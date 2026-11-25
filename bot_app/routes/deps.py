from typing import Any, Dict, Optional

from fastapi import HTTPException

from ..discord_client import bot, serialize_guilds
from ..role_sync import role_sync_manager
from ..settings import API_KEY, bot_config


def verify_api_key(x_api_key: Optional[str]) -> None:
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


def build_role_sync_options_payload(guild_id: Optional[str] = None) -> Dict[str, Any]:
    target_guilds = role_sync_manager.resolve_target_guilds(guild_id)
    primary_guild = target_guilds[0] if target_guilds else None
    diag = role_sync_manager.inspect_guild(primary_guild)
    return {
        "botReady": bot.is_ready(),
        "guilds": serialize_guilds(),
        "config": {
            "vc_role_sync_enabled": bool(bot_config.get("vc_role_sync_enabled", True)),
            "vc_role_guild_id": str(bot_config.get("vc_role_guild_id", "") or ""),
            "vc_role_channel_id": str(bot_config.get("vc_role_channel_id", "") or ""),
            "vc_role_channel_name": str(bot_config.get("vc_role_channel_name", "Chat") or "Chat"),
            "vc_role_id": str(bot_config.get("vc_role_id", "") or ""),
            "vc_role_name": str(bot_config.get("vc_role_name", "Chatting") or "Chatting"),
        },
        "diagnostics": diag,
        "lastSync": role_sync_manager.last_sync_summary,
    }
