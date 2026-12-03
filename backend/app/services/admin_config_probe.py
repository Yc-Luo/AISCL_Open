"""Read-only connectivity checks for administrator-owned draft settings."""

import asyncio
from collections.abc import Awaitable
from dataclasses import replace
from time import perf_counter
from urllib.parse import urlsplit

import httpx
from langchain_community.llms import Ollama
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.core.config import settings
from app.core.llm_config import _CompatibleChatOpenAI, _normalize_provider
from app.core.llm_runtime import _split_keys
from app.core.schemas.admin import (
    DialogueProbeDraft,
    DocumentParseProbeDraft,
    EmbeddingProbeDraft,
    LLMModelTestRequest,
    WebSearchProbeDraft,
)
from app.repositories.system_config import SystemConfig
from app.services.embedding_service import embedding_service
from app.services.web_search_service import WebSearchConfig, web_search_service

_MASK = "********"
_CHAT_PROVIDERS = {"openai", "openai_compatible", "deepseek", "deepseek-chat", "ollama"}


class ProbeInputError(ValueError):
    """Safe configuration error that can be displayed without provider output."""


def _endpoint(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value:
        return ""
    try:
        url = urlsplit(value)
        if (
            url.scheme in {"http", "https"} and url.hostname
            and not (url.username is not None or url.password or url.query or url.fragment)
            and not any(char.isspace() for char in value)
        ):
            return value
    except ValueError:
        pass
    raise ProbeInputError("Base URL 必须是有效的 HTTP(S) 地址，不能包含账号、查询参数或片段。")


def _secret(
    draft: SecretStr, saved: str, draft_target: tuple[str, str], saved_target: tuple[str, str],
) -> str:
    value = draft.get_secret_value().strip()
    if value != _MASK:
        return value
    if draft_target != saved_target or not saved or saved == _MASK:
        raise ProbeInputError("服务商或地址已改变，或没有可复用的密钥。请为当前连接填写密钥。")
    return saved


async def run_probe(service: str, operation: Awaitable[dict]) -> dict:
    started = perf_counter()
    try:
        result = await operation
    except ProbeInputError as exc:
        result = {"success": False, "error": str(exc)}
    except (TimeoutError, httpx.TimeoutException):
        result = {"success": False, "error": "连接超时，请检查服务地址和网络。"}
    except Exception as exc:
        # Provider errors may contain request URLs, headers or echoed credentials.
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, "status_code", None)
        hints = {
            400: "请检查请求格式、模型 ID 和参数。",
            401: "请检查密钥是否有效。",
            403: "请检查密钥权限和账户状态。",
            404: "请检查 Base URL 和模型 ID。",
            429: "请检查供应商限流或账户配额。",
        }
        result = {
            "success": False,
            "error": f"服务返回 HTTP {code}。{hints.get(code, '请检查连接设置和供应商状态。')}"
            if type(code) is int and 400 <= code <= 599
            else "无法完成连接测试，请检查服务地址、凭据和网络。",
        }
    return {"service": service, **result, "latency_ms": round((perf_counter() - started) * 1000)}


def _chat_defaults(provider: str) -> tuple[str, str, str, str]:
    if provider == "ollama":
        return settings.OLLAMA_BASE_URL, settings.OLLAMA_MODEL, "", ""
    if provider in {"deepseek", "deepseek-chat"}:
        return (
            settings.DEEPSEEK_BASE_URL or "https://api.deepseek.com",
            settings.DEEPSEEK_MODEL, settings.DEEPSEEK_API_KEY, settings.DEEPSEEK_API_KEYS,
        )
    return settings.OPENAI_BASE_URL or "https://api.openai.com/v1", settings.OPENAI_MODEL, settings.OPENAI_API_KEY, settings.OPENAI_API_KEYS


def _chat_endpoint(provider: str, base_url: str) -> str:
    base_url = base_url.strip()
    if not base_url and provider == "openai_compatible":
        raise ProbeInputError("请填写兼容 Chat Completions 服务的 Base URL。")
    return _endpoint(base_url or _chat_defaults(provider)[0])


async def _chat_call(provider: str, base_url: str, model: str, key: str) -> dict:
    if provider not in _CHAT_PROVIDERS:
        raise ProbeInputError("不支持当前对话模型服务商。")
    if not model.strip():
        raise ProbeInputError("请填写模型 ID。")
    timeout = min(settings.LLM_REQUEST_TIMEOUT_SECONDS, 30)
    if provider == "ollama":
        llm = Ollama(model=model, base_url=base_url, temperature=0, timeout=timeout)
    else:
        if not key or key == _MASK:
            raise ProbeInputError("此连接需要有效的 API Key。")
        client_class = ChatOpenAI if provider == "openai" else _CompatibleChatOpenAI
        llm = client_class(
            model=model, temperature=0, openai_api_key=key, openai_api_base=base_url,
            max_tokens=min(settings.LLM_MAX_OUTPUT_TOKENS, 256), timeout=timeout, max_retries=0,
        )
    # This probe does not advance production key rotation or mark a key as unhealthy.
    async with asyncio.timeout(timeout):
        reply = await llm.ainvoke("请只回复：AISCL_OK")
    content = getattr(reply, "content", reply)
    if not content or (isinstance(content, str) and not content.strip()):
        raise ProbeInputError("模型未返回可显示的内容。请检查模型配置。")
    return {
        "success": True,
        "response_preview": "AISCL_OK" if isinstance(content, str) and content.strip() == "AISCL_OK" else "已收到模型回复",
        "config": {"provider": provider, "base_url": base_url, "model": model, "has_key": bool(key)},
    }


