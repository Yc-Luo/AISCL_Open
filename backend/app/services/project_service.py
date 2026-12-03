"""Project-level service extensions for experiment-mode support."""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import uuid4

from beanie import PydanticObjectId
from pymongo import ReturnDocument

from app.core.ai_scaffold_mode import normalize_ai_scaffold_mode
from app.core.schemas.learning_design import DesignSnapshot
from app.repositories.collaboration_snapshot import CollaborationSnapshot
from app.repositories.course import Course
from app.repositories.document import Document
from app.repositories.project import Project
from app.repositories.wiki_item import WikiItem
from app.services.research_config_service import research_config_service


class ProjectService:
    """Service for project operations beyond basic CRUD routes."""

    @staticmethod
    async def remove_project_membership(project: Project, user_id: str) -> None:
        """Persist the removal and recheck the former member's live access."""
        from app.websocket.room_access import revoke_project_room_access

        project.members = [
            member for member in project.members if member.get("user_id") != user_id
        ]
        if project.leader_id == user_id:
            project.leader_id = next(
                (
                    member["user_id"]
                    for member in project.members
                    if member.get("user_id") and member["user_id"] != project.owner_id
                ),
                None,
            )
        await project.save()
        await revoke_project_room_access(str(project.id), user_id)

    @staticmethod
    def build_default_experiment_version(project_id: str) -> Dict[str, Any]:
        """Build default experiment-version payload for a project."""
        return {
            "project_id": project_id,
            "mode": "default",
            "version_name": "default",
            "stage_control_mode": "soft_guidance",
            "process_scaffold_mode": "on",
            "ai_scaffold_mode": "single_agent",
            "broadcast_stage_updates": True,
            "group_condition": None,
            "enabled_scaffold_layers": [],
            "enabled_scaffold_roles": [],
            "enabled_rule_set": None,
            "export_profile": None,
            "stage_sequence": [],
            "current_stage": None,
            "template_key": None,
            "template_label": None,
            "template_release_id": None,
            "template_release_note": None,
            "template_source": None,
            "graph_version": None,
            "source_course_id": None,
            "template_bound_at": None,
            "updated_at": None,
        }

    @staticmethod
    def build_named_experiment_template(project_id: str, template_key: Optional[str]) -> Dict[str, Any]:
        """Build a predefined experiment template by key."""
        binding = research_config_service.LEGACY_PRESETS.get(template_key or "")
        if not binding:
            return ProjectService.build_default_experiment_version(project_id)
        return research_config_service.materialize_project_experiment_version(
            project_id,
            research_config_service.build_experiment_version_from_template_config(
                {"id": template_key, **binding},
                graph_version=None,
                template_source="legacy_builtin",
            ),
        )

    @staticmethod
    async def get_experiment_version(project: Project) -> Dict[str, Any]:
        """Return project experiment-version payload with safe default."""
        if not project.experiment_version:
            return ProjectService.build_default_experiment_version(str(project.id))

        payload = ProjectService.build_default_experiment_version(str(project.id))
        payload.update(dict(project.experiment_version))
        payload["ai_scaffold_mode"] = normalize_ai_scaffold_mode(payload.get("ai_scaffold_mode"))
        payload["project_id"] = str(project.id)
        return payload

    @staticmethod
    async def update_experiment_version(project: Project, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Merge a configuration patch with the stored version, not a stale project snapshot."""
        project_id = str(project.id)
        now = datetime.utcnow()
        updates = {**data, "project_id": project_id, "updated_at": now}
        if "ai_scaffold_mode" in updates:
            updates["ai_scaffold_mode"] = normalize_ai_scaffold_mode(updates["ai_scaffold_mode"])
        stored = await Project.get_motor_collection().find_one_and_update(
            {"_id": project.id},
            [{"$set": {
                "updated_at": now,
                "experiment_version": {"$mergeObjects": [
                    {"$literal": ProjectService.build_default_experiment_version(project_id)},
                    "$experiment_version",
                    {"$literal": updates},
                ]},
            }}],
            projection={"experiment_version": 1},
            return_document=ReturnDocument.AFTER,
        )
        if stored is None:
            return None
        project.experiment_version = stored["experiment_version"]
        return await ProjectService.get_experiment_version(project)

    @staticmethod
    async def apply_course_learning_design(
        course: Course, project_id: PydanticObjectId, snapshot: DesignSnapshot, applied_by: str,
    ) -> bool:
        """Apply only the saved design, without rewriting the group's policies or progress."""
        now = datetime.utcnow()
        updates: list[dict[str, Any] | str] = [
            "$experiment_version",
            {"$literal": {"learning_design": snapshot.model_dump(), "updated_at": now}},
            {"learning_design_applications": {
                "$cond": [
                    {"$and": [
                        {"$eq": ["$experiment_version.learning_design.revision", snapshot.revision]},
                        {"$gt": [{"$size": {"$ifNull": ["$experiment_version.learning_design_applications", []]}}, 0]},
                    ]},
                    "$experiment_version.learning_design_applications",
                    {"$concatArrays": [
                        {"$ifNull": ["$experiment_version.learning_design_applications", []]},
                        [{
                            "revision": snapshot.revision,
                            "previous_revision": {"$ifNull": ["$experiment_version.learning_design.revision", None]},
                            "effective_at": "$$NOW",
                            "source": "applied",
                            "actor_id": applied_by,
                        }],
                    ]},
                ],
            }},
        ]
        if snapshot.has_stage_overrides():
            stages = list(research_config_service.CURRENT_STAGE_SEQUENCE)
            updates.append({"$cond": [
                {"$eq": [{"$ifNull": ["$experiment_version.stage_sequence", []]}, []]},
                {"$mergeObjects": [
                    {"$literal": {"stage_sequence": stages}},
                    {"$cond": [
                        {"$eq": [{"$ifNull": ["$experiment_version.current_stage", None]}, None]},
                        {"$literal": {"current_stage": stages[0]}},
                        {},
                    ]},
                ]},
                {},
            ]})
        result = await Project.get_motor_collection().update_one(
            {
                "_id": project_id,
                "course_id": str(course.id),
                "is_archived": {"$ne": True},
                "is_template": {"$ne": True},
            },
            [{"$set": {
                "updated_at": now,
                "experiment_version": {"$mergeObjects": updates},
            }}],
        )
        return bool(result.matched_count)

    @staticmethod
    async def initialize_project_from_course(
        project: Project,
        course: Course,
        owner_id: str,
        inherit_course_template: bool,
    ) -> None:
        """Apply course defaults and seed the task document for a new group."""
        project.course_id = str(course.id)

        if inherit_course_template and course.ai_settings is not None:
            settings = course.ai_settings
            multi_agent = settings.ai_scaffold_mode == "multi_agent"
            stages = list(research_config_service.CURRENT_STAGE_SEQUENCE)
            layers = ["multi_agent_scaffold"] if multi_agent else []
            if settings.process_scaffold_mode == "on":
                layers.append("process_scaffold")
            project.experiment_version = {
                **ProjectService.build_default_experiment_version(str(project.id)),
                **settings.model_dump(),
                "source_course_id": str(course.id),
                "stage_sequence": stages,
                "current_stage": stages[0],
                "enabled_scaffold_layers": layers,
                "enabled_scaffold_roles": list(research_config_service.ALL_SCAFFOLD_ROLES) if multi_agent else [],
            }
        elif inherit_course_template and course.experiment_template_key:
            if course.experiment_template_snapshot:
                project.experiment_version = research_config_service.materialize_project_experiment_version(
                    str(project.id),
                    course.experiment_template_snapshot,
                    source_course_id=str(course.id),
                    template_bound_at=course.experiment_template_bound_at,
                )
            else:
                binding = await research_config_service.resolve_template_binding(course.experiment_template_key)
                if binding:
                    project.experiment_version = research_config_service.materialize_project_experiment_version(
                        str(project.id),
                        binding.get("template_snapshot"),
                        source_course_id=str(course.id),
                    )
                else:
                    project.experiment_version = ProjectService.build_named_experiment_template(
                        str(project.id),
                        course.experiment_template_key,
                    )
            project.inherited_template_key = course.experiment_template_key
            project.inherited_template_label = course.experiment_template_label
            project.inherited_template_release_id = course.experiment_template_release_id
            project.inherited_template_source = course.experiment_template_source

        if inherit_course_template and course.learning_design is not None:
            snapshot = course.learning_design
            version = project.experiment_version or ProjectService.build_default_experiment_version(str(project.id))
            version["learning_design"] = snapshot.model_dump()
            version["learning_design_applications"] = [{
                "revision": snapshot.revision, "previous_revision": None,
                "effective_at": datetime.utcnow(), "source": "inherited", "actor_id": owner_id,
            }]
            if snapshot.has_stage_overrides() and not version.get("stage_sequence"):
                stages = list(research_config_service.CURRENT_STAGE_SEQUENCE)
                version["stage_sequence"] = stages
                if version.get("current_stage") is None:
                    version["current_stage"] = stages[0]
            project.experiment_version = version

        seeded_document = await ProjectService._create_initial_task_document(
            project=project,
            course=course,
            owner_id=owner_id,
        )
        if seeded_document:
            project.initial_task_document_id = str(seeded_document.id)

        project.updated_at = datetime.utcnow()
        await project.save()

    @staticmethod
    def _resolve_initial_task_document_payload(course: Course) -> Optional[tuple[str, str]]:
        """Return normalized task brief title/content for a course."""
        title = (course.initial_task_document_title or "").strip() or "项目说明"
        content = course.initial_task_document_content or ""
        if not content.strip() and not (course.initial_task_document_title or "").strip():
            return None
        if not content.strip():
            content = title
        return title, content

    @staticmethod
    async def _create_initial_task_document(
        *,
        project: Project,
        course: Course,
        owner_id: str,
    ) -> Optional[Document]:
        """Create the project-scoped task brief document and its Wiki seed item."""
        payload = ProjectService._resolve_initial_task_document_payload(course)
        if not payload:
            return None

        task_title, task_content = payload
        seeded_document = Document(
            project_id=str(project.id),
            title=task_title,
            content=task_content,
            content_state=b"",
            preview_text=task_content[:200] or None,
            scope="shared",
            owner_id=owner_id,
            last_modified_by=owner_id,
        )
        await seeded_document.insert()

        from app.services.wiki_service import wiki_service

        await wiki_service.create_item(
            {
                "project_id": str(project.id),
                "item_type": "task_brief",
                "title": task_title,
                "content": task_content,
                "summary": task_content[:500],
                "source_type": "teacher_brief",
                "source_id": str(seeded_document.id),
                "visibility": "project",
                "confidence_level": "verified",
            },
            current_user_id=owner_id,
            actor_type="teacher",
        )
        return seeded_document

    @staticmethod
    async def sync_course_initial_task_documents(
        course: Course,
        *,
        owner_id: str,
        previous_title: Optional[str] = None,
        previous_content: Optional[str] = None,
    ) -> Dict[str, int]:
        """Backfill or refresh task brief documents for existing course groups.

        The initial task document is a teacher-managed project brief, so course changes
        must propagate to existing groups. Stale collaborative snapshots are cleared so
        clients do not keep rendering an older Yjs state over the updated brief content.
        """
        payload = ProjectService._resolve_initial_task_document_payload(course)
        if not payload:
            return {"created": 0, "updated": 0, "skipped": 0}

        task_title, task_content = payload
        projects = await Project.find(Project.course_id == str(course.id)).to_list()
        result = {"created": 0, "updated": 0, "skipped": 0}

        for project in projects:
            existing_document: Optional[Document] = None
            if project.initial_task_document_id:
                try:
                    existing_document = await Document.get(project.initial_task_document_id)
                except Exception:
                    existing_document = None

            if not existing_document:
                seeded_document = await ProjectService._create_initial_task_document(
                    project=project,
                    course=course,
                    owner_id=owner_id,
                )
                if seeded_document:
                    project.initial_task_document_id = str(seeded_document.id)
                    project.updated_at = datetime.utcnow()
                    await project.save()
                    result["created"] += 1
                continue

            changed = False
            if existing_document.title != task_title:
                existing_document.title = task_title
                changed = True
            if existing_document.content != task_content:
                existing_document.content = task_content
                existing_document.preview_text = task_content[:200] or None
                changed = True
            if existing_document.content_state:
                existing_document.content_state = b""
                existing_document.content_state_revision = uuid4().hex
                changed = True

            if changed:
                existing_document.last_modified_by = owner_id
                if not getattr(existing_document, "owner_id", None):
                    existing_document.owner_id = owner_id
                existing_document.scope = "shared"
                existing_document.updated_at = datetime.utcnow()
                await existing_document.save()
                await CollaborationSnapshot.find(
                    CollaborationSnapshot.project_id == str(existing_document.id)
                ).delete()
                await ProjectService._refresh_task_brief_wiki_item(
                    project=project,
                    document=existing_document,
                    title=task_title,
                    content=task_content,
                    owner_id=owner_id,
                )
                result["updated"] += 1
            else:
                result["skipped"] += 1

        return result

    @staticmethod
    async def _refresh_task_brief_wiki_item(
        *,
        project: Project,
        document: Document,
        title: str,
        content: str,
        owner_id: str,
    ) -> None:
        """Keep the project Wiki task brief aligned with the teacher project brief."""
        wiki_item = await WikiItem.find_one(
            WikiItem.project_id == str(project.id),
            WikiItem.source_type == "teacher_brief",
            WikiItem.source_id == str(document.id),
        )
        if not wiki_item:
            return

        wiki_item.title = title
        wiki_item.content = content
        wiki_item.summary = content[:500]
        wiki_item.updated_by = owner_id
        wiki_item.updated_at = datetime.utcnow()
        await wiki_item.save()

        try:
            from app.services.rag_service import rag_service

            await rag_service.index_wiki_item(wiki_item)
        except Exception as exc:
            print(f"Task brief wiki reindex error: {exc}")


project_service = ProjectService()
