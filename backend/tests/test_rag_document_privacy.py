"""Exercise automatic document RAG with synthetic records and no external providers."""

import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from beanie import init_beanie
from motor.motor_asyncio import AsyncIOMotorClient

from app.repositories.chat_log import ChatLog
from app.repositories.document import Document
from app.repositories.project import Project
from app.services.embedding_service import embedding_service
from app.services.rag_service import rag_service
from app.services.vector_store_service import vector_store_service
from app.services.wiki_service import wiki_service


@pytest.fixture
async def document_db():
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Document RAG integration tests require test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = mongo[f"rag_privacy_test_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[Document, ChatLog])
        yield db
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


@pytest.mark.parametrize("project_id,user_id", [
    ("group-a", "learner-a"),
    ("group-a", "peer-a"),
    ("group-b", "learner-b"),
])
async def test_automatic_document_rag_only_returns_visible_project_documents(
    document_db, monkeypatch, project_id, user_id,
):
    monkeypatch.setattr(embedding_service, "embed_text", AsyncMock(return_value=[]))
    monkeypatch.setattr(wiki_service, "search_items", AsyncMock(return_value=[]))
    docs = [
        ("group-a", "shared", "learner-a", "alpha group shared"),
        ("group-a", None, "peer-a", "alpha group legacy"),
        ("group-a", "personal", "learner-a", "alpha learner personal"),
        ("group-a", "personal", "peer-a", "alpha peer personal"),
        ("group-b", "shared", "learner-b", "beta group shared"),
        ("group-b", None, "learner-b", "beta group legacy"),
        ("group-b", "personal", "learner-b", "beta learner personal"),
    ]
    visible_ids = []
    for i, (group, scope, owner, label) in enumerate(docs):
        preview = f"Evidence: {label}"
        record = {
            "project_id": group,
            "title": label,
            "owner_id": owner,
            "last_modified_by": owner,
            "preview_text": preview,
            "updated_at": datetime(2025, 1, 1) + timedelta(minutes=i),
        }
        if scope is not None:
            record["scope"] = scope
        inserted = await document_db.documents.insert_one(record)
        if group == project_id and scope != "personal":
            visible_ids.append(str(inserted.inserted_id))

    context = await rag_service.retrieve_context(
        project_id, "evidence", max_results=7, user_id=user_id, record_event=False,
    )

    # Two recent-document slots: private documents are newer than both visible ones.
    assert [citation["resource_id"] for citation in context["citations"]] == visible_ids[::-1]
    assert all(citation["resource_type"] == "document" for citation in context["citations"])
    for group, scope, _, label in docs:
        assert (f"Evidence: {label}" in context["content"]) is (
            group == project_id and scope != "personal"
        )


async def test_vector_retrieval_ignores_unverified_document_chunks(monkeypatch):
    monkeypatch.setattr(embedding_service, "embed_text", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(Project, "get", AsyncMock(return_value=None))
    matches = [
        {"score": 1.0, "payload": {
            "source_type": "document", "source_id": "legacy-point", "project_id": "group-a",
            "content": "Unverified document text",
        }},
        {"score": 0.9, "payload": {
            "source_type": "resource", "source_id": "shared-upload", "project_id": "group-a",
            "content": "Shared resource text",
        }},
    ]
    monkeypatch.setattr(vector_store_service, "search", AsyncMock(return_value=matches))

    results = await rag_service._vector_retrieve("group-a", "text", limit=2)

    assert [(result["id"], result["content"]) for result in results] == [
        ("shared-upload", "Shared resource text"),
    ]
