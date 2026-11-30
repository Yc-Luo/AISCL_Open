import os
from dataclasses import replace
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
    from app.api.v1 import learner_web_search
    from app.services.rag_service import rag_service

from app.core.security import setup_rate_limiting
from app.repositories.project import Project
from app.repositories.research_event import ResearchEvent
from app.repositories.wiki_item import WikiItem
from app.services.web_search_service import WebSearchConfig


@pytest.fixture
async def search_db():
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Learner search integration tests require test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    database = mongo[f"learner_search_test_{uuid4().hex}"]
    try:
        await init_beanie(database=database, document_models=[Project, WikiItem, ResearchEvent])
        yield database
    finally:
        await mongo.drop_database(database.name)
        mongo.close()


async def test_explicit_search_saves_one_evidence_and_links_research_events(search_db, monkeypatch):
    course, student, peer = (str(ObjectId()) for _ in range(3))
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
