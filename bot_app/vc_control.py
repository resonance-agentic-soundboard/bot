import asyncio
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord.ext import voice_recv

from .audio import audio_hub, browser_stream_manager, mixer
from .dave_patch import detach_raw_udp_probe
from .discord_client import bot
from .settings import logger
from .telemetry import bot_telemetry
from .vc_listener import ensure_listening, send_udp_pinhole_burst

_vc_control_lock: Optional[asyncio.Lock] = None


class VcControlError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _get_vc_lock() -> asyncio.Lock:
    global _vc_control_lock
    if _vc_control_lock is None:
        _vc_control_lock = asyncio.Lock()
    return _vc_control_lock


def is_supported_voice_channel(channel: Any) -> bool:
    voice_cls = getattr(discord, "VoiceChannel", None)
    stage_cls = getattr(discord, "StageChannel", None)
    allowed = tuple(cls for cls in (voice_cls, stage_cls) if isinstance(cls, type))
    if allowed:
        return isinstance(channel, allowed)
    return hasattr(channel, "connect") and hasattr(channel, "guild")


def get_channel_missing_permissions(channel: Any) -> List[str]:
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None) if guild is not None else None
    if me is None or not hasattr(channel, "permissions_for"):
        return []
    perms = channel.permissions_for(me)
    return [
        name
        for name, allowed in (
            ("View Channel", getattr(perms, "view_channel", True)),
            ("Connect", getattr(perms, "connect", True)),
            ("Speak", getattr(perms, "speak", True)),
        )
        if not allowed
    ]


def count_channel_humans(channel: Any) -> int:
    return sum(
        1
        for m in (getattr(channel, "members", []) or [])
        if not getattr(m, "bot", False)
    )


def find_voice_channel_by_id(channel_id: int) -> Optional[Any]:
    for guild in getattr(bot, "guilds", []) or []:
        ch = guild.get_channel(channel_id) if hasattr(guild, "get_channel") else None
        if ch is not None and is_supported_voice_channel(ch):
            return ch
        for candidate in list(getattr(guild, "voice_channels", []) or []) + list(
            getattr(guild, "stage_channels", []) or []
        ):
            if getattr(candidate, "id", None) == channel_id:
                return candidate
    return None


def serialize_voice_channels() -> Dict[str, Any]:
    vc = bot.get_connected_vc()
    active_channel = getattr(vc, "channel", None) if vc else None
    active_guild = getattr(vc, "guild", None) if vc else None
    active_channel_id = str(active_channel.id) if active_channel else None
    active_guild_id = str(active_guild.id) if active_guild else None

    stage_cls = getattr(discord, "StageChannel", None)
    channels: List[Dict[str, Any]] = []
    for guild in getattr(bot, "guilds", []) or []:
        guild_channels: List[Any] = list(getattr(guild, "voice_channels", []) or [])
        guild_channels.extend(list(getattr(guild, "stage_channels", []) or []))
        guild_channels.sort(
            key=lambda ch: (
                getattr(ch, "position", 0),
                str(getattr(ch, "name", "")).lower(),
            )
        )
        for ch in guild_channels:
            missing = get_channel_missing_permissions(ch)
            is_stage = isinstance(stage_cls, type) and isinstance(ch, stage_cls)
            cat = getattr(ch, "category", None)
            channels.append(
                {
                    "id": str(ch.id),
                    "name": str(getattr(ch, "name", ch.id)),
                    "type": "stage" if is_stage else "voice",
                    "guildId": str(guild.id),
                    "guildName": str(getattr(guild, "name", guild.id)),
                    "categoryName": str(cat.name) if cat else None,
                    "humanCount": count_channel_humans(ch),
                    "botConnected": bool(active_channel_id and str(ch.id) == active_channel_id),
                    "canJoin": len(missing) == 0,
                    "missingPermissions": missing,
                }
            )

    return {
        "botReady": bot.is_ready(),
        "vcConnected": vc is not None,
        "channelId": active_channel_id,
        "channelName": getattr(active_channel, "name", None) if active_channel else None,
        "guildId": active_guild_id,
        "guildName": getattr(active_guild, "name", None) if active_guild else None,
        "channels": channels,
    }


async def _disconnect_vc_client(
    vc: Any,
    *,
    actor: str,
    reason: str,
) -> Tuple[Optional[str], str]:
    await browser_stream_manager.stop_active(reason)
    mixer.stop_all()
    try:
        setattr(vc, "_resonance_want_listening", False)
    except Exception:
        pass
    detach_raw_udp_probe(vc)
    if vc.is_listening():
        vc.stop_listening()

    channel = getattr(vc, "channel", None)
    channel_id = str(channel.id) if channel else None
    channel_name = str(getattr(channel, "name", "VC")) if channel else "VC"
    try:
        await vc.disconnect(force=True)
    finally:
        if bot.active_vc is vc:
            bot.active_vc = None
    bot_telemetry.emit("VC", f"Left #{channel_name} (by {actor})", "INFO")
    return channel_id, channel_name


