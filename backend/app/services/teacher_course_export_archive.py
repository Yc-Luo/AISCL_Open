"""Collect explicitly group-visible data for the teacher export jobs."""

import csv
import io
import json
import re
import shutil
import tempfile
import zipfile
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from bson import ObjectId
from bs4 import BeautifulSoup

from app.core.datetime_utils import CHINA_TZ, ensure_aware_utc, utc_isoformat
from app.services.scaffold_followup_service import PUBLIC_SCAFFOLD
from app.core.db.mongodb import mongodb
from app.core.schemas.learning_design import DEFAULT_STAGE_NAMES
from app.core.schemas.research_events import AI_RETRIEVAL_EVENTS, LEARNER_WEB_EVENTS, WEB_FALLBACK_STATUSES
from app.repositories.chat_log import ChatLog
from app.repositories.collaboration_snapshot import CollaborationSnapshot
from app.repositories.course import Course
from app.repositories.document import Document, DocumentVersion
from app.repositories.inquiry_snapshot import InquirySnapshot
from app.repositories.project import Project
from app.repositories.research_event import ResearchEvent
from app.repositories.resource import Resource
from app.repositories.task import Task
from app.repositories.task_submission_artifact import TaskSubmissionArtifact
from app.repositories.user import User
from app.repositories.wiki_item import WikiItem
from app.services.agents.multi_agent_stage_matrix import STAGE_ALIASES
from app.services.research_config_service import ResearchConfigService
from app.services.teacher_inquiry_export import (
    TABLE_SCHEMAS as INQUIRY_TABLE_SCHEMAS,
    board_object_id,
    collect_inquiry_evidence,
    confirmed_inquiry_event,
)


STAGES = {
    **ResearchConfigService.LEGACY_STAGE_ID_MAP,
    **STAGE_ALIASES,
    "问题建构": "problem_construction",
    "summary": "application_solution",
    "reflection": "application_solution",
}
PRIVATE_FLAGS = ("teacher_help_request", "teacher_private_reply", "private")
SUBMITTED = ("submitted", "late_submitted", "auto_submitted")
COUNTS = {
    "discussion": "public_messages",
    "document_versions": "document_saves",
    "knowledge": "knowledge_items",
    "submissions": "task_submissions",
    "resources": "library_uploads",
}
GROUP_TABLES = {
    "participation": ("members", *COUNTS, "group_counts", "student_counts"),
    "artifacts": (
        "documents",
        "document_versions",
        "knowledge",
        "snapshots",
        "submissions",
        "submission_files",
        "resources",
    ),
    "research": (
        "members",
        "discussion",
        "documents",
        "knowledge",
        "snapshots",
        "submissions",
        "event_sequence",
        "stage_summary",
        "document_update_operations",
        "learning_design_applications",
        "scaffold_followups",
        *INQUIRY_TABLE_SCHEMAS,
    ),
}
SCHEMAS = {
    "groups": "case_id project_id group_code group_name group_condition ai_scaffold_mode process_scaffold_mode template_key learning_design_revision learning_design_effective_at",
    "members": "case_id actor_id role display_name",
    "discussion": "case_id object_id actor_id actor_type occurred_at stage_id stage_label_zh experiment_version_id message_type event_type reply_to_object_id content",
    "documents": "case_id object_id actor_id occurred_at title text html reference_only",
    "document_versions": "case_id object_id document_id actor_id occurred_at version_number",
    "knowledge": "case_id object_id actor_id occurred_at stage_id stage_label_zh item_type title content source_id source_url",
    "snapshots": "case_id object_id actor_id occurred_at snapshot_type snapshot_version",
    "submissions": "case_id object_id actor_id occurred_at title release_id status note linked_object_ids reference_only",
    "submission_files": "case_id object_id task_id actor_id occurred_at filename mime_type size artifact_type archive_path",
    "resources": "case_id object_id actor_id occurred_at filename mime_type size archive_path",
    "event_sequence": "case_id sequence_index event_id event_source event_domain event_type actor_id actor_type occurred_at stage_id stage_label_zh experiment_version_id object_id search_id source_id result_rank result_count query_length revision_id snapshot_version change_index web_fallback_status",
    "document_update_operations": "case_id operation_id object_id actor_id occurred_at operation_type payload_size",
    "learning_design_applications": "case_id design_revision previous_revision actor_id occurred_at source opening_context",
    "scaffold_followups": "case_id ai_message_id relation followup_message_id document_id document_version_id version_number revision_saved_at actor_id occurred_at stage_id",
    "stage_summary": "case_id stage_id stage_label_zh events public_messages unique_student_actors",
    "group_counts": "case_id student_count " + " ".join(COUNTS.values()),
    "student_counts": "case_id actor_id display_name " + " ".join(COUNTS.values()),
    "file_errors": "case_id object_id filename reason",
    **INQUIRY_TABLE_SCHEMAS,
}

# Only public research streams. Dialogue comes from ChatLog so it can be linked
# to real, visibility-checked messages instead of duplicate or private events.
EVENT_TYPES = {
    "stage_transition": (
        "learning_stage_enter",
        "learning_stage_transition",
        "group_leader_stage_change",
    ),
    "inquiry_structure": (
        "node_add",
        "node_content_commit",
        "node_position_commit",
        "node_type_update",
        "node_delete",
        "node_remove",
        "edge_add",
        "edge_relation_toggle",
        "edge_delete",
        "evidence_source_bind",
        "evidence_source_open",
        "card_to_node",
    ),
    "shared_record": (
        "shared_record_content_commit",
        "shared_record_save",
        "shared_record_create",
        "shared_record_annotation_create",
        "shared_record_annotation_edit",
        "shared_record_annotation_reply",
        "shared_record_annotation_resolve",
        "shared_record_annotation_delete",
        "course_task_submit",
        "course_task_auto_submit",
    ),
    "wiki": ("wiki_item_created", "wiki_item_updated", "wiki_item_quoted"),
    "rag": tuple(sorted(LEARNER_WEB_EVENTS)),
}
DOCUMENT_SCOPE = {"scope": {"$in": ["shared", None]}}
LIBRARY_SCOPE = {"source_type": {"$in": ["library", None]}}


