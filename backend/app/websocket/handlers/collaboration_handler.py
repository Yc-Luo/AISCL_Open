"""Collaboration handler for Socket.IO events (Whiteboard, Document, Inquiry)."""

import logging
from typing import Dict, Any, Optional
import base64
from datetime import datetime
from hashlib import sha256

from bson import ObjectId
from app.core.db.mongodb import mongodb
from app.services.collaboration_service import collaboration_service

logger = logging.getLogger(__name__)

async def unload_resources(room_id: str):
    """
    Unload resources for a collaborative room.
    """
    logger.info(f"Unloading resources for room: {room_id}")
    # Placeholder for potential memory cleanup or final sync check
    pass

async def sync_yjs_state(sio, sid, room_id: str, module: str):
    """
    Trigger synchronization of Yjs state for a joining user.
    """
    logger.info(f"Syncing Yjs state for user {sid} in room {room_id} (module: {module})")
    
    state_data: Optional[bytes] = None
    
    try:
        if module == "inquiry":
            # The inquiry room carries committed revision notifications, not editable snapshots.
            await sio.emit('sync_ready', {'room_id': room_id, 'module': module}, room=sid)
            return
        elif module == "document":
            state_data = await collaboration_service.load_latest_snapshot(room_id.removeprefix("doc:"), "document")
        
        if state_data:
            # Base64 encode for transmission
            encoded_state = base64.b64encode(state_data).decode("utf-8")
            await sio.emit('room-state', {
                'roomId': room_id,
                'module': module,
                'state': encoded_state,
                'isInitial': True
            }, room=sid)
            logger.info(f"[Sync] Sent authoritative state to {sid} for room {room_id}")
        else:
            # Fallback for new empty rooms
            await sio.emit('sync_ready', {'room_id': room_id, 'module': module}, room=sid)
            
    except Exception as e:
        logger.error(f"[Sync Error] Failed to sync state for {room_id}: {e}")

async def handle_collaboration_op(sio, sid, data: Dict[str, Any], user_id: str, module: str = "whiteboard"):
    """
    Handle general collaboration operations (Yjs awareness, updates, etc).
    Modules: whiteboard, document, inquiry
    """
    if module == "inquiry":
        return
    # Broadcast to room
    room_id = data.get("room_id") or data.get("roomId")
    if not room_id:
        logger.warning(f"Collaboration op from {user_id} has no room_id: {data}")
        return

    # Ensure prefix consistency if module is known
    # Note: frontend usually sends with prefix, but let's be robust
    if module == "inquiry" and not room_id.startswith("inquiry:"):
        room_id = f"inquiry:{room_id}"
    elif module == "document" and not room_id.startswith("doc:"):
        room_id = f"doc:{room_id}"
    elif (module == "whiteboard" or module == "collaboration") and not room_id.startswith("project:"):
        room_id = f"project:{room_id}"

    # Get members for debugging
    try:
        # In python-socketio async server, rooms are managed in the manager
        # This is a bit internal but useful for debugging
        participants = sio.manager.get_participants("/", room_id)
        participant_count = 0
        for _ in participants:
            participant_count += 1
        
        logger.info(f"Op from {user_id} (sid: {sid}) in {room_id} (module: {module}). Room participants: {participant_count}")
    except Exception:
        logger.info(f"Op from {user_id} in {room_id} (module: {module})")
    
    # CRITICAL: Ensure data.roomId matches the prefixed room_id for frontend matching
    data["roomId"] = room_id

    if module == "document" and data.get("type") in {"update", "sync-step-2"}:
        payload = data.get("data") or {}
        update_blob = payload.get("update")
        if not isinstance(update_blob, str) or not update_blob:
            raise ValueError("Missing Yjs document update")
        required_clocks = payload.get("stateVectorClocks")
        if required_clocks is not None and (
            not isinstance(required_clocks, list)
            or any(
                not isinstance(pair, list) or len(pair) != 2
                or any(type(value) is not int or value < 0 for value in pair)
                for pair in required_clocks
            )
        ):
            raise ValueError("Invalid Yjs state vector")
        doc_id = room_id.removeprefix("doc:")
        update = base64.b64decode(update_blob, validate=True)
        saved, _ = await collaboration_service.persist_document(doc_id, update, required_clocks=required_clocks)
        if saved is None:
            raise LookupError("Document no longer exists")
        op_id = data.get("id")
        event_id = (
            ObjectId(sha256(f"{doc_id}\0{user_id}\0{op_id}".encode()).digest()[:12])
            if op_id else ObjectId()
        )
        await mongodb.get_database()["document_update_stream"].update_one(
            {"_id": event_id}, {"$setOnInsert": {
                "timestamp": datetime.utcnow(),
                "document_id": doc_id,
                "room_id": room_id,
                "user_id": user_id,
                "operation_id": op_id,
                "operation_type": data.get("type"),
                "client_id": data.get("clientId"),
                "payload_size": len(update_blob),
                "update": update_blob,
            }}, upsert=True,
        )
    
    # Broadcast as a unified operation to support SyncService on the frontend
    await sio.emit("operation", data, room=room_id, skip_sid=sid)
