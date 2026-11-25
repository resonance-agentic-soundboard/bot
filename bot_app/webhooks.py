import time
from typing import Any, Dict, Optional

try:
    import discord
except Exception:  # pragma: no cover - optional in minimal test environments
    discord = None  # type: ignore[assignment]

import httpx

from .discord_client import bot
from .identity import bot_identity, safe_username
from .reminders_ui import build_due_reply_payload
from .settings import (
    bot_config,
    format_reminder_due_at,
    format_repeat_interval,
    logger,
)
from .telemetry import bot_telemetry

_last_transcript_key: Optional[tuple] = None
_last_transcript_ts: float = 0.0


async def post_discord_webhook_payload(webhook_url: str, payload: Dict[str, Any]) -> bool:
    if not webhook_url:
        return False
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(webhook_url, json=payload)
            if resp.status_code in (200, 204):
                return True
            logger.warning("Discord webhook returned HTTP %s: %s", resp.status_code, resp.text[:120])
    except Exception as exc:
        logger.warning("Discord webhook error: %s", exc)
    return False


def _build_discord_allowed_mentions(spec: Dict[str, Any]) -> Any:
    if discord is None:
        return None
    user_objs = [discord.Object(id=int(uid)) for uid in (spec.get("users") or []) if str(uid).isdigit()]
    role_objs = [discord.Object(id=int(rid)) for rid in (spec.get("roles") or []) if str(rid).isdigit()]
    return discord.AllowedMentions(
        everyone=bool(spec.get("everyone", False)),
        users=user_objs if user_objs else False,
        roles=role_objs if role_objs else False,
        replied_user=False,
    )


async def _resolve_target_channel(channel_id: str) -> Any:
    if not channel_id or not channel_id.isdigit():
        return None
    cid = int(channel_id)
    ch = bot.get_channel(cid) if hasattr(bot, "get_channel") else None
    if ch is None and hasattr(bot, "fetch_channel"):
        try:
            ch = await bot.fetch_channel(cid)
        except Exception:
            ch = None
    return ch


async def _deliver_channel_reply_reminder(data: Dict[str, Any]) -> bool:
    if discord is None:
        return False

    item_id = data.get("id")
    source_channel_id = str(data.get("sourceChannelId") or "").strip()
    source_message_id = str(data.get("sourceMessageId") or "").strip()
    if not source_channel_id.isdigit() or not source_message_id.isdigit():
        return False

    channel = await _resolve_target_channel(source_channel_id)
    if channel is None or not hasattr(channel, "send"):
        bot_telemetry.emit(
            "WEBHOOK",
            f"Target channel {source_channel_id} unavailable for reminder #{item_id}; falling back",
            "WARN",
        )
        return False

    reply_data = build_due_reply_payload(data)
    embed_obj = discord.Embed.from_dict(reply_data["embed"])
    allowed_mentions = _build_discord_allowed_mentions(reply_data["allowed_mentions"])
    ref = discord.MessageReference(
        message_id=int(source_message_id),
        channel_id=int(source_channel_id),
        fail_if_not_exists=False,
    )

    try:
        await channel.send(
            content=reply_data["content"],
            embed=embed_obj,
            reference=ref,
            allowed_mentions=allowed_mentions,
        )
        bot_telemetry.emit(
            "WEBHOOK",
            f"Posted message-reply reminder #{item_id} in channel {source_channel_id}",
            "INFO",
        )
        return True
    except discord.HTTPException as exc:
        logger.warning("Reply with MessageReference failed for reminder #%s (%s); retrying plain channel post", item_id, exc)
        try:
            msg_url = str(data.get("messageUrl") or "").strip()
            fallback_content = f"{reply_data['content']}\n{msg_url}".strip() if msg_url else reply_data["content"]
            await channel.send(
                content=fallback_content[:1950],
                embed=embed_obj,
                allowed_mentions=allowed_mentions,
            )
            bot_telemetry.emit(
                "WEBHOOK",
                f"Posted channel reminder #{item_id} in channel {source_channel_id} (without message reference)",
                "INFO",
            )
            return True
        except Exception as exc2:
            bot_telemetry.emit(
                "WEBHOOK",
                f"Failed to post channel reminder #{item_id}: {exc2}",
                "WARN",
            )
            return False
    except Exception as exc:
        bot_telemetry.emit(
            "WEBHOOK",
            f"Failed to post message-reply reminder #{item_id}: {exc}",
            "WARN",
        )
        return False