def _object_ids(values):
    return sorted({ObjectId(value) for value in values if ObjectId.is_valid(value)})


async def _find(model, query, fields):
    return await _projected(model.get_motor_collection(), query, fields)


async def _projected(collection, query, fields):
    return await collection.find(query, {field: 1 for field in fields.split()}).to_list(
        None
    )


def _window(from_date, through_date):
    if from_date and through_date and from_date > through_date:
        raise ValueError("Invalid export date range")
    bounds = {}
    if from_date:
        bounds["$gte"] = datetime.combine(from_date, time.min, CHINA_TZ).astimezone(
            timezone.utc
        )
    if through_date and through_date != date.max:
        bounds["$lt"] = datetime.combine(
            through_date + timedelta(days=1), time.min, CHINA_TZ
        ).astimezone(timezone.utc)
    return bounds


def _dated(field, bounds):
    return {field: bounds} if bounds else {}


def _stage(value):
    return STAGES.get(value) if isinstance(value, str) else None


def _staged(field, stage_id):
    return (
        {
            field: {
                "$in": [alias for alias, stage in STAGES.items() if stage == stage_id]
            }
        }
        if stage_id
        else {}
    )


def _stage_fields(stage_id):
    return {"stage_id": stage_id, "stage_label_zh": DEFAULT_STAGE_NAMES.get(stage_id)}


def _public(prefix):
    return {
        **{f"{prefix}.{flag}": {"$ne": True} for flag in PRIVATE_FLAGS},
        f"{prefix}.visibility": {"$nin": ["private", "personal"]},
        f"{prefix}.scope": {"$nin": ["private", "personal"]},
    }


def _stable_id(course_id, kind, value):
    return f"{kind}-{uuid5(NAMESPACE_URL, f'aiscl:{course_id}:{kind}:{value}').hex}"


def _id(kind, value):
    return f"{kind}:{value}"


def _record(case, actor, kind, item, user_field, time_field):
    return {
        "case_id": case,
        "object_id": _id(kind, item["_id"]),
        "actor_id": actor(item.get(user_field)),
        "occurred_at": item.get(time_field),
    }


async def _discussion(scope, case, actor, actor_type, bounds, stage_id):
    rows = await _find(
        ChatLog,
        {
            **scope,
            **_public("metadata"),
            **_dated("created_at", bounds),
            **_staged("metadata.stage_id", stage_id),
            "metadata.public_reply": {"$ne": False},
            # Group chat and private tutors share the chat_attachment resource type.
            "message_type": {"$in": ["text", "ai"]},
        },
        "user_id created_at message_type content metadata.stage_id metadata.experiment_version_id "
        "metadata.reply_to metadata.student_reply_to_ai",
    )
    discussion = []
    for item in rows:
        sender = item.get("user_id") or ""
        metadata = item.get("metadata") or {}
        auto_prompt = sender.startswith("auto_prompt:")
        is_ai = auto_prompt or sender == "ai_assistant" or item["message_type"] == "ai"
        discussion.append(
            {
                **_record(case, actor, "chat", item, "user_id", "created_at"),
                **_stage_fields(_stage(metadata.get("stage_id"))),
                "experiment_version_id": metadata.get("experiment_version_id"),
                "actor_type": "ai_assistant" if is_ai else actor_type(sender),
                "event_type": "auto_group_prompt_send"
                if auto_prompt
                else ("public_ai_message" if is_ai else "public_group_message"),
                "message_type": item["message_type"],
                "content": item.get("content"),
                "reply_to_object_id": _id("chat", metadata["reply_to"]) if ObjectId.is_valid(metadata.get("reply_to")) else None,
                "_student_reply_to_ai": metadata.get("student_reply_to_ai"),
            }
        )
    return discussion


