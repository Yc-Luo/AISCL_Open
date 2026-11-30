"""Project-scoped, whitelisted projection of committed inquiry board revisions."""

import json
import math
import re
import zlib
from urllib.parse import unquote, urlsplit, urlunsplit

from bson import ObjectId

from app.repositories.inquiry_snapshot import InquirySnapshot
from app.repositories.resource import Resource

OBJECT_FIELDS = (
    "object_kind object_type label content position_x position_y "
    "source_object_id source_url source_title image_resource_id author_id "
    "source_node_id target_node_id source_handle target_handle relation"
)
TABLE_SCHEMAS = {
    "inquiry_checkpoints": "case_id checkpoint revision_id snapshot_version occurred_at status",
    "inquiry_objects": f"case_id checkpoint revision_id object_id {OBJECT_FIELDS}",
    "inquiry_changes": (
        "case_id event_id revision_id snapshot_version change_index occurred_at actor_id actor_type "
        "stage_id stage_label_zh experiment_version_id object_id object_kind action changed_fields "
        "source_node_id target_node_id before_state after_state"
    ),
    "inquiry_observations": (
        "case_id observation_id occurred_at actor_id actor_type stage_id stage_label_zh "
        "experiment_version_id event_type object_id source_node_id target_node_id"
    ),
}
_KINDS = {"nodes": "node", "edges": "edge", "scrapbook": "material"}
_IMAGE_PATH = re.compile(r"/api/v1/storage/resources/([a-fA-F0-9]{24})/view")
_MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024


def board_object_id(kind, raw_id):
    if kind in _KINDS.values() and isinstance(raw_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", raw_id):
        return f"inquiry_{kind}:{raw_id}"
    return None


def _text(value):
    return value if isinstance(value, str) else None


def _coord(value):
    return value if type(value) in (int, float) and -1_000_000 <= value <= 1_000_000 and math.isfinite(value) else None


def _source_url(value):
    if not isinstance(value, str) or "\\" in value or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value)
        path = unquote(parsed.path)
        if path.startswith("/api/") or "/ai/attachments" in path.lower():
            return None
        if parsed.scheme in {"https", "http"} and parsed.hostname and parsed.username is None:
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        if not parsed.scheme and not parsed.netloc and value.startswith("/") and not value.startswith("//"):
            return parsed.path
    except ValueError:
        pass
    return None


def _image_id(value):
    if isinstance(value, str):
        try:
            match = _IMAGE_PATH.fullmatch(urlsplit(value).path)
        except ValueError:
            return None
        if match:
            return str(ObjectId(match[1]))
    return None


def _object_state(kind, item, actor):
    if not isinstance(item, dict):
        return None
    if kind == "edge":
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        fields = {
            "object_kind": kind,
            "source_node_id": board_object_id("node", item.get("source")),
            "target_node_id": board_object_id("node", item.get("target")),
            "source_handle": _text(item.get("sourceHandle")),
            "target_handle": _text(item.get("targetHandle")),
            "relation": _text(data.get("label")),
        }
    else:
        data = item if kind == "material" else item.get("data")
        if not isinstance(data, dict):
            data = {}
        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        fields = {
            "object_kind": kind, "object_type": _text(item.get("type")),
            "label": _text(data.get("label")), "content": _text(data.get("content")),
            "position_x": _coord(position.get("x")), "position_y": _coord(position.get("y")),
            "source_object_id": board_object_id("material", data.get("sourceRef")),
            "source_url": _source_url(data.get("sourceUrl")),
            "source_title": _text(data.get("sourceTitle")),
            "image_resource_id": _image_id(data.get("imageUrl")),
            "author_id": actor(data.get("authorId")),
        }
    return {key: value for key, value in fields.items() if value is not None}


def _changes(row, case, actor, stage_fields):
    revision = f"inquiry:{row['_id']}"
    for index, change in enumerate(row.get("committed_changes") or [], 1):
        kind, action = change.get("kind"), change.get("action")
        object_id = board_object_id(kind, change.get("object_id"))
        if not object_id or action not in {"create", "update", "delete"}:
            continue
        before = _object_state(kind, change.get("before"), actor)
        after = _object_state(kind, change.get("after"), actor)
        state = after or before or {}
        yield {
            "case_id": case, "event_id": f"inquiry_change:{row['_id']}:{index}",
            "revision_id": revision, "snapshot_version": row.get("snapshot_version"), "change_index": index,
            "occurred_at": row.get("created_at"), "actor_id": actor(row.get("created_by")),
            "actor_type": row.get("actor_type"), "experiment_version_id": row.get("experiment_version_id"),
            **stage_fields(row.get("stage_id")),
            "object_id": object_id, "object_kind": kind, "action": action,
            "source_node_id": state.get("source_node_id"), "target_node_id": state.get("target_node_id"),
            "before_state": before, "after_state": after,
        }