async def join_voice_channel(
    target_channel: Any,
    *,
    actor: str = "operator",
    notify_members: bool = True,
) -> Dict[str, Any]:
    if not is_supported_voice_channel(target_channel):
        raise VcControlError(400, "Target channel is not a voice or stage channel.")

    guild = getattr(target_channel, "guild", None)
    if guild is None:
        raise VcControlError(400, "Target voice channel is not attached to a Discord server.")

    missing = get_channel_missing_permissions(target_channel)
    if missing:
        bot_telemetry.emit(
            "VC",
            f"Join denied on #{target_channel.name} (by {actor}): missing {', '.join(missing)}",
            "WARN",
        )
        raise VcControlError(
            403,
            f"Missing permissions in #{target_channel.name}: {', '.join(missing)}.",
        )

    async with _get_vc_lock():
        vc = bot.get_connected_vc()
        if vc and getattr(vc, "channel", None) and vc.channel.id == target_channel.id:
            ensure_listening(vc)
            return {
                "status": "already_connected",
                "moved": False,
                "previousChannelName": None,
                "channelId": str(target_channel.id),
                "channelName": target_channel.name,
                "guildId": str(guild.id),
                "guildName": guild.name,
                "humanCount": count_channel_humans(target_channel),
            }

        try:
            stale_guild_vc = getattr(guild, "voice_client", None)
            if stale_guild_vc and not stale_guild_vc.is_connected():
                await stale_guild_vc.disconnect(force=True)

            previous_channel_name: Optional[str] = None
            moved = False

            if vc and getattr(vc, "guild", None) and vc.guild.id == guild.id:
                previous_channel_name = vc.channel.name if getattr(vc, "channel", None) else None
                await vc.move_to(target_channel)
                moved = True
                status = "moved"
                bot_telemetry.emit(
                    "VC",
                    f"Moved #{previous_channel_name or 'VC'} -> #{target_channel.name} (by {actor})",
                    "INFO",
                )
            else:
                if vc:
                    previous_channel_name = vc.channel.name if getattr(vc, "channel", None) else None
                    await _disconnect_vc_client(vc, actor=actor, reason="vc_switch_guild")
                    moved = True

                vc = await target_channel.connect(
                    cls=voice_recv.VoiceRecvClient,
                    timeout=15.0,
                    reconnect=False,
                    self_deaf=False,
                )
                bot.active_vc = vc
                status = "moved" if moved else "joined"
                bot_telemetry.emit(
                    "VC",
                    f"Joined #{target_channel.name} (by {actor})",
                    "INFO",
                )

            ensure_listening(vc)
            asyncio.create_task(send_udp_pinhole_burst(vc, f"join:{actor}"))

            if notify_members:
                for m in list(getattr(vc.channel, "members", []) or []):
                    if not getattr(m, "bot", False):
                        bot.cache_vc_member(m)
                        audio_hub.send_control(
                            "event.vc_member_join",
                            {
                                "userId": str(m.id),
                                "userName": m.display_name,
                                "channelId": str(vc.channel.id),
                                "channelName": vc.channel.name,
                                "guildId": str(guild.id),
                                "fromJoinEvent": False,
                            },
                        )

            return {
                "status": status,
                "moved": moved,
                "previousChannelName": previous_channel_name,
                "channelId": str(target_channel.id),
                "channelName": target_channel.name,
                "guildId": str(guild.id),
                "guildName": guild.name,
                "humanCount": count_channel_humans(vc.channel),
            }
        except VcControlError:
            raise
        except Exception as exc:
            logger.exception("Failed to join voice channel %s", target_channel.id)
            bot_telemetry.emit(
                "VC",
                f"Failed to join #{target_channel.name} (by {actor}): {type(exc).__name__}: {exc}",
                "ERROR",
            )
            raise VcControlError(
                500,
                f"Failed to join #{target_channel.name} ({type(exc).__name__}: {exc})",
            ) from exc


async def leave_voice_channel(
    *,
    actor: str = "operator",
    reason: str = "vc_leave",
) -> Dict[str, Any]:
    async with _get_vc_lock():
        vc = bot.get_connected_vc()
        if not vc:
            raise VcControlError(409, "Not currently in a voice channel.")

        try:
            channel_id, channel_name = await _disconnect_vc_client(
                vc,
                actor=actor,
                reason=reason,
            )
            return {
                "status": "left",
                "channelId": channel_id,
                "channelName": channel_name,
            }
        except Exception as exc:
            logger.exception("Failed to disconnect from voice channel")
            bot_telemetry.emit(
                "VC",
                f"Failed to leave voice channel (by {actor}): {type(exc).__name__}: {exc}",
                "ERROR",
            )
            raise VcControlError(
                500,
                f"Failed to leave voice channel ({type(exc).__name__}: {exc})",
            ) from exc
