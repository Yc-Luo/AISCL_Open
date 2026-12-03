"""Course (class) model."""

from datetime import datetime
from typing import List, Optional

from beanie import Document
from pydantic import Field

from app.core.schemas.course import CourseAISettings, CourseWebSearchPolicy
from app.core.schemas.learning_design import DesignSnapshot


class Course(Document):
    """Course document model."""

    name: str = Field(..., min_length=1, max_length=100)
    teacher_id: str = Field(..., index=True)
    semester: str  # e.g., "2024-Spring"
    invite_code: str = Field(..., unique=True, index=True)
    students: List[str] = Field(default_factory=list)  # List of student user IDs
    description: Optional[str] = None
    ai_settings: Optional[CourseAISettings] = None
    web_search_policy: CourseWebSearchPolicy = Field(default_factory=CourseWebSearchPolicy)
    learning_design: Optional[DesignSnapshot] = None
    learning_design_published_at: Optional[datetime] = None
    learning_design_restored_from: Optional[str] = None
    experiment_template_key: Optional[str] = None
    experiment_template_label: Optional[str] = None
    experiment_template_release_id: Optional[str] = None
    experiment_template_release_note: Optional[str] = None
    experiment_template_source: Optional[str] = None
    experiment_template_bound_at: Optional[datetime] = None
    experiment_template_snapshot: Optional[dict] = None
    initial_task_document_title: Optional[str] = None
    initial_task_document_content: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    class Settings:
        """Beanie settings."""

        name = "courses"
        use_state_management = True
        state_management_replace_objects = True
        indexes = [
            [("teacher_id", 1)],
            [("invite_code", 1)],
            [("students", 1)],
        ]