def _read_checkpoint(row):
    data = row.get("data")
    if not isinstance(data, bytes):
        raise ValueError("Missing board bytes")
    if row.get("compressed"):
        inflater = zlib.decompressobj()
        data = inflater.decompress(data, _MAX_CHECKPOINT_BYTES + 1)
        if not inflater.eof:
            raise ValueError("Incomplete or oversized board")
    if len(data) > _MAX_CHECKPOINT_BYTES:
        raise ValueError("Oversized board")
    board = json.loads(data)
    if not isinstance(board, dict) or not any(key in board for key in _KINDS):
        raise ValueError("Not an inquiry board")
    if any(not isinstance(board.get(key, []), list) for key in _KINDS):
        raise ValueError("Invalid inquiry board collections")
    return board


def _add_checkpoint(row, label, case, actor, tables):
    if row is None:
        return
    revision = f"inquiry:{row['_id']}"
    record = {
        "case_id": case, "checkpoint": label, "revision_id": revision,
        "snapshot_version": row.get("snapshot_version"), "occurred_at": row.get("created_at"),
        "status": "ok",
    }
    tables["inquiry_checkpoints"].append(record)
    try:
        board = _read_checkpoint(row)
    except (ValueError, zlib.error, RecursionError):
        record["status"] = "unreadable"
        return
    for collection, kind in _KINDS.items():
        for item in board.get(collection, []):
            object_id = board_object_id(kind, item.get("id")) if isinstance(item, dict) else None
            state = _object_state(kind, item, actor)
            if object_id and state:
                tables["inquiry_objects"].append({
                    "case_id": case, "checkpoint": label, "revision_id": revision, "object_id": object_id,
                    **state,
                })


async def collect_inquiry_evidence(tables, project_id, case, actor, bounds, stage_filter, stage_fields):
    collection = InquirySnapshot.get_motor_collection()

    async def last_checkpoint(filter_fields):
        return await collection.find_one(
            {"project_id": project_id, "data": {"$type": "binData"}, **filter_fields},
            {name: 1 for name in ("data", "compressed", "created_at", "snapshot_version")},
            sort=[("snapshot_version", -1), ("created_at", -1), ("_id", -1)],
        )

    upper = {"created_at": {"$lt": bounds["$lt"]}} if "$lt" in bounds else {}
    # Pin the closing version first so edits committed while exporting cannot change what is replayed.
    closing = None if stage_filter else await last_checkpoint(upper)
    revisions = await collection.find(
        {
            "project_id": project_id, "committed_changes": {"$type": "array"},
            **({"created_at": bounds} if bounds else {}), **stage_filter,
            **({} if stage_filter else {"snapshot_version": {"$lte": closing["snapshot_version"] if closing else 0}}),
        },
        {name: 1 for name in (
            "snapshot_version", "created_at", "created_by", "actor_type", "stage_id",
            "experiment_version_id", "committed_changes",
        )},
    ).sort("snapshot_version", 1).to_list(None)
    changes = tables["inquiry_changes"]
    for row in revisions:
        changes.extend(_changes(row, case, actor, stage_fields))

    if not stage_filter:
        if revisions:
            opening = await last_checkpoint({**upper, "snapshot_version": {"$lt": revisions[0]["snapshot_version"]}})
        elif "$gte" in bounds:
            opening = await last_checkpoint({"created_at": {"$lt": bounds["$gte"]}})
        else:
            opening = None
        _add_checkpoint(opening, "opening", case, actor, tables)
        _add_checkpoint(closing, "closing", case, actor, tables)

    states = [
        *tables["inquiry_objects"],
        *(change[field] for change in changes for field in ("before_state", "after_state") if change[field]),
    ]
    image_ids = {state["image_resource_id"] for state in states if "image_resource_id" in state}
    if image_ids:
        images = await Resource.get_motor_collection().find(
            {"project_id": project_id, "_id": {"$in": [ObjectId(value) for value in sorted(image_ids)]}},
            {"_id": 1},
        ).to_list(None)
        authorized = {str(image["_id"]) for image in images}
        for state in states:
            image_id = state.get("image_resource_id")
            if image_id in authorized:
                state["image_resource_id"] = f"resource:{image_id}"
            else:
                state.pop("image_resource_id", None)
    for change in changes:
        before, after = change["before_state"] or {}, change["after_state"] or {}
        change["changed_fields"] = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    return {row["object_id"] for row in tables["inquiry_objects"]} | {row["object_id"] for row in changes}


def confirmed_inquiry_event(change):
    kind, action = change["object_kind"], change["action"]
    fields = set(change["changed_fields"])
    if kind == "node" and action == "update":
        if fields == {"content"}:
            event_type = "node_content_commit"
        elif fields == {"object_type"}:
            event_type = "node_type_update"
        elif fields and fields <= {"position_x", "position_y"}:
            event_type = "node_position_commit"
        else:
            event_type = "node_update"
    elif kind == "edge" and action == "update" and fields == {"relation"}:
        event_type = "edge_relation_toggle"
    else:
        name = "card" if kind == "material" else kind
        event_type = f"{name}_{'add' if action == 'create' else action}"
    keys = (
        "case_id", "event_id", "object_id", "occurred_at", "actor_type", "actor_id", "stage_id", "stage_label_zh",
        "experiment_version_id", "revision_id", "snapshot_version", "change_index",
    )
    return {
        **{key: change[key] for key in keys},
        "event_source": "inquiry_revision", "event_domain": "inquiry_structure", "event_type": event_type,
    }
