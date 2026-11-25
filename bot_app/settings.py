import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("resonance-bot")

# Clean any accidental quotes/whitespace from .env values
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip().strip('"').strip("'")
DISCORD_GUILD_ID = os.getenv("DISCORD_GUILD_ID", "").strip().strip('"').strip("'")
DISCORD_BOT_INVITE_URL = os.getenv("DISCORD_BOT_INVITE_URL", "").strip().strip('"').strip("'")

# Required Discord guild permissions bitmask:
# View Channels (1024) + Send Messages (2048) + Embed Links (16384)
# + Connect (1048576) + Speak (2097152) + Use Voice Activity (33554432)
# + Change Nickname (67108864) + Manage Roles (268435456) = 372263936
REQUIRED_GUILD_PERMISSIONS: Tuple[Tuple[str, str, int], ...] = (
    ("view_channel", "View Channels", 1 << 10),
    ("send_messages", "Send Messages", 1 << 11),
    ("embed_links", "Embed Links", 1 << 14),
    ("connect", "Connect", 1 << 20),
    ("speak", "Speak", 1 << 21),
    ("use_voice_activation", "Use Voice Activity", 1 << 25),
    ("change_nickname", "Change Nickname", 1 << 26),
    ("manage_roles", "Manage Roles", 1 << 28),
)
DEFAULT_INVITE_PERMISSIONS_INT = sum(bit for _, _, bit in REQUIRED_GUILD_PERMISSIONS)
DEFAULT_INVITE_PERMISSIONS = str(DEFAULT_INVITE_PERMISSIONS_INT)
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip().strip('"').strip("'")
REMINDER_WEBHOOK_URL = os.getenv("REMINDER_WEBHOOK_URL", "").strip().strip('"').strip("'")
REMINDER_MENTION_USER = os.getenv("REMINDER_MENTION_USER", "true").lower() in ("true", "1", "yes")
REMINDER_CONFIRM_EPHEMERAL = os.getenv("REMINDER_CONFIRM_EPHEMERAL", "false").lower() in ("true", "1", "yes")
VC_ROLE_SYNC_ENABLED = os.getenv("VC_ROLE_SYNC_ENABLED", "true").lower() in ("true", "1", "yes")
VC_ROLE_GUILD_ID = os.getenv("VC_ROLE_GUILD_ID", "").strip().strip('"').strip("'")
VC_ROLE_CHANNEL_ID = os.getenv("VC_ROLE_CHANNEL_ID", "").strip().strip('"').strip("'")
VC_ROLE_CHANNEL_NAME = os.getenv("VC_ROLE_CHANNEL_NAME", "Chat").strip().strip('"').strip("'") or "Chat"
VC_ROLE_ID = os.getenv("VC_ROLE_ID", "").strip().strip('"').strip("'")
VC_ROLE_NAME = os.getenv("VC_ROLE_NAME", "Chatting").strip().strip('"').strip("'") or "Chatting"
TEXT_CHAT_ENABLED = os.getenv("TEXT_CHAT_ENABLED", "true").lower() in ("true", "1", "yes")
BOT_PORT = int(os.getenv("BOT_PORT", "8443"))

DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
CACHE_DIR = DATA_DIR / "cache"
TTS_TMP_DIR = DATA_DIR / "tts_tmp"
MANIFEST_PATH = DATA_DIR / "manifest.json"
CONFIG_PATH = DATA_DIR / "bot_config.json"
DEFAULT_AVATAR_PATH = DATA_DIR / "default_bot_avatar.bin"
IDENTITY_STATE_PATH = DATA_DIR / "bot_identity_state.json"
ROLE_SYNC_STATE_PATH = DATA_DIR / "vc_role_sync_state.json"
SOUNDBOARD_PANEL_STATE_PATH = DATA_DIR / "soundboard_panel_state.json"
MAX_AVATAR_BYTES = 8 * 1024 * 1024
API_KEY = os.getenv("API_KEY", "").strip()

