"""Project Wiki service for structured knowledge capture and retrieval."""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.repositories.wiki_item import WikiItem
from app.services.research_event_service import research_event_service


class WikiService:
    """Service for project Wiki operations."""

    _QUERY_FILLERS = frozenset({
        "what", "which", "when", "where", "how", "why", "who", "the", "and", "or", "of", "to", "in",
        "for", "is", "are", "about", "with", "can", "please", "find", "search", "help",
        "research", "study", "studies", "evidence", "source", "sources", "paper", "papers",
        "请帮我", "帮我找", "请查找", "查找有", "找有关", "有关的", "相关的", "的资料", "找资料",
        "相关资", "关资料", "相关研", "关研究", "的研究", "的证据", "的文献", "有哪些", "有没有",
    })
    @staticmethod
    def _to_response_dict(item: WikiItem) -> Dict[str, Any]:
        """Convert a Wiki item document to an API-friendly dict."""
        return {
            "id": str(item.id),
            "project_id": item.project_id,
            "group_id": item.group_id,
            "stage_id": item.stage_id,
            "item_type": item.item_type,
            "title": item.title,
            "content": item.content,
            "summary": item.summary,
            "source_type": item.source_type,
            "source_id": item.source_id,
            "source_url": getattr(item, "source_url", None),
            "source_event_ids": item.source_event_ids,
            "linked_item_ids": item.linked_item_ids,
            "created_by": item.created_by,
            "updated_by": item.updated_by,
            "visibility": item.visibility,
            "confidence_level": item.confidence_level,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }

    @staticmethod
    def _build_query(
        project_id: str,
        group_id: Optional[str] = None,
        item_type: Optional[str] = None,
        item_types: Optional[List[str]] = None,
        stage_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build a Mongo query with project-level and optional group-level visibility."""
        query: Dict[str, Any] = {
            "project_id": project_id,
            "$nor": [{"item_type": "stage_summary", "source_type": "system"}],
        }
        if group_id:
            query["$or"] = [
                {"visibility": "project"},
                {"group_id": group_id},
            ]
        if item_type:
            query["item_type"] = item_type
        elif item_types:
            query["item_type"] = {"$in": item_types}
        if stage_id:
            query["stage_id"] = stage_id
        return query

    @staticmethod
    def _terms(query: str) -> List[str]:
        """Use complete Latin words and short Chinese phrases, not arbitrary bigrams."""
        terms = set()
        for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", (query or "").lower()):
            if len(part) >= 2:
                terms.add(part)
            if not part.isascii() and len(part) > 3:
                terms.update(part[i : i + 3] for i in range(len(part) - 2))
        return sorted(terms - WikiService._QUERY_FILLERS)

    @staticmethod
    def _contains_term(text: str, term: str) -> bool:
        if term.isascii():
            return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text))
        return term in text

    @staticmethod
    def matches_query(text: str, query: str) -> bool:
        normalized = text.lower()
        return any(WikiService._contains_term(normalized, term) for term in WikiService._terms(query))

    @staticmethod
    def _score_item(item: WikiItem, terms: List[str]) -> float:
        """Score an item with deterministic keyword matching."""
        if not terms:
            return 0.0

        fields = [(item.title or "").lower(), (item.summary or "").lower(), (item.content or "").lower()]
        score = 0.0
        for term in terms:
            score += sum(weight for weight, text in zip((3, 2, 1), fields) if WikiService._contains_term(text, term))
        if score and item.item_type in {"task_brief", "evidence", "stage_summary"}:
            score += 0.2
        return score

    @staticmethod
    async def create_item(
        data: Dict[str, Any],
        *,
        current_user_id: str,
        actor_type: str = "student",
        record_event: bool = True,
    ) -> WikiItem:
        """Create a Wiki item and optionally record a research event."""
        now = datetime.utcnow()
        item = WikiItem(
            **data,
            created_by=current_user_id,
            updated_by=current_user_id,
            created_at=now,
            updated_at=now,
        )
        await item.insert()

        try:
            from app.services.rag_service import rag_service

            await rag_service.index_wiki_item(item)
        except Exception as exc:
            print(f"Wiki vector index error: {exc}")

        if record_event:
            await research_event_service.record_batch_events(
                events=[
                    {
                        "project_id": item.project_id,
                        "group_id": item.group_id,
                        "user_id": current_user_id,
                        "actor_type": actor_type,
                        "event_domain": "wiki",
                        "event_type": "wiki_item_created",
                        "stage_id": item.stage_id,
                        "payload": {
                            "wiki_item_id": str(item.id),
                            "item_type": item.item_type,
                            "source_type": item.source_type,
                            "source_id": item.source_id,
                            "visibility": item.visibility,
                            "confidence_level": item.confidence_level,
                        },
                    }
                ],
                current_user_id=current_user_id if actor_type != "system" else None,
            )

        return item

    @staticmethod
    async def list_items(
        project_id: str,
        *,
        group_id: Optional[str] = None,
        item_type: Optional[str] = None,
        item_types: Optional[List[str]] = None,
        stage_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> Tuple[List[WikiItem], int]:
        """List Wiki items for a project."""
        query = WikiService._build_query(project_id, group_id, item_type, item_types, stage_id)
        cursor = WikiItem.find(query).sort("-updated_at").skip(skip).limit(limit)
        items = await cursor.to_list()
        total = await WikiItem.find(query).count()
        return items, total

    @staticmethod
    async def update_item(
        item: WikiItem,
        data: Dict[str, Any],
        *,
        current_user_id: str,
        actor_type: str = "student",
    ) -> WikiItem:
        """Update a Wiki item and record a research event."""
        for key, value in data.items():
            if value is not None and hasattr(item, key):
                setattr(item, key, value)
        item.updated_by = current_user_id
        item.updated_at = datetime.utcnow()
        await item.save()

        try:
            from app.services.rag_service import rag_service

            await rag_service.index_wiki_item(item)
        except Exception as exc:
            print(f"Wiki vector reindex error: {exc}")

        await research_event_service.record_batch_events(
            events=[
                {
                    "project_id": item.project_id,
                    "group_id": item.group_id,
                    "user_id": current_user_id,
                    "actor_type": actor_type,
                    "event_domain": "wiki",
                    "event_type": "wiki_item_updated",
                    "stage_id": item.stage_id,
                    "payload": {
                        "wiki_item_id": str(item.id),
                        "item_type": item.item_type,
                        "updated_fields": sorted(data.keys()),
                    },
                }
            ],
            current_user_id=current_user_id if actor_type != "system" else None,
        )
        return item

    @staticmethod
    async def delete_item(
        item: WikiItem,
        *,
        current_user_id: str,
        actor_type: str = "student",
    ) -> None:
        """Delete a Wiki item and remove its vector index best effort."""
        deleted_payload = {
            "wiki_item_id": str(item.id),
            "item_type": item.item_type,
            "source_type": item.source_type,
            "source_id": item.source_id,
            "visibility": item.visibility,
            "confidence_level": item.confidence_level,
            "title": item.title,
        }

        try:
            from app.services.vector_store_service import vector_store_service

            await vector_store_service.delete_source_points(
                project_id=item.project_id,
                source_type="wiki",
                source_id=str(item.id),
            )
        except Exception as exc:
            print(f"Wiki vector delete error: {exc}")

        project_id = item.project_id
        group_id = item.group_id
        stage_id = item.stage_id
        await item.delete()

        await research_event_service.record_batch_events(
            events=[
                {
                    "project_id": project_id,
                    "group_id": group_id,
                    "user_id": current_user_id,
                    "actor_type": actor_type,
                    "event_domain": "wiki",
                    "event_type": "wiki_item_deleted",
                    "stage_id": stage_id,
                    "payload": deleted_payload,
                }
            ],
            current_user_id=current_user_id if actor_type != "system" else None,
        )

    @staticmethod
    async def search_items(
        project_id: str,
        query: str,
        *,
        group_id: Optional[str] = None,
        item_type: Optional[str] = None,
        item_types: Optional[List[str]] = None,
        stage_id: Optional[str] = None,
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Search Wiki items using deterministic keyword scoring."""
        if limit <= 0:
            return []

        db_query = WikiService._build_query(project_id, group_id, item_type, item_types, stage_id)
        candidates = await WikiItem.find(db_query).sort("-updated_at").limit(100).to_list()
        terms = WikiService._terms(query)
        scored = [(WikiService._score_item(item, terms), item) for item in candidates]
        ranked = [
            (score, item) for score, item in sorted(scored, key=lambda pair: pair[0], reverse=True)
            if score > 0
        ]
        if not ranked:
            ranked = scored[: min(limit, 2)]

        return [
            {
                **WikiService._to_response_dict(item),
                "score": score or 0.1,
                "matched": score > 0,
            }
            for score, item in ranked[:limit]
        ]


wiki_service = WikiService()