async def _scaffold_followups(tables, project_id, case, actor, bounds, stage_id, shared_ids):
    quoted = []
    parent_ids = []
    for row in tables["discussion"]:
        reply_to = row.pop("_student_reply_to_ai", None)
        if ObjectId.is_valid(reply_to) and row.get("reply_to_object_id") == _id("chat", reply_to):
            parent_ids.append(reply_to)
            quoted.append((row, reply_to))
    if parent_ids:
        parents = await _find(
            ChatLog, {"project_id": project_id, "_id": {"$in": _object_ids(parent_ids)}, **PUBLIC_SCAFFOLD}, "_id",
        )
        visible_ids = {str(row["_id"]) for row in parents}
        tables["scaffold_followups"].extend({
            "case_id": case, "ai_message_id": _id("chat", parent), "relation": "quoted_reply",
            "followup_message_id": row["object_id"], "actor_id": row["actor_id"],
            "occurred_at": row["occurred_at"], "stage_id": row["stage_id"],
        } for row, parent in quoted if parent in visible_ids)

    if not shared_ids:
        return
    sources = await _find(
        ChatLog, {"project_id": project_id, **PUBLIC_SCAFFOLD,
                  "metadata.document_revision_links": {"$type": "array"}},
        "created_at metadata.document_revision_links",
    )
    candidates = []
    shared = set(shared_ids)
    for source in sources:
        for link in (source.get("metadata") or {}).get("document_revision_links") or []:
            stage = _stage(link.get("stage_id"))
            timestamp = link.get("linked_at")
            if not isinstance(timestamp, datetime) or (stage_id and stage != stage_id) or link.get("document_id") not in shared:
                continue
            timestamp = ensure_aware_utc(timestamp)
            if ("$gte" in bounds and timestamp < bounds["$gte"]) or ("$lt" in bounds and timestamp >= bounds["$lt"]):
                continue
            candidates.append((source, link, stage, timestamp))
    revision_ids = _object_ids(link.get("revision_id") for _, link, _, _ in candidates)
    if not revision_ids:
        return
    versions = await _find(
        DocumentVersion, {"_id": {"$in": revision_ids}, "document_id": {"$in": shared_ids}, "scope": "shared"},
        "document_id created_at created_by version_number",
    )
    by_id = {str(row["_id"]): row for row in versions}
    linked_docs = set()
    for source, link, stage, timestamp in candidates:
        version = by_id.get(link.get("revision_id"))
        if (not version or version["document_id"] != link["document_id"]
                or version["created_by"] != link.get("student_id")
                or ensure_aware_utc(version["created_at"]) <= ensure_aware_utc(source["created_at"])):
            continue
        doc_id = _id("document", version["document_id"])
        linked_docs.add(doc_id)
        tables["scaffold_followups"].append({
            "case_id": case, "ai_message_id": _id("chat", source["_id"]), "relation": "linked_document_revision",
            "document_id": doc_id, "document_version_id": _id("version", version["_id"]),
            "version_number": version["version_number"], "revision_saved_at": version["created_at"],
            "actor_id": actor(version["created_by"]), "occurred_at": timestamp, "stage_id": stage,
        })
    _reference_documents(tables, case, linked_docs)


async def _documents(tables, scope, case, actor, bounds, profile):
    query = {**scope, **DOCUMENT_SCOPE}
    if profile == "participation" or bounds:
        shared_ids = [str(item["_id"]) for item in await _find(Document, query, "_id")]
    else:
        shared_ids = []

    if profile != "participation":
        rows = await _find(
            Document,
            {**query, **_dated("updated_at", bounds)},
            "title content last_modified_by updated_at",
        )
        for item in rows:
            html = item.get("content") or ""
            tables["documents"].append(
                {
                    **_record(
                        case, actor, "document", item, "last_modified_by", "updated_at"
                    ),
                    "title": item.get("title"),
                    "html": html,
                    "text": BeautifulSoup(html, "html.parser").get_text(
                        " ", strip=True
                    ),
                    "reference_only": False,
                }
            )
        if not bounds:
            shared_ids = [str(item["_id"]) for item in rows]

    if profile != "research" and shared_ids:
        versions = await _find(
            DocumentVersion,
            {"document_id": {"$in": shared_ids}, **_dated("created_at", bounds)},
            "document_id version_number created_by created_at",
        )
        exported = {row["object_id"] for row in tables.get("documents", ())}
        for version in versions:
            document_id = _id("document", version["document_id"])
            tables["document_versions"].append(
                {
                    **_record(
                        case, actor, "version", version, "created_by", "created_at"
                    ),
                    "document_id": document_id,
                    "version_number": version.get("version_number"),
                }
            )
            if profile == "artifacts" and document_id not in exported:
                tables["documents"].append(
                    {"case_id": case, "object_id": document_id, "reference_only": True}
                )
                exported.add(document_id)
    return shared_ids


async def _knowledge(scope, case, actor, bounds, stage_id, shared_ids, include_content):
    project_id = scope["project_id"]
    rows = await _find(
        WikiItem,
        {
            **scope,
            **_dated("updated_at", bounds),
            **_staged("stage_id", stage_id),
            "visibility": {"$in": ["project", "group", None]},
            "group_id": {"$in": [None, project_id, f"project:{project_id}"]},
            "$or": [
                {"source_type": {"$in": ["manual", "teacher_brief", "inquiry", "web", None]}},
                {"source_type": "document", "source_id": {"$in": shared_ids}},
            ],
        },
        "created_by updated_at stage_id item_type title source_type source_id source_url"
        + (" content" if include_content else ""),
    )
    return [
        {
            **_record(case, actor, "wiki", item, "created_by", "updated_at"),
            **_stage_fields(_stage(item.get("stage_id"))),
            **{field: item.get(field) for field in ("item_type", "title", "content")},
            **({field: item.get(field) for field in ("source_id", "source_url")} if item.get("source_type") == "web" else {}),
            **({"_inquiry_node": item.get("source_id")} if item.get("source_type") == "inquiry" else {}),
        }
        for item in rows
    ]


async def _snapshots(scope, case, actor, bounds):
    rows = []
    for model, kind, time_field, fields in (
        (
            InquirySnapshot,
            "inquiry",
            "created_at",
            "created_by snapshot_type snapshot_version",
        ),
        (CollaborationSnapshot, "whiteboard", "updated_at", "snapshot_data.type"),
    ):
        query = {**scope, **_dated(time_field, bounds)}
        if model is CollaborationSnapshot:
            query["snapshot_data.type"] = {"$in": ["whiteboard", "inquiry", None]}
        for item in await _find(model, query, f"{fields} {time_field}"):
            rows.append(
                {
                    **_record(case, actor, kind, item, "created_by", time_field),
                    "snapshot_type": item.get("snapshot_type")
                    or (item.get("snapshot_data") or {}).get("type")
                    or kind,
                    "snapshot_version": item.get("snapshot_version"),
                }
            )
    return rows


