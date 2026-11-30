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
    await board_db["inquiry_snapshots"].insert_one({
        "project_id": str(group.id), "snapshot_version": 3,
        "data": json.dumps({"nodes": [legacy_node], "edges": [], "scrapbook": []}).encode(),
    })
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

    revisions = await InquirySnapshot.find({"project_id": str(group.id)}).sort("snapshot_version").to_list()
    assert [revision.snapshot_version for revision in revisions] == list(range(3, 12))
    assert revisions[0].committed_changes is None
    assert revisions[0].stage_id is None
    assert revisions[0].experiment_version_id is None
    assert revisions[0].actor_type is None
    assert all(revision.actor_type == "student" for revision in revisions[1:])
    assert all(revision.stage_id is None and revision.experiment_version_id is None for revision in revisions[1:])
    assert sum(revision.mutation_id == "edit-claim" for revision in revisions) == 1
    previous_claim = legacy_node
    for revision in revisions[4:6]:
        assert revision.mutation_id in {"edit-claim", "move-claim"}
        (effect,) = revision.committed_changes
        assert (effect["kind"], effect["object_id"], effect["action"]) == ("node", "existing", "update")
        assert effect["before"] == previous_claim
        previous_claim = effect["after"]
    assert previous_claim["data"]["content"] == "Revised claim"
    assert previous_claim["position"] == {"x": 80, "y": 90}
    assert revisions[-1].committed_changes == [
        {"kind": "node", "object_id": "evidence", "action": "delete", "before": nodes["evidence"], "after": None},
        {"kind": "edge", "object_id": "edge-proof", "action": "delete", "before": board["edges"][0], "after": None},
    ]


async def test_board_stores_final_delta_and_trusted_context_in_the_revision(board_db, monkeypatch):
    actors = {
        key: SimpleNamespace(id=str(ObjectId()), role=role, class_id=None, username=key)
        for key, role in (("a", "student"), ("teacher", "teacher"))
    }
    group = await Project(
        name="Versioned board", owner_id=actors["a"].id,
        members=[{"user_id": actors["teacher"].id, "role": "editor"}],
        experiment_version={"current_stage": "inquiry", "version_name": "fixture-v1"},
    ).insert()
    monkeypatch.setattr(sio, "emit", AsyncMock())
    endpoint = f"/inquiry/projects/{group.id}/board"
    snapshots = board_db["inquiry_snapshots"]

    def connect(key, source):
        return {"action": "edge_create", "id": key, "source": source, "target": "claim.1", "relation": "supports"}

    async with AsyncClient(transport=ASGITransport(app=_app(actors)), base_url="http://test") as client:
        seed = _mutation(
            "seed",
            _create("proof:1", "evidence", "Proof"),
            _create("note", "note", "Note"),
            _create("claim.1", "claim", "Original"),
            connect("proof:1", "proof:1"),
            connect("edge-update", "note"),
            {"action": "card_create", "id": "claim.1", "type": "text", "data": {"content": "Material"}},
        )
        initial, retry = await asyncio.gather(client.post(endpoint, json=seed), client.post(endpoint, json=seed))
        assert initial.status_code == retry.status_code == 200
        assert initial.json()["version"] == retry.json()["version"] == 1
        assert set(initial.json()) == {"version", "updated_at", "can_edit", "board"}
        before = initial.json()["board"]

        await group.set({Project.experiment_version: {"current_stage": "review", "version_name": "fixture-v2"}})
        batch = _mutation(
            "edit",
            {"action": "node_update", "id": "claim.1", "data": {"content": "Intermediate"}},
            {"action": "node_delete", "id": "proof:1"},
            {"action": "edge_delete", "id": "proof:1"},
            {"action": "edge_update", "id": "edge-update", "relation": "refutes"},
            {"action": "card_delete", "id": "claim.1"},
            _create("new", "note", "Draft"),
            {"action": "node_update", "id": "new", "data": {"content": "Final note"}},
            _create("temp", "note", "Transient"),
            {"action": "node_delete", "id": "temp"},
            {"action": "node_update", "id": "claim.1", "data": {"content": "Final", "label": None}},
        )
        teacher = {"X-Actor": "teacher"}
        spoofed = await client.post(endpoint, headers=teacher, json={
            **batch, "stage_id": "untrusted", "experiment_version_id": "untrusted", "actor_type": "student",
        })
        assert spoofed.status_code == 422
        edit = await client.post(endpoint, headers=teacher, json=batch)
        assert edit.status_code == 200, edit.text
        assert edit.json()["version"] == 2
        after = edit.json()["board"]

        no_op = await client.post(endpoint, json=_mutation(
            "empty-delta",
            {"action": "node_update", "id": "claim.1", "data": {"content": "Final"}},
            {"action": "node_delete", "id": "missing"},
            connect("duplicate-edge", "note"),
        ))
        assert no_op.status_code == 200
        assert no_op.json()["version"] == 3
        assert no_op.json()["board"] == after

        oversized = await client.post(endpoint, json=_mutation(
            "oversized", *(_create(f"large-{i}", "note", "\u5927" * 12000) for i in range(60)),
        ))
        assert oversized.status_code == 413

    first, second, third = await snapshots.find({"project_id": str(group.id)}).sort("snapshot_version").to_list(None)

    def effects(kind, action, old, new):
        return {"kind": kind, "object_id": (old or new)["id"], "action": action, "before": old, "after": new}

    assert first["committed_changes"] == [
        effects(kind, "create", None, item)
        for kind, key in (("node", "nodes"), ("edge", "edges"), ("material", "scrapbook"))
        for item in sorted(before[key], key=lambda entity: entity["id"])
    ]
    assert (first["stage_id"], first["experiment_version_id"], first["actor_type"]) == (
        "inquiry", "fixture-v1", "student",
    )
    before_nodes = {item["id"]: item for item in before["nodes"]}
    after_nodes = {item["id"]: item for item in after["nodes"]}
    before_edges = {item["id"]: item for item in before["edges"]}
    assert after_nodes["claim.1"]["data"]["content"] == "Final"
    assert after_nodes["new"]["data"]["content"] == "Final note"
    assert second["committed_changes"] == [
        effects("node", "update", before_nodes["claim.1"], after_nodes["claim.1"]),
        effects("node", "create", None, after_nodes["new"]),
        effects("node", "delete", before_nodes["proof:1"], None),
        effects("edge", "update", before_edges["edge-update"], after["edges"][0]),
        effects("edge", "delete", before_edges["proof:1"], None),
        effects("material", "delete", before["scrapbook"][0], None),
    ]
    assert (second["stage_id"], second["experiment_version_id"], second["actor_type"]) == (
        "review", "fixture-v2", "teacher",
    )
    assert second["created_by"] == actors["teacher"].id
    assert third["committed_changes"] == []
    assert any(
        index["key"] == [("project_id", 1), ("created_at", 1)]
        for index in (await snapshots.index_information()).values()
    )