# Discord PCM format constants: 48kHz, 16-bit signed stereo, 20ms frame = 3840 bytes
FRAME_BYTES = 3840
SAMPLES_PER_FRAME = FRAME_BYTES // 2

AUDIO_MIME_TO_EXT: Dict[str, str] = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/flac": "flac",
}


def ensure_data_dirs() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    TTS_TMP_DIR.mkdir(parents=True, exist_ok=True)


def clamp_volume(value: Any, default: float = 1.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = default
    return max(0.0, min(v, 1.5))


def clamp_context_limit(value: Any, default: int = 10) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = default
    return max(0, min(v, 20))


def normalize_channel_id_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(item or "").strip() for item in raw]
    else:
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = item.strip().strip('"').strip("'")
        if cleaned.startswith("<#") and cleaned.endswith(">"):
            cleaned = cleaned[2:-1].strip()
        if not cleaned.isdigit() or len(cleaned) < 15 or len(cleaned) > 22:
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def decode_audio_data_uri(audio_data: str, default_ext: str = "audio") -> Tuple[bytes, str]:
    ext = default_ext
    b64_str = audio_data
    if ";base64," in audio_data:
        header, b64_str = audio_data.split(";base64,", 1)
        mime = header.replace("data:", "").strip().lower()
        if mime in AUDIO_MIME_TO_EXT:
            ext = AUDIO_MIME_TO_EXT[mime]
        elif "mp3" in mime or "mpeg" in mime:
            ext = "mp3"
        elif "wav" in mime:
            ext = "wav"
        elif "ogg" in mime:
            ext = "ogg"
        elif "webm" in mime:
            ext = "webm"
        elif "flac" in mime:
            ext = "flac"
        elif "m4a" in mime or "mp4" in mime:
            ext = "m4a"
    return base64.b64decode(b64_str), ext


def format_repeat_interval(seconds: Any) -> str:
    try:
        sec = int(seconds)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    if sec % 604800 == 0:
        weeks = sec // 604800
        return "Weekly" if weeks == 1 else f"Every {weeks} weeks"
    if sec % 86400 == 0:
        days = sec // 86400
        return "Daily" if days == 1 else f"Every {days} days"
    if sec % 3600 == 0:
        hours = sec // 3600
        return "Hourly" if hours == 1 else f"Every {hours} hours"
    if sec % 60 == 0:
        return f"Every {sec // 60} min"
    return f"Every {sec}s"


def format_reminder_due_at(due_at: Any, due_at_utc: Any = None) -> str:
    candidate = due_at_utc if due_at_utc is not None else due_at
    if isinstance(candidate, (int, float)) and candidate > 0:
        return f"<t:{int(candidate)}:f>"
    if isinstance(candidate, str):
        stripped = candidate.strip()
        if not stripped:
            return "Now"
        try:
            ts = float(stripped)
            if ts > 0:
                return f"<t:{int(ts)}:f>"
        except ValueError:
            return stripped
    if due_at:
        return str(due_at)
    return "Now"


def mask_url(url: str) -> str:
    if not url:
        return ""
    if len(url) <= 12:
        return "********"
    return url[:12] + "..." + url[-6:]


def mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 10:
        return "********"
    return secret[:6] + "..." + secret[-4:]


