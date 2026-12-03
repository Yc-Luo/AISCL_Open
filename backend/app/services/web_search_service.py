"""Optional provider adapters for RAG fallback and learner-initiated search.

This service is intentionally server-side and opt-in. It is not a Codex MCP
bridge. The deployed AISCL app calls only the search provider configured by an
administrator.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bson import ObjectId

from app.core.config import settings
from app.core.schemas.course import CourseWebSearchPolicy
from app.core.schemas.research_events import WebFallbackStatus
from app.repositories.course import Course
from app.repositories.project import Project
from app.repositories.system_config import SystemConfig


MASKED_SECRET_VALUE = "********"
logger = logging.getLogger(__name__)
MAX_WEB_QUERY_LENGTH = 240
SEARCH_KEY_PROVIDERS = {"tavily", "brave", "bing", "serpapi"}
PLATFORM_OPERATION_TERMS = {
    "aiscl",
    "平台",
    "系统",
    "按钮",
    "页面",
    "页签",
    "上传",
    "提交",
    "登录",
    "资源库",
    "wiki",
    "知识沉淀",
    "协作文档",
    "论证空间",
    "教师支持",
    "怎么用",
    "如何使用",
}

@dataclass
class WebFallbackResult:
    status: WebFallbackStatus
    results: List[Dict[str, Any]] = field(default_factory=list)
    query_length: int | None = None


def public_search_result_url(value: str) -> str | None:
    """Normalize a provider link for citation or display; do not fetch it."""
    if not value or len(value) > 1800 or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".")
        if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None or "%" in host:
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if "." not in host or host.endswith((".localhost", ".local", ".internal")):
                return None
            # Browsers accept noncanonical IPv4 spellings that ipaddress rejects.
            try:
                socket.inet_aton(host)
            except OSError:
                pass
            else:
                return None
        port = parsed.port
        netloc = f"[{host}]" if ":" in host else host
        if port and not ((parsed.scheme == "https" and port == 443) or (parsed.scheme == "http" and port == 80)):
            netloc = f"{netloc}:{port}"
        return urlunsplit((parsed.scheme, netloc, parsed.path or "/", parsed.query, ""))
    except ValueError:
        return None


@dataclass
class WebSearchConfig:
    enabled: bool
    provider: str
    api_key: str
    base_url: str
    max_results: int
    learner_enabled: bool = False

    def is_configured(self) -> bool:
        if self.provider == "searxng":
            return bool(self.base_url)
        return self.provider in SEARCH_KEY_PROVIDERS and bool(self.api_key)


def _as_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _as_int(value: Optional[str], default: int) -> int:
    try:
        parsed = int(str(value).strip())
    except Exception:  # noqa: BLE001
        return default
    return max(1, min(parsed, 10))


def _clean_text(value: Any, max_chars: int = 600) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."


class WebSearchService:
    """Provider adapters for optional search grounding."""

    async def get_config(self) -> WebSearchConfig:
        keys = [
            "web_search_enabled",
            "web_search_learner_enabled",
            "web_search_provider",
            "web_search_key",
            "web_search_base_url",
            "web_search_max_results",
        ]
        rows = await SystemConfig.find({"key": {"$in": keys}}).to_list()
        db_values = {row.key: row.value.strip() for row in rows if isinstance(row.value, str)}

        api_key = db_values.get("web_search_key") or settings.WEB_SEARCH_API_KEY
        if api_key == MASKED_SECRET_VALUE:
            api_key = settings.WEB_SEARCH_API_KEY

        return WebSearchConfig(
            enabled=_as_bool(db_values.get("web_search_enabled"), settings.WEB_SEARCH_ENABLED),
            provider=(db_values.get("web_search_provider") or settings.WEB_SEARCH_PROVIDER or "searxng").strip().lower(),
            api_key=api_key or "",
            base_url=(db_values.get("web_search_base_url") or settings.WEB_SEARCH_BASE_URL or "").strip(),
            max_results=_as_int(db_values.get("web_search_max_results"), settings.WEB_SEARCH_MAX_RESULTS),
            learner_enabled=_as_bool(db_values.get("web_search_learner_enabled"), settings.WEB_SEARCH_LEARNER_ENABLED),
        )

    @staticmethod
    def should_search(query: str) -> bool:
        """Avoid web search for platform-operation questions and very short prompts."""
        normalized = re.sub(r"\s+", "", (query or "").lower())
        if len(normalized) < 8:
            return False
        return not any(term.lower() in normalized for term in PLATFORM_OPERATION_TERMS)

    @staticmethod
    async def course_policy(project: Project | None) -> CourseWebSearchPolicy:
        if not project or project.is_template or not project.course_id or not ObjectId.is_valid(project.course_id):
            return CourseWebSearchPolicy()
        course = await Course.get(project.course_id)
        return course.web_search_policy if course else CourseWebSearchPolicy()

    async def platform_readiness(self) -> CourseWebSearchPolicy:
        config = await self.get_config()
        configured = config.is_configured()
        return CourseWebSearchPolicy(
            learner_enabled=configured and config.learner_enabled,
            ai_fallback_enabled=configured and config.enabled,
        )

    async def search_for_project_fallback(self, project_id: str, query: str, *, max_results: int) -> WebFallbackResult:
        normalized = " ".join(query.split())
        if len(normalized) > MAX_WEB_QUERY_LENGTH or not self.should_search(normalized):
            return WebFallbackResult("query_ineligible")
        try:
            project = await Project.get(project_id) if ObjectId.is_valid(project_id) else None
            if not (await self.course_policy(project)).ai_fallback_enabled:
                return WebFallbackResult("course_disabled")
            config = await self.get_config()
        except Exception as exc:
            logger.warning("Web fallback configuration unavailable: %s", type(exc).__name__)
            return WebFallbackResult("provider_unavailable")
        if not config.enabled:
            return WebFallbackResult("platform_disabled")
        if not config.is_configured():
            return WebFallbackResult("provider_unavailable")

        query_length = len(normalized)
        try:
            raw = await self._search_provider(normalized, config, max_results)
        except Exception as exc:
            logger.warning("Web search fallback failed: %s", type(exc).__name__)
            return WebFallbackResult("failed", query_length=query_length)

        usable = {}
        for item in raw:
            url = public_search_result_url(str(item.get("url") or ""))
            if url and str(item.get("content") or "").strip():
                usable.setdefault(url, {**item, "id": url, "url": url})
        return WebFallbackResult("succeeded" if usable else "no_results", list(usable.values()), query_length)

    async def search(self, query: str, *, max_results: Optional[int] = None) -> List[Dict[str, Any]]:
        config = await self.get_config()
        if not config.enabled or not config.is_configured() or not self.should_search(query):
            return []
        return await self._search_provider(query, config, max_results)

    async def search_for_learner(self, query: str, config: WebSearchConfig) -> List[Dict[str, Any]]:
        return await self._search_provider(query, config)

    async def _search_provider(self, query, config, max_results=None) -> List[Dict[str, Any]]:
        limit = min(max_results or config.max_results, config.max_results, 5)
        provider = config.provider
        if provider == "tavily":
            return await self._search_tavily(query, config, limit)
        if provider == "brave":
            return await self._search_brave(query, config, limit)
        if provider == "bing":
            return await self._search_bing(query, config, limit)
        if provider == "serpapi":
            return await self._search_serpapi(query, config, limit)
        return await self._search_searxng(query, config, limit)

    async def test_search(self, config: WebSearchConfig) -> Dict[str, Any]:
        if not config.is_configured():
            return {
                "success": False,
                "service": "web_search",
                "error": "检索服务未配置完整，请检查服务商、地址和密钥。",
                "config": self.safe_summary(config),
            }
        results = await self._search_provider("AISCL web search connectivity test", config, 2)
        if not results:
            return {
                "success": False,
                "service": "web_search",
                "error": "未返回搜索结果。请检查 Provider、Base URL、API Key 或服务网络。",
                "config": self.safe_summary(config),
            }
        return {
            "success": True,
            "service": "web_search",
            "result_count": len(results),
            "config": self.safe_summary(config),
        }

    @staticmethod
    def safe_summary(config: WebSearchConfig) -> Dict[str, Any]:
        return {
            "provider": config.provider,
            "base_url": config.base_url,
            "model": None,
            "has_key": bool(config.api_key),
            "max_results": config.max_results,
            "enabled": config.enabled,
            "learner_enabled": config.learner_enabled,
        }

    @staticmethod
    def _normalize_results(raw_results: List[Dict[str, Any]], *, provider: str, limit: int) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for index, item in enumerate(raw_results[:limit]):
            title = _clean_text(item.get("title") or item.get("name") or item.get("url"), 180)
            url = str(item.get("url") or item.get("link") or "").strip()
            snippet = _clean_text(
                item.get("content") or item.get("snippet") or item.get("description") or item.get("body"),
                700,
            )
            if not title and not snippet:
                continue
            results.append({
                "id": url or f"{provider}:{index}",
                "type": "web",
                "title": title or "网页搜索结果",
                "source_type": "web_search",
                "content": snippet,
                "url": url,
                "score": float(item.get("score") or item.get("rank") or max(0.1, 1 - index * 0.08)),
                "provider": provider,
                "citation_source": provider,
            })
        return results

    async def _search_searxng(self, query: str, config: WebSearchConfig, limit: int) -> List[Dict[str, Any]]:
        if not config.base_url:
            return []
        url = urljoin(config.base_url.rstrip("/") + "/", "search")
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                url,
                params={"q": query, "format": "json", "language": "zh-CN", "categories": "general"},
            )
            response.raise_for_status()
            data = response.json()
        return self._normalize_results(data.get("results") or [], provider="searxng", limit=limit)

    async def _search_tavily(self, query: str, config: WebSearchConfig, limit: int) -> List[Dict[str, Any]]:
        if not config.api_key:
            return []
        url = config.base_url or "https://api.tavily.com/search"
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                url,
                json={
                    "api_key": config.api_key,
                    "query": query,
                    "max_results": limit,
                    "search_depth": "basic",
                    "include_answer": False,
                },
            )
            response.raise_for_status()
            data = response.json()
        return self._normalize_results(data.get("results") or [], provider="tavily", limit=limit)

    async def _search_brave(self, query: str, config: WebSearchConfig, limit: int) -> List[Dict[str, Any]]:
        if not config.api_key:
            return []
        url = config.base_url or "https://api.search.brave.com/res/v1/web/search"
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                url,
                headers={"X-Subscription-Token": config.api_key, "Accept": "application/json"},
                params={"q": query, "count": limit},
            )
            response.raise_for_status()
            data = response.json()
        return self._normalize_results((data.get("web") or {}).get("results") or [], provider="brave", limit=limit)

    async def _search_bing(self, query: str, config: WebSearchConfig, limit: int) -> List[Dict[str, Any]]:
        if not config.api_key:
            return []
        url = config.base_url or "https://api.bing.microsoft.com/v7.0/search"
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                url,
                headers={"Ocp-Apim-Subscription-Key": config.api_key},
                params={"q": query, "count": limit, "mkt": "zh-CN"},
            )
            response.raise_for_status()
            data = response.json()
        return self._normalize_results((data.get("webPages") or {}).get("value") or [], provider="bing", limit=limit)

    async def _search_serpapi(self, query: str, config: WebSearchConfig, limit: int) -> List[Dict[str, Any]]:
        if not config.api_key:
            return []
        url = config.base_url or "https://serpapi.com/search.json"
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                url,
                params={"engine": "google", "q": query, "api_key": config.api_key, "num": limit, "hl": "zh-cn"},
            )
            response.raise_for_status()
            data = response.json()
        return self._normalize_results(data.get("organic_results") or [], provider="serpapi", limit=limit)


web_search_service = WebSearchService()
