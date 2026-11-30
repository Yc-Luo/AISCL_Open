"""Explicit web searches initiated by students in their group workspace."""

import ipaddress
import logging
import socket
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from jose import jwt
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.api.v1.auth import get_current_user
from app.core.config import settings
from app.core.permissions import can_edit_project_content, check_project_member_permission
from app.core.security import limiter
from app.repositories.project import Project
from app.repositories.research_event import ResearchEvent
from app.repositories.user import User
from app.repositories.wiki_item import WikiItem
from app.services.auth_service import verify_token
from app.services.web_search_service import MAX_WEB_QUERY_LENGTH, WebSearchConfig, web_search_service
from app.services.wiki_service import wiki_service

router = APIRouter(prefix="/projects/{project_id}/web-search", tags=["learner web search"])
logger = logging.getLogger(__name__)
_RESULT_TOKEN = "learner_web_result"
SearchState = Literal["available", "course_disabled", "platform_disabled", "provider_unavailable"]


class SearchBody(BaseModel):
    query: str = Field(min_length=2, max_length=MAX_WEB_QUERY_LENGTH)


class ResultAction(BaseModel):
    result_token: str = Field(min_length=1, max_length=65536)


class SaveResult(ResultAction):
    note: str = Field(default="", max_length=800)


async def _search_actor(request: Request, user: User = Depends(get_current_user)) -> User:
    request.state.learner_search_user_id = str(user.id)
    return user


def _rate_key(request: Request) -> str:
    return request.state.learner_search_user_id


async def _student_project(project_id: str, user: User) -> Project:
    project = await Project.get(project_id) if ObjectId.is_valid(project_id) else None
    if (
        not project or project.is_template or user.role != "student" or not project.course_id
        or project.course_id != user.class_id
        or not await check_project_member_permission(user, project)
    ):
        raise HTTPException(status_code=404, detail="Group not available for learner search")
    return project


def _external_url(value: str) -> str | None:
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


async def _record(project: Project, user: User, kind: str, payload: dict) -> ResearchEvent:
    version = project.experiment_version or {}
    return await ResearchEvent(
        project_id=str(project.id), group_id=f"project:{project.id}", user_id=str(user.id),
        actor_type="student", event_domain="rag", event_type=kind,
        stage_id=version.get("current_stage"), experiment_version_id=version.get("version_name"),
        payload=payload,
    ).insert()


def _result_claims(body: ResultAction, project: Project, user: User) -> dict:
    claims = verify_token(body.result_token, token_type=_RESULT_TOKEN)
    if not claims or claims.get("sub") != str(user.id) or claims.get("project_id") != str(project.id):
        raise HTTPException(status_code=404, detail="Search result expired or unavailable")
    return claims


async def _learner_search_state(project: Project) -> tuple[SearchState, WebSearchConfig | None]:
    if not (await web_search_service.course_policy(project)).learner_enabled:
        return "course_disabled", None
    config = await web_search_service.get_config()
    if not config.learner_enabled:
        return "platform_disabled", None
    if not config.is_configured():
        return "provider_unavailable", None
    return "available", config


@router.get("")
async def search_status(project_id: str, user: User = Depends(get_current_user)) -> dict[str, SearchState]:
    project = await _student_project(project_id, user)
    state, _ = await _learner_search_state(project)
    return {"state": state}


@router.post("")
@limiter.limit("20/minute", key_func=_rate_key)
async def search(project_id: str, body: SearchBody, request: Request, user: User = Depends(_search_actor)):
    project = await _student_project(project_id, user)
    query = " ".join(body.query.split())
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Please enter a search query")

    state, config = await _learner_search_state(project)
    if config is None:
        raise HTTPException(status_code=503 if state == "provider_unavailable" else 403, detail=state)
    try:
        raw = await web_search_service.search_for_learner(query, config)
    except Exception as exc:
        logger.warning("Learner web search provider failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Search provider is unavailable") from None

    results = []
    seen = set()
    for rank, row in enumerate(raw, start=1):
        url = _external_url(str(row.get("url") or ""))
        if not url or url in seen:
            continue
        seen.add(url)
        results.append({
            "source_id": f"web:{sha256(url.encode()).hexdigest()}",
            "title": (str(row.get("title") or "").strip() or "网页来源")[:180],
            "url": url,
            "snippet": str(row.get("content") or "")[:700],
            "rank": rank,
        })

    # The search event doubles as the stable parent ID. Raw queries and provider snippets are not logged.
    search_event = await _record(project, user, "learner_web_search", {
        "query_length": len(query), "result_count": len(results), "provider": config.provider,
    })
    expires = datetime.now(timezone.utc) + timedelta(minutes=45)
    for result in results:
        result["result_token"] = jwt.encode({
            **result, "sub": str(user.id), "project_id": str(project.id),
            "search_id": str(search_event.id), "type": _RESULT_TOKEN, "exp": expires,
        }, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return {
        "search_id": str(search_event.id), "results": results,
        "can_save": not project.is_archived and await can_edit_project_content(user, project),
    }


@router.post("/open", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("60/minute", key_func=_rate_key)
async def open_result(project_id: str, body: ResultAction, request: Request, user: User = Depends(_search_actor)):
    project = await _student_project(project_id, user)
    claims = _result_claims(body, project, user)
    await _record(project, user, "learner_web_result_open", {
        "search_id": claims["search_id"], "source_id": claims["source_id"], "result_rank": claims["rank"],
    })
    return Response(status_code=204)


@router.post("/save")
@limiter.limit("30/minute", key_func=_rate_key)
async def save_result(project_id: str, body: SaveResult, request: Request, user: User = Depends(_search_actor)):
    project = await _student_project(project_id, user)
    claims = _result_claims(body, project, user)
    if project.is_archived or not await can_edit_project_content(user, project):
        raise HTTPException(status_code=403, detail="Group knowledge is read-only")
    state, _ = await _learner_search_state(project)
    if state != "available":
        raise HTTPException(status_code=503 if state == "provider_unavailable" else 403, detail=state)

    query = {"project_id": str(project.id), "source_type": "web", "source_id": claims["source_id"]}
    existing = await WikiItem.find_one(query)
    if existing:
        return {"wiki_item_id": str(existing.id), "already_saved": True}

    note = body.note.strip()
    snippet = claims["snippet"].strip()
    content = "\n\n".join(filter(None, [
        f"学习者笔记：{note}" if note else "",
        f"检索摘要（待核验）：{snippet}" if snippet else "",
    ])) or "网页来源，待阅读与核验。"
    try:
        item = await wiki_service.create_item({
            **query, "group_id": f"project:{project.id}", "stage_id": (project.experiment_version or {}).get("current_stage"),
            "title": claims["title"], "content": content, "item_type": "evidence",
            "source_url": claims["url"], "source_event_ids": [claims["search_id"]],
            "confidence_level": "unverified",
        }, current_user_id=str(user.id), record_event=False)
    except DuplicateKeyError:
        existing = await WikiItem.find_one(query)
        if not existing:
            raise
        return {"wiki_item_id": str(existing.id), "already_saved": True}
    await _record(project, user, "learner_web_result_save", {
        "search_id": claims["search_id"], "source_id": claims["source_id"], "result_rank": claims["rank"],
        "wiki_item_id": str(item.id),
    })
    return {"wiki_item_id": str(item.id), "already_saved": False}