class BotConfigStore:
    def __init__(self, path: Path):
        self.path = path
        self.config: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        defaults = {
            "discord_webhook_url": DISCORD_WEBHOOK_URL,
            "reminder_webhook_url": REMINDER_WEBHOOK_URL,
            "reminder_mention_user": REMINDER_MENTION_USER,
            "reminder_confirm_ephemeral": REMINDER_CONFIRM_EPHEMERAL,
            "default_sfx_volume": float(os.getenv("DEFAULT_SFX_VOLUME", "1.0")),
            "default_tts_volume": float(os.getenv("DEFAULT_TTS_VOLUME", "1.0")),
            "browser_stream_volume": float(os.getenv("DEFAULT_BROWSER_STREAM_VOLUME", "1.0")),
            "vc_role_sync_enabled": VC_ROLE_SYNC_ENABLED,
            "vc_role_guild_id": VC_ROLE_GUILD_ID,
            "vc_role_channel_id": VC_ROLE_CHANNEL_ID,
            "vc_role_channel_name": VC_ROLE_CHANNEL_NAME,
            "vc_role_id": VC_ROLE_ID,
            "vc_role_name": VC_ROLE_NAME,
            "text_chat_enabled": TEXT_CHAT_ENABLED,
            "text_chat_channel_ids": [],
            "text_chat_reply_followup": True,
            "text_chat_context_limit": 10,
            "discord_guild_id": "",
            "discord_bot_invite_url": "",
            "discord_token": "",
        }
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                defaults.update({k: v for k, v in saved.items() if v is not None})
            except Exception as e:
                logger.warning("Failed to read %s: %s", self.path, e)
        defaults["text_chat_channel_ids"] = normalize_channel_id_list(defaults.get("text_chat_channel_ids"))
        defaults["text_chat_context_limit"] = clamp_context_limit(defaults.get("text_chat_context_limit", 10))
        defaults["text_chat_enabled"] = bool(defaults.get("text_chat_enabled", True))
        defaults["text_chat_reply_followup"] = bool(defaults.get("text_chat_reply_followup", True))
        return defaults

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning("Failed to save %s: %s", self.path, e)

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        for k, v in patch.items():
            if k in ("discord_webhook_url", "reminder_webhook_url", "reminder_mention_user", "reminder_confirm_ephemeral"):
                self.config[k] = bool(v) if k in ("reminder_mention_user", "reminder_confirm_ephemeral") else v
            elif k in ("default_sfx_volume", "default_tts_volume", "browser_stream_volume"):
                self.config[k] = clamp_volume(v)
            elif k in ("vc_role_sync_enabled", "text_chat_enabled", "text_chat_reply_followup"):
                self.config[k] = bool(v)
            elif k == "text_chat_channel_ids":
                self.config[k] = normalize_channel_id_list(v)
            elif k == "text_chat_context_limit":
                self.config[k] = clamp_context_limit(v)
            elif k in (
                "vc_role_guild_id",
                "vc_role_channel_id",
                "vc_role_channel_name",
                "vc_role_id",
                "vc_role_name",
                "discord_guild_id",
                "discord_bot_invite_url",
                "discord_token",
            ):
                self.config[k] = str(v or "").strip().strip('"').strip("'")
        self.save()
        return self.config


class BotRuntimeState:
    """Shared mutable event-loop, gateway-error, and guild auto-detection holders."""

    def __init__(self) -> None:
        self.main_loop: Optional[asyncio.AbstractEventLoop] = None
        self.bot_error: Optional[str] = None
        self.bot_warning: Optional[str] = None
        self.auto_detected_guild_id: Optional[str] = None
        self.ensure_discord_started: Any = None
        self.gateway_phase: str = "idle"
        self.last_close_code: Optional[int] = None
        self.last_close_reason: Optional[str] = None
        self.last_disconnect_at: Optional[float] = None
        self.last_ready_at: Optional[float] = None
        self.reconnect_attempts: int = 0
        self.intent_fallback_active: bool = False
        self.preferred_members_intent: bool = True
        self.preferred_message_content_intent: bool = True
        self.message_content_fallback_active: bool = False
        self.last_gateway_probe: Optional[Dict[str, Any]] = None


ensure_data_dirs()
bot_config = BotConfigStore(CONFIG_PATH)
runtime_state = BotRuntimeState()


def get_discord_token() -> Tuple[str, str]:
    """Resolve Discord bot token with .env taking precedence over UI-saved bot_config."""
    if DISCORD_TOKEN:
        return DISCORD_TOKEN, "env"
    saved = str(bot_config.get("discord_token", "") or "").strip().strip('"').strip("'")
    if saved:
        return saved, "ui"
    return "", "none"


