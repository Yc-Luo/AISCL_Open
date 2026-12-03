import os
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from minio import Minio
from motor.motor_asyncio import AsyncIOMotorClient

with patch.object(Minio, "bucket_exists", return_value=True):
    from app.api.v1 import ai, analytics, courses, learner_web_search
    from app.services.rag_service import rag_service
    from app.websocket.handlers.chat_handler import _group_web_query

from app.core.schemas.ai import AIChatRequest
from app.core.schemas.course import CourseWebSearchPolicy
from app.core.security import setup_rate_limiting
from app.repositories.chat_log import ChatLog
from app.repositories.course import Course
from app.repositories.document import Document
from app.repositories.project import Project
from app.repositories.research_event import ResearchEvent
from app.repositories.system_config import SystemConfig
from app.repositories.wiki_item import WikiItem
from app.services.web_search_service import WebSearchConfig
from app.services.wiki_service import wiki_service
from app.services.research_event_service import research_event_service


@pytest.fixture
async def search_db():
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Learner search integration tests require test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    database = mongo[f"learner_search_test_{uuid4().hex}"]
    try:
        await init_beanie(database=database, document_models=[
            Course, Project, WikiItem, ResearchEvent, SystemConfig, ChatLog, Document,
        ])
        yield database
    finally:
        await mongo.drop_database(database.name)
        mongo.close()


async def test_explicit_search_saves_one_evidence_and_links_research_events(search_db, monkeypatch):
    student, peer = (str(ObjectId()) for _ in range(2))
    classroom = await Course(
        name="Optics course", teacher_id="teacher", semester="2026", invite_code="OPTICS",
        web_search_policy=CourseWebSearchPolicy(learner_enabled=True),
    ).insert()
    course = str(classroom.id)
    group = await Project(
        name="Optics", owner_id="teacher", course_id=course,
        members=[{"user_id": student, "role": "editor"}, {"user_id": peer, "role": "viewer"}],
        experiment_version={"current_stage": "meaning_exploration"},
    ).insert()
    other = await Project(
        name="Other group", owner_id="teacher", course_id=course,
        members=[{"user_id": student, "role": "editor"}],
    ).insert()
    actor = SimpleNamespace(id=student, role="student", class_id=course)
    app = setup_rate_limiting(FastAPI())
    app.include_router(learner_web_search.router)
    app.dependency_overrides[learner_web_search.get_current_user] = lambda: actor
    config = WebSearchConfig(False, "searxng", "", "http://search.test", 5, learner_enabled=False)
    provider = AsyncMock(return_value=[
        {"title": "Optics paper", "url": "https://example.test/paper#context", "content": "A short result."},
        {"title": "Duplicate", "url": "https://example.test/paper"},
        {"title": "Not a page", "url": "javascript:alert(1)"},
        {"title": "Private", "url": "http://127.0.0.1/page"},
        {"title": "Noncanonical", "url": "http://0177.1/page"},
    ])
    service = learner_web_search.web_search_service
    monkeypatch.setattr(service, "get_config", AsyncMock(side_effect=lambda: config))
    monkeypatch.setattr(service, "_search_provider", provider)
    monkeypatch.setattr(rag_service, "index_wiki_item", AsyncMock())
    endpoint = f"/projects/{group.id}/web-search"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        request = {"query": "  wave    optics  "}
        assert (await client.post(endpoint, json=request)).status_code == 403
        config = replace(config, learner_enabled=True)
        actor.class_id = str(ObjectId())
        assert (await client.post(endpoint, json=request)).status_code == 404
        actor.class_id = course
        actor.id = str(ObjectId())
        assert (await client.post(endpoint, json=request)).status_code == 404
        actor.id = student
        assert await service.search("wave optics") == []
        provider.assert_not_awaited()
        result = await client.post(endpoint, json=request)
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["can_save"]
        assert len(body["results"]) == 1
        provider.assert_awaited_once_with("wave optics", config)
        source = body["results"][0]
        assert source["url"] == "https://example.test/paper"
        action = {"result_token": source["result_token"]}
        assert (await client.post(f"/projects/{other.id}/web-search/open", json=action)).status_code == 404
        actor.id = peer
        assert (await client.post(f"{endpoint}/open", json=action)).status_code == 404
        read_only = (await client.post(endpoint, json=request)).json()
        assert not read_only["can_save"]
        assert (await client.post(f"{endpoint}/save", json={
            "result_token": read_only["results"][0]["result_token"],
        })).status_code == 403
        actor.id = student
        assert (await client.post(f"{endpoint}/open", json=action)).status_code == 204
        created = await client.post(f"{endpoint}/save", json={**action, "note": "Check the source"})
        assert created.status_code == 200, created.text
        duplicate = await client.post(f"{endpoint}/save", json=action)
        assert duplicate.json() == {"wiki_item_id": created.json()["wiki_item_id"], "already_saved": True}
        await classroom.set({Course.web_search_policy: CourseWebSearchPolicy()})
        gated = await client.post(f"{endpoint}/save", json=action)
        assert gated.status_code == 403 and gated.json()["detail"] == "course_disabled"
        await classroom.set({Course.web_search_policy: CourseWebSearchPolicy(learner_enabled=True)})
        group.is_archived = True
        await group.save()
        assert (await client.post(f"{endpoint}/save", json=action)).status_code == 403

    assert await WikiItem.find_all().count() == 1
    item = await WikiItem.find_one({"project_id": str(group.id)})
    assert item.confidence_level == "unverified" and item.source_url == source["url"]
    assert item.source_event_ids == [body["search_id"]]
    assert "Check the source" in item.content
    rows = await ResearchEvent.find({"user_id": student}).to_list()
    events = {event.event_type: event for event in rows}
    assert len(rows) == 3
    assert events["learner_web_search"].payload == {"query_length": 11, "result_count": 1, "provider": "searxng"}
    for event_type in ("learner_web_result_open", "learner_web_result_save"):
        event = events[event_type]
        assert event.payload["search_id"] == body["search_id"]
        assert event.payload["source_id"] == source["source_id"]
        assert event.stage_id == "meaning_exploration"
    assert events["learner_web_result_save"].payload["wiki_item_id"] == str(item.id)