async def _deliver_private_dm_reminder(data: Dict[str, Any]) -> bool:
    if discord is None:
        return False

    item_id = data.get("id")
    user_id = str(data.get("userId") or "").strip()
    if not user_id.isdigit():
        return False

    user_obj = bot.get_user(int(user_id)) if hasattr(bot, "get_user") else None
    if user_obj is None and hasattr(bot, "fetch_user"):
        try:
            user_obj = await bot.fetch_user(int(user_id))
        except Exception:
            user_obj = None

    if user_obj is None or not hasattr(user_obj, "send"):
        return False

    reply_data = build_due_reply_payload(data)
    embed_obj = discord.Embed.from_dict(reply_data["embed"])
    try:
        await user_obj.send(content=reply_data["content"], embed=embed_obj)
        bot_telemetry.emit("WEBHOOK", f"Sent private DM reminder #{item_id} to user {user_id}", "INFO")
        return True
    except Exception as exc:
        bot_telemetry.emit(
            "WEBHOOK",
            f"Could not DM reminder #{item_id} to user {user_id} ({exc}); falling back to channel reply",
            "WARN",
        )
        # Fallback to channel reply mentioning only the invoker if their DMs are closed
        fallback_data = dict(data)
        fallback_data["deliveryMode"] = "channel_reply"
        fallback_data["mentionTargets"] = {
            "userIds": [user_id],
            "roleIds": [],
            "mentionHere": False,
        }
        return await _deliver_channel_reply_reminder(fallback_data)


async def handle_reminder_due(data: Dict[str, Any]) -> None:
    delivery_mode = str(data.get("deliveryMode") or "voice_and_webhook").strip()
    if delivery_mode == "dm_private":
        if await _deliver_private_dm_reminder(data):
            return
    elif delivery_mode == "channel_reply":
        if await _deliver_channel_reply_reminder(data):
            return

    item_id = data.get("id")
    task = data.get("task", "Reminder")
    user_id = str(data.get("userId", ""))
    user_name = data.get("userName", "User")
    vc_spoken_live = bool(data.get("vcSpokenLive", False))
    due_display = format_reminder_due_at(data.get("dueAt"), data.get("dueAtUtc"))
    schedule_field = data.get("repeat") or format_repeat_interval(data.get("repeatIntervalSec"))

    allow_ping = bool(bot_config.get("reminder_mention_user", True)) and user_id.isdigit()
    mention = f"<@{user_id}>" if allow_ping else f"**{user_name}**"

    delivery_note = (
        "Spoken aloud in voice channel"
        if vc_spoken_live
        else "Posted here (queued for voice readout when you join VC)"
    )

    embed = {
        "title": f"⏰ Reminder #{item_id}",
        "description": f"**{task}**",
        "color": 0x10B981 if vc_spoken_live else 0xF59E0B,
        "fields": [
            {"name": "For", "value": mention, "inline": True},
            {"name": "Triggered", "value": due_display, "inline": True},
        ],
        "footer": {"text": f"Resonance Reminder System • {delivery_note}"},
    }
    if schedule_field:
        embed["fields"].append({"name": "Repeat", "value": str(schedule_field), "inline": False})

    rem_username, rem_avatar = await bot_identity.get_reminder_webhook_identity()
    payload: Dict[str, Any] = {
        "content": f"⏰ {mention} — **{task}**",
        "username": rem_username,
        "embeds": [embed],
        "allowed_mentions": {"users": [user_id]} if allow_ping else {"parse": []},
    }
    if rem_avatar:
        payload["avatar_url"] = rem_avatar

    target_webhook = bot_config.get("reminder_webhook_url") or bot_config.get("discord_webhook_url")
    if target_webhook:
        ok = await post_discord_webhook_payload(target_webhook, payload)
        if ok:
            bot_telemetry.emit("WEBHOOK", f"Posted reminder #{item_id} for {user_name}: '{task}'", "INFO")
        else:
            bot_telemetry.emit("WEBHOOK", f"Failed to post reminder #{item_id} for {user_name}", "WARN")
    else:
        vc = bot.get_connected_vc()
        if vc and hasattr(vc.channel, "send"):
            try:
                await vc.channel.send(content=payload["content"])
                bot_telemetry.emit("WEBHOOK", f"Posted reminder #{item_id} to #{vc.channel.name} text chat", "INFO")
            except Exception as e:
                logger.debug("Could not send reminder to VC channel: %s", e)
                bot_telemetry.emit("WEBHOOK", f"Failed to post reminder #{item_id} to VC chat: {e}", "WARN")