async def _submissions(data, tables, scope, case, actor, bounds, course_id, profile):
    query = {
        **scope,
        "source_type": "course_task_release",
        "submission_status": {"$in": list(SUBMITTED)},
    }
    fields = "title course_task_release_id submission_status submitted_at submitted_by"
    if profile == "artifacts":
        fields += " submission_note artifact_document_id artifact_document_ids artifact_wiki_item_ids artifact_inquiry_snapshot_id artifact_snapshot_id submission_artifact_ids"
    tasks = await _find(Task, {**query, **_dated("submitted_at", bounds)}, fields)
    by_id = {str(item["_id"]): item for item in tasks}
    if profile == "artifacts":
        files = await _find(
            TaskSubmissionArtifact,
            {
                **scope,
                "course_id": {"$in": [course_id, None]},
                **_dated("uploaded_at", bounds),
            },
            "task_id filename file_key mime_type size artifact_type uploaded_at uploaded_by",
        )
        missing_parents = _object_ids(
            item["task_id"] for item in files if item["task_id"] not in by_id
        )
        if missing_parents:
            parents = await _find(
                Task,
                {**query, "_id": {"$in": missing_parents}},
                "submission_artifact_ids",
            )
            by_id.update({str(item["_id"]): item for item in parents})
        for item in files:
            parent = by_id.get(item["task_id"])
            if not parent or str(item["_id"]) not in (
                parent.get("submission_artifact_ids") or []
            ):
                continue
            prefix = f"projects/{scope['project_id']}/task-artifacts/{item['task_id']}/"
            row = _file_row(data, case, actor, "submission_file", item, prefix)
            row.update(
                task_id=_id("task", item["task_id"]),
                artifact_type=item.get("artifact_type"),
            )
            tables["submission_files"].append(row)

    targets = {
        row["object_id"]
        for name in ("documents", "knowledge", "snapshots", "submission_files")
        for row in tables.get(name, ())
    }
    for item in tasks:
        refs = [
            *(
                _id("document", value)
                for value in [
                    item.get("artifact_document_id"),
                    *(item.get("artifact_document_ids") or []),
                ]
                if value
            ),
            *(_id("wiki", value) for value in item.get("artifact_wiki_item_ids") or []),
            *(
                _id("submission_file", value)
                for value in item.get("submission_artifact_ids") or []
            ),
        ]
        if snapshot := item.get("artifact_inquiry_snapshot_id") or item.get(
            "artifact_snapshot_id"
        ):
            refs.extend((_id("inquiry", snapshot), _id("whiteboard", snapshot)))
        tables["submissions"].append(
            {
                **_record(case, actor, "task", item, "submitted_by", "submitted_at"),
                "title": item.get("title"),
                "release_id": item.get("course_task_release_id"),
                "status": item.get("submission_status"),
                "note": item.get("submission_note"),
                "linked_object_ids": sorted(set(refs) & targets),
                "reference_only": False,
            }
        )
    task_ids = {row["object_id"] for row in tables["submissions"]}
    for task_id in sorted(
        {row["task_id"] for row in tables.get("submission_files", ())} - task_ids
    ):
        tables["submissions"].append(
            {"case_id": case, "object_id": task_id, "reference_only": True}
        )


def _file_row(data, case, actor, kind, item, prefix=None):
    row = {
        **_record(case, actor, kind, item, "uploaded_by", "uploaded_at"),
        **{field: item.get(field) for field in ("filename", "mime_type", "size")},
    }
    if prefix:
        key = item.get("file_key") or ""
        # Never follow a pointer into another group or to a different file namespace.
        suffix = key.removeprefix(prefix)
        valid = key.startswith(prefix) and bool(re.fullmatch(r"[A-Za-z0-9_-]+", suffix))
        data["originals"].setdefault(case, []).append((row, key if valid else None))
    return row


async def _resources(data, scope, case, actor, bounds, prefix=None):
    rows = await _find(
        Resource,
        {**scope, **LIBRARY_SCOPE, **_dated("uploaded_at", bounds)},
        "uploaded_by uploaded_at filename mime_type size"
        + (" file_key" if prefix else ""),
    )
    return [_file_row(data, case, actor, "resource", item, prefix) for item in rows]


def _reference_documents(tables, case, references):
    existing = {row["object_id"] for row in tables["documents"]}
    for ref in sorted(references - existing):
        tables["documents"].append(
            {"case_id": case, "object_id": ref, "reference_only": True}
        )


async def _document_updates(tables, case, actor, bounds, shared_ids):
    if not shared_ids:
        return
    rows = await _projected(
        mongodb.get_database()["document_update_stream"],
        {
            "document_id": {"$in": shared_ids},
            "operation_type": {"$in": ["update", "sync-step-2"]},
            **_dated("timestamp", bounds),
        },
        "document_id user_id timestamp operation_type payload_size",
    )
    operations = [
        {
            "case_id": case,
            "operation_id": _id("document_update", item["_id"]),
            "object_id": _id("document", item["document_id"]),
            "actor_id": actor(item.get("user_id")),
            "occurred_at": item["timestamp"],
            "operation_type": item["operation_type"],
            "payload_size": item.get("payload_size"),
        }
        for item in rows
    ]
    tables["document_update_operations"] = operations
    _reference_documents(tables, case, {row["object_id"] for row in operations})


