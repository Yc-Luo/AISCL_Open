import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from beanie import init_beanie
from bson import ObjectId
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1 import inquiry
from app.repositories.inquiry_snapshot import InquirySnapshot
from app.repositories.project import Project
from app.repositories.resource import Resource
from app.websocket.socketio_server import sio


@pytest.fixture
async def board_db():
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Inquiry board integration requires test MongoDB")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = client[f"inquiry_board_test_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[Project, InquirySnapshot, Resource])
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


def _app(actors):
    app = FastAPI()
    app.include_router(inquiry.router)

    async def actor(request: Request):
        return actors[request.headers.get("X-Actor", "a")]

    app.dependency_overrides[inquiry.get_current_user] = actor
    return app


def _mutation(key, *changes):
    return {"mutation_id": key, "changes": changes}


def _create(key, kind, content):
    return {"action": "node_create", "id": key, "type": kind, "position": {"x": 10, "y": 20},
            "data": {"label": "", "content": content}}


async def test_board_merges_two_students_and_recovers_the_persisted_graph(board_db, monkeypatch):
    course = str(ObjectId())
    actors = {key: SimpleNamespace(id=str(ObjectId()), role="student", class_id=course, username=key) for key in ("a", "b", "viewer", "outsider")}
    group = await Project(name="Shared inquiry", course_id=course, owner_id=actors["a"].id,
                          members=[{"user_id": actors["b"].id, "role": "editor"},
                                   {"user_id": actors["viewer"].id, "role": "viewer"}]).insert()
    other = await Project(name="Other inquiry", course_id=course, owner_id=actors["outsider"].id).insert()
    unrelated = await Resource(filename="photo.png", file_key="example", size=8, url="", mime_type="image/png",
                               project_id=str(other.id), uploaded_by=actors["outsider"].id).insert()
    legacy_node = {"id": "existing", "type": "claim", "position": {"x": 1, "y": 2}, "data": {"label": "Legacy claim"}}
    await InquirySnapshot(project_id=str(group.id), snapshot_version=3,
                          data=json.dumps({"nodes": [legacy_node], "edges": [], "scrapbook": []}).encode()).insert()
    emit = AsyncMock()
    monkeypatch.setattr(sio, "emit", emit)
    endpoint = f"/inquiry/projects/{group.id}/board"
    async with AsyncClient(transport=ASGITransport(app=_app(actors)), base_url="http://test") as client:
        get = await client.get(endpoint)
        assert get.json()["version"] == 3
        assert get.json()["board"]["nodes"] == [legacy_node]
        assert (await client.get(endpoint, params={"known_version": 3})).json()["board"] is None
        assert (await client.get(endpoint, headers={"X-Actor": "outsider"})).status_code == 403
        viewer = (await client.get(endpoint, headers={"X-Actor": "viewer"})).json()
        assert not viewer["can_edit"] and viewer["board"]["nodes"] == [legacy_node]
        assert (await client.post(endpoint, headers={"X-Actor": "viewer"}, json=_mutation("viewer", _create("v", "note", "Read only")))).status_code == 403
        assert (await client.post(endpoint, json=_mutation("foreign-image", {
            **_create("image", "image", "Foreign image"), "data": {"imageUrl": f"/api/v1/storage/resources/{unrelated.id}/view"},
        }))).status_code == 422

        first, second, material = await asyncio.gather(
            client.post(endpoint, json=_mutation("new-a", _create("note", "note", "Question for the group"))),
            client.post(endpoint, headers={"X-Actor": "b"}, json=_mutation("new-b", _create("evidence", "evidence", "Evidence A"))),
            client.post(endpoint, headers={"X-Actor": "b"}, json=_mutation("material", {
                "action": "card_create", "id": "card-1", "type": "link",
                "data": {"content": "Study", "sourceUrl": "https://example.test/study"},
            })),
        )
        assert sorted(reply.json()["version"] for reply in (first, second, material)) == [4, 5, 6]
        assert all(call.kwargs["room"] == f"inquiry:{group.id}" for call in emit.await_args_list)

        edited = _mutation("edit-claim", {"action": "node_update", "id": "existing", "data": {"content": "Revised claim"}})
        moved = _mutation("move-claim", {"action": "node_update", "id": "existing", "position": {"x": 80, "y": 90}})
        await asyncio.gather(client.post(endpoint, json=edited), client.post(endpoint, json=moved, headers={"X-Actor": "b"}))
        connected = await client.post(endpoint, json=_mutation("relation", {
            "action": "edge_create", "id": "edge-proof", "source": "evidence", "target": "existing", "relation": "supports",
        }))
        assert connected.status_code == 200, connected.text
        updated = await client.post(endpoint, json=_mutation("new-text", {
            "action": "node_update", "id": "existing", "data": {"content": "More recent text"},
        }))
        version = updated.json()["version"]
        retry = await client.post(endpoint, json=edited)
        assert retry.json()["version"] == version
        stale = f"/inquiry/projects/{group.id}/snapshot"
        assert (await client.post(stale, json={"data": ""})).status_code == 409

    # A fresh app and client recover from Mongo without relying on an open peer.
    async with AsyncClient(transport=ASGITransport(app=_app(actors)), base_url="http://test") as client:
        board = (await client.get(endpoint)).json()["board"]
        nodes = {node["id"]: node for node in board["nodes"]}
        assert set(nodes) == {"existing", "note", "evidence"}
        assert nodes["existing"]["position"] == {"x": 80, "y": 90}
        assert nodes["existing"]["data"] == {"label": "Legacy claim", "content": "More recent text"}
        assert nodes["evidence"]["data"]["authorId"] == actors["b"].id
        assert board["scrapbook"][0]["sourceUrl"] == "https://example.test/study"
        assert board["edges"][0]["id"] == "edge-proof" and board["edges"][0]["data"] == {"label": "supports"}
        deleted = await client.post(endpoint, json=_mutation("delete", {"action": "node_delete", "id": "evidence"}))
        assert deleted.json()["board"]["edges"] == []
        await group.set({Project.is_archived: True})
        assert not (await client.get(endpoint)).json()["can_edit"]
        assert (await client.post(endpoint, json=_mutation("archived", _create("new", "note", "no")))).status_code == 403
        actors["a"].class_id = str(ObjectId())
        assert (await client.get(endpoint)).status_code == 403