async def handle_transcript(data: Dict[str, Any]) -> None:
    global _last_transcript_key, _last_transcript_ts
    msg_type = data.get("type", "user_speech")
    user_name = data.get("userName", "User")
    avatar_url = data.get("avatarUrl", "")
    text = (data.get("text") or "").strip()
    is_awake = bool(data.get("isAwake", True))
    detail = data.get("detail", "")

    wh_username, wh_avatar = bot_identity.get_transcript_webhook_identity()

    if msg_type == "mute_change":
        is_muted = bool(data.get("muted", False))
        actor = str(data.get("actor") or "").strip()
        who = f" (by {actor})" if actor else ""
        bot_telemetry.emit("WEBHOOK", f"Agent transcription -> {'Muted' if is_muted else 'Listening'}{who}", "INFO")
        content = (
            "-# 🔇 **Muted** — Transcription paused. Use `/listen` to resume."
            if is_muted
            else "-# 🎙️ **Listening** — Transcription resumed."
        )
        payload = {
            "content": content,
            "username": wh_username,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar
    elif msg_type == "state_change":
        state_label = "Awake" if is_awake else (f"Sleeping ({detail})" if detail else "Sleeping")
        bot_telemetry.emit("WEBHOOK", f"Agent state -> {state_label}", "INFO")
        if is_awake:
            content = "-# 🟢 **Awake** — Listening and ready to respond to commands."
        else:
            suffix = f" ({detail})" if detail else ""
            content = f"-# 💤 **Sleeping** — Won't respond until woken with a wake word{suffix}."
        payload = {
            "content": content,
            "username": wh_username,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar
    elif msg_type == "character_change":
        char_name = str(data.get("characterName") or wh_username).strip()
        actor = str(data.get("actor") or "").strip()
        by_clause = f" (requested by {actor})" if actor else ""
        bot_telemetry.emit("WEBHOOK", f"Active character -> {char_name}{by_clause}", "INFO")
        content = f"-# 🎭 **Character switched** — Now active: **{char_name}**{by_clause}."
        payload = {
            "content": content,
            "username": wh_username,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar
    elif msg_type == "observer_change":
        enabled = bool(data.get("enabled", False))
        actor = str(data.get("actor") or "").strip()
        who = f" (by {actor})" if actor else ""
        bot_telemetry.emit("WEBHOOK", f"Agent SFX observer -> {'ON' if enabled else 'OFF'}{who}", "INFO")
        content = (
            f"-# 🎧 **Observer Mode ON** — Listening passively and playing context-based sound effects{who}."
            if enabled
            else f"-# 🔕 **Observer Mode OFF** — Passive background sound effects paused{who}."
        )
        payload = {
            "content": content,
            "username": wh_username,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar
    elif msg_type == "agent_reply":
        if not text:
            return
        payload = {
            "content": text[:1950],
            "username": wh_username,
            "allowed_mentions": {"parse": []},
        }
        if wh_avatar:
            payload["avatar_url"] = wh_avatar
    else:
        if not text:
            return
        now = time.monotonic()
        key = (user_name, text)
        if _last_transcript_key == key and (now - _last_transcript_ts) < 2.0:
            return
        _last_transcript_key = key
        _last_transcript_ts = now

        payload = {
            "content": text[:1950],
            "username": safe_username(user_name),
            "allowed_mentions": {"parse": []},
        }
        if avatar_url and avatar_url.startswith("http"):
            payload["avatar_url"] = avatar_url

    target_webhook = bot_config.get("discord_webhook_url")
    if target_webhook:
        ok = await post_discord_webhook_payload(target_webhook, payload)
        if not ok:
            bot_telemetry.emit("WEBHOOK", f"Transcript webhook delivery failed ({msg_type})", "WARN")
        elif msg_type != "state_change":
            bot_telemetry.emit("WEBHOOK", f"Relayed {msg_type} [{user_name}] to transcript webhook", "DEBUG")
