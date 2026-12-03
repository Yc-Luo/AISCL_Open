"""RAG (Retrieval-Augmented Generation) service.

The deployable version keeps retrieval lightweight. Local embedding models are
disabled because they pull large ML/CUDA wheels during Docker build, which is
too costly for the teaching-experiment server.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.schemas.research_events import WEB_FALLBACK_ATTEMPTED
from app.repositories.chat_log import ChatLog
from app.repositories.document import Document
from app.repositories.project import Project
from app.repositories.resource import Resource
from app.services.embedding_service import embedding_service
from app.services.research_event_service import research_event_service
from app.services.vector_store_service import vector_store_service
from app.services.web_search_service import WebFallbackResult, web_search_service
from app.services.wiki_service import wiki_service

logger = logging.getLogger(__name__)


class RAGService:
    """Service for RAG retrieval and generation."""

    VECTOR_WEIGHT = 0.45
    SLIDING_WINDOW_WEIGHT = 0.5
    REALTIME_WEIGHT = 0.5
    WIKI_MAX_RESULTS = 3
    VECTOR_MAX_RESULTS = 4
    # Use high-similarity cosine hits as a relevance signal, not proof of source quality.
    STRONG_VECTOR_MATCH = 0.75

    @staticmethod
    async def process_resource(
        resource_id: str,
        content: str,
        chunk_size: Optional[int] = None,
        overlap: Optional[int] = None,
    ) -> bool:
        """Index an uploaded resource into the external vector store."""
        resource = await Resource.get(resource_id)
        if not resource:
            return False
        return await RAGService.index_resource(
            resource, content, chunk_size=chunk_size, overlap=overlap
        )

    @staticmethod
    async def index_resource(
        resource: Resource,
        content: str,
        *,
        chunk_size: Optional[int] = None,
        overlap: Optional[int] = None,
    ) -> bool:
        """Index extracted text and persist the ingestion status on its resource."""
        index_project_id = resource.project_id
        if resource.scope == "course" and resource.course_id:
            index_project_id = RAGService.course_resource_namespace(resource.course_id)
        if not index_project_id:
            await resource.set_rag_status("failed", "Resource has no vector namespace")
            return False

        return await RAGService.index_text(
            project_id=index_project_id,
            source_type="resource",
            source_id=str(resource.id),
            title=resource.filename,
            content=content,
            metadata={
                "resource_id": str(resource.id),
                "filename": resource.filename,
                "mime_type": resource.mime_type,
                "uploaded_by": resource.uploaded_by,
                "scope": resource.scope,
                "course_id": resource.course_id,
                "resource_project_id": resource.project_id,
            },
            chunk_size=chunk_size,
            overlap=overlap,
            resource=resource,
        )

    @staticmethod
    def course_resource_namespace(course_id: str) -> str:
        """Return the vector namespace used by course-scoped resources."""
        return f"course:{course_id}"

    @staticmethod
    async def index_wiki_item(wiki_item: Any) -> bool:
        """Index one Wiki item for semantic retrieval."""
        if wiki_item.item_type == "stage_summary" and wiki_item.source_type == "system":
            return False
        return await RAGService.index_text(
            project_id=wiki_item.project_id,
            group_id=wiki_item.group_id,
            stage_id=wiki_item.stage_id,
            source_type="wiki",
            source_id=str(wiki_item.id),
            title=wiki_item.title,
            content=f"{wiki_item.title}\n\n{wiki_item.summary or ''}\n\n{wiki_item.content}",
            metadata={
                "wiki_item_id": str(wiki_item.id),
                "item_type": wiki_item.item_type,
                "source_type_detail": wiki_item.source_type,
                "visibility": wiki_item.visibility,
                "confidence_level": wiki_item.confidence_level,
            },
        )

    @staticmethod
    async def index_text(
        *,
        project_id: str,
        source_type: str,
        source_id: str,
        title: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        group_id: Optional[str] = None,
        stage_id: Optional[str] = None,
        chunk_size: Optional[int] = None,
        overlap: Optional[int] = None,
        resource: Optional[Resource] = None,
    ) -> bool:
        """Chunk, embed, and index text into Qdrant."""
        chunks = RAGService._chunk_text(
            content,
            chunk_size=chunk_size or settings.RAG_CHUNK_SIZE,
            overlap=overlap if overlap is not None else settings.RAG_CHUNK_OVERLAP,
        )
        if not chunks:
            if resource is not None:
                await resource.set_rag_status("no_text")
            return False

        if not vector_store_service.is_enabled() or not await embedding_service.is_enabled():
            if resource is not None:
                await resource.set_rag_status("disabled", "Vector search is not configured")
            return False

        if resource is not None:
            await resource.set_rag_status("embedding")
        try:
            vectors = await embedding_service.embed_texts(chunks)
        except Exception as exc:
            logger.warning("Embedding failed for %s %s: %s", source_type, source_id, exc)
            if resource is not None:
                await resource.set_rag_status("failed", "Embedding failed")
            return False
        if len(vectors) != len(chunks) or any(not vector for vector in vectors):
            logger.warning(
                "Expected %d nonempty vectors for %s %s; received %d",
                len(chunks), source_type, source_id, len(vectors),
            )
            if resource is not None:
                await resource.set_rag_status("failed", "Embedding did not return one vector per chunk")
            return False

        points = []
        for chunk_index, (chunk, vector) in enumerate(zip(chunks, vectors)):
            points.append({
                "id": vector_store_service.point_id(source_type, source_id, chunk_index),
                "vector": vector,
                "payload": {
                    "project_id": project_id,
                    "group_id": group_id,
                    "stage_id": stage_id,
                    "source_type": source_type,
                    "source_id": source_id,
                    "title": title,
                    "content": chunk,
                    "chunk_index": chunk_index,
                    "visibility": "project" if not group_id else "group",
                    **(metadata or {}),
                },
            })

        if resource is not None:
            await resource.set_rag_status("indexing")
        indexed = await vector_store_service.upsert_points(points)
        if resource is not None:
            if indexed:
                await resource.set_rag_status("indexed")
            else:
                await resource.set_rag_status("failed", "Vector indexing failed")
        return indexed

    @staticmethod
    def _chunk_text(text: str, *, chunk_size: int, overlap: int) -> List[str]:
        """Split text into overlapping chunks."""
        cleaned = re.sub(r"\s+", " ", (text or "").strip())
        if not cleaned:
            return []
        if len(cleaned) <= chunk_size:
            return [cleaned]

        chunks = []
        start = 0
        safe_overlap = max(0, min(overlap, chunk_size // 2))
        while start < len(cleaned):
            end = min(len(cleaned), start + chunk_size)
            chunks.append(cleaned[start:end])
            if end >= len(cleaned):
                break
            start = max(end - safe_overlap, start + 1)
        return chunks

    @staticmethod
    async def retrieve_context(
        project_id: str,
        query: str,
        max_results: int = 5,
        *,
        group_id: Optional[str] = None,
        stage_id: Optional[str] = None,
        user_id: Optional[str] = None,
        actor_type: str = "system",
        room_id: Optional[str] = None,
        experiment_version_id: Optional[str] = None,
        source_types: Optional[List[str]] = None,
        wiki_item_types: Optional[List[str]] = None,
        record_event: bool = True,
        web_query: Optional[str] = None,
        current_chat_message_id: Optional[str] = None,
    ) -> dict:
        """Retrieve context using Wiki-first lightweight retrieval."""
        if max_results <= 0:
            return {"content": "", "citations": []}

        retrieval_query = web_query or query
        wiki_limit = min(RAGService.WIKI_MAX_RESULTS, max_results)
        remaining_limit = max(0, max_results - wiki_limit)
        sliding_limit = max(1, int(remaining_limit * RAGService.SLIDING_WINDOW_WEIGHT)) if remaining_limit else 0
        realtime_limit = max(0, remaining_limit - sliding_limit)

        try:
            vector_results = await RAGService._vector_retrieve(
                project_id,
                retrieval_query,
                min(RAGService.VECTOR_MAX_RESULTS, max_results),
                group_id=group_id,
                stage_id=stage_id,
                source_types=source_types,
                wiki_item_types=wiki_item_types,
            )
        except Exception as exc:
            logger.warning("Vector retrieval unavailable: %s", type(exc).__name__)
            vector_results = []
        wiki_results = await RAGService._wiki_retrieve(
            project_id,
            retrieval_query,
            wiki_limit,
            group_id=group_id,
            stage_id=stage_id,
            item_types=wiki_item_types,
        )
        sliding_results = await RAGService._sliding_window_retrieve(
            project_id,
            retrieval_query,
            sliding_limit,
        )
        realtime_results = await RAGService._realtime_retrieve(
            project_id,
            retrieval_query,
            realtime_limit,
            exclude_message_id=current_chat_message_id,
        )

        all_results = vector_results + wiki_results + sliding_results + realtime_results

        unique_results = []
        seen_ids = set()

        for res in all_results:
            key = f"{res['type']}:{res['id']}:{res.get('chunk_index', '')}"
            if key not in seen_ids:
                unique_results.append(res)
                seen_ids.add(key)

        web_fallback = WebFallbackResult("not_requested")
        background = []
        citation_results = unique_results[:max_results]
        if web_query:
            local_evidence, candidate_background = [], []
            for result in unique_results:
                if RAGService._supports_current_query(result, retrieval_query):
                    local_evidence.append(result)
                else:
                    candidate_background.append(result)

            if local_evidence:
                web_fallback = WebFallbackResult("local_evidence")
            elif source_types and not set(source_types).issubset({"wiki", "resource"}):
                web_fallback = WebFallbackResult("role_restricted")
            else:
                web_fallback = await web_search_service.search_for_project_fallback(
                    project_id, web_query, max_results=max_results,
                )
            citation_results = (local_evidence or web_fallback.results)[:max_results]
            background = candidate_background[:max_results - len(citation_results)]

        if record_event:
            await RAGService._record_retrieval_event(
                project_id=project_id,
                query=query,
                results=citation_results,
                group_id=group_id,
                stage_id=stage_id,
                user_id=user_id,
                actor_type=actor_type,
                room_id=room_id,
                experiment_version_id=experiment_version_id,
                source_types=source_types,
                wiki_item_types=wiki_item_types,
                web_fallback=web_fallback,
                background_count=len(background),
            )

        return {
            "content": "\n\n".join(
                [RAGService._format_context_block(r) for r in citation_results]
                + [f"[协作背景，勿作本轮证据] {RAGService._format_context_block(r)}" for r in background]
            ),
            "web_fallback_status": web_fallback.status,
            "citations": [
                {
                    "resource_id": r["id"],
                    "resource_type": r["type"],
                    "score": r.get("score", 0),
                    "title": r.get("title"),
                    "source_type": r.get("source_type"),
                    "scope": r.get("scope"),
                    "course_id": r.get("course_id"),
                    "url": r.get("url"),
                    "provider": r.get("provider"),
                }
                for r in citation_results
            ],
        }

    @staticmethod
    def _supports_current_query(result: dict, query: str) -> bool:
        if (
            not (result.get("content") or "").strip()
            or result.get("source_type") in {"teacher_brief", "chat", "ai", "system"}
            or result.get("item_type") in {"task_brief", "stage_summary"}
        ):
            return False
        source_kind = result.get("type")
        if result.get("citation_source") == "qdrant" and source_kind in {"resource", "wiki"}:
            score = result.get("score")
            return (
                type(score) in (int, float) and score >= RAGService.STRONG_VECTOR_MATCH
            ) or wiki_service.matches_query(f"{result.get('title') or ''} {result['content']}", query)
        if source_kind == "wiki":
            return result.get("matched") is True and wiki_service.matches_query(
                f"{result.get('title') or ''} {result['content']}", query,
            )
        return source_kind == "document"

    @staticmethod
    def retrieval_summary(context: dict | None) -> str:
        context = context or {}
        messages = {
            "succeeded": "项目内未找到可用依据，已补充网页来源，引用前仍需核验。",
            "no_results": "已尝试补充网页资料，但未找到可用来源。",
            "failed": "网页检索暂未成功，本轮不会把未核实的网页当作依据。",
            "provider_unavailable": "网页检索服务暂不可用。",
        }
        return messages.get(context.get("web_fallback_status")) or (
            "已找到可引用的项目资料或知识卡片。" if context.get("citations") else "项目内未找到可用引用来源。"
        )

    @staticmethod
    def _format_context_block(result: dict) -> str:
        """Format one retrieval result for the model context."""
        if result.get("type") == "wiki":
            title = result.get("title") or "Wiki 条目"
            item_type = result.get("item_type") or "note"
            return f"[WIKI:{item_type}:{title}]: {result['content']}"
        if result.get("type") == "web":
            title = result.get("title") or "网页搜索结果"
            url = result.get("url") or ""
            return f"[WEB:{title}]: {result['content']}\nURL: {url}"
        return f"[{result['type'].upper()}]: {result['content']}"

    @staticmethod
    async def _record_retrieval_event(
        *,
        project_id: str,
        query: str,
        results: List[dict],
        group_id: Optional[str],
        stage_id: Optional[str],
        user_id: Optional[str],
        actor_type: str,
        room_id: Optional[str],
        experiment_version_id: Optional[str],
        source_types: Optional[List[str]],
        wiki_item_types: Optional[List[str]],
        web_fallback: WebFallbackResult,
        background_count: int,
    ) -> None:
        """Record a lightweight retrieval event for later RAG trace analysis."""
        try:
            base_event = {
                "project_id": project_id,
                "experiment_version_id": experiment_version_id,
                "room_id": room_id,
                "group_id": group_id,
                "user_id": user_id,
                "actor_type": actor_type if actor_type in {
                    "student",
                    "teacher",
                    "ai_assistant",
                    "ai_tutor",
                    "system",
                } else "system",
                "stage_id": stage_id,
            }
            await research_event_service.record_batch_events(
                events=[
                    {
                        **base_event,
                        "event_domain": "rag",
                        "event_type": "retrieval_requested",
                        "payload": {
                            "query_length": len(query or ""),
                            "result_count": len(results),
                            "result_types": [result.get("type") for result in results],
                            "citation_ids": [result.get("id") for result in results],
                            "citation_titles": [result.get("title") for result in results],
                            "wiki_result_count": len([
                                result for result in results
                                if result.get("type") == "wiki"
                            ]),
                            "resource_result_count": len([
                                result for result in results
                                if result.get("type") == "resource"
                            ]),
                            "web_result_count": len([
                                result for result in results
                                if result.get("type") == "web"
                            ]),
                            "web_fallback_used": web_fallback.status == "succeeded",
                            "web_fallback_status": web_fallback.status,
                            "background_result_count": background_count,
                            "source_types_filter": source_types or [],
                            "wiki_item_types_filter": wiki_item_types or [],
                        },
                    }
                ] + ([
                    {
                        **base_event,
                        "event_domain": "rag",
                        "event_type": "web_search_requested",
                        "payload": {
                            "query_length": web_fallback.query_length,
                            "web_fallback_status": web_fallback.status,
                            "result_count": len([result for result in results if result.get("type") == "web"]),
                            "citation_titles": [
                                result.get("title") for result in results if result.get("type") == "web"
                            ],
                            "citation_urls": [
                                result.get("url") for result in results if result.get("type") == "web"
                            ],
                        },
                    }
                ] if web_fallback.status in WEB_FALLBACK_ATTEMPTED else []) + ([
                    {
                        **base_event,
                        "event_domain": "rag",
                        "event_type": "citation_attached",
                        "payload": {
                            "citation_count": len(results),
                            "citation_ids": [result.get("id") for result in results],
                            "citation_titles": [result.get("title") for result in results],
                            "citation_types": [result.get("type") for result in results],
                        },
                    }
                ] if results else []),
                current_user_id=user_id,
            )
        except Exception as exc:
            print(f"RAG event record error: {exc}")

    @staticmethod
    async def _vector_retrieve(
        project_id: str,
        query: str,
        limit: int,
        *,
        group_id: Optional[str] = None,
        stage_id: Optional[str] = None,
        source_types: Optional[List[str]] = None,
        wiki_item_types: Optional[List[str]] = None,
    ) -> List[dict]:
        """Retrieve semantic matches from Qdrant."""
        if limit <= 0:
            return []

        query_vector = await embedding_service.embed_text(query)
        if not query_vector:
            return []

        matches = await vector_store_service.search(
            query_vector,
            project_id=project_id,
            group_id=group_id,
            stage_id=stage_id,
            source_types=source_types,
            item_types=wiki_item_types,
            limit=limit,
        )

        project = await Project.get(project_id)
        course_matches = []
        if project and project.course_id:
            course_matches = await vector_store_service.search(
                query_vector,
                project_id=RAGService.course_resource_namespace(project.course_id),
                source_types=source_types,
                item_types=wiki_item_types,
                limit=limit,
            )
        # Collaborative documents are retrieved from MongoDB, where current
        # project and scope can be checked. Do not trust document vector payloads.
        matches = sorted(
            (
                match for match in [*matches, *course_matches]
                if (match.get("payload") or {}).get("source_type") != "document"
            ),
            key=lambda item: item.get("score", 0),
            reverse=True,
        )[:limit]

        results = []
        for match in matches:
            payload = match.get("payload") or {}
            source_type = payload.get("source_type") or "vector"
            if (
                source_type == "wiki"
                and payload.get("item_type") == "stage_summary"
                and payload.get("source_type_detail") == "system"
            ):
                continue
            results.append({
                "id": payload.get("source_id") or str(match.get("id")),
                "type": source_type,
                "title": payload.get("title"),
                "item_type": payload.get("item_type"),
                "source_type": payload.get("source_type_detail") or source_type,
                "content": payload.get("content") or "",
                "score": match.get("score", 0),
                "chunk_index": payload.get("chunk_index"),
                "scope": payload.get("scope"),
                "course_id": payload.get("course_id"),
                "citation_source": "qdrant",
            })
        return results

    @staticmethod
    async def _wiki_retrieve(
        project_id: str,
        query: str,
        limit: int,
        *,
        group_id: Optional[str] = None,
        stage_id: Optional[str] = None,
        item_types: Optional[List[str]] = None,
    ) -> List[dict]:
        """Retrieve structured project Wiki items before unstructured context."""
        results = await wiki_service.search_items(
            project_id,
            query,
            group_id=group_id,
            stage_id=stage_id,
            item_types=item_types,
            limit=limit,
        )
        return [
            {
                "id": item["id"],
                "type": "wiki",
                "item_type": item.get("item_type"),
                "title": item.get("title"),
                "source_type": item.get("source_type"),
                "content": (item.get("summary") or item.get("content") or "")[:800],
                "score": item.get("score", 0.9),
                "matched": item.get("matched", False),
            }
            for item in results
        ]

    @staticmethod
    async def _sliding_window_retrieve(project_id: str, query: str, limit: int) -> List[dict]:
        """Retrieve recent shared documents, including records predating scope."""
        if limit <= 0:
            return []
        results = []
        docs = await Document.find({
            "project_id": project_id,
            "is_archived": {"$ne": True},
            "$or": [{"scope": "shared"}, {"scope": {"$exists": False}}],
        }).sort("-updated_at").limit(limit).to_list()

        for doc in docs:
            if doc.preview_text and query.lower() in doc.preview_text.lower():
                results.append({
                    "id": str(doc.id),
                    "type": "document",
                    "content": doc.preview_text[:500],
                    "score": 0.85,
                })
        return results

    @staticmethod
    async def _realtime_retrieve(
        project_id: str, query: str, limit: int, *, exclude_message_id: str | None = None,
    ) -> List[dict]:
        """Retrieve recent chat context."""
        if limit <= 0:
            return []
        results = []
        chats = await ChatLog.find(
            ChatLog.project_id == project_id
        ).sort("-created_at").limit(limit * 2).to_list()

        normalized = " ".join(query.lower().split())
        for chat in chats:
            if exclude_message_id and str(chat.id) == exclude_message_id:
                continue
            content = " ".join(chat.content.lower().split())
            if normalized and normalized != content and normalized in content:
                results.append({
                    "id": str(chat.id),
                    "type": "chat",
                    "content": f"{chat.user_id}: {chat.content}",
                    "score": 0.75,
                })
                if len(results) >= limit:
                    break
        return results


rag_service = RAGService()
