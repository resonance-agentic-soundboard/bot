from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException

from ..discord_client import bot
from ..role_sync import role_sync_manager
from ..schemas import (
    BOT_PORTABLE_CONFIG_KEYS,
    BotConfigImportRequest,
    UpdateBotConfigRequest,
)
from ..settings import (
    BOT_PORT,
    DEFAULT_INVITE_PERMISSIONS,
    DISCORD_BOT_INVITE_URL,
    DISCORD_GUILD_ID,
    bot_config,
    clamp_context_limit,
    clamp_volume,
    get_discord_token,
    get_effective_guild_id,
    mask_secret,
    mask_url,
    normalize_channel_id_list,
    runtime_state,
)
from ..telemetry import bot_telemetry
from .deps import verify_api_key

router = APIRouter()


def _validate_snowflake_or_empty(raw: Any, label: str = "Discord server ID") -> str:
    cleaned = str(raw or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""
    if not cleaned.isdigit() or len(cleaned) < 15 or len(cleaned) > 22:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {label}: expected numeric Discord ID (15-22 digits).",
        )
    return cleaned


def _validate_invite_url_or_empty(raw: Any) -> str:
    cleaned = str(raw or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(
            status_code=400,
            detail="Invalid invite URL: expected an http:// or https:// URL.",
        )
    return cleaned


@router.get("/api/config")
async def get_bot_config(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    disc_wh = bot_config.get("discord_webhook_url", "")
    rem_wh = bot_config.get("reminder_webhook_url", "")
    effective_gid, gid_source = get_effective_guild_id()
    token_val, token_source = get_discord_token()
    return {
        "discord_webhook_url_set": bool(disc_wh),
        "discord_webhook_url_masked": mask_url(disc_wh),
        "reminder_webhook_url_set": bool(rem_wh),
        "reminder_webhook_url_masked": mask_url(rem_wh),
        "discord_token_set": bool(token_val),
        "discord_token_masked": mask_secret(token_val),
        "discord_token_source": token_source,
        "reminder_mention_user": bool(bot_config.get("reminder_mention_user", True)),
        "reminder_confirm_ephemeral": bool(bot_config.get("reminder_confirm_ephemeral", False)),
        "default_sfx_volume": float(bot_config.get("default_sfx_volume", 1.0)),
        "default_tts_volume": float(bot_config.get("default_tts_volume", 1.0)),
        "browser_stream_volume": float(bot_config.get("browser_stream_volume", 1.0)),
        "vc_role_sync_enabled": bool(bot_config.get("vc_role_sync_enabled", True)),
        "vc_role_guild_id": str(bot_config.get("vc_role_guild_id", "") or ""),
        "vc_role_channel_id": str(bot_config.get("vc_role_channel_id", "") or ""),
        "vc_role_channel_name": str(bot_config.get("vc_role_channel_name", "Chat") or "Chat"),
        "vc_role_id": str(bot_config.get("vc_role_id", "") or ""),
        "vc_role_name": str(bot_config.get("vc_role_name", "Chatting") or "Chatting"),
        "text_chat_enabled": bool(bot_config.get("text_chat_enabled", True)),
        "text_chat_channel_ids": normalize_channel_id_list(bot_config.get("text_chat_channel_ids", [])),
        "text_chat_reply_followup": bool(bot_config.get("text_chat_reply_followup", True)),
        "text_chat_context_limit": clamp_context_limit(bot_config.get("text_chat_context_limit", 10)),
        "discord_guild_id": str(bot_config.get("discord_guild_id", "") or ""),
        "discord_bot_invite_url": str(bot_config.get("discord_bot_invite_url", "") or ""),
        "env_guild_id": DISCORD_GUILD_ID,
        "env_invite_url": DISCORD_BOT_INVITE_URL,
        "auto_detected_guild_id": runtime_state.auto_detected_guild_id or "",
        "effective_guild_id": effective_gid or "",
        "guild_id_source": gid_source,
        "required_invite_permissions": DEFAULT_INVITE_PERMISSIONS,
        "guildId": effective_gid or DISCORD_GUILD_ID,
        "port": BOT_PORT,
    }


@router.post("/api/config")
async def update_bot_config(
    req: UpdateBotConfigRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    patch: Dict[str, Any] = {}
    if req.clear_discord_webhook_url:
        patch["discord_webhook_url"] = ""
    elif req.discord_webhook_url is not None:
        patch["discord_webhook_url"] = req.discord_webhook_url.strip()

    if req.clear_reminder_webhook_url:
        patch["reminder_webhook_url"] = ""
    elif req.reminder_webhook_url is not None:
        patch["reminder_webhook_url"] = req.reminder_webhook_url.strip()

    if req.reminder_mention_user is not None:
        patch["reminder_mention_user"] = req.reminder_mention_user

    if req.reminder_confirm_ephemeral is not None:
        patch["reminder_confirm_ephemeral"] = bool(req.reminder_confirm_ephemeral)

    if req.default_sfx_volume is not None:
        patch["default_sfx_volume"] = clamp_volume(req.default_sfx_volume)

    if req.default_tts_volume is not None:
        patch["default_tts_volume"] = clamp_volume(req.default_tts_volume)

    if req.browser_stream_volume is not None:
        patch["browser_stream_volume"] = clamp_volume(req.browser_stream_volume)

    guild_override_changed = False
    if req.clear_discord_guild_id:
        patch["discord_guild_id"] = ""
        guild_override_changed = True
    elif req.discord_guild_id is not None:
        patch["discord_guild_id"] = _validate_snowflake_or_empty(req.discord_guild_id, "Discord server ID")
        guild_override_changed = True

    if req.clear_discord_bot_invite_url:
        patch["discord_bot_invite_url"] = ""
    elif req.discord_bot_invite_url is not None:
        patch["discord_bot_invite_url"] = _validate_invite_url_or_empty(req.discord_bot_invite_url)

    role_sync_changed = False
    if req.clear_vc_role_config:
        patch["vc_role_guild_id"] = ""
        patch["vc_role_channel_id"] = ""
        patch["vc_role_channel_name"] = "Chat"
        patch["vc_role_id"] = ""
        patch["vc_role_name"] = "Chatting"
        role_sync_changed = True
    else:
        if req.vc_role_sync_enabled is not None:
            patch["vc_role_sync_enabled"] = req.vc_role_sync_enabled
            role_sync_changed = True
        if req.vc_role_guild_id is not None:
            patch["vc_role_guild_id"] = req.vc_role_guild_id.strip()
            role_sync_changed = True
        if req.vc_role_channel_id is not None:
            patch["vc_role_channel_id"] = req.vc_role_channel_id.strip()
            role_sync_changed = True
        if req.vc_role_channel_name is not None:
            patch["vc_role_channel_name"] = req.vc_role_channel_name.strip() or "Chat"
            role_sync_changed = True
        if req.vc_role_id is not None:
            patch["vc_role_id"] = req.vc_role_id.strip()
            role_sync_changed = True
        if req.vc_role_name is not None:
            patch["vc_role_name"] = req.vc_role_name.strip() or "Chatting"
            role_sync_changed = True

    token_changed = False
    if req.clear_discord_token:
        patch["discord_token"] = ""
        token_changed = True
    elif req.discord_token is not None:
        cleaned_tok = req.discord_token.strip().strip('"').strip("'")
        if cleaned_tok:
            patch["discord_token"] = cleaned_tok
            token_changed = True

    if req.text_chat_enabled is not None:
        patch["text_chat_enabled"] = bool(req.text_chat_enabled)
    if req.text_chat_reply_followup is not None:
        patch["text_chat_reply_followup"] = bool(req.text_chat_reply_followup)
    if req.text_chat_context_limit is not None:
        patch["text_chat_context_limit"] = clamp_context_limit(req.text_chat_context_limit)
    if req.text_chat_channel_ids is not None:
        validated_ids = [
            _validate_snowflake_or_empty(ch_id, "Discord channel ID")
            for ch_id in req.text_chat_channel_ids
            if str(ch_id or "").strip()
        ]
        patch["text_chat_channel_ids"] = normalize_channel_id_list(validated_ids)

    bot_config.update(patch)
    if patch:
        redacted_keys = [k for k in sorted(patch.keys())]
        bot_telemetry.emit("SYSTEM", f"Bot settings updated ({', '.join(redacted_keys)})", "INFO")

    if token_changed and callable(runtime_state.ensure_discord_started):
        await runtime_state.ensure_discord_started(force_restart=True)

    if guild_override_changed and bot.is_ready():
        bot.refresh_auto_detected_guild()
        effective_gid, gid_source = get_effective_guild_id()
        if effective_gid and any(str(g.id) == effective_gid for g in (getattr(bot, "guilds", []) or [])):
            await bot.sync_commands_to_guild(effective_gid, reason=gid_source)
        role_sync_changed = True

    role_sync_result = None
    if role_sync_changed and bot.is_ready():
        role_sync_result = await role_sync_manager.reconcile_all(reason="config_save")

    return {
        "status": "updated",
        "config": await get_bot_config(x_api_key),
        "roleSyncResult": role_sync_result,
    }


@router.get("/api/config/export")
async def export_bot_config(
    include_secrets: bool = False, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    disc_wh = str(bot_config.get("discord_webhook_url", "") or "")
    rem_wh = str(bot_config.get("reminder_webhook_url", "") or "")
    exported_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    portable_cfg: Dict[str, Any] = {
        "reminder_mention_user": bool(bot_config.get("reminder_mention_user", True)),
        "reminder_confirm_ephemeral": bool(bot_config.get("reminder_confirm_ephemeral", False)),
        "default_sfx_volume": float(bot_config.get("default_sfx_volume", 1.0)),
        "default_tts_volume": float(bot_config.get("default_tts_volume", 1.0)),
        "browser_stream_volume": float(bot_config.get("browser_stream_volume", 1.0)),
        "vc_role_sync_enabled": bool(bot_config.get("vc_role_sync_enabled", True)),
        "vc_role_guild_id": str(bot_config.get("vc_role_guild_id", "") or ""),
        "vc_role_channel_id": str(bot_config.get("vc_role_channel_id", "") or ""),
        "vc_role_channel_name": str(bot_config.get("vc_role_channel_name", "Chat") or "Chat"),
        "vc_role_id": str(bot_config.get("vc_role_id", "") or ""),
        "vc_role_name": str(bot_config.get("vc_role_name", "Chatting") or "Chatting"),
        "text_chat_enabled": bool(bot_config.get("text_chat_enabled", True)),
        "text_chat_channel_ids": normalize_channel_id_list(bot_config.get("text_chat_channel_ids", [])),
        "text_chat_reply_followup": bool(bot_config.get("text_chat_reply_followup", True)),
        "text_chat_context_limit": clamp_context_limit(bot_config.get("text_chat_context_limit", 10)),
        "discord_guild_id": str(bot_config.get("discord_guild_id", "") or ""),
        "discord_bot_invite_url": str(bot_config.get("discord_bot_invite_url", "") or ""),
    }
    redacted_count = 0 if include_secrets else ((1 if disc_wh else 0) + (1 if rem_wh else 0))

    return {
        "format": "resonance.bot.config",
        "schema_version": 1,
        "exported_at": exported_at,
        "secrets_included": bool(include_secrets),
        "redacted_webhooks_count": redacted_count,
        "config": portable_cfg,
        "webhooks": (
            {
                "discord_webhook_url": disc_wh,
                "reminder_webhook_url": rem_wh,
            }
            if include_secrets
            else None
        ),
    }


@router.post("/api/config/import")
async def import_bot_config(
    req: BotConfigImportRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    if req.format != "resonance.bot.config":
        raise HTTPException(
            status_code=400,
            detail="Invalid Bot config export format (expected 'resonance.bot.config').",
        )

    raw_cfg = req.config if isinstance(req.config, dict) else {}
    patch: Dict[str, Any] = {}
    role_sync_changed = False
    guild_override_changed = False

    for key in BOT_PORTABLE_CONFIG_KEYS:
        if key not in raw_cfg or raw_cfg[key] is None:
            continue
        val = raw_cfg[key]
        if key in (
            "reminder_mention_user",
            "reminder_confirm_ephemeral",
            "vc_role_sync_enabled",
            "text_chat_enabled",
            "text_chat_reply_followup",
        ):
            patch[key] = bool(val)
            if key == "vc_role_sync_enabled":
                role_sync_changed = True
        elif key == "text_chat_channel_ids":
            if isinstance(val, list):
                validated_ids = [
                    _validate_snowflake_or_empty(ch_id, "Discord channel ID")
                    for ch_id in val
                    if str(ch_id or "").strip()
                ]
                patch[key] = normalize_channel_id_list(validated_ids)
            else:
                patch[key] = normalize_channel_id_list(val)
        elif key == "text_chat_context_limit":
            try:
                patch[key] = clamp_context_limit(val)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"Invalid numeric value for '{key}'")
        elif key in ("default_sfx_volume", "default_tts_volume", "browser_stream_volume"):
            try:
                patch[key] = clamp_volume(val)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"Invalid numeric value for '{key}'")
        elif key == "vc_role_channel_name":
            patch[key] = str(val).strip() or "Chat"
            role_sync_changed = True
        elif key == "vc_role_name":
            patch[key] = str(val).strip() or "Chatting"
            role_sync_changed = True
        elif key == "discord_guild_id":
            patch[key] = _validate_snowflake_or_empty(val, "Discord server ID")
            guild_override_changed = True
        elif key == "discord_bot_invite_url":
            patch[key] = _validate_invite_url_or_empty(val)
        else:
            patch[key] = str(val).strip()
            role_sync_changed = True

    webhooks_imported = 0
    if req.secrets_included and isinstance(req.webhooks, dict):
        for wh_key in ("discord_webhook_url", "reminder_webhook_url"):
            raw_wh = req.webhooks.get(wh_key)
            if isinstance(raw_wh, str) and raw_wh.strip():
                patch[wh_key] = raw_wh.strip()
                webhooks_imported += 1

    bot_config.update(patch)
    if patch:
        bot_telemetry.emit(
            "SYSTEM",
            f"Imported Bot config ({len(patch)} fields, webhooks_imported={webhooks_imported})",
            "INFO",
        )

    if guild_override_changed and bot.is_ready():
        bot.refresh_auto_detected_guild()
        effective_gid, gid_source = get_effective_guild_id()
        if effective_gid and any(str(g.id) == effective_gid for g in (getattr(bot, "guilds", []) or [])):
            await bot.sync_commands_to_guild(effective_gid, reason=gid_source)
        role_sync_changed = True

    role_sync_result = None
    if role_sync_changed and bot.is_ready():
        role_sync_result = await role_sync_manager.reconcile_all(reason="config_import")

    return {
        "status": "imported",
        "updated_fields": sorted(patch.keys()),
        "webhooks_imported": webhooks_imported,
        "secrets_included": bool(req.secrets_included),
        "config": await get_bot_config(x_api_key),
        "roleSyncResult": role_sync_result,
    }
