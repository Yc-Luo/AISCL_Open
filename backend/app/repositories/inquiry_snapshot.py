"""Inquiry space snapshot model."""

from datetime import datetime
from typing import Literal, Optional, TypedDict
from beanie import Document
from pydantic import Field


class CommittedBoardChange(TypedDict):
    kind: Literal["node", "edge", "material"]
    object_id: str
    action: Literal["create", "update", "delete"]
    before: dict | None
    after: dict | None


class InquirySnapshot(Document):
    """Deep inquiry space snapshot document model."""

    project_id: str = Field(..., index=True)
    # 存储 Nodes 和 Edges 的 JSON 结构，或者 Y.js 更新向量
    data: bytes  # 保持与白板一致，使用 Y.js 更新向量
    snapshot_version: int = Field(default=1)
    snapshot_type: str = Field(default="inquiry")
    mutation_id: Optional[str] = None
    committed_changes: Optional[list[CommittedBoardChange]] = None
    stage_id: Optional[str] = None
    experiment_version_id: Optional[str] = None
    actor_type: Optional[str] = None
    compressed: bool = Field(default=False)
    created_by: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)

    class Settings:
        """Beanie settings."""
        name = "inquiry_snapshots"
        indexes = [
            [("project_id", 1)],
            [("project_id", 1), ("snapshot_version", -1)],
            [("project_id", 1), ("mutation_id", 1)],
            [("project_id", 1), ("created_at", 1)],
            [("created_at", 1)],
        ]
