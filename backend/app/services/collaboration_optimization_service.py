"""Deterministic collaboration optimization hints for experimental groups."""

from __future__ import annotations

from collections import Counter
from typing import Dict, Optional

from app.repositories.learning_object_memory import LearningObjectMemory
from app.services.learning_object_memory_service import (
    is_experimental_memory_enabled,
)
from app.services.memory_policy_config import get_memory_policy_config


class CollaborationOptimizationService:
    """Build safe, group-scoped optimization hints from memory outcomes."""

    @staticmethod
    async def build_prompt_context(
        *,
        project_id: str,
        group_id: str,
        stage_id: Optional[str],
        experiment_version: Optional[dict],
        linked_document: bool = False,
    ) -> Dict[str, str]:
        """Return prompt-ready optimization hints for experimental groups only."""
        if not is_experimental_memory_enabled(experiment_version):
            return {"content": "", "mode": "off", "optimization_version_id": None}
        policy = await get_memory_policy_config(experiment_version)
        mode = policy["collaboration_optimization_mode"]
        if mode == "off":
            return {
                "content": "",
                "mode": "off",
                "optimization_version_id": policy["collaboration_optimization_version"],
            }

        object_query = {
            "project_id": project_id,
            "group_id": group_id,
            "condition_type": "experimental",
            "status": {"$nin": ["rejected", "stale", "superseded"]},
        }
        if stage_id:
            object_query["$or"] = [{"stage_id": stage_id}, {"stage_id": None}]

        objects = await LearningObjectMemory.find(object_query).sort("-updated_at").limit(40).to_list()

        type_counts = Counter(item.object_type for item in objects)
        status_counts = Counter(item.status for item in objects)

        hints: list[str] = []
        if type_counts.get("claim", 0) >= 2 and type_counts.get("evidence", 0) == 0:
            hints.append("本组近期观点多于证据，优先引导成员补充来源、证据标准或资料摘录。")
        if type_counts.get("conflict", 0) or status_counts.get("contested", 0):
            hints.append("本组存在待处理分歧，优先帮助小组比较依据、边界和反例，不要直接裁决。")
        if type_counts.get("emotion_motivation", 0):
            hints.append("本组出现情绪或动机信号，回复应更短、更温和，并给出 10 分钟内能完成的小动作。")
        if linked_document:
            hints.append("有成员将支架与共享文档保存版本关联。可请成员说明核对或修改了什么，不预设其采纳了建议。")
        if not hints and objects:
            hints.append("优先引用本组已形成的学习对象，但对待核验内容只提示比较和确认。")

        content = ""
        if hints:
            content = "协作学习优化提示（仅限本实验组）：\n" + "\n".join(f"- {hint}" for hint in hints[:4])
        if mode in {"shadow", "review"}:
            content = ""
        return {
            "content": content,
            "mode": mode if hints else "shadow",
            "optimization_version_id": policy["collaboration_optimization_version"],
        }


collaboration_optimization_service = CollaborationOptimizationService()
