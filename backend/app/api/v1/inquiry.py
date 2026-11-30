"""Inquiry space snapshot API routes."""

import base64
import logging
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.v1.auth import get_current_user
from app.core.datetime_utils import utc_isoformat
from app.core.permissions import can_edit_project_content, check_project_member_permission
from app.core.schemas.inquiry_board import BoardMutation
from app.repositories.project import Project
from app.repositories.resource import Resource
from app.repositories.user import User
from app.services.inquiry_service import BoardTooLarge, BoardWriteBusy, inquiry_service

router = APIRouter(prefix="/inquiry", tags=["inquiry"])
logger = logging.getLogger(__name__)


async def _board_project(project_id: str, user: User) -> Project:
    project = await Project.get(project_id) if ObjectId.is_valid(project_id) else None
    if not project:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if (
        user.role == "student" and project.course_id is not None and project.course_id != user.class_id
    ) or not await check_project_member_permission(user, project):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No permission")
    return project


async def _can_edit_board(project: Project, user: User) -> bool:
    return not project.is_archived and await can_edit_project_content(user, project)


def _board_response(snapshot, *, can_edit: bool, known_version: int | None = None) -> dict:
    version = snapshot.snapshot_version if snapshot else 0
    return {
        "version": version,
        "updated_at": utc_isoformat(snapshot.created_at) if snapshot else None,
        "can_edit": can_edit,
        "board": inquiry_service.read_board(snapshot) if version != known_version else None,
    }


@router.get("/projects/{project_id}/board")
async def get_board(
    project_id: str,
    known_version: int | None = Query(None, ge=0),
    current_user: User = Depends(get_current_user),
) -> dict:
    project = await _board_project(project_id, current_user)
    snapshot = await inquiry_service.load_latest_snapshot_record(project_id)
    return _board_response(snapshot, can_edit=await _can_edit_board(project, current_user), known_version=known_version)


@router.post("/projects/{project_id}/board")
async def change_board(
    project_id: str,
    mutation: BoardMutation,
    current_user: User = Depends(get_current_user),
) -> dict:
    project = await _board_project(project_id, current_user)
    if not await _can_edit_board(project, current_user):
        raise HTTPException(status_code=403, detail="Board is read-only")

    image_ids = {
        ObjectId(change.data.imageUrl.split("/")[-2])
        for change in mutation.changes
        if change.action in {"node_create", "node_update", "card_create"} and change.data and change.data.imageUrl
    }
    if image_ids:
        images = await Resource.find({
            "_id": {"$in": list(image_ids)}, "project_id": project_id,
            "mime_type": {"$in": ["image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"]},
        }).to_list()
        if len(images) != len(image_ids):
            raise HTTPException(status_code=422, detail="Board images must belong to this group")

    version = project.experiment_version or {}
    stage_id, version_name = version.get("current_stage"), version.get("version_name")
    try:
        snapshot = await inquiry_service.change_board(
            project_id, mutation, str(current_user.id), current_user.username,
            stage_id=stage_id if isinstance(stage_id, str) else None,
            experiment_version_id=version_name if isinstance(version_name, str) else None,
            actor_type=current_user.role,
        )
    except BoardTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except BoardWriteBusy as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Peers pull the authorized revision; no uncommitted client payload is broadcast.
    try:
        from app.websocket.socketio_server import sio

        room_id = f"inquiry:{project_id}"
        await sio.emit("operation", {
            "id": f"board:{project_id}:{snapshot.snapshot_version}", "module": "inquiry", "type": "update",
            "roomId": room_id, "version": snapshot.snapshot_version, "data": {"board_version": snapshot.snapshot_version},
        }, room=room_id)
    except Exception:
        logger.warning("Board revision %s saved but notification failed", project_id, exc_info=True)
    return _board_response(snapshot, can_edit=True)

@router.get(
    "/projects/{project_id}/snapshot",
    summary="Get Latest Inquiry Snapshot",
    responses={
        200: {"description": "Snapshot retrieved successfully"},
        403: {"description": "Insufficient permissions"},
        404: {"description": "Project not found or no snapshot available"}
    }
)
async def get_inquiry_snapshot(
    project_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get latest inquiry space snapshot."""
    await _board_project(project_id, current_user)

    try:
        snapshot = await inquiry_service.load_latest_snapshot_record(project_id)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

    if not snapshot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No snapshot found")

    snapshot_data = inquiry_service.decode_snapshot_data(snapshot)

    return {
        "project_id": project_id,
        "snapshot_id": str(snapshot.id),
        "data": base64.b64encode(snapshot_data).decode("utf-8"),
        "version": snapshot.snapshot_version,
        "updated_at": utc_isoformat(snapshot.created_at),
        "updated_by": snapshot.created_by,
    }

@router.post(
    "/projects/{project_id}/snapshot",
    summary="Save Inquiry Snapshot",
)
async def save_inquiry_snapshot(
    project_id: str,
    current_user: User = Depends(get_current_user),
) -> dict:
    """Protect committed changes from outdated tabs using full snapshot writes."""
    await _board_project(project_id, current_user)
    raise HTTPException(status_code=409, detail="Reload to edit the shared board")
