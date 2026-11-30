"""Inquiry service for snapshot management."""

import zlib
import asyncio
import json
import logging
from datetime import datetime, timedelta
from hashlib import sha256
from time import time
from typing import Dict, Optional

from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError

from app.core.schemas.inquiry_board import BoardMutation
from app.repositories.inquiry_snapshot import CommittedBoardChange, InquirySnapshot

logger = logging.getLogger(__name__)


class BoardWriteBusy(RuntimeError):
    pass


class BoardTooLarge(ValueError):
    pass


def _revision_id(project_id: str, version: int) -> PydanticObjectId:
    # Reserve one Mongo _id per project/version so simultaneous writers cannot branch the history.
    return PydanticObjectId(sha256(f"inquiry-board:{project_id}:{version}".encode()).digest()[:12])


def _apply_board_changes(board: dict, mutation: BoardMutation, actor_id: str, actor_name: str) -> dict:
    nodes = {n["id"]: n for n in board["nodes"]}
    edges = {e["id"]: e for e in board["edges"]}
    cards = {c["id"]: c for c in board["scrapbook"]}
    now_ms = int(time() * 1000)
    for command in mutation.changes:
        action, item_id = command.action, command.id
        if action == "node_create" and item_id not in nodes:
            nodes[item_id] = {
                "id": item_id, "type": command.type, "position": command.position.model_dump(),
                "data": {**command.data.model_dump(exclude_none=True), "authorId": actor_id},
            }
        elif action == "node_update" and item_id in nodes:
            node = nodes[item_id].copy()
            if command.type is not None:
                node["type"] = command.type
            if command.position is not None:
                node["position"] = command.position.model_dump()
            if command.data is not None:
                node["data"] = {**node.get("data", {}), **command.data.model_dump(exclude_unset=True)}
            nodes[item_id] = node
        elif action == "node_delete":
            nodes.pop(item_id, None)
            edges = {key: edge for key, edge in edges.items() if item_id not in (edge.get("source"), edge.get("target"))}
        elif action == "edge_create" and item_id not in edges and command.source in nodes and command.target in nodes:
            duplicate = any(
                edge.get("source") == command.source and edge.get("target") == command.target
                and edge.get("sourceHandle") == command.sourceHandle and edge.get("targetHandle") == command.targetHandle
                for edge in edges.values()
            )
            if not duplicate:
                edges[item_id] = {
                    "id": item_id, "type": "argument", "source": command.source, "target": command.target,
                    "sourceHandle": command.sourceHandle, "targetHandle": command.targetHandle,
                    "data": {"label": command.relation},
                }
        elif action == "edge_update" and item_id in edges:
            edge = edges[item_id]
            edges[item_id] = {**edge, "data": {**edge.get("data", {}), "label": command.relation}}
        elif action == "edge_delete":
            edges.pop(item_id, None)
        elif action == "card_create" and item_id not in cards:
            cards[item_id] = {
                "id": item_id, "type": command.type, "content": "",
                **command.data.model_dump(exclude_none=True),
                "authorId": actor_id, "authorName": actor_name, "createdAt": now_ms,
            }
        elif action == "card_delete":
            cards.pop(item_id, None)
    return {"nodes": list(nodes.values()), "edges": list(edges.values()), "scrapbook": list(cards.values())}


def _committed_board_changes(before: dict, after: dict) -> list[CommittedBoardChange]:
    # Compare final states so intermediate commands and implicit edge removals are handled alike.
    changes: list[CommittedBoardChange] = []
    for kind, key in (("node", "nodes"), ("edge", "edges"), ("material", "scrapbook")):
        previous = {item["id"]: item for item in before[key]}
        current = {item["id"]: item for item in after[key]}
        for object_id in sorted(previous.keys() | current.keys()):
            old, new = previous.get(object_id), current.get(object_id)
            if old != new:
                changes.append({
                    "kind": kind, "object_id": object_id,
                    "action": "create" if old is None else "delete" if new is None else "update",
                    "before": old, "after": new,
                })
    return changes


