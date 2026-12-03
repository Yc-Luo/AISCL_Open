"""Course (class) management API routes."""

import logging
import secrets
from datetime import datetime
from typing import List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pymongo.errors import DuplicateKeyError

from app.api.v1.auth import get_current_user
from app.core.datetime_utils import utc_isoformat
from app.repositories.course import Course
from app.repositories.course_design_revision import CourseDesignRevision
from app.repositories.project import Project
from app.repositories.user import User
from app.core.schemas.course import (
    CourseAISettings,
    CourseAISettingsResponse,
    CourseCreateRequest,
    CourseJoinRequest,
    CourseListResponse,
    CourseResponse,
    CourseStudentImportRequest,
    CourseStudentImportResponse,
    CourseStudentImportRowResult,
    CourseUpdateRequest,
    CourseWebSearchPolicy,
    CourseWebSearchPolicyResponse,
)
from app.core.schemas.learning_design import (
    ApplyLearningDesignResponse,
    DesignSnapshot,
    LearningDesign,
    LearningDesignGroup,
    LearningDesignGroupsResponse,
    LearningDesignHistoryResponse,
    LearningDesignModelsResponse,
    LearningDesignResponse,
)
from app.core.student_number import normalize_student_number
from app.services.course_learning_design_history import current_revision, find_revision, publish_design, revision_info
from app.services.course_model_service import (
    CourseModelUnavailable,
    list_course_model_choices,
    validate_course_model_assignments,
)
from app.services.project_service import project_service
from app.services.research_config_service import research_config_service
from app.services.web_search_service import web_search_service

router = APIRouter(prefix="/courses", tags=["courses"])


def has_course_access(current_user: User, course: Course) -> bool:
    """Return whether user can view a course."""
    if current_user.role == "admin":
        return True
    if current_user.role == "teacher":
        return course.teacher_id == str(current_user.id)
    return str(current_user.id) in course.students


def has_course_manage_access(current_user: User, course: Course) -> bool:
    """Return whether user can manage a course."""
    return current_user.role == "admin" or course.teacher_id == str(current_user.id)


def generate_invite_code() -> str:
    """Generate 6-digit random invite code."""
    return secrets.token_hex(3).upper()[:6]


