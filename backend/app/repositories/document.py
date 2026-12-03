"""Document model for collaborative document editing."""

from datetime import datetime
from typing import Optional

from beanie import Document as BeanieDocument
from pydantic import Field


class Document(BeanieDocument):
    """Document document model."""

    project_id: str = Field(..., index=True)
    title: str = Field(..., min_length=1, max_length=200)
    content: Optional[str] = Field(None)  # HTML content
    content_state: bytes = Field(default=b"")  # Y.js ProseMirror state (binary)
    content_state_revision: Optional[str] = None
    preview_text: Optional[str] = Field(None, max_length=200)  # First 50 chars for preview
    scope: str = Field(default="shared", pattern="^(shared|personal)$", index=True)
    owner_id: Optional[str] = Field(default=None, index=True)
    last_modified_by: str = Field(..., index=True)
    is_archived: bool = Field(default=False)
    source_type: Optional[str] = Field(default=None, index=True)
    course_task_release_id: Optional[str] = Field(default=None, index=True)
    sort_order: int = Field(default=0, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    class Settings:
        """Beanie settings."""

        name = "documents"
        indexes = [
            [("project_id", 1)],
            [("project_id", 1), ("scope", 1)],
            [("project_id", 1), ("owner_id", 1)],
            [("project_id", 1), ("sort_order", 1), ("created_at", 1)],
            [("title", 1)],
            [("course_task_release_id", 1)],
            # [("project_id", 1), ("title", 1)],
        ]


class DocumentVersion(BeanieDocument):
    """Document version snapshot for history."""

    document_id: str = Field(..., index=True)
    content_state: bytes  # Y.js ProseMirror state snapshot
    version_number: int = Field(..., index=True)
    created_by: str = Field(..., index=True)
    scope: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)

    class Settings:
        """Beanie settings."""

        name = "document_versions"
        indexes = [
            [("document_id", 1)],
            [("document_id", 1), ("version_number", 1)],
        ]
