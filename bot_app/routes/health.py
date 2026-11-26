import asyncio
import json
from typing import Optional

from discord.ext import voice_recv
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse

from ..audio import audio_hub, mixer, store
from ..dave_patch import detach_raw_udp_probe, get_vc_diag_snapshot
from ..discord_client import bot, resolve_bot_invite_url, serialize_guilds
from ..extensions import bot_extensions, is_hosted_mode
from ..gateway_diag import run_gateway_diagnostics
from ..identity import bot_identity
from ..settings import (
    DEFAULT_INVITE_PERMISSIONS,
    bot_config,
    get_discord_token,
    get_effective_guild_id,
    logger,
    runtime_state,
)
from ..telemetry import bot_telemetry
from ..vc_listener import ensure_listening, send_udp_pinhole_burst
from ..vc_stats import vc_rx_stats
from .deps import verify_api_key

router = APIRouter()


@router.get("/api/health")
async def health_check():
    vc = bot.get_connected_vc()
    bot_avatar = bot_identity.get_bot_avatar_url() or None
    invite_url, invite_source = resolve_bot_invite_url()
    guilds = serialize_guilds()
    effective_gid, gid_source = get_effective_guild_id()
    vc_members = (
        [str(m.id) for m in (getattr(vc.channel, "members", []) or []) if not getattr(m, "bot", False)]
        if (vc and vc.channel)
        else []
    )
    vc_diag = get_vc_diag_snapshot(vc)
    stream_snap = mixer.browser_stream_snapshot()
    token_val, token_source = get_discord_token()
    ws = getattr(bot, "ws", None)
    ws_connected = bool(ws is not None and not getattr(ws, "_closing", False))
    members_intent = (
        bot.members_intent_enabled()
        if hasattr(bot, "members_intent_enabled")
        else bool(getattr(getattr(bot, "intents", None), "members", False))
    )
    msg_content_intent = (
        bot.message_content_intent_enabled()
        if hasattr(bot, "message_content_intent_enabled")
        else bool(getattr(getattr(bot, "intents", None), "message_content", False))
    )
    return {
        "status": "ok",
        "botReady": bot.is_ready(),
        "hostedMode": is_hosted_mode(),
        "extensionLoaded": bot_extensions.is_loaded(),
        "discordTokenConfigured": bool(token_val),
        "discordTokenSource": token_source,
        "botUser": str(bot.user) if bot.user else None,
        "botAvatarUrl": bot_avatar,
        "botError": runtime_state.bot_error,
        "botWarning": runtime_state.bot_warning,
        "gatewayPhase": runtime_state.gateway_phase,
        "wsConnected": ws_connected,
        "membersIntentEnabled": members_intent,
        "messageContentIntentEnabled": msg_content_intent,
        "intentFallbackActive": runtime_state.intent_fallback_active,
        "messageContentFallbackActive": runtime_state.message_content_fallback_active,
        "lastCloseCode": runtime_state.last_close_code,
        "lastCloseReason": runtime_state.last_close_reason,
        "lastDisconnectAt": runtime_state.last_disconnect_at,
        "lastReadyAt": runtime_state.last_ready_at,
        "reconnectAttempts": runtime_state.reconnect_attempts,
        "lastGatewayProbe": runtime_state.last_gateway_probe,
        "botInviteUrl": invite_url,
        "inviteUrlSource": invite_source,
        "requiredPermissionsInt": DEFAULT_INVITE_PERMISSIONS,
        "effectiveGuildId": effective_gid,
        "guildIdSource": gid_source,
        "configuredGuildId": str(bot_config.get("discord_guild_id", "") or ""),
        "autoDetectedGuildId": runtime_state.auto_detected_guild_id,
        "configuredInviteUrl": str(bot_config.get("discord_bot_invite_url", "") or ""),
        "guildCount": len(guilds),
        "guilds": guilds,
        "vcConnected": vc is not None,
        "vcListening": bool(vc and vc.is_listening()),
        "vcMembers": vc_members,
        "ttsSpeaking": mixer.tts_queue_count() > 0,
        "activeAudioTracks": mixer.active_count(),
        "browserStreamActive": bool(stream_snap.get("active")),
        "browserStreamMuted": bool(stream_snap.get("muted")),
        "browserStreamSource": stream_snap.get("source"),
        "browserStreamBufferedMs": stream_snap.get("bufferedMs", 0),
        "browserStreamPackets": stream_snap.get("packetsIn", 0),
        "browserStreamDroppedFrames": stream_snap.get("droppedFrames", 0),
        "browserStreamVolume": stream_snap.get("volume", 1.0),
        "agentAudioConnected": audio_hub.has_clients(),
        "agentTranscriptionMuted": audio_hub.agent_transcription_muted,
        "channelId": str(vc.channel.id) if (vc and vc.channel) else None,
        "channelName": vc.channel.name if vc else None,
        "guildId": str(vc.guild.id) if (vc and vc.guild) else None,
        "cachedSounds": sum(1 for s in store.manifest.values() if s.get("cached")),
        "catalogCount": len(store.manifest),
        "activeIdentity": bot_identity.public_summary(),
        **vc_diag,
        **vc_rx_stats.snapshot(),
    }


