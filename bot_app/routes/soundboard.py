from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query

from ..schemas import (
    SoundboardBlockUserRequest,
    SoundboardPanelConfigRequest,
    SoundboardProfileSyncRequest,
)
from ..soundboard_panel import SoundboardPanelError, soundboard_panel_manager
from .deps import verify_api_key

router = APIRouter()


@router.get("/api/soundboard/panel")
async def get_soundboard_panel_status(
    guild_id: Optional[str] = Query(default=None),
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    return soundboard_panel_manager.get_panel_status_payload(guild_id_override=guild_id)


@router.post("/api/soundboard/profile")
async def sync_soundboard_profile(
    req: SoundboardProfileSyncRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    summary = soundboard_panel_manager.sync_profile_state(
        profiles=req.profiles,
        active_profile_id=req.activeProfileId,
        active_profile_name=req.activeProfileName,
    )
    refreshed = await soundboard_panel_manager.refresh_live_panel(reason="profile_sync")
    return {
        "status": "synced",
        **summary,
        "panelRefreshed": refreshed,
        "panel": soundboard_panel_manager.get_panel_status_payload(),
    }


@router.post("/api/soundboard/panel")
async def post_or_update_soundboard_panel(
    req: SoundboardPanelConfigRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    try:
        result = await soundboard_panel_manager.post_or_update_panel(
            guild_id=req.guildId,
            channel_id=req.channelId,
            thread_log_enabled=req.threadLogEnabled,
        )
    except SoundboardPanelError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return {
        **result,
        "panel": soundboard_panel_manager.get_panel_status_payload(guild_id_override=req.guildId),
    }


@router.post("/api/soundboard/panel/refresh")
async def refresh_soundboard_panel(
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    refreshed = await soundboard_panel_manager.refresh_live_panel(reason="manual_refresh")
    if not refreshed:
        raise HTTPException(
            status_code=409,
            detail="No live Discord Soundboard panel to refresh (or Bot is disconnected / message deleted). Use Post / Update Panel.",
        )
    return {
        "status": "refreshed",
        "panel": soundboard_panel_manager.get_panel_status_payload(),
    }


@router.delete("/api/soundboard/panel")
async def delete_soundboard_panel(
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    res = await soundboard_panel_manager.remove_panel()
    return {
        **res,
        "panel": soundboard_panel_manager.get_panel_status_payload(),
    }


@router.post("/api/soundboard/block")
async def block_soundboard_user(
    req: SoundboardBlockUserRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    try:
        entry = soundboard_panel_manager.block_user(
            user_id=req.userId,
            display_name=req.displayName or "",
            reason=req.reason or "",
            blocked_by="Bot Gateway UI",
        )
    except SoundboardPanelError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return {
        "status": "blocked",
        "entry": entry,
        "blockedUsers": soundboard_panel_manager.list_blocked_users(),
    }


@router.delete("/api/soundboard/block/{user_id}")
async def unblock_soundboard_user(
    user_id: str,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    removed = soundboard_panel_manager.unblock_user(user_id)
    return {
        "status": "unblocked" if removed else "not_found",
        "userId": user_id,
        "blockedUsers": soundboard_panel_manager.list_blocked_users(),
    }