@router.get("", response_model=CourseListResponse)
async def get_courses(
    current_user: User = Depends(get_current_user),
) -> CourseListResponse:
    """Get courses (Teacher sees own courses, Student sees joined courses)."""
    if current_user.role == "teacher":
        courses = await Course.find(Course.teacher_id == str(current_user.id)).to_list()
    elif current_user.role == "student":
        # Find courses where student is in the students array
        from beanie.operators import In
        courses = await Course.find(In(Course.students, [str(current_user.id)])).to_list()
    else:
        # Admin can see all courses
        courses = await Course.find().to_list()

    return CourseListResponse(
        courses=[
            CourseResponse(
                id=str(c.id),
                name=c.name,
                teacher_id=c.teacher_id,
                semester=c.semester,
                invite_code=c.invite_code,
                students=c.students,
                description=c.description,
                experiment_template_key=c.experiment_template_key,
                experiment_template_label=c.experiment_template_label,
                experiment_template_release_id=c.experiment_template_release_id,
                experiment_template_release_note=c.experiment_template_release_note,
                experiment_template_source=c.experiment_template_source,
                experiment_template_bound_at=c.experiment_template_bound_at,
                initial_task_document_title=c.initial_task_document_title,
                initial_task_document_content=c.initial_task_document_content,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
            for c in courses
        ]
    )


@router.get("/experiment-templates")
async def get_experiment_templates(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get admin-published experiment templates available for class binding."""
    if current_user.role not in ["teacher", "admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only teachers and admins can view experiment templates",
        )

    return {
        "templates": await research_config_service.list_available_template_options(current_user)
    }


@router.post("", response_model=CourseResponse, status_code=status.HTTP_201_CREATED)
async def create_course(
    course_data: CourseCreateRequest,
    current_user: User = Depends(get_current_user),
) -> CourseResponse:
    """Create a new course (Teacher only)."""
    if current_user.role not in ["teacher", "admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only teachers can create courses",
        )

    # Generate unique invite code
    invite_code = generate_invite_code()
    while await Course.find_one(Course.invite_code == invite_code):
        invite_code = generate_invite_code()

    new_course = Course(
        name=course_data.name,
        teacher_id=str(current_user.id),
        semester=course_data.semester,
        invite_code=invite_code,
        description=course_data.description,
        initial_task_document_title=course_data.initial_task_document_title,
        initial_task_document_content=course_data.initial_task_document_content,
    )
    if course_data.experiment_template_key:
        binding = await research_config_service.resolve_template_binding(course_data.experiment_template_key, current_user)
        if not binding:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Experiment template is unavailable or not assigned to this teacher",
            )
        research_config_service.apply_binding_to_course(new_course, binding)
    await new_course.insert()

    return CourseResponse(
        id=str(new_course.id),
        name=new_course.name,
        teacher_id=new_course.teacher_id,
        semester=new_course.semester,
        invite_code=new_course.invite_code,
        students=new_course.students,
        description=new_course.description,
        experiment_template_key=new_course.experiment_template_key,
        experiment_template_label=new_course.experiment_template_label,
        experiment_template_release_id=new_course.experiment_template_release_id,
        experiment_template_release_note=new_course.experiment_template_release_note,
        experiment_template_source=new_course.experiment_template_source,
        experiment_template_bound_at=new_course.experiment_template_bound_at,
        initial_task_document_title=new_course.initial_task_document_title,
        initial_task_document_content=new_course.initial_task_document_content,
        created_at=new_course.created_at,
        updated_at=new_course.updated_at,
    )


@router.get("/{course_id}", response_model=CourseResponse)
async def get_course(
    course_id: str,
    current_user: User = Depends(get_current_user),
) -> CourseResponse:
    """Get course details."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    if not has_course_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this course",
        )

    return CourseResponse(
        id=str(course.id),
        name=course.name,
        teacher_id=course.teacher_id,
        semester=course.semester,
        invite_code=course.invite_code,
        students=course.students,
        description=course.description,
        experiment_template_key=course.experiment_template_key,
        experiment_template_label=course.experiment_template_label,
        experiment_template_release_id=course.experiment_template_release_id,
        experiment_template_release_note=course.experiment_template_release_note,
        experiment_template_source=course.experiment_template_source,
        experiment_template_bound_at=course.experiment_template_bound_at,
        initial_task_document_title=course.initial_task_document_title,
        initial_task_document_content=course.initial_task_document_content,
        created_at=course.created_at,
        updated_at=course.updated_at,
    )


@router.put("/{course_id}", response_model=CourseResponse)
async def update_course(
    course_id: str,
    course_data: CourseUpdateRequest,
    current_user: User = Depends(get_current_user),
) -> CourseResponse:
    """Update course (Teacher/Owner only)."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    # Check permission
    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only course owner can update course",
        )

    previous_initial_task_title = course.initial_task_document_title
    previous_initial_task_content = course.initial_task_document_content
    should_sync_initial_task_document = (
        "initial_task_document_title" in course_data.model_fields_set
        or "initial_task_document_content" in course_data.model_fields_set
    )

    if course_data.name:
        course.name = course_data.name
    if course_data.semester is not None:
        course.semester = course_data.semester
    if course_data.description is not None:
        course.description = course_data.description
    if "experiment_template_key" in course_data.model_fields_set:
        if course_data.experiment_template_key:
            binding = await research_config_service.resolve_template_binding(course_data.experiment_template_key, current_user)
            if not binding:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Experiment template is unavailable or not assigned to this teacher",
                )
            research_config_service.apply_binding_to_course(course, binding)
        else:
            research_config_service.clear_course_binding(course)
    if course_data.initial_task_document_title is not None:
        course.initial_task_document_title = course_data.initial_task_document_title
    if course_data.initial_task_document_content is not None:
        course.initial_task_document_content = course_data.initial_task_document_content
    course.updated_at = datetime.utcnow()

    await course.save_changes()

    if should_sync_initial_task_document:
        await project_service.sync_course_initial_task_documents(
            course,
            owner_id=str(current_user.id),
            previous_title=previous_initial_task_title,
            previous_content=previous_initial_task_content,
        )

    return CourseResponse(
        id=str(course.id),
        name=course.name,
        teacher_id=course.teacher_id,
        semester=course.semester,
        invite_code=course.invite_code,
        students=course.students,
        description=course.description,
        experiment_template_key=course.experiment_template_key,
        experiment_template_label=course.experiment_template_label,
        experiment_template_release_id=course.experiment_template_release_id,
        experiment_template_release_note=course.experiment_template_release_note,
        experiment_template_source=course.experiment_template_source,
        experiment_template_bound_at=course.experiment_template_bound_at,
        initial_task_document_title=course.initial_task_document_title,
        initial_task_document_content=course.initial_task_document_content,
        created_at=course.created_at,
        updated_at=course.updated_at,
    )


async def _get_course_for_ai_configuration(
    course_id: PydanticObjectId,
    current_user: User = Depends(get_current_user),
) -> Course:
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    if current_user.role != "admin" and not (
        current_user.role == "teacher" and course.teacher_id == str(current_user.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the owning teacher or an admin can access course AI configuration",
        )
    return course


@router.get("/{course_id}/ai-settings", response_model=CourseAISettingsResponse)
async def get_course_ai_settings(
    course: Course = Depends(_get_course_for_ai_configuration),
) -> CourseAISettingsResponse:
    return CourseAISettingsResponse(settings=course.ai_settings)


@router.put("/{course_id}/ai-settings", response_model=CourseAISettingsResponse)
async def update_course_ai_settings(
    settings: CourseAISettings,
    course: Course = Depends(_get_course_for_ai_configuration),
) -> CourseAISettingsResponse:
    result = await Course.find_one({"_id": course.id}).set(
        {"ai_settings": settings.model_dump(), "updated_at": datetime.utcnow()},
    )
    if not result.matched_count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return CourseAISettingsResponse(settings=settings)


@router.get("/{course_id}/web-search-policy", response_model=CourseWebSearchPolicyResponse)
async def get_course_web_search_policy(
    course: Course = Depends(_get_course_for_ai_configuration),
) -> CourseWebSearchPolicyResponse:
    return CourseWebSearchPolicyResponse(
        policy=course.web_search_policy,
        platform_ready=await web_search_service.platform_readiness(),
    )


@router.put("/{course_id}/web-search-policy", response_model=CourseWebSearchPolicyResponse)
async def update_course_web_search_policy(
    policy: CourseWebSearchPolicy,
    course: Course = Depends(_get_course_for_ai_configuration),
) -> CourseWebSearchPolicyResponse:
    readiness = await web_search_service.platform_readiness()
    result = await Course.find_one({"_id": course.id, "teacher_id": course.teacher_id}).set(
        {"web_search_policy": policy.model_dump(), "updated_at": datetime.utcnow()},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Course no longer available")
    return CourseWebSearchPolicyResponse(policy=policy, platform_ready=readiness)


@router.get("/{course_id}/learning-design", response_model=LearningDesignResponse)
async def get_course_learning_design(
    course: Course = Depends(_get_course_for_ai_configuration),
) -> LearningDesignResponse:
    return LearningDesignResponse(design=course.learning_design)


@router.get("/{course_id}/learning-design/models", response_model=LearningDesignModelsResponse)
async def get_course_learning_design_models(
    course: Course = Depends(_get_course_for_ai_configuration),
) -> LearningDesignModelsResponse:
    return LearningDesignModelsResponse(models=await list_course_model_choices(course))


@router.put("/{course_id}/learning-design", response_model=LearningDesignResponse)
async def update_course_learning_design(
    design: LearningDesign,
    course: Course = Depends(_get_course_for_ai_configuration),
    expected_revision: str | None = Query(default=None, max_length=80),
) -> LearningDesignResponse:
    _check_design_revision(course, expected_revision)
    try:
        await validate_course_model_assignments(course, design.model_assignments)
    except CourseModelUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    snapshot = DesignSnapshot.from_design(design)
    if not await publish_design(course, snapshot):
        raise HTTPException(status_code=409, detail="Learning design has changed; reload the course")
    return LearningDesignResponse(design=snapshot)


def _check_design_revision(course: Course, expected_revision: str | None) -> None:
    if expected_revision is not None and (expected_revision or None) != current_revision(course):
        raise HTTPException(status_code=409, detail="Learning design has changed; reload the course")


@router.get("/{course_id}/learning-design/revisions", response_model=LearningDesignHistoryResponse)
async def list_course_design_revisions(
    course: Course = Depends(_get_course_for_ai_configuration),
    skip: int = Query(default=0, ge=0),
) -> LearningDesignHistoryResponse:
    page_size = 12
    archive = await CourseDesignRevision.find({
        "course_id": str(course.id), "design.revision": {"$ne": current_revision(course)},
    }).sort("-published_at", "-_id").skip(skip).limit(page_size + 1).to_list()
    revisions = [
        revision_info(row.design, row.published_at, row.restored_from) for row in archive[:page_size]
    ]
    if not skip and course.learning_design:
        revisions.insert(0, revision_info(
            course.learning_design, course.learning_design_published_at, course.learning_design_restored_from,
        ))
    return LearningDesignHistoryResponse(
        revisions=revisions, next_skip=skip + page_size if len(archive) > page_size else None,
    )


@router.get("/{course_id}/learning-design/revisions/{revision}", response_model=LearningDesignResponse)
async def get_course_design_revision(
    revision: str, course: Course = Depends(_get_course_for_ai_configuration),
) -> LearningDesignResponse:
    snapshot = await find_revision(course, revision)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Learning design revision not found")
    return LearningDesignResponse(design=snapshot)


@router.post("/{course_id}/learning-design/revisions/{revision}/restore", response_model=LearningDesignResponse)
async def restore_course_design_revision(
    revision: str,
    expected_revision: str = Query(max_length=80),
    course: Course = Depends(_get_course_for_ai_configuration),
) -> LearningDesignResponse:
    _check_design_revision(course, expected_revision)
    if revision == current_revision(course):
        raise HTTPException(status_code=409, detail="Learning design revision is already current")
    snapshot = await find_revision(course, revision)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Learning design revision not found")
    try:
        await validate_course_model_assignments(course, snapshot.model_assignments)
    except CourseModelUnavailable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    restored = DesignSnapshot.from_design(snapshot)
    if not await publish_design(course, restored, restored_from=revision):
        raise HTTPException(status_code=409, detail="Learning design has changed; reload the course")
    return LearningDesignResponse(design=restored)


@router.get("/{course_id}/learning-design/groups", response_model=LearningDesignGroupsResponse)
async def list_course_design_groups(
    course: Course = Depends(_get_course_for_ai_configuration),
    skip: int = Query(default=0, ge=0),
) -> LearningDesignGroupsResponse:
    page_size = 25
    rows = await Project.get_motor_collection().find(
        {"course_id": str(course.id), "is_template": {"$ne": True}, "is_archived": {"$ne": True}},
        {"name": 1, "experiment_version.learning_design.revision": 1,
         "experiment_version.learning_design_applications": {"$slice": -1}},
    ).sort([("name", 1), ("_id", 1)]).skip(skip).limit(page_size + 1).to_list(length=page_size + 1)
    groups = []
    for row in rows[:page_size]:
        version = row.get("experiment_version") or {}
        revision = (version.get("learning_design") or {}).get("revision")
        last = next(iter(version.get("learning_design_applications") or []), {})
        groups.append(LearningDesignGroup(
            id=str(row["_id"]), name=row["name"], revision=revision,
            effective_at=utc_isoformat(last.get("effective_at")) if last.get("revision") == revision else None,
        ))
    return LearningDesignGroupsResponse(groups=groups, next_skip=skip + page_size if len(rows) > page_size else None)


@router.post(
    "/{course_id}/learning-design/projects/{project_id}",
    response_model=ApplyLearningDesignResponse,
)
async def apply_course_learning_design(
    project_id: PydanticObjectId,
    course: Course = Depends(_get_course_for_ai_configuration),
    current_user: User = Depends(get_current_user),
    expected_revision: str | None = Query(default=None, max_length=80),
) -> ApplyLearningDesignResponse:
    _check_design_revision(course, expected_revision)
    snapshot = course.learning_design
    if snapshot is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No saved learning design")
    try:
        await validate_course_model_assignments(course, snapshot.model_assignments)
    except CourseModelUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if not await project_service.apply_course_learning_design(course, project_id, snapshot, str(current_user.id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active course group not found")
    return ApplyLearningDesignResponse(project_id=str(project_id), revision=snapshot.revision)


@router.delete("/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_course(
    course_id: str,
    current_user: User = Depends(get_current_user),
) -> None:
    """Delete course (Teacher/Owner only)."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    # Check permission
    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only course owner can delete course",
        )

    await course.delete()


