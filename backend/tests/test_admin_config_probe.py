import asyncio
import json
import os
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from beanie import init_beanie
from fastapi import FastAPI, Request
from minio import Minio
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1 import admin
from app.core import llm_runtime
from app.core.config import settings
from app.core.error_handlers import setup_error_handlers
from app.repositories.system_config import SystemConfig
from app.services import admin_config_probe


ROOT = "/api/v1/admin/system-configs"
KEY = "probe-only-synthetic-credential"
LIVE_KEY = "live-synthetic-credential"
LIVE_POOL = "live-synthetic-pool"
LIVE_URL = "https://live.example.test/v1"
LIVE = {
    "llm_provider": "openai_compatible", "llm_model": "live-model",
    "llm_base_url": LIVE_URL, "llm_key": LIVE_KEY, "llm_key_pool": LIVE_POOL,
    "embedding_provider": "openai_compatible", "embedding_model": "live-embedding",
    "embedding_base_url": LIVE_URL, "embedding_key": LIVE_KEY,
    "web_search_provider": "brave", "web_search_base_url": "https://live.example.test/search",
    "web_search_key": LIVE_KEY, "web_search_enabled": "false", "web_search_learner_enabled": "false",
    "document_parse_provider": "mineru", "mineru_base_url": "https://live.example.test",
    "mineru_api_token": LIVE_KEY,
}
DIALOGUE = {
    "provider": "siliconflow", "base_url": "https://draft.example.test/v1",
    "model": "draft-chat", "api_key": KEY, "api_key_pool": "",
}
EMBEDDING = {
    "provider": "openai_compatible", "base_url": "https://draft.example.test/v1/embeddings",
    "model": "Qwen/Qwen3-Embedding-4B", "api_key": KEY, "embedding_type": "db",
    "group_id": "", "dimensions": 2,
}
WEB_SEARCH = {
    "provider": "brave", "base_url": "https://draft.example.test/search",
    "api_key": KEY, "enabled": False, "learner_enabled": False, "max_results": 3,
}
DOCUMENT_PARSE = {
    "provider": "mineru", "base_url": "https://draft.example.test",
    "api_token": KEY, "model_version": "vlm", "enable_table": True,
    "enable_formula": False, "is_ocr": True, "language": "ch",
}


@pytest.fixture
async def probe_app(monkeypatch):
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Administrator probes require test MongoDB")
    mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = mongo[f"admin_config_probe_test_{uuid4().hex}"]
    try:
        await init_beanie(database=db, document_models=[SystemConfig])
        for key, value in LIVE.items():
            await SystemConfig(key=key, value=value, updated_by="fixture-admin").insert()
        monkeypatch.setattr(settings, "LLM_CONFIG_SOURCE", "db")
        monkeypatch.setattr(settings, "RAG_VECTOR_ENABLED", False)
        monkeypatch.setattr(llm_runtime, "_key_cursor", {})
        monkeypatch.setattr(llm_runtime, "_key_cooldowns", {})
        app = FastAPI()
        setup_error_handlers(app)
        app.include_router(admin.router, prefix="/api/v1")
        async def actor(request: Request):
            return SimpleNamespace(id="fixture-admin", role=request.headers.get("x-test-role", "admin"))

        app.dependency_overrides[admin.get_current_user] = actor
        with patch.object(Minio, "bucket_exists", return_value=True):
            import_module("app.services.document_parse_service")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
            yield api, db
    finally:
        await mongo.drop_database(db.name)
        mongo.close()


async def _stored(db):
    return await db[SystemConfig.get_collection_name()].find({}).sort("key", 1).to_list(None)


def _use_transport(monkeypatch, handler):
    real_chat = admin_config_probe._CompatibleChatOpenAI

    def make_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    def make_chat(**kwargs):
        return real_chat(http_async_client=make_client(), **kwargs)

    for name in ("embedding_service", "web_search_service", "document_parse_service"):
        service_module = import_module(f"app.services.{name}")
        monkeypatch.setattr(service_module, "httpx", SimpleNamespace(
            AsyncClient=make_client, HTTPStatusError=httpx.HTTPStatusError,
        ))
    monkeypatch.setattr(admin_config_probe, "_CompatibleChatOpenAI", make_chat)