class InquiryService:
    """Service for managing deep inquiry space snapshots."""

    _last_activity: Dict[str, datetime] = {}
    _last_snapshot: Dict[str, datetime] = {}
    _debounce_tasks: Dict[str, asyncio.Task] = {}

    DEBOUNCE_INTERVAL = timedelta(seconds=5)
    FORCE_SAVE_INTERVAL = timedelta(seconds=60)

    @classmethod
    def read_board(cls, snapshot: Optional[InquirySnapshot]) -> dict:
        if snapshot is None:
            return {"nodes": [], "edges": [], "scrapbook": []}
        board = json.loads(cls.decode_snapshot_data(snapshot))
        if not isinstance(board, dict):
            raise ValueError("Invalid inquiry snapshot")
        payload = {}
        for key in ("nodes", "edges", "scrapbook"):
            items = board.get(key, [])
            if not isinstance(items, list) or any(not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in items):
                raise ValueError("Invalid inquiry snapshot")
            payload[key] = items
        return payload

    @classmethod
    async def change_board(
        cls,
        project_id: str,
        mutation: BoardMutation,
        actor_id: str,
        actor_name: str,
        *,
        stage_id: str | None = None,
        experiment_version_id: str | None = None,
        actor_type: str | None = None,
    ) -> InquirySnapshot:
        for attempt in range(8):
            latest = await cls.load_latest_snapshot_record(project_id)
            if await InquirySnapshot.find_one({"project_id": project_id, "mutation_id": mutation.mutation_id}):
                # A retry after a lost HTTP response must not reapply an older field value.
                current = await cls.load_latest_snapshot_record(project_id)
                if current is not None:
                    return current
            version = (latest.snapshot_version if latest else 0) + 1
            previous = cls.read_board(latest)
            board = _apply_board_changes(previous, mutation, actor_id, actor_name)
            raw = json.dumps(board, ensure_ascii=False, separators=(",", ":")).encode()
            if len(raw) > 2 * 1024 * 1024:
                raise BoardTooLarge("Board exceeds 2 MiB")
            snapshot = InquirySnapshot(
                id=_revision_id(project_id, version), project_id=project_id, data=zlib.compress(raw),
                compressed=True, snapshot_version=version, mutation_id=mutation.mutation_id, created_by=actor_id,
                committed_changes=_committed_board_changes(previous, board),
                stage_id=stage_id, experiment_version_id=experiment_version_id, actor_type=actor_type,
            )
            try:
                return await snapshot.insert()
            except DuplicateKeyError:
                # Another writer committed. Read and replay only this command against that revision.
                await asyncio.sleep(0.005 * (attempt + 1))
        raise BoardWriteBusy("Board write contention")

    @classmethod
    async def save_snapshot(
        cls,
        project_id: str,
        snapshot_data: bytes,
        compress: bool = True,
        base_version: Optional[int] = None,
        created_by: Optional[str] = None,
    ) -> str:
        """Save inquiry space snapshot."""
        if not project_id:
            raise ValueError("project_id cannot be empty")
        if not snapshot_data:
            raise ValueError("snapshot_data cannot be empty")

        data_to_save = snapshot_data
        is_compressed = False
        
        if compress:
            try:
                compressed_data = zlib.compress(snapshot_data)
                if len(compressed_data) < len(snapshot_data):
                    data_to_save = compressed_data
                    is_compressed = True
            except Exception as e:
                logger.warning(f"Compression failed: {e}")

        try:
            latest_snapshots = (
                await InquirySnapshot.find({"project_id": project_id})
                .sort("-snapshot_version")
                .limit(1)
                .to_list()
            )
            latest = latest_snapshots[0] if latest_snapshots else None
            next_version = (latest.snapshot_version + 1) if latest else 1
            if base_version is not None and latest and base_version < latest.snapshot_version:
                raise ValueError(f"snapshot_conflict:{latest.snapshot_version}")

            snapshot = InquirySnapshot(
                project_id=project_id,
                data=data_to_save,
                snapshot_version=next_version,
                compressed=is_compressed,
                created_by=created_by,
            )
            await snapshot.insert()
            
            cls._last_snapshot[project_id] = datetime.utcnow()
            logger.info(f"Saved inquiry snapshot for project {project_id} (version {next_version}, compressed={is_compressed})")
            return str(snapshot.id)
        except Exception as e:
            logger.error(f"Failed to save inquiry snapshot: {str(e)}")
            raise

    @classmethod
    async def load_latest_snapshot(cls, project_id: str) -> Optional[bytes]:
        """Load latest inquiry snapshot."""
        try:
            snapshots = (
                await InquirySnapshot.find({"project_id": project_id})
                .sort("-snapshot_version")
                .limit(1)
                .to_list()
            )
            snapshot = snapshots[0] if snapshots else None

            if snapshot:
                data = snapshot.data
                if getattr(snapshot, "compressed", False):
                    try:
                        data = zlib.decompress(data)
                    except Exception as e:
                        logger.error(f"Failed to decompress inquiry snapshot: {e}")
                        raise
                return data
            return None
        except Exception as e:
            logger.error(f"Failed to load inquiry snapshot: {str(e)}")
            raise

    @classmethod
    async def load_latest_snapshot_record(cls, project_id: str) -> Optional[InquirySnapshot]:
        snapshots = (
            await InquirySnapshot.find({"project_id": project_id})
            .sort("-snapshot_version", "-created_at")
            .limit(1)
            .to_list()
        )
        return snapshots[0] if snapshots else None

    @classmethod
    def decode_snapshot_data(cls, snapshot: InquirySnapshot) -> bytes:
        data = snapshot.data
        if getattr(snapshot, "compressed", False):
            data = zlib.decompress(data)
        return data

inquiry_service = InquiryService()