@router.post("/join", status_code=status.HTTP_200_OK)
async def join_course(
    join_data: CourseJoinRequest,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Join a course using invite code (Student only)."""
    if current_user.role != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only students can join courses",
        )

    # Find course by invite code
    course = await Course.find_one(Course.invite_code == join_data.invite_code)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid invite code",
        )

    # Check if already a member
    if str(current_user.id) in course.students:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You are already a member of this course",
        )
    if current_user.class_id and current_user.class_id != str(course.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You already belong to another class",
        )

    # Add student to course
    course.students.append(str(current_user.id))
    await course.save_changes()

    # The auth dependency returns a lightweight user object, so persist through
    # the repository model instead of mutating the dependency object directly.
    student = await User.get(str(current_user.id))
    if not student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student not found",
        )
    student.class_id = str(course.id)
    await student.save()

    return {"message": "Successfully joined course", "course_id": str(course.id)}


@router.get("/{course_id}/students")
async def get_course_students(
    course_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get course students list."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have access to this course",
        )

    # Get student details
    from app.repositories.user import User

    students = []
    for student_id in course.students:
        student = await User.get(student_id)
        if student:
            students.append(
                {
                    "id": str(student.id),
                    "username": student.username,
                    "email": student.email,
                    "student_number": student.student_number,
                    "avatar_url": student.avatar_url,
                }
            )

    return {"students": students}


@router.post("/{course_id}/students")
async def add_student_to_course(
    course_id: str,
    student_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Add student to course (Teacher only)."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    # Check permission
    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only course owner can add students",
        )

    from app.repositories.user import User as UserModel

    student = await UserModel.get(student_id)
    if not student or student.role != "student":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student not found",
        )
    if not student.student_number:
        raise HTTPException(status_code=400, detail="请先使用学号导入学生。")

    if student.class_id and student.class_id != str(course.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student already belongs to another class",
        )

    # Check if already a member
    if student_id in course.students:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student is already a member of this course",
        )

    # Add student
    course.students.append(student_id)
    await course.save_changes()
    student.class_id = str(course.id)
    await student.save()

    return {"message": "Student added successfully"}


@router.post("/{course_id}/students/bulk-import", response_model=CourseStudentImportResponse)
async def bulk_import_students_to_course(
    course_id: str,
    import_data: CourseStudentImportRequest,
    current_user: User = Depends(get_current_user),
) -> CourseStudentImportResponse:
    """Create/link student accounts and add them to a teacher-owned course."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only course owner can import students",
        )

    results: list[CourseStudentImportRowResult] = []
    seen_numbers: set[str] = set()
    member_ids = set(course.students)
    added_ids: list[str] = []
    course_id = str(course.id)
    counts = dict.fromkeys(("created", "linked", "skipped", "failed"), 0)

    for row, item in enumerate(import_data.students, start=1):
        username = item.username.strip()
        number = item.student_number.strip()
        user_id = None
        try:
            number = normalize_student_number(number)
            if not username:
                raise ValueError
        except ValueError:
            outcome, message = "failed", "请填写姓名和有效学号（1–40 位字母、数字、- 或 _）"
        else:
            if number in seen_numbers:
                outcome, message = "skipped", "同一批次学号重复，已跳过"
            else:
                seen_numbers.add(number)
                try:
                    user = await User.find_one(User.student_number == number)
                    if user and (user.role != "student" or (user.class_id and user.class_id != course_id)):
                        outcome, message = "failed", "该学号已使用，无法加入本班"
                    elif user and (not user.is_active or user.is_banned):
                        outcome, message = "failed", "该学生账号不可用"
                    elif user and user.class_id == course_id and str(user.id) in member_ids:
                        outcome, message, user_id = "skipped", "学生已在本班", str(user.id)
                    else:
                        if user is None:
                            user = await User(
                                username=username, email="", password_hash="", role="student",
                                student_number=number, class_id=course_id,
                            ).insert()
                            outcome, message = "created", "已导入，可以使用学号登录"
                        else:
                            if user.class_id != course_id:
                                result = await User.find_one({"_id": user.id, "class_id": None}).update(
                                    {"$set": {"class_id": course_id, "updated_at": datetime.utcnow()}},
                                )
                                if not result.modified_count:
                                    raise DuplicateKeyError("Student enrollment was claimed concurrently")
                            outcome, message = "linked", "已加入本班，可以使用学号登录"
                        user_id = str(user.id)
                        added_ids.append(user_id)
                        member_ids.add(user_id)
                except DuplicateKeyError:
                    outcome, message = "failed", "该学号已被使用，请刷新名单后重试"
                except Exception:
                    logging.getLogger(__name__).exception("Student import row could not be saved")
                    outcome, message = "failed", "导入未完成，请稍后重试"
        counts[outcome] += 1
        results.append(CourseStudentImportRowResult(
            row=row, username=username, student_number=number, status=outcome, message=message, user_id=user_id,
        ))

    if added_ids:
        await course.update({
            "$addToSet": {"students": {"$each": added_ids}},
            "$set": {"updated_at": datetime.utcnow()},
        })

    return CourseStudentImportResponse(
        created_count=counts["created"],
        linked_count=counts["linked"],
        skipped_count=counts["skipped"],
        failed_count=counts["failed"],
        results=results,
    )


@router.delete("/{course_id}/students/{student_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_student_from_course(
    course_id: str,
    student_id: str,
    current_user: User = Depends(get_current_user),
) -> None:
    """Remove student from course (Teacher only)."""
    course = await Course.get(course_id)
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )

    # Check permission
    if not has_course_manage_access(current_user, course):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only course owner can remove students",
        )

    course_id = str(course.id)
    student = await User.get(student_id)
    if student_id in course.students:
        course.students.remove(student_id)
        await course.save_changes()
    if student and student.role != "student":
        return
    if student and student.class_id == course_id:
        student.class_id = None
        await student.save()

    # Project access is granted independently of the course roster.
    projects = await Project.find(
        {
            "course_id": course_id,
            "$or": [{"owner_id": student_id}, {"members.user_id": student_id}],
        }
    ).to_list()
    for project in projects:
        if project.owner_id == student_id:
            project.owner_id = course.teacher_id
        await project_service.remove_project_membership(project, student_id)