async def probe_dialogue(draft: DialogueProbeDraft | None) -> dict:
    stored = {}
    if draft is not None or settings.LLM_CONFIG_SOURCE.lower() == "db":
        keys = ("llm_provider", "llm_base_url", "llm_model", "llm_key", "llm_key_pool")
        rows = await SystemConfig.find({"key": {"$in": keys}}).to_list()
        stored = {row.key: row.value.strip() for row in rows if isinstance(row.value, str)}
    provider = _normalize_provider(stored.get("llm_provider") or settings.LLM_PROVIDER)
    if draft is None and not stored.get("llm_provider"):
        provider = {
            "gpt-4o": "openai", "gpt-3.5-turbo": "openai",
            "deepseek-chat": "deepseek", "deepseek-reasoner": "deepseek", "ollama": "ollama",
        }.get(stored.get("llm_model"), provider)
    default_url, default_model, default_key, default_pool = _chat_defaults(provider)
    base_url = stored.get("llm_base_url") or default_url
    model = stored.get("llm_model") or default_model
    key = stored.get("llm_key") or default_key
    pool = stored.get("llm_key_pool") or default_pool
    if draft:
        new_provider = _normalize_provider(draft.provider)
        new_base_url = _chat_endpoint(new_provider, draft.base_url)
        if new_provider != "ollama":
            current_target = (provider, base_url.strip().rstrip("/"))
            target = (new_provider, new_base_url)
            key = _secret(draft.api_key, key, target, current_target)
            pool = _secret(draft.api_key_pool, pool, target, current_target)
        provider, base_url, model = new_provider, new_base_url, draft.model.strip()
    candidates = _split_keys(pool)
    probe_key = (candidates[0] if candidates else key) if provider != "ollama" else ""
    return await _chat_call(provider, _endpoint(base_url), model, probe_key)


async def probe_pool_entry(candidate: LLMModelTestRequest) -> dict:
    provider = _normalize_provider(candidate.provider)
    return await _chat_call(
        provider,
        _chat_endpoint(provider, candidate.base_url or ""),
        candidate.id.strip(),
        candidate.api_key.get_secret_value().strip() if candidate.api_key else "",
    )


async def probe_embedding(draft: EmbeddingProbeDraft | None) -> dict:
    config = await embedding_service._resolve_config()
    if draft:
        provider = draft.provider.strip().lower().replace("-", "_")
        base_url = _endpoint(draft.base_url)
        if not base_url or not draft.model.strip():
            raise ProbeInputError("请填写向量模型 ID 和 Base URL。")
        endpoint = embedding_service._resolve_embedding_endpoint
        config = replace(
            config, provider=provider, base_url=base_url, model=draft.model.strip(),
            api_key=_secret(
                draft.api_key, config.api_key, (provider, endpoint(base_url)),
                (config.provider.replace("-", "_"), endpoint(config.base_url)),
            ),
            embedding_type=draft.embedding_type, group_id=draft.group_id.strip(), dimensions=draft.dimensions,
        )
    else:
        _endpoint(config.base_url)
    vectors = await embedding_service.embed_with_config(
        ["AISCL embedding connectivity test"], config=config, purpose="query",
    )
    if not vectors:
        raise ProbeInputError("未返回向量。请检查服务商、API Key、模型 ID 和维度设置。")
    return {
        "success": True, "vector_dimensions": len(vectors[0]),
        "config": {
            "provider": config.provider, "base_url": config.base_url, "model": config.model,
            "has_key": bool(config.api_key), "configured_dimensions": config.dimensions, "enabled": settings.RAG_VECTOR_ENABLED,
        },
    }


async def probe_web_search(draft: WebSearchProbeDraft | None) -> dict:
    config = await web_search_service.get_config()
    if draft:
        provider, base_url = draft.provider.strip().lower(), _endpoint(draft.base_url)
        key = "" if provider == "searxng" else _secret(
            draft.api_key, config.api_key, (provider, base_url), (config.provider, config.base_url.rstrip("/")),
        )
        config = WebSearchConfig(
            draft.enabled, provider, key, base_url, draft.max_results, learner_enabled=draft.learner_enabled,
        )
    else:
        _endpoint(config.base_url)
    return await web_search_service.test_search(config)


async def probe_document_parse(draft: DocumentParseProbeDraft | None) -> dict:
    from app.services.document_parse_service import document_parse_service

    config = await document_parse_service.get_mineru_config()
    if draft:
        if draft.provider.strip().lower() != "mineru":
            raise ProbeInputError("未选择 MinerU，无需测试外部解析。")
        base_url = _endpoint(draft.base_url or settings.MINERU_BASE_URL)
        api_path = document_parse_service._api_base_url
        token = _secret(
            draft.api_token, config.api_token, ("mineru", api_path(base_url)), ("mineru", api_path(config.base_url)),
        )
        config = replace(
            config, enabled=bool(token), api_token=token, base_url=base_url,
            model_version=draft.model_version, enable_table=draft.enable_table,
            enable_formula=draft.enable_formula, is_ocr=draft.is_ocr, language=draft.language,
        )
    else:
        _endpoint(config.base_url)
    return await document_parse_service.test_mineru_config(config)