async def test_two_classes_select_search_modes_independently_and_ai_only_sends_explicit_text(search_db, monkeypatch):
    owner_a, owner_b = (str(ObjectId()) for _ in range(2))
    class_a = await Course(name="Class A", teacher_id=owner_a, semester="2026", invite_code="CLASSA").insert()
    class_b = await Course(name="Class B", teacher_id=owner_b, semester="2026", invite_code="CLASSB").insert()
    student_a, student_b = (str(ObjectId()) for _ in range(2))
    group_a = await Project(name="Existing A", course_id=str(class_a.id), owner_id=student_a).insert()
    group_b = await Project(name="Existing B", course_id=str(class_b.id), owner_id=student_b).insert()
    flags = {
        "web_search_enabled": "true", "web_search_learner_enabled": "true",
        "web_search_provider": "searxng", "web_search_base_url": "https://search.example.test",
        "web_search_key": "platform-test-secret",
    }
    admin_flags = {key: await SystemConfig(key=key, value=value, updated_by="admin").insert() for key, value in flags.items()}
    provider = AsyncMock(return_value=[
        {"id": "web:1", "type": "web", "title": "Open reference", "url": "https://example.test/paper",
         "content": "Public evidence", "provider": "searxng"},
    ])
    monkeypatch.setattr(learner_web_search.web_search_service, "_search_provider", provider)
    for method in ("_vector_retrieve", "_wiki_retrieve", "_sliding_window_retrieve", "_realtime_retrieve"):
        monkeypatch.setattr(type(rag_service), method, AsyncMock(return_value=[]))

    actor = SimpleNamespace(id=owner_a, role="teacher", class_id=None)
    app = setup_rate_limiting(FastAPI())
    app.include_router(courses.router)
    app.include_router(learner_web_search.router)
    app.dependency_overrides[courses.get_current_user] = lambda: actor
    path_a = f"/courses/{class_a.id}/web-search-policy"
    path_b = f"/courses/{class_b.id}/web-search-policy"
    search_a = f"/projects/{group_a.id}/web-search"
    search_b = f"/projects/{group_b.id}/web-search"
    only_learner = {"learner_enabled": True, "ai_fallback_enabled": False}
    only_ai = {"learner_enabled": False, "ai_fallback_enabled": True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        initial = await client.get(path_a)
        assert initial.json() == {
            "policy": {"learner_enabled": False, "ai_fallback_enabled": False},
            "platform_ready": {"learner_enabled": True, "ai_fallback_enabled": True},
        }
        assert flags["web_search_key"] not in initial.text and flags["web_search_base_url"] not in initial.text
        assert (await client.put(path_b, json=only_learner)).status_code == 403
        assert (await client.put(path_a, json={**only_learner, "api_key": "teacher-key"})).status_code == 422
        assert (await client.put(path_a, json={"learner_enabled": "true"})).status_code == 422
        assert (await client.put(path_a, json=only_learner)).json()["policy"] == only_learner
        actor.id = owner_b
        assert (await client.put(path_b, json=only_ai)).json()["policy"] == only_ai
        actor.id, actor.role, actor.class_id = student_b, "student", str(class_b.id)
        assert (await client.get(path_b)).status_code == 403
        assert (await client.get(search_b)).json() == {"state": "course_disabled"}
        assert (await client.post(search_b, json={"query": "wave optics"})).status_code == 403
        assert (await client.get(search_a)).status_code == 404
        actor.id, actor.class_id = student_a, str(class_a.id)
        assert (await client.get(search_a)).json() == {"state": "available"}
        provider.assert_not_awaited()
        assert (await client.post(search_a, json={"query": "wave optics"})).status_code == 200
        assert provider.await_args.args[0] == "wave optics"
        provider.reset_mock()

        async def retrieve(group, web_query=None):
            return await rag_service.retrieve_context(
                str(group.id), "PRIVATE_HISTORY plus system tasks and file contents",
                web_query=web_query, record_event=False,
            )

        assert (await retrieve(group_a, "wave optics"))["citations"] == []
        assert (await retrieve(group_b))["citations"] == []
        assert (await retrieve(group_b, "x" * 241))["citations"] == []
        provider.assert_not_awaited()
        cited = await retrieve(group_b, "  light    diffraction  ")
        assert cited["citations"][0]["resource_type"] == "web"
        provider.assert_awaited_once()
        assert provider.await_args.args[0] == "light diffraction"
        provider.reset_mock()

        wiki = type(rag_service)._wiki_retrieve
        wiki.return_value = [{"id": "local", "type": "wiki", "content": "Wave optics evidence", "matched": True}]
        assert (await retrieve(group_b, "wave optics"))["citations"][0]["resource_type"] == "wiki"
        wiki.return_value = []
        await admin_flags["web_search_enabled"].set({SystemConfig.value: "false"})
        assert (await retrieve(group_b, "wave optics"))["citations"] == []
        provider.assert_not_awaited()
        assert (await client.get(search_a)).json() == {"state": "available"}
        await admin_flags["web_search_learner_enabled"].set({SystemConfig.value: "false"})
        assert (await client.get(search_a)).json() == {"state": "platform_disabled"}
        assert (await client.post(search_a, json={"query": "wave optics"})).status_code == 403
        provider.assert_not_awaited()
        actor.id, actor.role = owner_a, "teacher"
        both = {"learner_enabled": True, "ai_fallback_enabled": True}
        pending = await client.put(path_a, json=both)
        assert pending.json() == {"policy": both, "platform_ready": {"learner_enabled": False, "ai_fallback_enabled": False}}


async def test_real_wiki_background_and_the_current_chat_line_do_not_block_web_fallback(search_db, monkeypatch):
    classroom = await Course(
        name="Optics", teacher_id="teacher", semester="2026", invite_code="RAGTEST",
        web_search_policy=CourseWebSearchPolicy(ai_fallback_enabled=True),
    ).insert()
    group = await Project(name="Optics group", course_id=str(classroom.id), owner_id="student").insert()
    project_id = str(group.id)
    query = "请帮我查找关于同伴互评的研究证据"
    room_id = f"project:{project_id}"
    service = learner_web_search.web_search_service
    config = WebSearchConfig(True, "searxng", "", "https://search.example.test", 5)
    monkeypatch.setattr(service, "get_config", AsyncMock(side_effect=lambda: config))
    provider = AsyncMock(return_value=[
        {"type": "web", "id": "good", "title": "Peer assessment", "content": "Comparable evidence.",
         "url": "https://example.test/paper#source"},
        {"type": "web", "id": "duplicate", "content": "Duplicate.", "url": "https://example.test/paper"},
        {"type": "web", "id": "unsafe", "content": "Unsafe result.", "url": "http://127.0.0.1/paper"},
        {"type": "web", "id": "empty", "title": "Title only", "content": "", "url": "https://example.test/empty"},
    ])
    monkeypatch.setattr(service, "_search_provider", provider)
    monkeypatch.setattr(type(rag_service), "_vector_retrieve", AsyncMock(return_value=[]))
    await WikiItem(
        project_id=project_id, title="进度安排", content="组内分工和提交时段。", item_type="evidence",
        created_by="student",
    ).insert()
    group_input = f"@AISCL智能助手：{query}"
    current = await ChatLog(project_id=project_id, user_id="current-asker", content=group_input).insert()
    await ChatLog(project_id=project_id, user_id="group-peer", content=f"小组还在讨论：{query}").insert()

    unrelated, = await wiki_service.search_items(project_id, query)
    assert unrelated["matched"] is False

    async def retrieve(web_query=_group_web_query(group_input), **kwargs):
        return await rag_service.retrieve_context(
            project_id, "INTERNAL HISTORY", web_query=web_query,
            current_chat_message_id=str(current.id),
            room_id=room_id, group_id=room_id, actor_type="ai_assistant", **kwargs,
        )

    result = await retrieve()
    assert result["web_fallback_status"] == "succeeded"
    assert [(item["resource_type"], item["url"]) for item in result["citations"]] == [("web", "https://example.test/paper")]
    assert "进度安排" in result["content"] and "协作背景" in result["content"]
    assert "current-asker" not in result["content"] and "group-peer" in result["content"]
    provider.assert_awaited_once_with(query, config, 5)

    provider.return_value = []
    empty = await retrieve()
    assert empty["web_fallback_status"] == "no_results" and empty["citations"] == []
    assert "进度安排" in empty["content"]
    provider.side_effect = TimeoutError("DO NOT LOG PROVIDER ERROR")
    failure = await retrieve()
    assert failure["web_fallback_status"] == "failed" and failure["citations"] == []
    assert "DO NOT LOG PROVIDER ERROR" not in failure["content"]
    attempts = await ResearchEvent.find({"event_type": "web_search_requested"}).sort("event_time").to_list()
    assert [event.payload["web_fallback_status"] for event in attempts] == ["succeeded", "no_results", "failed"]
    assert all(event.payload["query_length"] == len(query) for event in attempts)
    assert all(query not in str(event.payload) and "DO NOT LOG" not in str(event.payload) for event in attempts)

    provider.reset_mock()
    assert (await retrieve("如何使用平台查看通知"))["web_fallback_status"] == "query_ineligible"
    platform_question = _group_web_query("＠AISCL智能助手，请问如何上传协作文档")
    assert (await retrieve(platform_question))["web_fallback_status"] == "query_ineligible"
    assert (await retrieve(source_types=["document"]))["web_fallback_status"] == "role_restricted"
    assert (await retrieve(None))["web_fallback_status"] == "not_requested"
    config = replace(config, enabled=False)
    assert (await retrieve())["web_fallback_status"] == "platform_disabled"
    config = replace(config, enabled=True, base_url="")
    assert (await retrieve())["web_fallback_status"] == "provider_unavailable"
    await classroom.set({Course.web_search_policy: CourseWebSearchPolicy()})
    assert (await retrieve())["web_fallback_status"] == "course_disabled"
    provider.assert_not_awaited()

    await classroom.set({Course.web_search_policy: CourseWebSearchPolicy(ai_fallback_enabled=True)})
    related = await WikiItem(
        project_id=project_id, title="同伴互评方式", content="介绍同伴互评的评价方法和来源。", item_type="evidence",
        created_by="student",
    ).insert()
    local = await retrieve()
    assert local["web_fallback_status"] == "local_evidence"
    assert [citation["resource_id"] for citation in local["citations"]] == [str(related.id)]
    provider.assert_not_awaited()
    await ResearchEvent(
        project_id=project_id, room_id=room_id, event_type="retrieval_requested", event_domain="rag",
        actor_type="ai_tutor", payload={"web_fallback_status": "succeeded"},
    ).insert()
    await ResearchEvent(
        project_id=project_id, room_id=room_id, event_type="retrieval_requested", event_domain="rag",
        actor_type="ai_assistant", payload={"private": True, "web_fallback_status": "failed"},
    ).insert()
    summary = await research_event_service.get_project_health_snapshot(project_id)
    assert summary["latest_group_web_fallback"]["status"] == "local_evidence"


def test_local_evidence_requires_a_relevant_source_with_content():
    query = "please find research about diffraction"
    chunk = {"type": "resource", "citation_source": "qdrant", "content": "Only research about grammar."}
    assert not rag_service._supports_current_query({**chunk, "score": 0.24}, query)
    assert rag_service._supports_current_query({**chunk, "content": "Diffraction occurs at apertures.", "score": 0.3}, query)
    assert rag_service._supports_current_query({**chunk, "score": 0.87}, query)
    assert not rag_service._supports_current_query({**chunk, "score": 0.95, "content": " "}, query)
    assert not rag_service._supports_current_query({**chunk, "score": 0.95, "type": "wiki", "item_type": "task_brief"}, query)
    assert not rag_service._supports_current_query({"type": "chat", "content": query}, query)


@pytest.mark.parametrize("event_type", ["retrieval_requested", "web_search_requested"])
async def test_ai_fallback_events_cannot_be_submitted_as_browser_telemetry(monkeypatch, event_type):
    app = FastAPI()
    app.include_router(analytics.router)
    app.dependency_overrides[analytics.get_current_user] = lambda: SimpleNamespace(id="student", role="student")
    monkeypatch.setattr(analytics, "ensure_project_id_access", AsyncMock())
    record = AsyncMock()
    monkeypatch.setattr(analytics.research_event_service, "record_batch_events", record)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"{analytics.router.prefix}/research-events/batch", json={"events": [{
            "project_id": "group", "event_domain": "rag", "event_type": event_type, "actor_type": "ai_assistant",
            "event_time": datetime.now(timezone.utc).isoformat(), "payload": {"web_fallback_status": "succeeded"},
        }]})
    assert resp.status_code == 403
    record.assert_not_awaited()


@pytest.mark.parametrize("params", [{"attachment_ids": ["attachment"]}, {"selected_text": "private excerpt"}, {"use_rag": False}])
def test_tutor_does_not_offer_web_query_for_attachment_selection_or_disabled_rag(params):
    message = "查找关于协作学习的研究"
    assert ai._web_query_for_tutor(AIChatRequest(project_id="project", message=message)) == message
    assert ai._web_query_for_tutor(AIChatRequest(project_id="project", message=message, **params)) is None
