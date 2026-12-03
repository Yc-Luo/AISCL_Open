"""Verified links to public group messages, never inferred from time proximity."""

import re
from datetime import datetime, timezone

from bson import ObjectId

from app.repositories.chat_log import ChatLog
from app.repositories.document import Document, DocumentVersion


PUBLIC_CHAT = {
    "metadata.teacher_help_request": {"$ne": True},
    "metadata.teacher_private_reply": {"$ne": True},
    "metadata.private": {"$ne": True},
    "metadata.visibility": {"$nin": ["private", "personal"]},
    "metadata.scope": {"$nin": ["private", "personal"]},
    "metadata.public_reply": {"$ne": False},
    "metadata.is_recalled": {"$ne": True},
}
AI_SENDER = re.compile(r"^(?:ai_assistant$|auto_prompt:)")
FALLBACK_MARKERS = ["空回复兜底提示", "生成失败兜底提示"]
PUBLIC_SCAFFOLD = {
    **PUBLIC_CHAT,
    "user_id": AI_SENDER,
    "metadata.ai_meta.routing_summary": {"$nin": FALLBACK_MARKERS},
}


async def resolve_chat_quote(project_id: str, reference: object) -> ChatLog | None:
    if not isinstance(reference, str) or not reference or len(reference) > 100:
        return None
    scope = {"project_id": project_id, **PUBLIC_CHAT}
    if ObjectId.is_valid(reference):
        return await ChatLog.find_one({**scope, "_id": ObjectId(reference)})
    return await ChatLog.find_one({**scope, "metadata.client_message_id": reference})


def is_scaffold_sender(message: ChatLog) -> bool:
    # The target has already passed the public same-project query.
    routing = ((message.metadata or {}).get("ai_meta") or {}).get("routing_summary") or []
    return bool(AI_SENDER.match(message.user_id)) and not any(marker in routing for marker in FALLBACK_MARKERS)


async def confirmed_followups(project_id: str, ai_message_ids: list[str]) -> dict[str, set[str]]:
    """Read only compact links for the requested rounds in their own group."""
    ids = [ObjectId(item) for item in ai_message_ids if ObjectId.is_valid(item)]
    if not ids:
        return {}
    collection = ChatLog.get_motor_collection()
    rows = await collection.find(
        {"project_id": project_id, "_id": {"$in": ids}, **PUBLIC_SCAFFOLD},
        {"metadata.document_revision_links": 1},
    ).to_list(length=len(ids))
    evidence = {
        str(row["_id"]): {"document_revision"} if (row.get("metadata") or {}).get("document_revision_links") else set()
        for row in rows
    }
    if evidence:
        reply_ids = await collection.distinct(
            "metadata.student_reply_to_ai",
            {"project_id": project_id, "metadata.student_reply_to_ai": {"$in": list(evidence)}, **PUBLIC_CHAT},
        )
        for message_id in reply_ids:
            evidence[message_id].add("quoted_reply")
    return evidence


async def linkable_document_versions(
    message: ChatLog, student_id: str, revision_id: ObjectId | None = None,
) -> list[dict]:
    docs = await Document.get_motor_collection().find(
        {"project_id": message.project_id, "scope": {"$in": ["shared", None]}, "is_archived": {"$ne": True}},
        {"title": 1},
    ).to_list(length=None)
    titles = {str(row["_id"]): row["title"] for row in docs}
    if not titles:
        return []
    query = {
        "document_id": {"$in": list(titles)}, "scope": "shared",
        "created_by": student_id, "created_at": {"$gt": message.created_at},
    }
    if revision_id is not None:
        query["_id"] = revision_id
    rows = await DocumentVersion.get_motor_collection().find(
        query, {"document_id": 1, "version_number": 1, "created_at": 1},
    ).sort([("created_at", -1), ("_id", -1)]).limit(25).to_list(length=25)
    return [{**row, "document_title": titles[row["document_id"]]} for row in rows]


async def link_document_version(
    message: ChatLog, version: dict, student_id: str, stage_id: str | None,
) -> bool:
    link = {
        "revision_id": str(version["_id"]), "document_id": version["document_id"],
        "student_id": student_id, "linked_at": datetime.now(timezone.utc), "stage_id": stage_id,
    }
    scope = {"_id": message.id, "project_id": message.project_id, **PUBLIC_SCAFFOLD}
    collection = ChatLog.get_motor_collection()
    result = await collection.update_one(
        {**scope, "metadata.document_revision_links.revision_id": {"$ne": link["revision_id"]}},
        [{"$set": {"metadata": {"$mergeObjects": [
            "$metadata", {"document_revision_links": {"$concatArrays": [
                {"$ifNull": ["$metadata.document_revision_links", []]}, {"$literal": [link]},
            ]}},
        ]}}}],
    )
    if result.matched_count:
        return True
    return bool(await collection.find_one(
        {**scope, "metadata.document_revision_links.revision_id": link["revision_id"]}, {"_id": 1},
    ))
