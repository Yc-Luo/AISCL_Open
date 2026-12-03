"""Collaboration service for managing real-time collaboration snapshots."""

import asyncio
import logging
from datetime import datetime
from typing import Optional, Dict
from uuid import uuid4

from beanie import PydanticObjectId
from pymongo import ReturnDocument

from app.repositories.collaboration_snapshot import CollaborationSnapshot
from app.repositories.document import Document

logger = logging.getLogger(__name__)

try:
    import y_py as Y
except ImportError:  # pragma: no cover - handled at runtime in deployments
    Y = None


class InvalidDocumentUpdate(ValueError):
    pass


class DocumentSaveConflict(RuntimeError):
    pass


def _apply_document_update(ydoc, update: bytes) -> None:
    try:
        Y.apply_update(ydoc, update)
    except Exception as exc:
        raise InvalidDocumentUpdate("Invalid Yjs document update") from exc


def _state_vector_clocks(vector: bytes) -> dict[int, int]:
    # Yjs v1 state vectors encode a count, then client/clock pairs as varuints.
    remaining = iter(vector)

    def read_varuint():
        result = shift = 0
        for byte in remaining:
            result |= (byte & 0x7F) << shift
            if byte < 0x80:
                return result
            shift += 7
        raise ValueError("Truncated Yjs state vector")

    clocks = {}
    for _ in range(read_varuint()):
        client = read_varuint()
        clocks[client] = read_varuint()
    return clocks


class CollaborationService:
    def __init__(self):
        self._debounce_tasks: Dict[str, asyncio.Task] = {}

    async def persist_document(
        self,
        resource_id: str,
        update: bytes,
        *,
        fields: dict | None = None,
        html_fields: dict | None = None,
        required_clocks: list[list[int]] | None = None,
    ) -> tuple[Document | None, bool]:
        """Merge into the latest state across workers; reject stale HTML projections."""
        if Y is None:
            raise RuntimeError("Document collaboration is unavailable")

        client_snapshot = None
        if html_fields is not None:
            incoming = Y.YDoc()
            _apply_document_update(incoming, update)
            client_snapshot = Y.encode_state_as_update(incoming)
        collection = Document.get_motor_collection()
        object_id = PydanticObjectId(resource_id)
        for _ in range(8):
            current = await collection.find_one(
                {"_id": object_id}, {"content_state": 1, "content_state_revision": 1},
            )
            if current is None:
                return None, False
            ydoc = Y.YDoc()
            if current.get("content_state"):
                _apply_document_update(ydoc, current["content_state"])
            _apply_document_update(ydoc, update)
            if required_clocks:
                persisted_clocks = _state_vector_clocks(Y.encode_state_vector(ydoc))
                if any(persisted_clocks.get(client, 0) < clock for client, clock in required_clocks):
                    # y_py can leave an out-of-order delta pending without encoding it in the snapshot.
                    raise DocumentSaveConflict("Document update is waiting for earlier changes")
            merged = Y.encode_state_as_update(ydoc)
            needs_refresh = client_snapshot is not None and merged != client_snapshot
            changes = {
                **(fields or {}),
                **({} if needs_refresh else (html_fields or {})),
                "content_state": merged,
                "content_state_revision": uuid4().hex,
                "updated_at": datetime.utcnow(),
            }
            saved = await collection.find_one_and_update(
                {"_id": object_id, "content_state_revision": current.get("content_state_revision")},
                {"$set": changes},
                return_document=ReturnDocument.AFTER,
            )
            if saved is not None:
                return Document.model_validate(saved), needs_refresh
        raise DocumentSaveConflict("Document changed while saving")

    async def load_latest_snapshot(self, resource_id: str, snapshot_type: str = "whiteboard") -> Optional[bytes]:
        """
        Load the latest snapshot for a project/document and type.
        resource_id: project_id (for whiteboard/inquiry) or document_id (for docs)
        """
        logger.info(f"Loading snapshot for {resource_id} ({snapshot_type})")
        
        if snapshot_type == "document":
            document = await Document.get(resource_id)
            return document.content_state if document and document.content_state else None

        snapshot = await CollaborationSnapshot.get_latest(resource_id)
        if snapshot and snapshot.snapshot_data:
            return snapshot.snapshot_data.get("data")
        return None

    async def save_snapshot(self, resource_id: str, state: bytes, snapshot_type: str = "whiteboard"):
        """Save a snapshot for a specific resource (project, doc, etc)."""
        logger.info(f"Saving snapshot for {resource_id} ({snapshot_type}, {len(state)} bytes)")

        if snapshot_type == "document":
            document, _ = await self.persist_document(resource_id, state)
            if document is None:
                raise LookupError("Document no longer exists")
            return
        
        snapshot = CollaborationSnapshot(
            project_id=resource_id, # Reusing this field as generic resource ID
            snapshot_data={"data": state}
        )
        await snapshot.save()

    async def debounced_save(self, resource_id: str, state: bytes, snapshot_type: str = "whiteboard", wait: float = 2.0):
        """Debounce save operations."""
        key = f"{snapshot_type}:{resource_id}"
        
        if key in self._debounce_tasks:
            self._debounce_tasks[key].cancel()
            
        async def delayed_save():
            await asyncio.sleep(wait)
            try:
                await self.save_snapshot(resource_id, state, snapshot_type)
            except Exception as e:
                logger.error(f"Error in debounced save: {e}")
            finally:
                self._debounce_tasks.pop(key, None)

        self._debounce_tasks[key] = asyncio.create_task(delayed_save())


collaboration_service = CollaborationService()
