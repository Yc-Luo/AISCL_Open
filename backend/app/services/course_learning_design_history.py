"""Publish and retain course design snapshots without affecting assigned groups."""

from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError

from app.core.datetime_utils import utc_isoformat
from app.core.schemas.learning_design import DesignRevisionInfo, DesignSnapshot
from app.repositories.course import Course
from app.repositories.course_design_revision import CourseDesignRevision


def current_revision(course: Course) -> str | None:
    return course.learning_design.revision if course.learning_design else None


def revision_info(
    design: DesignSnapshot, published_at: datetime | None, restored_from: str | None,
) -> DesignRevisionInfo:
    return DesignRevisionInfo(
        revision=design.revision, published_at=utc_isoformat(published_at),
        restored_from=restored_from, orchestration_mode=design.orchestration_mode,
    )


async def find_revision(course: Course, revision: str) -> DesignSnapshot | None:
    if current_revision(course) == revision:
        return course.learning_design
    row = await CourseDesignRevision.find_one({"course_id": str(course.id), "design.revision": revision})
    return row.design if row else None


async def publish_design(course: Course, design: DesignSnapshot, restored_from: str | None = None) -> bool:
    old = course.learning_design
    if old:
        # Archive before swapping the pointer. A failed swap can only duplicate an already published version.
        archive = {
            "course_id": str(course.id), "design": old.model_dump(),
            "published_at": course.learning_design_published_at,
            "restored_from": course.learning_design_restored_from,
        }
        try:
            await CourseDesignRevision.get_motor_collection().update_one(
                {"course_id": archive["course_id"], "design.revision": old.revision},
                {"$setOnInsert": archive}, upsert=True,
            )
        except DuplicateKeyError:
            # A concurrent publisher archived the same immutable version.
            pass
    now = datetime.now(timezone.utc)
    result = await Course.get_motor_collection().update_one(
        {"_id": course.id, "teacher_id": course.teacher_id, "learning_design.revision": current_revision(course)},
        {"$set": {
            "learning_design": design.model_dump(), "learning_design_published_at": now,
            "learning_design_restored_from": restored_from, "updated_at": now,
        }},
    )
    return bool(result.matched_count)
