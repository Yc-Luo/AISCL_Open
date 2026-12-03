import asyncio
import base64
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import y_py as Y
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1 import collaboration, documents
from app.core.db.mongodb import mongodb
from app.repositories.document import Document, DocumentVersion
from app.repositories.project import Project
from app.repositories.user import User
from app.services.activity_service import activity_service
from app.services.collaboration_service import CollaborationService
from app.websocket import socketio_server


@pytest.fixture
async def workspace(monkeypatch):
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Document persistence integration requires test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = mongo[f"document_persistence_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[Project, Document, DocumentVersion])
        people = {key: SimpleNamespace(id=str(ObjectId()), role="student") for key in ("a", "b")}
        project = await Project(
            name="Writing", owner_id=people["a"].id, members=[{"user_id": people["b"].id, "role": "editor"}],
        ).insert()
        document = await Document(
            project_id=str(project.id), title="Working draft", content="Draft", last_modified_by=people["a"].id,
        ).insert()
        # Legacy documents did not store a revision.
        await db.documents.update_one({"_id": document.id}, {"$unset": {"content_state_revision": ""}})
        monkeypatch.setattr(mongodb, "get_database", lambda: db)
        by_id = {p.id: p for p in people.values()}
        monkeypatch.setattr(User, "get", AsyncMock(side_effect=by_id.get))
        monkeypatch.setattr(activity_service, "log_activity", AsyncMock())
        sio = SimpleNamespace(
            get_session=AsyncMock(side_effect=lambda sid: {"user_id": people[sid].id}),
            manager=SimpleNamespace(get_participants=lambda *_: ()),
            emit=AsyncMock(),
        )
        monkeypatch.setattr(socketio_server, "sio", sio)
        yield db, people, str(document.id), sio
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


def _app(people):
    async def get_actor(request: Request):
        return people[request.headers.get("X-Actor", "a")]

    app = FastAPI()
    app.include_router(documents.router)
    app.include_router(collaboration.router)
    app.dependency_overrides[documents.get_current_user] = get_actor
    return app


def _ydoc(state=None, client_id=1):
    doc = Y.YDoc(client_id=client_id)
    if state:
        Y.apply_update(doc, state)
    return doc


def _edit(doc, index, text):
    previous = Y.encode_state_vector(doc)
    with doc.begin_transaction() as transaction:
        doc.get_text("body").insert(transaction, index, text)
    return Y.encode_state_as_update(doc, previous)


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _edit_op(doc_id, key, update, clocks=None):
    return {"id": key, "type": "update", "module": "document", "roomId": f"doc:{doc_id}", "data": {
        "update": _b64(update), **({"stateVectorClocks": clocks} if clocks is not None else {}),
    }}


async def test_stale_manual_and_legacy_snapshots_merge_with_acknowledged_realtime_edits(workspace):
    db, people, doc_id, _ = workspace
    a = _ydoc(client_id=21)
    _edit(a, 0, "Draft")
    old = Y.encode_state_as_update(a)
    app = _app(people)
    endpoint = f"/documents/{doc_id}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        initial = await client.put(endpoint, json={"content": "<p>Draft</p>", "content_state": _b64(old)})
        assert initial.status_code == 200, initial.text
        assert initial.json()["merged_content_state"] is None

        b = _ydoc(old, client_id=22)
        live = _edit(b, 5, " from B")
        offline = _edit(a, 0, "A: ")
        ack = await socketio_server.batch_operations("b", {"operations": [
            _edit_op(doc_id, "b-live", live, [[21, 5], [22, 7]]),
        ]})
        assert ack == {"status": "success", "processed": 1, "denied": 0}
        stale_save = await client.put(endpoint, json={
            "content": "<p>A: Draft</p>", "content_state": _b64(Y.encode_state_as_update(a)),
        })
        assert stale_save.status_code == 200, stale_save.text
        assert stale_save.json()["content"] == "<p>Draft</p>"
        assert str(_ydoc(base64.b64decode(stale_save.json()["merged_content_state"])).get_text("body")) == "A: Draft from B"
        assert await DocumentVersion.find({"document_id": doc_id}).count() == 1

        # An old client's snapshot and a replayed realtime operation cannot roll the document back.
        legacy = await client.post(f"/collaboration/projects/{doc_id}/snapshot?type=document", json={"data": _b64(old)})
        assert legacy.status_code == 200, legacy.text
        assert (await socketio_server.batch_operations("b", {"operations": [
            _edit_op(doc_id, "b-live", live, [[21, 5], [22, 7]]),
        ]}))["processed"] == 1
        assert await db.document_update_stream.count_documents({"document_id": doc_id}) == 1

        Y.apply_update(b, offline)
        confirmed = await client.put(endpoint, json={
            "content": "<p>A: Draft from B</p>", "content_state": _b64(Y.encode_state_as_update(b)),
        })
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["merged_content_state"] is None
        assert confirmed.json()["content"] == "<p>A: Draft from B</p>"
        invalid = await client.put(endpoint, json={"content": "Invalid", "content_state": _b64(b"bad yjs")})
        assert invalid.status_code == 400

    # A new service and HTTP connection recover persisted state without another peer.
    restarted = CollaborationService()
    state = await restarted.load_latest_snapshot(doc_id, "document")
    assert str(_ydoc(state).get_text("body")) == "A: Draft from B"
    assert await DocumentVersion.find({"document_id": doc_id}).count() == 2


async def test_document_ack_waits_for_causal_updates_and_snapshot_survives_concurrent_writes(workspace):
    db, _, doc_id, sio = workspace
    client = _ydoc(client_id=300_123_456)
    first = _edit(client, 0, "start")
    second = _edit(client, 5, " later")
    second_op = _edit_op(doc_id, "second", second, [[client.client_id, 11]])
    denied = await socketio_server.batch_operations("a", {"operations": [second_op]})
    assert denied["processed"] == 0 and denied["denied"] == 1
    assert not sio.emit.await_count
    assert not await db.document_update_stream.count_documents({"document_id": doc_id})

    first_op = _edit_op(doc_id, "first", first, [[client.client_id, 5]])
    assert (await socketio_server.batch_operations("a", {"operations": [first_op, second_op]}))["processed"] == 2
    state = await CollaborationService().load_latest_snapshot(doc_id, "document")
    assert str(_ydoc(state).get_text("body")) == "start later"
    a, b = _ydoc(state, 41), _ydoc(state, 42)
    left, right = _edit(a, 0, "A "), _edit(b, 11, " B")
    await asyncio.gather(
        CollaborationService().save_snapshot(doc_id, left, "document"),
        CollaborationService().save_snapshot(doc_id, right, "document"),
    )
    recovered = await CollaborationService().load_latest_snapshot(doc_id, "document")
    assert str(_ydoc(recovered).get_text("body")) == "A start later B"