async def _research(tables, project_id, case, actor, bounds, stage_id, shared_ids, board_objects):
    objects = {
        row["object_id"]
        for table in ("documents", "knowledge", "submissions")
        for row in tables[table]
    }
    objects.update(_id("document", value) for value in shared_ids)
    # For the streams that can touch personal documents require a known public
    # target at query time. The only projected payload fields are these IDs.
    branches = []
    for domain, kinds in EVENT_TYPES.items():
        if domain in {"shared_record", "wiki"}:
            for field, kind, event_types in (
                (
                    "document_id",
                    "document",
                    [
                        name
                        for name in kinds
                        if name.startswith("shared_record_")
                        or name == "wiki_item_quoted"
                    ],
                ),
                (
                    "task_id",
                    "task",
                    [name for name in kinds if name.startswith("course_task_")],
                ),
                (
                    "wiki_item_id",
                    "wiki",
                    [
                        name
                        for name in kinds
                        if name in {"wiki_item_created", "wiki_item_updated"}
                    ],
                ),
            ):
                ids = sorted(
                    value.split(":", 1)[1]
                    for value in objects
                    if value.startswith(kind + ":")
                )
                if ids and event_types:
                    branches.append(
                        {
                            "event_domain": domain,
                            "event_type": {"$in": event_types},
                            f"payload.{field}": {"$in": ids},
                        }
                    )
        else:
            branches.append(
                {"event_domain": domain, "event_type": {"$in": list(kinds)}}
            )
    rows = await _find(
        ResearchEvent,
        {
            "project_id": project_id,
            "group_id": {"$in": [None, project_id, f"project:{project_id}"]},
            **_public("payload"),
            **_dated("event_time", bounds),
            **_staged("stage_id", stage_id),
            "$or": [*branches, {
                "event_domain": "rag", "event_type": {"$in": sorted(AI_RETRIEVAL_EVENTS)},
                "actor_type": "ai_assistant", "room_id": f"project:{project_id}",
                "payload.web_fallback_status": {"$in": list(WEB_FALLBACK_STATUSES)},
            }],
        },
        "event_time event_type event_domain actor_type user_id stage_id experiment_version_id "
        "payload.document_id payload.wiki_item_id payload.task_id payload.search_id payload.source_id "
        "payload.result_rank payload.result_count payload.query_length payload.web_fallback_status "
        "payload.node_id payload.edge_id payload.card_id payload.target_id",
    )
    events = [confirmed_inquiry_event(change) for change in tables["inquiry_changes"]]

    def known_board_object(kind, value):
        object_id = board_object_id(kind, value)
        return object_id if object_id in board_objects else None

    for item in rows:
        event_type = item["event_type"]
        payload = item.get("payload") or {}
        if item["event_domain"] == "inquiry_structure":
            # Browser telemetry is not a persistence receipt, even when it names a real node or edge.
            tables["inquiry_observations"].append({
                "case_id": case, "observation_id": _id("research", item["_id"]),
                "occurred_at": item["event_time"], "actor_id": actor(item.get("user_id")),
                "actor_type": item["actor_type"], "experiment_version_id": item.get("experiment_version_id"),
                "event_type": event_type, **_stage_fields(_stage(item.get("stage_id"))),
                "object_id": known_board_object("node", payload.get("node_id"))
                or known_board_object("edge", payload.get("edge_id"))
                or known_board_object("material", payload.get("card_id")),
                "source_node_id": known_board_object("node", payload.get("source_id")),
                "target_node_id": known_board_object("node", payload.get("target_id")),
            })
            continue
        object_id = None
        for prefix, field, matches in (
            (
                "document",
                "document_id",
                event_type.startswith("shared_record_")
                or event_type == "wiki_item_quoted",
            ),
            ("task", "task_id", event_type.startswith("course_task_")),
            (
                "wiki",
                "wiki_item_id",
                event_type in {"wiki_item_created", "wiki_item_updated", "learner_web_result_save"},
            ),
        ):
            if matches:
                candidate = payload.get(field)
                if isinstance(candidate, str) and _id(prefix, candidate) in objects:
                    object_id = _id(prefix, candidate)
                break
        search_fields = {}
        if item["event_domain"] == "rag" and event_type in LEARNER_WEB_EVENTS:
            search = str(item["_id"]) if event_type == "learner_web_search" else payload.get("search_id")
            search_fields = {
                "search_id": _id("research", search) if search else None,
                "source_id": payload.get("source_id"),
                "result_rank": payload.get("result_rank"),
                "result_count": payload.get("result_count"),
                "query_length": payload.get("query_length"),
            }
        elif item["event_domain"] == "rag" and event_type in AI_RETRIEVAL_EVENTS:
            fallback_status = payload.get("web_fallback_status")
            if not isinstance(fallback_status, str) or fallback_status not in WEB_FALLBACK_STATUSES:
                continue
            search_fields = {
                "web_fallback_status": fallback_status,
                **{key: payload[key] for key in ("result_count", "query_length") if type(payload.get(key)) is int},
            }
        events.append(
            {
                "case_id": case,
                "event_id": _id("research", item["_id"]),
                "event_source": "research_event",
                "event_domain": item["event_domain"],
                "event_type": event_type,
                "object_id": object_id,
                "actor_type": item["actor_type"],
                "actor_id": actor(item.get("user_id")),
                "experiment_version_id": item.get("experiment_version_id"),
                "occurred_at": item["event_time"],
                **search_fields,
                **_stage_fields(_stage(item.get("stage_id"))),
            }
        )
    for row in tables["discussion"]:
        events.append(
            {
                **{
                    key: value
                    for key, value in row.items()
                    if key not in {"content", "message_type"}
                },
                "event_id": row["object_id"],
                "event_source": "chat_log",
                "event_domain": "dialogue",
            }
        )
    _reference_documents(
        tables,
        case,
        {
            row["object_id"]
            for row in events
            if (row["object_id"] or "").startswith("document:")
        },
    )
    events.sort(
        key=lambda row: (
            utc_isoformat(row["occurred_at"]) or "",
            row.get("snapshot_version") or 0, row.get("change_index") or 0, row["event_id"],
        )
    )
    for index, event in enumerate(events, 1):
        event["sequence_index"] = index
    tables["event_sequence"] = events
    stages = [stage_id] if stage_id else list(DEFAULT_STAGE_NAMES)
    if not stage_id and any(row["stage_id"] is None for row in events):
        stages.append(None)
    for stage in stages:
        selected = [row for row in events if row["stage_id"] == stage]
        tables["stage_summary"].append(
            {
                "case_id": case,
                **_stage_fields(stage),
                "events": len(selected),
                "public_messages": sum(
                    row["event_source"] == "chat_log" for row in selected
                ),
                "unique_student_actors": len(
                    {
                        row["actor_id"]
                        for row in selected
                        if row["actor_id"] and row["actor_type"] == "student"
                    }
                ),
            }
        )