def get_effective_guild_id(explicit_guild_id: Optional[str] = None) -> Tuple[Optional[str], str]:
    """
    Resolve target Discord Guild ID in precedence order:
      1. Explicit caller/API parameter
      2. UI runtime override (bot_config['discord_guild_id'])
      3. .env DISCORD_GUILD_ID
      4. Auto-detected Guild ID from connected gateway membership
    """
    candidates = (
        (explicit_guild_id, "explicit"),
        (bot_config.get("discord_guild_id", ""), "ui_override"),
        (DISCORD_GUILD_ID, "env"),
        (runtime_state.auto_detected_guild_id, "auto_detected"),
    )
    for raw, source in candidates:
        cleaned = str(raw or "").strip().strip('"').strip("'")
        if cleaned.isdigit():
            return cleaned, source
    return None, "none"


def build_discord_invite_url(
    *,
    configured_url: Optional[str] = None,
    env_url: Optional[str] = None,
    client_id: Optional[Any] = None,
    guild_id: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Build the Discord OAuth2 / Install Link URL with required permissions (372262912),
    bot + applications.commands scopes, guild integration_type=0, and optional guild_id.
    """
    ui_url = str(
        bot_config.get("discord_bot_invite_url", "") if configured_url is None else configured_url
    ).strip()
    fallback_env_url = str(DISCORD_BOT_INVITE_URL if env_url is None else env_url).strip()

    raw_url: Optional[str] = None
    source: Optional[str] = None
    if ui_url:
        raw_url = ui_url
        source = "ui_override"
    elif fallback_env_url:
        raw_url = fallback_env_url
        source = "env"
    elif client_id:
        raw_url = (
            f"https://discord.com/oauth2/authorize?client_id={client_id}"
            f"&permissions={DEFAULT_INVITE_PERMISSIONS}&integration_type=0"
            f"&scope=bot+applications.commands"
        )
        source = "auto"
    else:
        return None, None

    target_gid = str(guild_id or "").strip()
    if not target_gid.isdigit():
        target_gid = ""

    parsed = urlparse(raw_url)
    host = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    oauth_hosts = {
        "discord.com",
        "www.discord.com",
        "discordapp.com",
        "www.discordapp.com",
        "ptb.discord.com",
        "canary.discord.com",
    }
    if host not in oauth_hosts or path != "/oauth2/authorize":
        return raw_url, source

    params_list = parse_qsl(parsed.query, keep_blank_values=True)
    params: Dict[str, str] = {}
    ordered_keys: List[str] = []
    for k, v in params_list:
        if k not in params:
            ordered_keys.append(k)
        params[k] = v

    existing_perms = str(params.get("permissions", "") or "").strip()
    if existing_perms.isdigit():
        merged_perms = int(existing_perms) | DEFAULT_INVITE_PERMISSIONS_INT
    else:
        merged_perms = DEFAULT_INVITE_PERMISSIONS_INT
    params["permissions"] = str(merged_perms)
    if "permissions" not in ordered_keys:
        ordered_keys.append("permissions")

    if not str(params.get("integration_type", "") or "").strip():
        params["integration_type"] = "0"
        if "integration_type" not in ordered_keys:
            ordered_keys.append("integration_type")

    raw_scope = str(params.get("scope", "") or "").strip()
    scope_tokens = [s for s in raw_scope.replace(",", " ").split() if s]
    for req_scope in ("bot", "applications.commands"):
        if req_scope not in scope_tokens:
            scope_tokens.append(req_scope)
    params["scope"] = " ".join(scope_tokens)
    if "scope" not in ordered_keys:
        ordered_keys.append("scope")

    if target_gid:
        params["guild_id"] = target_gid
        if "guild_id" not in ordered_keys:
            ordered_keys.append("guild_id")
        # Keep guild selection editable in Discord's modal so users can recover if needed
        params.pop("disable_guild_select", None)
        if "disable_guild_select" in ordered_keys:
            ordered_keys.remove("disable_guild_select")

    final_pairs = [(k, params[k]) for k in ordered_keys if k in params]
    rebuilt = parsed._replace(query=urlencode(final_pairs))
    return urlunparse(rebuilt), source

