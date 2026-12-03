"""Exercise the board write, real Mongo projection, queued ZIP and ticket download together."""

import asyncio
import csv
import io
import json
import os
import zipfile
from uuid import uuid4

import pytest
from beanie import init_beanie
from fastapi import FastAPI, Header
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1 import course_exports, courses, inquiry
from app.repositories.ai_conversation import AIConversation
from app.repositories.ai_message import AIMessage
from app.repositories.chat_log import ChatLog
from app.repositories.collaboration_snapshot import CollaborationSnapshot
from app.repositories.course import Course
from app.repositories.document import Document, DocumentVersion
from app.repositories.export_job import ExportJob
from app.repositories.inquiry_snapshot import InquirySnapshot
from app.repositories.project import Project
from app.repositories.research_event import ResearchEvent
from app.repositories.resource import Resource
from app.repositories.task import Task
from app.repositories.task_submission_artifact import TaskSubmissionArtifact
from app.repositories.user import User
from app.repositories.wiki_item import WikiItem
from app.services import teacher_course_export_archive, teacher_course_exports


@pytest.mark.asyncio
async def test_teacher_and_admin_download_the_same_public_group_research(monkeypatch, tmp_path):
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Whiteboard ZIP replay requires test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = mongo[f"whiteboard_export_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[
            AIConversation, AIMessage, ChatLog, CollaborationSnapshot, Course, Document, DocumentVersion, ExportJob, InquirySnapshot,
            Project, ResearchEvent, Resource, Task, TaskSubmissionArtifact, User, WikiItem,
        ])
        teacher = await User(username="teacher", role="teacher", email="teacher@example.test", password_hash="unused").insert()
        admin = await User(username="admin", role="admin", email="admin@example.test", password_hash="unused").insert()
        course = await Course(name="Research course", teacher_id=str(teacher.id), semester="2026", invite_code="BOARD").insert()
        student = await User(username="student", role="student", email="student@example.test", password_hash="unused",
                             class_id=str(course.id)).insert()
        await course.set({Course.students: [str(student.id)]})
        group = await Project(name="Inquiry group", course_id=str(course.id), owner_id=str(student.id),
                              experiment_version={"current_stage": "meaning_exploration", "version_name": "class-v1"}).insert()
        other_group = await Project(name="Unselected group", course_id=str(course.id), owner_id=str(student.id)).insert()
        for project, content in [(group, "PUBLIC_GROUP_DISCUSSION"), (other_group, "UNSELECTED_GROUP_DISCUSSION")]:
            await ChatLog(project_id=str(project.id), user_id=str(student.id), content=content).insert()
        for scope, content in [("shared", "PUBLIC_GROUP_DOCUMENT"), ("personal", "PRIVATE_STUDENT_DOCUMENT")]:
            await Document(project_id=str(group.id), title=content, content=content, scope=scope,
                           owner_id=str(student.id), last_modified_by=str(student.id)).insert()
        personal_conversation = await AIConversation(project_id=str(group.id), user_id=str(student.id)).insert()
        await AIMessage(conversation_id=str(personal_conversation.id), role="user", content="PRIVATE_AI_DIALOGUE").insert()
        await db["heartbeat_stream"].insert_one({"metadata": {"project_id": str(group.id)}, "marker": "RAW_HEARTBEAT"})
        await InquirySnapshot(project_id=str(group.id), data=json.dumps({
            "nodes": [{"id": "claim", "type": "claim", "position": {"x": 0, "y": 0},
                       "data": {"content": "Opening claim"}}], "edges": [], "scrapbook": [],
        }).encode()).insert()

        async def current_actor(x_actor: str = Header("teacher")):
            return {"student": student, "teacher": teacher, "admin": admin}[x_actor]

        app = FastAPI()
        app.include_router(inquiry.router, prefix="/api/v1")
        app.include_router(courses.router, prefix="/api/v1")
        app.include_router(course_exports.router, prefix="/api/v1")
        app.dependency_overrides[inquiry.get_current_user] = current_actor
        monkeypatch.setattr(teacher_course_exports, "EXPORT_DIR", tmp_path)
        monkeypatch.setattr(teacher_course_export_archive.mongodb, "get_database", lambda: db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            design_url = f"/api/v1/courses/{course.id}/learning-design"
            design = await client.put(design_url, json={
                "roles": [{"id": "feedback_prompter", "enabled": True, "prompt": "PRIVATE_RESEARCH_PROMPT"}],
                "orchestration_mode": "single", "stages": [],
            })
            assert design.status_code == 200, design.text
            revision = design.json()["design"]["revision"]
            applied = await client.post(f"{design_url}/projects/{group.id}", params={"expected_revision": revision})
            assert applied.status_code == 200, applied.text
            board_endpoint = f"/api/v1/inquiry/projects/{group.id}/board"
            for mutation_id, batch in [
                ("add", [
                    {"action": "node_create", "id": "evidence", "type": "evidence", "position": {"x": 1, "y": 2},
                     "data": {"content": "Selected evidence"}},
                    {"action": "edge_create", "id": "edge", "source": "evidence", "target": "claim", "relation": "supports"},
                ]),
                ("edit", [{"action": "node_update", "id": "claim", "data": {"content": "Revised claim"}}]),
                ("delete", [{"action": "node_delete", "id": "evidence"}]),
            ]:
                saved = await client.post(
                    board_endpoint, json={"mutation_id": mutation_id, "changes": batch}, headers={"X-Actor": "student"},
                )
                assert saved.status_code == 200, saved.text

            jobs = f"/api/v1/courses/{course.id}/export-jobs"
            denied = await client.post(jobs, json={"profile": "research"}, headers={"X-Actor": "student"})
            assert denied.status_code == 403
            downloads = []
            for role in ("teacher", "admin"):
                headers = {"X-Actor": role}
                created = await client.post(jobs, json={"profile": "research", "project_ids": [str(group.id)]}, headers=headers)
                assert created.status_code == 202, created.text
                job = f"{jobs}/{created.json()['id']}"
                for _ in range(150):
                    state = (await client.get(job, headers=headers)).json()
                    if state["status"] not in {"queued", "running"}:
                        break
                    await asyncio.sleep(0.02)
                assert state["status"] == "completed", state
                ticket = await client.post(f"{job}/download-ticket", headers=headers)
                assert ticket.status_code == 200, ticket.text
                download = await client.get(ticket.json()["download_url"])
                assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
                downloads.append(download.content)

        def csv_files(zipped):
            with zipfile.ZipFile(io.BytesIO(zipped)) as result:
                return {path: result.read(path) for path in result.namelist() if path.endswith(".csv")}

        tables = csv_files(downloads[0])
        assert tables == csv_files(downloads[1])
        payload = b"".join(tables.values())
        assert b"PUBLIC_GROUP_DISCUSSION" in payload and b"PUBLIC_GROUP_DOCUMENT" in payload
        for private_marker in (b"PRIVATE_STUDENT_DOCUMENT", b"PRIVATE_AI_DIALOGUE", b"RAW_HEARTBEAT",
                               b"UNSELECTED_GROUP_DISCUSSION", b"PRIVATE_RESEARCH_PROMPT"):
            assert private_marker not in payload

        with zipfile.ZipFile(io.BytesIO(downloads[0])) as result:
            def read(path):
                return list(csv.DictReader(io.StringIO(result.read(path).decode("utf-8-sig"))))

            exported_group = read("groups.csv")[0]
            case = exported_group["case_id"]
            prefix = f"groups/{case}"
            activations = read(f"{prefix}/learning_design_applications.csv")
            assert len(activations) == 1 and activations[0]["source"] == "applied"
            assert exported_group["learning_design_revision"] == activations[0]["design_revision"] == revision
            assert exported_group["learning_design_effective_at"] == activations[0]["occurred_at"]
            rows = read(f"{prefix}/inquiry_objects.csv")
            changes = read(f"{prefix}/inquiry_changes.csv")
            before_and_after = [{row["object_id"]: row["content"] for row in rows if row["checkpoint"] == checkpoint}
                                for checkpoint in ("opening", "closing")]
            replay, closing = before_and_after
            for change in changes:
                key = change["object_id"]
                if change["before_state"]:
                    assert replay[key] == json.loads(change["before_state"]).get("content", "")
                if change["after_state"]:
                    replay[key] = json.loads(change["after_state"]).get("content", "")
                else:
                    del replay[key]
            assert replay == closing == {"inquiry_node:claim": "Revised claim"}
            assert len(changes) == 5
            assert {row["stage_id"] for row in changes} == {"meaning_exploration"}
            assert {row["experiment_version_id"] for row in changes} == {"class-v1"}
            change_ids = [row["event_id"] for row in changes]
            assert [row["event_id"] for row in read(f"{prefix}/event_sequence.csv") if row["event_id"] in change_ids] == change_ids
    finally:
        await teacher_course_exports.stop_teacher_exports()
        await mongo.drop_database(db.name)
        mongo.close()