def _participation(tables, case):
    counts = {
        field: Counter(row["actor_id"] for row in tables[table])
        for table, field in COUNTS.items()
    }
    members = [row for row in tables["members"] if row["role"] == "student"]
    tables["student_counts"] = [
        {
            **member,
            **{field: tally[member["actor_id"]] for field, tally in counts.items()},
        }
        for member in members
    ]
    tables["group_counts"] = [
        {
            "case_id": case,
            "student_count": len(members),
            **{field: len(tables[table]) for table, field in COUNTS.items()},
        }
    ]


def _design_applications(version, case, actor, bounds):
    opening, included = None, []
    for entry in version.get("learning_design_applications") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("effective_at"), datetime):
            continue
        occurred_at = ensure_aware_utc(entry["effective_at"])
        row = {
            "case_id": case, "design_revision": entry.get("revision"),
            "previous_revision": entry.get("previous_revision"), "actor_id": actor(entry.get("actor_id")),
            "occurred_at": occurred_at, "source": entry.get("source"), "opening_context": False,
        }
        if "$gte" in bounds and occurred_at < bounds["$gte"]:
            opening = row
        elif "$lt" not in bounds or occurred_at < bounds["$lt"]:
            included.append(row)
    return ([{**opening, "opening_context": True}] if opening else []) + included


async def collect_teacher_export(
    course: Course,
    *,
    project_ids: list[str],
    profile: str,
    from_date: date | None,
    through_date: date | None,
    stage_id: str | None,
) -> dict:
    """Read the creation-time group allowlist again, intersected with this course."""
    if profile not in GROUP_TABLES:
        raise ValueError("Unknown teacher export profile")
    selected_stage = _stage(stage_id) if profile == "research" else None
    if profile == "research" and stage_id is not None and selected_stage is None:
        raise ValueError("Unknown research stage")
    bounds = _window(from_date, through_date)
    course_id = str(course.id)
    data = {
        "course_id": course_id,
        "profile": profile,
        "groups": [],
        "tables": {},
        "originals": {},
        "course_resources": [],
        "filters": {
            "from_date": from_date,
            "through_date": through_date,
            "stage_id": selected_stage,
        },
    }
    if not (allowed_ids := _object_ids(project_ids)):
        return data

    conditions = (
        "group_condition",
        "ai_scaffold_mode",
        "process_scaffold_mode",
        "template_key",
    )
    projects = await _find(
        Project,
        {
            "_id": {"$in": allowed_ids},
            "course_id": course_id,
            "is_template": {"$ne": True},
        },
        "name group_code owner_id members.user_id"
        + (
            " " + " ".join(f"experiment_version.{field}" for field in (
                *conditions, "learning_design.revision", "learning_design_applications",
            ))
            if profile == "research"
            else ""
        ),
    )
    if not projects:
        return data

    students = set(course.students or [])

    def actor(user_id):
        if isinstance(user_id, str) and user_id:
            return _stable_id(course_id, "actor", user_id)
        return None

    def actor_type(user_id):
        if user_id in students:
            return "student"
        return "teacher" if user_id == course.teacher_id else "other"

    def member_ids(project):
        return {
            m["user_id"] for m in project.get("members", []) if m.get("user_id")
        } | {project.get("owner_id")}

    project_members = set().union(*(member_ids(project) for project in projects))
    names = {}
    if profile == "participation":
        roster = _object_ids(project_members)
        if roster:
            users = await _find(User, {"_id": {"$in": roster}}, "username role")
            for user in users:
                user_id = str(user["_id"])
                if user.get("role") == "student":
                    students.add(user_id)
                    names[user_id] = user.get("username")
                elif user.get("role"):
                    students.discard(user_id)

    for project in sorted(projects, key=lambda item: str(item["_id"])):
        project_id = str(project["_id"])
        case = _stable_id(course_id, "case", project_id)
        scope = {"project_id": project_id}
        tables = {table: [] for table in GROUP_TABLES[profile]}
        data["tables"][case] = tables
        version = project.get("experiment_version") or {}
        revision = (version.get("learning_design") or {}).get("revision")
        applications = version.get("learning_design_applications") or []
        latest = applications[-1] if applications else {}
        data["groups"].append(
            {
                "case_id": case,
                "project_id": project_id,
                "group_code": project.get("group_code"),
                "group_name": project.get("name"),
                **{
                    field: version.get(field)
                    for field in conditions
                },
                "learning_design_revision": revision,
                "learning_design_effective_at": latest.get("effective_at") if latest.get("revision") == revision else None,
            }
        )
        if "members" in tables:
            tables["members"] = [
                {
                    "case_id": case,
                    "actor_id": actor(user_id),
                    "role": "student",
                    "display_name": names.get(user_id),
                }
                for user_id in sorted(students & member_ids(project))
            ]
        if "discussion" in tables:
            tables["discussion"] = await _discussion(
                scope, case, actor, actor_type, bounds, selected_stage
            )
        shared_ids = await _documents(tables, scope, case, actor, bounds, profile)
        tables["knowledge"] = await _knowledge(
            scope,
            case,
            actor,
            bounds,
            selected_stage,
            shared_ids,
            profile != "participation",
        )
        if "snapshots" in tables:
            tables["snapshots"] = await _snapshots(scope, case, actor, bounds)
        await _submissions(data, tables, scope, case, actor, bounds, course_id, profile)
        if "resources" in tables:
            prefix = f"projects/{project_id}/files/" if profile == "artifacts" else None
            tables["resources"] = await _resources(
                data,
                {**scope, "scope": {"$in": ["project", None]}, "course_id": None},
                case,
                actor,
                bounds,
                prefix,
            )
        if profile == "research":
            await _scaffold_followups(tables, project_id, case, actor, bounds, selected_stage, shared_ids)
            tables["learning_design_applications"] = _design_applications(version, case, actor, bounds)
            board_objects = await collect_inquiry_evidence(
                tables, project_id, case, actor, bounds, _staged("stage_id", selected_stage),
                lambda value: _stage_fields(_stage(value)),
            )
            for row in tables["knowledge"]:
                node_ref = board_object_id("node", row.pop("_inquiry_node", None))
                if node_ref in board_objects:
                    row["source_id"] = node_ref
            await _research(
                tables, project_id, case, actor, bounds, selected_stage, shared_ids, board_objects
            )
            if not selected_stage:
                await _document_updates(tables, case, actor, bounds, shared_ids)
        elif profile == "participation":
            _participation(tables, case)
    if profile == "artifacts":
        data["course_resources"] = await _resources(
            data,
            {"course_id": course_id, "project_id": None, "scope": "course"},
            None,
            actor,
            bounds,
            f"courses/{course_id}/files/",
        )
    return data