def _chat_reply(content):
    return {"id": "abc", "object": "chat.completion", "model": "fixture-model", "created": 1, "choices": [
        {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"},
    ]}


@pytest.mark.parametrize(("path", "draft", "provider_path", "credential_header", "reply"), [
    ("test-llm", DIALOGUE, "/v1/chat/completions", "authorization", _chat_reply(f"echo {KEY}")),
    ("test-embedding", EMBEDDING, "/v1/embeddings", "authorization", {"data": [{"index": 0, "embedding": [0.1, 0.2]}]}),
    ("test-web-search", WEB_SEARCH, "/search", "x-subscription-token",
     {"web": {"results": [{"title": f"echo {KEY}", "url": "https://result.example.test"}]}}),
    ("test-document-parse", DOCUMENT_PARSE, "/api/v4/extract/task/aiscl-connectivity-test", "authorization", {"code": 0}),
])
async def test_success_and_failure_leave_saved_configs_untouched(
    probe_app, monkeypatch, caplog, path, draft, provider_path, credential_header, reply,
):
    api, db = probe_app
    before = await _stored(db)
    hits = []
    fail = False

    def respond(request):
        hits.append(request)
        assert request.url.host == "draft.example.test"
        assert request.url.path == provider_path
        assert request.headers[credential_header] == (f"Bearer {KEY}" if credential_header == "authorization" else KEY)
        return httpx.Response(429 if fail else 200, json={"error": KEY} if fail else reply)

    _use_transport(monkeypatch, respond)
    denied = await api.post(f"{ROOT}/{path}", json=draft, headers={"x-test-role": "teacher"})
    assert denied.status_code == 403 and not hits
    success = await api.post(f"{ROOT}/{path}", json=draft)
    assert success.status_code == 200 and success.json()["success"], success.text
    assert KEY not in success.text
    if path == "test-llm":
        assert json.loads(hits[0].content)["model"] == draft["model"]
    if path == "test-embedding":
        assert success.json()["vector_dimensions"] == 2
        assert json.loads(hits[0].content)["dimensions"] == 2
    if path == "test-web-search":
        assert success.json()["result_count"] == 1
        assert success.json()["config"]["enabled"] is False
    if path == "test-document-parse":
        assert hits[0].method == "GET" and hits[0].content == b""

    fail = True
    failure = await api.post(f"{ROOT}/{path}", json=draft)
    assert failure.status_code == 200 and not failure.json()["success"]
    assert "429" in failure.json()["error"]
    assert KEY not in failure.text and KEY not in caplog.text
    assert len(hits) == 2
    assert await _stored(db) == before
    assert not llm_runtime._key_cursor and not llm_runtime._key_cooldowns


@pytest.mark.parametrize(("path", "draft", "secret_field", "saved_endpoint"), [
    ("test-llm", DIALOGUE, "api_key", LIVE_URL),
    ("test-embedding", EMBEDDING, "api_key", LIVE_URL + "/embeddings"),
    ("test-web-search", WEB_SEARCH, "api_key", LIVE["web_search_base_url"]),
    ("test-document-parse", DOCUMENT_PARSE, "api_token", LIVE["mineru_base_url"] + "/api/v4"),
])
async def test_only_the_same_connection_can_reuse_a_masked_secret(
    probe_app, monkeypatch, path, draft, secret_field, saved_endpoint,
):
    api, db = probe_app
    before = await _stored(db)
    hits = []

    def respond(request):
        hits.append(request)
        assert request.url.host == "live.example.test"
        value = request.headers.get("authorization") or request.headers.get("x-subscription-token")
        assert value in {LIVE_KEY, f"Bearer {LIVE_KEY}"}
        return httpx.Response(429, json={"error": LIVE_KEY})

    _use_transport(monkeypatch, respond)
    masked = {**draft, secret_field: "********"}
    rejected = await api.post(f"{ROOT}/{path}", json=masked)
    assert not rejected.json()["success"] and "地址" in rejected.json()["error"]
    assert not hits
    allowed = await api.post(f"{ROOT}/{path}", json={**masked, "base_url": saved_endpoint})
    assert "429" in allowed.json()["error"] and LIVE_KEY not in allowed.text
    assert len(hits) == 1
    assert await _stored(db) == before


async def test_pending_probe_does_not_change_the_active_connection_or_log_bad_requests(probe_app, monkeypatch, caplog):
    api, db = probe_app
    started, release = asyncio.Event(), asyncio.Event()

    async def respond(request):
        if request.url.host == "draft.example.test":
            started.set()
            await release.wait()
        else:
            assert request.url.host == "live.example.test"
            assert request.headers["authorization"] == f"Bearer {LIVE_POOL}"
            assert json.loads(request.content)["model"] == "live-model"
        return httpx.Response(200, json=_chat_reply("AISCL_OK"))

    _use_transport(monkeypatch, respond)
    before = await _stored(db)
    async with asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(api.post(f"{ROOT}/test-llm", json=DIALOGUE))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            active = await api.post(f"{ROOT}/test-llm")
            assert active.json()["success"] and active.json()["config"]["model"] == "live-model"
            assert await _stored(db) == before
        finally:
            release.set()
    assert pending.result().json()["success"]

    invalid = await api.post(f"{ROOT}/test-embedding", json={**EMBEDDING, "dimensions": KEY})
    assert invalid.status_code == 422
    assert KEY not in invalid.text and KEY not in caplog.text
    assert await _stored(db) == before

    saved = await api.put(f"{ROOT}/llm_model", json={"value": "manually-saved-model"})
    assert saved.status_code == 200 and saved.json()["value"] == "manually-saved-model"
