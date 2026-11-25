from typing import Any, Dict, List, Optional

from pydantic import BaseModel

BOT_PORTABLE_CONFIG_KEYS = (
    "reminder_mention_user",
    "reminder_confirm_ephemeral",
    "default_sfx_volume",
    "default_tts_volume",
    "browser_stream_volume",
    "vc_role_sync_enabled",
    "vc_role_guild_id",
    "vc_role_channel_id",
    "vc_role_channel_name",
    "vc_role_id",
    "vc_role_name",
    "text_chat_enabled",
    "text_chat_channel_ids",
    "text_chat_reply_followup",
    "text_chat_context_limit",
    "discord_guild_id",
    "discord_bot_invite_url",
)


class PlayRequest(BaseModel):
    soundId: str
    title: Optional[str] = ""
    category: Optional[str] = "General"
    tags: Optional[List[str]] = []
    profiles: Optional[List[str]] = None
    stackMode: bool = False
    volume: Optional[float] = None


class CacheSoundRequest(BaseModel):
    soundId: str
    title: str
    category: Optional[str] = "General"
    tags: Optional[List[str]] = []
    profiles: Optional[List[str]] = None
    desc: Optional[str] = ""
    audioData: Optional[str] = None
    sourceUrl: Optional[str] = None
    sourceTime: Optional[str] = None
    volume: Optional[float] = 1.0


class SyncLibraryRequest(BaseModel):
    sounds: List[CacheSoundRequest]
    profiles: Optional[List[Dict[str, Any]]] = None
    activeProfileId: Optional[str] = None
    activeProfileName: Optional[str] = None


class SoundboardProfileSyncRequest(BaseModel):
    profiles: Optional[List[Dict[str, Any]]] = None
    activeProfileId: Optional[str] = ""
    activeProfileName: Optional[str] = ""


class SoundboardPanelConfigRequest(BaseModel):
    guildId: Optional[str] = None
    channelId: str
    threadLogEnabled: Optional[bool] = None


class SoundboardBlockUserRequest(BaseModel):
    userId: str
    displayName: Optional[str] = ""
    reason: Optional[str] = ""


class TTSStreamRequest(BaseModel):
    audioData: str
    volume: Optional[float] = 1.0


class BotIdentitySyncRequest(BaseModel):
    profileId: Optional[str] = ""
    profileName: Optional[str] = ""
    nickname: Optional[str] = ""
    avatarData: Optional[str] = None
    avatarUrl: Optional[str] = None
    resetAvatar: bool = False
    guildId: Optional[str] = None


class NotifyRequest(BaseModel):
    event: str
    data: Dict[str, Any]


class UpdateBotConfigRequest(BaseModel):
    discord_webhook_url: Optional[str] = None
    clear_discord_webhook_url: bool = False
    reminder_webhook_url: Optional[str] = None
    clear_reminder_webhook_url: bool = False
    reminder_mention_user: Optional[bool] = None
    reminder_confirm_ephemeral: Optional[bool] = None
    default_sfx_volume: Optional[float] = None
    default_tts_volume: Optional[float] = None
    browser_stream_volume: Optional[float] = None
    vc_role_sync_enabled: Optional[bool] = None
    vc_role_guild_id: Optional[str] = None
    vc_role_channel_id: Optional[str] = None
    vc_role_channel_name: Optional[str] = None
    vc_role_id: Optional[str] = None
    vc_role_name: Optional[str] = None
    clear_vc_role_config: bool = False
    discord_guild_id: Optional[str] = None
    clear_discord_guild_id: bool = False
    discord_bot_invite_url: Optional[str] = None
    clear_discord_bot_invite_url: bool = False
    discord_token: Optional[str] = None
    clear_discord_token: bool = False
    text_chat_enabled: Optional[bool] = None
    text_chat_channel_ids: Optional[List[str]] = None
    text_chat_reply_followup: Optional[bool] = None
    text_chat_context_limit: Optional[int] = None


class TestWebhookRequest(BaseModel):
    webhook_url: Optional[str] = None
    target: str = "transcript"


class BotConfigImportRequest(BaseModel):
    format: str
    schema_version: int = 1
    secrets_included: bool = False
    config: Dict[str, Any] = {}
    webhooks: Optional[Dict[str, str]] = None


class VoiceJoinRequest(BaseModel):
    channelId: str


