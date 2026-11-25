from typing import Optional

from fastapi import APIRouter, Header, HTTPException

from ..discord_client import bot
from ..schemas import VoiceJoinRequest
from ..vc_control import (
    VcControlError,
    find_voice_channel_by_id,
    join_voice_channel,
    leave_voice_channel,
    serialize_voice_channels,
)
from .deps import verify_api_key

router = APIRouter()


@router.get("/api/voice/channels")
async def list_voice_channels(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    return serialize_voice_channels()


@router.post("/api/voice/join")
async def join_voice_channel_endpoint(
    req: VoiceJoinRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    if not bot.is_ready():
        raise HTTPException(status_code=409, detail="Discord gateway is not connected yet.")

    raw_channel_id = (req.channelId or "").strip()
    if not raw_channel_id.isdigit():
        raise HTTPException(status_code=400, detail="Invalid Discord voice channel ID.")

    target_channel = find_voice_channel_by_id(int(raw_channel_id))
    if target_channel is None:
        raise HTTPException(status_code=404, detail="Voice channel not found in any connected server.")

    try:
        return await join_voice_channel(
            target_channel,
            actor="Bot Gateway UI",
            notify_members=True,
        )
    except VcControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.post("/api/voice/leave")
async def leave_voice_channel_endpoint(
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    if not bot.is_ready() and bot.get_connected_vc() is None:
        raise HTTPException(status_code=409, detail="Discord gateway is not connected yet.")

    try:
        return await leave_voice_channel(
            actor="Bot Gateway UI",
            reason="vc_leave_ui",
        )
    except VcControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