@router.post("/api/gateway/diagnose")
async def diagnose_discord_gateway(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    return await run_gateway_diagnostics(bot)


@router.post("/api/gateway/reconnect")
async def reconnect_discord_gateway(
    try_members_intent: bool = True,
    try_message_content_intent: bool = True,
    x_api_key: Optional[str] = Header(default=None),
):
    verify_api_key(x_api_key)
    if not callable(runtime_state.ensure_discord_started):
        raise HTTPException(status_code=503, detail="Discord client lifecycle handler is unavailable.")
    bot_telemetry.emit(
        "DISCORD",
        f"Operator requested Discord Gateway reconnect (try_members_intent={bool(try_members_intent)}, try_message_content_intent={bool(try_message_content_intent)})",
        "INFO",
    )
    started = await runtime_state.ensure_discord_started(
        force_restart=True,
        members_intent=bool(try_members_intent),
        message_content_intent=bool(try_message_content_intent),
    )
    return {
        "status": "reconnecting" if started else "token_missing",
        "started": bool(started),
        "gatewayPhase": runtime_state.gateway_phase,
        "botError": runtime_state.bot_error,
    }


@router.get("/api/voice/diag")
async def voice_diagnostics(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    vc = bot.get_connected_vc()
    state = getattr(vc, "_connection", None) if vc is not None else None
    ssrc_map = getattr(vc, "_ssrc_to_id", None) if vc is not None else None
    return {
        "vcConnected": vc is not None,
        "channelId": str(vc.channel.id) if (vc and vc.channel) else None,
        "channelName": vc.channel.name if (vc and vc.channel) else None,
        "vcPlaying": bool(vc and vc.is_playing()),
        "vcListening": bool(vc and vc.is_listening()),
        "ssrcToUser": {str(k): str(v) for k, v in ssrc_map.items()} if isinstance(ssrc_map, dict) else {},
        "supportedModes": list(getattr(state, "supported_modes", ()) or ()) if state is not None else [],
        **get_vc_diag_snapshot(vc),
        **vc_rx_stats.snapshot(),
    }


@router.get("/api/logs")
async def get_bot_logs(limit: int = 500):
    return {"events": bot_telemetry.recent(limit)}


@router.post("/api/logs/clear")
async def clear_bot_logs():
    bot_telemetry.clear()
    bot_telemetry.emit("SYSTEM", "Bot log buffer cleared by operator", "INFO")
    return {"status": "cleared"}


@router.get("/api/logs/stream")
async def stream_bot_logs():
    q = bot_telemetry.subscribe()

    async def log_generator():
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bot_telemetry.unsubscribe(q)

    return StreamingResponse(log_generator(), media_type="text/event-stream")


@router.post("/api/voice/reset-listener")
async def reset_voice_listener(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    vc = bot.get_connected_vc()
    if not vc or not vc.is_connected():
        raise HTTPException(status_code=409, detail="Bot is not connected to a voice channel")

    try:
        reader = getattr(vc, "_reader", None)
        router_obj = getattr(reader, "router", None) if reader else None
        router_dead = reader is None or (router_obj is not None and not router_obj.is_alive())

        try:
            setattr(vc, "_resonance_want_listening", False)
        except Exception:
            pass
        detach_raw_udp_probe(vc)
        if vc.is_listening():
            vc.stop_listening()
        await asyncio.sleep(0.2)

        if router_dead:
            channel = vc.channel
            await vc.disconnect(force=True)
            await asyncio.sleep(0.4)
            new_vc = await channel.connect(
                cls=voice_recv.VoiceRecvClient,
                timeout=15.0,
                reconnect=False,
                self_deaf=False,
            )
            bot.active_vc = new_vc
            ensure_listening(new_vc)
            await send_udp_pinhole_burst(new_vc, "reset_reconnected")
            logger.warning("Reconnected VoiceRecvClient on '%s' after dead reader thread", channel.name)
            bot_telemetry.emit(
                "VC",
                f"Reconnected voice receiver on #{channel.name} after dead reader thread",
                "WARN",
            )
            return {"status": "reconnected", "channel": channel.name}

        ensure_listening(vc)
        await send_udp_pinhole_burst(vc, "reset_cycled")
        logger.info("Cycled voice_recv listener sink on '%s'", vc.channel.name)
        bot_telemetry.emit("VC", f"Cycled voice receiver sink on #{vc.channel.name}", "INFO")
        return {"status": "reset", "channel": vc.channel.name}
    except Exception as exc:
        logger.exception("Failed to reset voice_recv listener")
        bot_telemetry.emit("VC", f"Failed to cycle voice listener: {exc}", "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))
