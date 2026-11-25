from typing import Optional

import discord
from fastapi import APIRouter, Header, HTTPException, Query

from ..audio import browser_stream_manager, mixer
from ..dave_patch import detach_raw_udp_probe
from ..discord_client import bot
from ..identity import bot_identity
from ..role_sync import role_sync_manager
from ..schemas import BotIdentitySyncRequest, NotifyRequest, TestWebhookRequest
from ..settings import bot_config, logger, runtime_state
from ..telemetry import bot_telemetry
from ..text_chat import build_text_chat_options_payload
from ..webhooks import handle_reminder_due, handle_transcript, post_discord_webhook_payload
from .deps import build_role_sync_options_payload, verify_api_key

router = APIRouter()


@router.post("/api/bot/identity")
async def sync_bot_identity_endpoint(
    req: BotIdentitySyncRequest,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    return await bot_identity.apply_identity(
        profile_id=req.profileId or "",
        profile_name=req.profileName or "",
        nickname=req.nickname or "",
        avatar_data=req.avatarData,
        avatar_url=req.avatarUrl,
        reset_avatar=bool(req.resetAvatar),
        guild_id=req.guildId,
    )


@router.post("/api/guilds/{guild_id}/leave")
async def leave_discord_guild(
    guild_id: str,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    if not bot.is_ready():
        raise HTTPException(status_code=409, detail="Discord gateway is not connected yet.")
    if not guild_id.isdigit():
        raise HTTPException(status_code=400, detail="Invalid Discord server ID.")

    target_id = int(guild_id)
    guild = discord.utils.get(bot.guilds, id=target_id)
    if guild is None:
        raise HTTPException(status_code=404, detail="Bot is not currently connected to that server.")

    guild_name = guild.name
    vc = bot.get_connected_vc()
    if vc and vc.guild and vc.guild.id == target_id:
        try:
            await browser_stream_manager.stop_active("guild_leave")
            mixer.stop_all()
            try:
                setattr(vc, "_resonance_want_listening", False)
            except Exception:
                pass
            detach_raw_udp_probe(vc)
            if vc.is_listening():
                vc.stop_listening()
            await vc.disconnect(force=True)
        except Exception as exc:
            logger.warning("VC cleanup before leaving guild %s raised: %s", guild_name, exc)
        finally:
            bot.active_vc = None

    try:
        await guild.leave()
    except Exception as exc:
        logger.exception("Failed to leave guild '%s' (%s)", guild_name, target_id)
        bot_telemetry.emit("DISCORD", f"Failed to leave server '{guild_name}': {exc}", "ERROR")
        raise HTTPException(status_code=500, detail=f"Failed to leave server: {exc}")

    if runtime_state.auto_detected_guild_id == str(target_id):
        runtime_state.auto_detected_guild_id = None
    remaining = [g for g in bot.guilds if g.id != target_id]
    if remaining and not runtime_state.auto_detected_guild_id:
        runtime_state.auto_detected_guild_id = str(remaining[0].id)

    bot_telemetry.emit(
        "DISCORD",
        f"Left server '{guild_name}' (ID: {target_id}) via Bot Gateway UI",
        "WARN",
    )
    return {
        "status": "left",
        "guildId": str(target_id),
        "guildName": guild_name,
        "remainingGuilds": len(remaining),
    }


@router.post("/api/notify")
async def post_notification(
    req: NotifyRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    if req.event == "reminder.due":
        await handle_reminder_due(req.data)
        return {"status": "dispatched", "event": req.event}
    elif req.event == "transcript":
        await handle_transcript(req.data)
        return {"status": "dispatched", "event": req.event}
    return {"status": "ignored", "event": req.event}


@router.get("/api/members")
async def list_known_members(
    guild_id: Optional[str] = Query(default=None),
    limit: int = Query(default=1000, ge=1, le=5000),
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    vc = bot.get_connected_vc()
    return {
        "botReady": bot.is_ready(),
        "vcConnected": vc is not None,
        "guildId": str(vc.guild.id) if (vc and vc.guild) else None,
        "channelId": str(vc.channel.id) if (vc and vc.channel) else None,
        "membersIntentEnabled": bool(getattr(getattr(bot, "intents", None), "members", False)),
        "members": bot.collect_known_members(guild_id=guild_id, limit=limit),
    }


@router.get("/api/role-sync/options")
async def get_role_sync_options(
    guild_id: Optional[str] = Query(default=None),
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    return build_role_sync_options_payload(guild_id)


@router.post("/api/role-sync/sync")
async def sync_vc_roles_now(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    if not bot.is_ready():
        raise HTTPException(status_code=409, detail="Discord gateway is not connected yet.")
    result = await role_sync_manager.reconcile_all(reason="manual_sync")
    return {
        "status": "ok",
        "result": result,
        "options": build_role_sync_options_payload(),
    }


@router.get("/api/text-chat/options")
async def get_text_chat_options(
    guild_id: Optional[str] = Query(default=None),
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    return build_text_chat_options_payload(bot, guild_id=guild_id)


@router.post("/api/webhooks/test")
async def test_webhook(
    req: TestWebhookRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    url = (req.webhook_url or "").strip()
    if not url:
        if req.target == "reminder":
            url = bot_config.get("reminder_webhook_url") or bot_config.get("discord_webhook_url")
        else:
            url = bot_config.get("discord_webhook_url")
    if not url:
        raise HTTPException(status_code=400, detail="No webhook URL configured to test")

    if req.target == "reminder":
        rem_user, rem_avatar = await bot_identity.get_reminder_webhook_identity()
        payload = {
            "content": "⏰ **[TEST PING]** — Resonance Reminder Alert",
            "username": rem_user,
            "embeds": [{
                "title": "⏰ Reminder #TEST",
                "description": "**This is a test notification from the Resonance Discord Bot gateway.**",
                "color": 0x10B981,
                "fields": [
                    {"name": "Status", "value": "✓ Connected & Verified", "inline": True},
                    {"name": "Delivery", "value": "Discord Reminder Webhook", "inline": True},
                ],
                "footer": {"text": "Resonance Reminder Gateway • Test Ping"},
            }],
        }
        if rem_avatar:
            payload["avatar_url"] = rem_avatar
    else:
        wh_user, wh_avatar = bot_identity.get_transcript_webhook_identity()
        payload = {
            "content": "-# 💬 **[TEST PING]** VC Transcript test ping from Resonance Discord Bot.",
            "username": wh_user,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar

    ok = await post_discord_webhook_payload(url, payload)
    if not ok:
        bot_telemetry.emit("WEBHOOK", f"Test ping to {req.target} webhook failed", "ERROR")
        raise HTTPException(status_code=502, detail="Webhook request failed. Check that the Discord webhook URL is valid.")
    bot_telemetry.emit("WEBHOOK", f"Test ping sent to {req.target} webhook", "INFO")
    return {"status": "ok", "message": f"Successfully sent test card to {req.target} webhook"}
