"""Previous published learning designs, separate from live course reads."""

from datetime import datetime

from beanie import Document
from pymongo import IndexModel

from app.core.schemas.learning_design import DesignSnapshot


class CourseDesignRevision(Document):
    course_id: str
    design: DesignSnapshot
    published_at: datetime | None = None
    restored_from: str | None = None

    class Settings:
        name = "course_design_revisions"
        indexes = [
            IndexModel([("course_id", 1), ("design.revision", 1)], unique=True),
            IndexModel([("course_id", 1), ("published_at", -1), ("_id", -1)]),
        ]
