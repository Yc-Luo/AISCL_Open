"""Only public, intentionally linked follow-ups inform memory and export."""

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from beanie import init_beanie
from fastapi import FastAPI, Header
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1 import chat
from app.repositories.chat_log import ChatLog
from app.repositories.document import Document, DocumentVersion
from app.repositories.learning_object_memory import LearningObjectMemory
from app.repositories.project import Project
from app.repositories.scaffold_round_memory import ScaffoldRoundMemory
from app.repositories.user import User
from app.services import teacher_course_export_archive as export
from app.services import collaboration_optimization_service as optimization
from app.services.scaffold_followup_service import confirmed_followups
from app.services.scaffold_round_memory_service import scaffold_round_memory_service
from app.websocket.handlers import chat_handler


@pytest.mark.asyncio
async def test_reply_and_document_links_are_explicit_scoped_and_exportable(monkeypatch):
    uri = os.environ.get("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Explicit scaffold links require test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = mongo[f"scaffold_links_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[
            ChatLog, Document, DocumentVersion, LearningObjectMemory, Project, ScaffoldRoundMemory, User,
        ])
        student = await User(username="Student", role="student", email="student@example.test", password_hash="unused").insert()
        other = await User(username="Outsider", role="student", email="other@example.test", password_hash="unused").insert()
        group = await Project(name="Local group", owner_id=str(student.id)).insert()
        foreign = await Project(name="Other group", owner_id=str(other.id)).insert()
        project_id = str(group.id)
        group_id = f"project:{project_id}"
        now = datetime.now(timezone.utc)
        sent = now - timedelta(minutes=4)

        async def source(project, client_id, **metadata):
            return await ChatLog(
                project_id=str(project.id), user_id="ai_assistant", content=f"AI {client_id}", created_at=sent,
                metadata={"client_message_id": client_id, **metadata},
            ).insert()

        first = await source(group, "scaffold-a")
        second = await source(group, "scaffold-b")
        external = await source(foreign, "outside-scaffold")
        private = await source(group, "private-scaffold", visibility="personal")
        failed = await source(group, "fallback", ai_meta={"routing_summary": ["生成失败兜底提示"]})
        legacy = await ScaffoldRoundMemory(
            project_id=project_id, group_id=group_id, output_message_id=str(second.id),
            outcome_label="edited_document", response_text="Previous text",
        ).insert()
        recent = await ScaffoldRoundMemory(
            project_id=project_id, group_id=group_id, output_message_id=str(first.id), response_text="Recent text",
        ).insert()

        monkeypatch.setattr(chat.activity_service, "log_activity", AsyncMock())
        monkeypatch.setattr(chat.research_event_service, "record_batch_events", AsyncMock())
        monkeypatch.setattr(chat_handler, "_evaluate_shadow_prompt_candidates", AsyncMock())
        sio = SimpleNamespace(emit=AsyncMock())

        async def say(content, reply_to=None):
            payload = {"messageId": content, "content": content, "mentions": []}
            if reply_to:
                payload["replyTo"] = reply_to
            await chat_handler.handle_chat_op(sio, "sid", {"roomId": group_id, "type": "message", "data": payload}, str(student.id))
            message = await ChatLog.find_one({"project_id": project_id, "metadata.client_message_id": content})
            assert message is not None
            return message

        plain = await say("ordinary-discussion")
        assert (plain.metadata or {}).get("reply_to") is None
        for invalid in (str(external.id), "outside-scaffold", "private-scaffold"):
            rejected = await say(f"attempt-{invalid}", invalid)
            assert (rejected.metadata or {}).get("reply_to") is None
        invalid_scaffold = await say("reply-to-error-message", "fallback")
        assert invalid_scaffold.metadata["reply_to"] == str(failed.id)
        assert "student_reply_to_ai" not in invalid_scaffold.metadata
        quote = await say("question-about-the-suggestion", "scaffold-a")
        assert quote.metadata["reply_to"] == quote.metadata["student_reply_to_ai"] == str(first.id)
        assert sio.emit.await_args.args[1]["data"]["replyTo"] == "scaffold-a"
        assert (await ScaffoldRoundMemory.get(legacy.id)).outcome_label == "edited_document"
        evidence = await confirmed_followups(project_id, [str(first.id), str(second.id), str(external.id), str(private.id)])
        assert evidence == {str(first.id): {"quoted_reply"}, str(second.id): set()}
        context = scaffold_round_memory_service.format_for_prompt([recent, legacy], evidence)
        assert "有引用回复" in context and "未记录可核对的回应" in context and "edited_document" not in context

        async def document(project, title, scope="shared"):
            return await Document(project_id=str(project.id), title=title, scope=scope, content="<p>Shared text</p>",
                                  last_modified_by=str(student.id), updated_at=now).insert()

        shared = await document(group, "Shared revision")
        personal = await document(group, "Never share this", "personal")
        outside_doc = await document(foreign, "Other group's revision")

        async def version(doc, *, scope="shared", author=student, saved_at=now):
            return await DocumentVersion(
                document_id=str(doc.id), content_state=b"PRIVATE_UPDATE_BYTES", created_by=str(author.id),
                version_number=3, scope=scope, created_at=saved_at,
            ).insert()

        eligible = await version(shared)
        invalid_versions = [
            await version(shared, scope=None), await version(shared, scope="personal"),
            await version(shared, author=other), await version(shared, saved_at=sent),
            await version(personal), await version(outside_doc),
        ]

        async def actor(x_actor: str = Header("student")):
            return student if x_actor == "student" else other

        app = FastAPI()
        app.include_router(chat.router, prefix="/api/v1")
        app.dependency_overrides[chat.get_current_user] = actor
        root = f"/api/v1/chat/projects/{project_id}/messages"
        url = f"{root}/scaffold-a/document-revisions"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
            history = await api.get(root)
            assert history.status_code == 200, history.text
            messages = {row["id"]: row for row in history.json()["messages"]}
            assert messages[str(quote.id)]["reply_to"] == str(first.id)
            assert str(private.id) not in messages and str(external.id) not in messages
            available = await api.get(url)
            assert available.status_code == 200, available.text
            assert [(row["revision_id"], row["linked"]) for row in available.json()] == [(str(eligible.id), False)]
            assert (await api.get(url, headers={"X-Actor": "other"})).status_code == 403
            assert (await api.get(f"{root}/outside-scaffold/document-revisions")).status_code == 404
            for invalid in invalid_versions:
                assert (await api.post(url, json={"revision_id": str(invalid.id)})).status_code == 404
            for _ in range(2):
                assert (await api.post(url, json={"revision_id": str(eligible.id)})).json() == {"linked": True}
            assert (await api.get(url)).json()[0]["linked"] is True

        refreshed = await ChatLog.get(first.id)
        assert len(refreshed.metadata["document_revision_links"]) == 1
        assert await confirmed_followups(project_id, [str(first.id)]) == {str(first.id): {"quoted_reply", "document_revision"}}
        monkeypatch.setattr(optimization, "get_memory_policy_config", AsyncMock(return_value={
            "collaboration_optimization_mode": "active", "collaboration_optimization_version": "v1",
        }))
        optimize = optimization.collaboration_optimization_service.build_prompt_context
        options = dict(project_id=project_id, group_id=group_id, stage_id=None,
                       experiment_version={"ai_scaffold_mode": "multi_agent"})
        assert (await optimize(**options))["content"] == ""
        assert "不预设其采纳了建议" in (await optimize(**options, linked_document=True))["content"]
        assert (await optimize(**{**options, "experiment_version": {"ai_scaffold_mode": "single_agent"}},
                               linked_document=True))["content"] == ""
        actor_id = lambda value: "research-actor" if value else None
        rows = await export._discussion({"project_id": project_id}, "case", actor_id, lambda _: "student", {}, None)
        tables = {"discussion": rows, "scaffold_followups": [], "documents": []}
        await export._scaffold_followups(tables, project_id, "case", actor_id, {}, None, [str(shared.id)])
        assert [row["relation"] for row in tables["scaffold_followups"]] == ["quoted_reply", "linked_document_revision"]
        links = tables["scaffold_followups"]
        assert {row["ai_message_id"] for row in links} == {f"chat:{first.id}"}
        assert links[0]["followup_message_id"] == f"chat:{quote.id}"
        assert links[1]["document_version_id"] == f"version:{eligible.id}"
        assert str(student.id) not in repr(links) and "PRIVATE_UPDATE_BYTES" not in repr(links)
        assert "_student_reply_to_ai" not in repr(tables)
    finally:
        await mongo.drop_database(db.name)
        mongo.close()