def _csv_cell(value):
    if isinstance(value, datetime):
        return utc_isoformat(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        if value.startswith("'") or re.match(
            r"^[\s\ufeff]*[=+\-@\t\r\n\uff1d\uff0b\uff0d\uff20]", value
        ):
            return "'" + value
    return value


def _write_csv(archive, path, table, rows):
    columns = SCHEMAS[table].split()
    with archive.open(path, "w", force_zip64=True) as raw:
        with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(
                [_csv_cell(row.get(column)) for column in columns] for row in rows
            )


def _ordered(rows):
    def key(row):
        timestamp = row.get("occurred_at")
        return (
            ensure_aware_utc(timestamp).isoformat() if timestamp else "",
            row.get("operation_id") or row.get("observation_id") or row.get("object_id") or row.get("actor_id") or "",
        )

    return sorted(rows, key=key)


def _write_original(archive, path, key, size):
    if key is None:
        return "unavailable"
    from app.services.storage_service import storage_service

    # Stage one object on disk so a failed download cannot publish a partial ZIP entry.
    with tempfile.TemporaryFile() as source:
        try:
            written = storage_service.write_file_to(key, source)
        except Exception:
            return "unavailable"
        if written != size:
            return "size_mismatch"
        source.seek(0)
        with archive.open(path, "w", force_zip64=True) as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
    return None


def write_teacher_export(
    path: str, course: Course, data: dict, *, profile: str, include_files: bool
) -> int:
    """Write the selected export, returning the number of unavailable originals."""
    if profile != data["profile"] or str(course.id) != data["course_id"]:
        raise ValueError(
            "Teacher export data does not match the requested course/profile"
        )
    include_files = bool(include_files and profile == "artifacts")
    errors = []
    paths = {}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if include_files:
            for case, entries in data["originals"].items():
                folder = f"groups/{case}" if case else "course"
                for row, key in sorted(
                    entries, key=lambda entry: entry[0]["object_id"]
                ):
                    filename = (
                        re.sub(r"[^\w. -]", "_", row.get("filename") or "")[:60].strip(
                            " ."
                        )
                        or "file"
                    )
                    object_id = row["object_id"]
                    target = f"{folder}/originals/{object_id.replace(':', '/')}/file-{filename}"
                    reason = _write_original(archive, target, key, row.get("size"))
                    if reason:
                        errors.append({**row, "reason": reason})
                    else:
                        paths[object_id] = target
        _write_csv(archive, "groups.csv", "groups", data["groups"])
        for case, tables in data["tables"].items():
            for table, rows in tables.items():
                if table not in {"event_sequence", "stage_summary", "inquiry_checkpoints", "inquiry_objects", "inquiry_changes",
                                 "learning_design_applications"}:
                    rows = _ordered(rows)
                if table in {"resources", "submission_files"}:
                    rows = (
                        {**row, "archive_path": paths.get(row["object_id"])}
                        for row in rows
                    )
                _write_csv(archive, f"groups/{case}/{table}.csv", table, rows)
        if profile == "artifacts":
            rows = (
                {**row, "archive_path": paths.get(row["object_id"])}
                for row in _ordered(data["course_resources"])
            )
            _write_csv(archive, "course/resources.csv", "resources", rows)
            _write_csv(archive, "file_errors.csv", "file_errors", errors)
        manifest = {
            "schema_version": 4 if profile == "research" else 3 if profile == "participation" else 2,
            "profile": profile,
            "course_id": data["course_id"],
            "course_name": course.name,
            "timezone": "Asia/Shanghai",
            "timestamps": "UTC ISO 8601",
            "filters": data["filters"],
            "include_files": include_files,
            "missing_files": len(errors),
            "group_count": len(data["groups"]),
            "stages": DEFAULT_STAGE_NAMES,
            "table_schemas": {
                table: SCHEMAS[table].split()
                for table in (
                    "groups",
                    *GROUP_TABLES[profile],
                    *(("file_errors",) if profile == "artifacts" else ()),
                )
            },
            "group_table_path": "groups/{case_id}/{table}.csv",
            "joins": "case_id joins groups; actor_id is stable per course; object_id is type-prefixed. "
            "Join event_sequence.object_id to an object table within the same case. "
            "document_versions.document_id and submission_files.task_id reference object_id.",
            "date_policy": "Inclusive Shanghai calendar dates. occurred_at is chat/event/version/snapshot creation "
            "(collaboration snapshots: update), resource/file upload, task submission, or current document/wiki update. "
            "Reference-only parent rows have no out-of-window contents. Research stage filters tagged "
            "events, discussion and knowledge; untagged artifact tables supply date-scoped context.",
            "csv_policy": "UTF-8 BOM. Text beginning with an apostrophe or a spreadsheet formula prefix "
            "(including after leading whitespace) has one apostrophe prepended. "
            "To reverse after parsing CSV, remove exactly one initial apostrophe from text cells that have one. "
            "Stable IDs are not changed. Structured cells contain JSON arrays or objects.",
            "coverage": "Public group records only. No chat attachments or private AI/support records. "
            "Research includes allowlisted group events and public text/AI chat; blank stage means unassigned. "
            "Document versions are saved checkpoints, not realtime operations. Actor IDs are pseudonyms, "
            "not anonymization of public contributions. Counts cover exported records, not all platform activity.",
        }
        if profile == "research":
            manifest["scaffold_followups"] = (
                "Quoted replies link the student's public chat to the specific public AI message. "
                "Document links are student declarations tied to a saved shared document version; "
                "occurred_at is when the relationship was recorded, revision_saved_at is the document checkpoint time. "
                "Chat IDs join discussion.object_id (and event_sequence.event_id) within the same case. "
                "Date or stage filters can omit referenced messages. Neither link implies adoption or causation. "
                "Temporal adjacency is available in event_sequence but not exported as a link."
            )
            manifest["learning_design"] = (
                "groups.csv shows the currently applied design and its last recorded activation, "
                "not a reconstruction at the end of the date filter. An empty time means no recorded activation. "
                "learning_design_applications.csv contains version changes, independent of the stage filter. "
                "opening_context=true is the last recorded activation before the start date and is not an in-window event. "
                "These are configuration changes, not student learning events; no prompts or credentials are exported."
            )
            manifest["inquiry_board"] = {
                "confirmed_changes": "Join inquiry_changes.event_id to event_sequence.event_id within case_id. "
                "Read snapshot_version and change_index in that order; entries of one revision are atomic, "
                "not a sequence of separately timed actions. Deletes retain before_state; no-ops are not actions.",
                "objects": "inquiry_objects contains nodes, edges and materials at each revision_id listed "
                "in inquiry_checkpoints. Match object_id on inquiry_changes and source_node_id/target_node_id on edges. "
                "A deleted object may exist only in before_state. knowledge.source_id references a known inquiry node "
                "when a knowledge item was made from one.",
                "checkpoint_window": "Closing is the last persisted board before the inclusive date filter's end. "
                "Opening precedes the first included audited revision (or precedes the start date if none is included). "
                "Opening may be outside the selected dates or later than the start when older snapshots lack an audit. "
                "Missing opening means no earlier checkpoint was found. Unreadable checkpoints are marked. "
                "Whole-board checkpoints are omitted with a stage filter.",
                "observations": "inquiry_observations holds client-reported activity, including older mutation telemetry. "
                "It is not proof of a committed change or source reading and is excluded from event_sequence. "
                "Legacy checkpoints without a commit audit are not converted into inferred actions.",
                "visibility": "Only the selected case's public board is projected. Internal or private source links, "
                "URL queries and fragments, direct author names, and images not owned by the group are omitted. "
                "Image references do not include image bytes. Blank stage means no recorded stage.",
            }
            manifest["learner_web_search"] = (
                "Within a case, learner_web_result_open and learner_web_result_save reference "
                "learner_web_search via search_id (the search event_id). source_id joins saved webpages "
                "in knowledge.csv when the card is in the export window. Filters may exclude parent rows. "
                "Opening indicates a click, not a completed read. The query text is not collected."
            )
            manifest["ai_web_fallback"] = (
                "Public group AI only, separate from learner web search. retrieval_requested records "
                "the decision; web_search_requested records an actual provider request including no-results "
                "and failure. Group AI web decisions are available only when logged with web_fallback_status. "
                "Private tutor events, raw queries and provider errors are not exported."
            )
            manifest["document_update_operations"] = (
                "Persisted Yjs protocol updates (update and sync-step-2), not text, keystrokes, or semantic "
                "actions. Rows are scoped to currently shared documents and the timestamp window. "
                "operation_id is stable; object_id joins documents within the case. payload_size is the "
                "stored encoded update length. No update bytes, save-event substitutes, or stage inference. "
                "The table is empty with a stage filter and separate from event_sequence."
            )
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2, default=date.isoformat),
        )
    return len(errors)
