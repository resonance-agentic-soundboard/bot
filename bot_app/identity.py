import asyncio
import base64
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import discord
import httpx

from .settings import (
    DEFAULT_AVATAR_PATH,
    IDENTITY_STATE_PATH,
    MAX_AVATAR_BYTES,
    get_effective_guild_id,
    logger,
)
from .telemetry import bot_telemetry


def safe_username(raw_name: str) -> str:
    cleaned = (raw_name or "Speaker").strip()[:80]
    for forbidden in ("discord", "clyde"):
        if forbidden in cleaned.lower():
            cleaned = cleaned.replace("Discord", "User").replace("discord", "user")
            cleaned = cleaned.replace("Clyde", "User").replace("clyde", "user")
    return cleaned or "Speaker"


def is_valid_image_bytes(raw: bytes) -> bool:
    if not raw or len(raw) < 8:
        return False
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if raw.startswith(b"\xff\xd8\xff"):
        return True
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return True
    if raw[:4] == b"RIFF" and len(raw) >= 12 and raw[8:12] == b"WEBP":
        return True
    return False


def decode_avatar_data_uri(avatar_data: str) -> bytes:
    b64_str = (avatar_data or "").strip()
    if ";base64," in b64_str:
        _, b64_str = b64_str.split(";base64,", 1)
    raw = base64.b64decode(b64_str)
    if len(raw) > MAX_AVATAR_BYTES:
        raise ValueError(f"Avatar image exceeds {MAX_AVATAR_BYTES // (1024 * 1024)}MB limit")
    if not is_valid_image_bytes(raw):
        raise ValueError("Unsupported avatar image format (use PNG, JPEG, WebP, or GIF)")
    return raw


class BotIdentityManager:
    """
    Manages character-driven Discord bot nickname, global avatar (with original PFP snapshot &
    SHA-256 deduplication), and transcript/reminder webhook branding.
    """

    def __init__(self, state_path: Path, default_avatar_path: Path) -> None:
        self._state_path = state_path
        self._default_avatar_path = default_avatar_path
        self._lock = threading.Lock()
        self._apply_lock: Optional[asyncio.Lock] = None
        self._default_url_probe: Tuple[str, bool, float] = ("", False, 0.0)
        self._bot: Optional[discord.Client] = None
        self.state: Dict[str, Any] = self._load()

    def bind_bot(self, client: discord.Client) -> None:
        self._bot = client

    def get_bot_avatar_url(self) -> str:
        if self._bot and self._bot.user and getattr(self._bot.user, "display_avatar", None):
            return str(self._bot.user.display_avatar.url)
        return ""

    def _get_apply_lock(self) -> asyncio.Lock:
        if self._apply_lock is None:
            self._apply_lock = asyncio.Lock()
        return self._apply_lock

    def _load(self) -> Dict[str, Any]:
        defaults: Dict[str, Any] = {
            "active_profile_id": "",
            "active_profile_name": "",
            "active_nickname": "",
            "webhook_username": "Resonance",
            "webhook_avatar_url": "",
            "last_avatar_sha256": "",
            "default_avatar_sha256": "",
            "default_bot_username": "",
            "default_bot_avatar_url": "",
            "has_custom_avatar": False,
        }
        if self._state_path.exists():
            try:
                saved = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    defaults.update({k: v for k, v in saved.items() if v is not None})
            except Exception as exc:
                logger.warning("Failed to read %s: %s", self._state_path, exc)
        return defaults

    def _save(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(self.state, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to save %s: %s", self._state_path, exc)

    def public_summary(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "profileId": self.state.get("active_profile_id") or "",
                "profileName": self.state.get("active_profile_name") or "",
                "nickname": self.state.get("active_nickname") or "",
                "webhookUsername": self.state.get("webhook_username") or "Resonance",
                "hasCustomAvatar": bool(self.state.get("has_custom_avatar", False)),
                "defaultAvatarCached": bool(
                    self._default_avatar_path.exists() or self.state.get("default_avatar_sha256") == "none"
                ),
            }

    async def snapshot_original_avatar(self, client: discord.Client) -> None:
        user = getattr(client, "user", None)
        if user is None:
            return

        changed = False
        with self._lock:
            if not self.state.get("default_bot_username") and getattr(user, "name", None):
                self.state["default_bot_username"] = str(user.name)
                changed = True
            already_cached = (
                self._default_avatar_path.exists()
                or self.state.get("default_avatar_sha256") == "none"
            )
            has_custom = bool(self.state.get("has_custom_avatar", False))

        if already_cached or has_custom:
            if changed:
                with self._lock:
                    self._save()
            return

        display_asset = getattr(user, "display_avatar", None)
        custom_asset = getattr(user, "avatar", None)
        orig_url = str(display_asset.url) if display_asset else ""

        if custom_asset is None:
            with self._lock:
                self.state["default_avatar_sha256"] = "none"
                if not self.state.get("last_avatar_sha256"):
                    self.state["last_avatar_sha256"] = "none"
                if orig_url and not self.state.get("default_bot_avatar_url"):
                    self.state["default_bot_avatar_url"] = orig_url
                self._save()
            return

        raw: Optional[bytes] = None
        try:
            raw = await custom_asset.read()
        except Exception:
            if orig_url:
                try:
                    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as http_client:
                        resp = await http_client.get(orig_url)
                        if resp.status_code == 200 and is_valid_image_bytes(resp.content):
                            raw = resp.content
                except Exception:
                    raw = None

        if raw and is_valid_image_bytes(raw):
            digest = hashlib.sha256(raw).hexdigest()
            self._default_avatar_path.parent.mkdir(parents=True, exist_ok=True)
            self._default_avatar_path.write_bytes(raw)
            with self._lock:
                self.state["default_avatar_sha256"] = digest
                if not self.state.get("last_avatar_sha256"):
                    self.state["last_avatar_sha256"] = digest
                if orig_url:
                    self.state["default_bot_avatar_url"] = orig_url
                self._save()
            bot_telemetry.emit("DISCORD", "Cached original bot avatar for safe character fallback", "INFO")

    def get_transcript_webhook_identity(self) -> Tuple[str, str]:
        with self._lock:
            raw_name = (
                self.state.get("webhook_username")
                or self.state.get("active_nickname")
                or self.state.get("default_bot_username")
                or "Resonance"
            )
            saved_avatar = self.state.get("webhook_avatar_url") or ""
        live_avatar = self.get_bot_avatar_url()
        avatar = saved_avatar if saved_avatar.startswith("http") else live_avatar
        return safe_username(raw_name), avatar

    async def get_reminder_webhook_identity(self) -> Tuple[str, str]:
        """Reminders stay neutral under the bot's original default name & original PFP."""
        bot_user = getattr(self._bot, "user", None) if self._bot else None
        with self._lock:
            default_name = (
                self.state.get("default_bot_username")
                or (bot_user.name if bot_user else "Resonance")
                or "Resonance"
            )
            has_custom = bool(self.state.get("has_custom_avatar", False))
            default_url = str(self.state.get("default_bot_avatar_url") or "")

        username = safe_username(default_name)
        if not has_custom:
            return username, self.get_bot_avatar_url()

        if default_url.startswith("http"):
            cached_url, cached_ok, checked_ts = self._default_url_probe
            now = time.monotonic()
            if cached_url == default_url and (now - checked_ts) < 300.0:
                return username, (default_url if cached_ok else "")
            ok = False
            try:
                async with httpx.AsyncClient(timeout=3.0, follow_redirects=True) as client:
                    resp = await client.head(default_url)
                    ok = resp.status_code == 200
            except Exception:
                ok = False
            self._default_url_probe = (default_url, ok, now)
            return username, (default_url if ok else "")

        return username, ""

    async def _download_avatar_url(self, url: str) -> bytes:
        clean = (url or "").strip()
        if not (clean.startswith("https://") or clean.startswith("http://")):
            raise ValueError("Avatar URL must start with https:// or http://")
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(clean)
            if resp.status_code != 200:
                raise ValueError(f"HTTP {resp.status_code} fetching avatar URL")
            raw = resp.content
            if len(raw) > MAX_AVATAR_BYTES:
                raise ValueError(f"Remote avatar exceeds {MAX_AVATAR_BYTES // (1024 * 1024)}MB limit")
            if not is_valid_image_bytes(raw):
                raise ValueError("Remote URL did not return a valid PNG, JPEG, WebP, or GIF image")
            return raw

    async def apply_identity(
        self,
        *,
        profile_id: str = "",
        profile_name: str = "",
        nickname: str = "",
        avatar_data: Optional[str] = None,
        avatar_url: Optional[str] = None,
        reset_avatar: bool = False,
        guild_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        bot = self._bot
        async with self._get_apply_lock():
            clean_nick = (nickname or "").strip()[:32]
            clean_url = (avatar_url or "").strip()
            clean_name = (profile_name or "").strip()
            warnings: List[str] = []

            if not bot or not bot.is_ready() or not bot.user:
                with self._lock:
                    default_name = self.state.get("default_bot_username") or "Resonance"
                    wh_user = safe_username(clean_nick or clean_name or default_name)
                    self.state["active_profile_id"] = profile_id
                    self.state["active_profile_name"] = clean_name
                    self.state["active_nickname"] = clean_nick
                    self.state["webhook_username"] = wh_user
                    if clean_url.startswith("http"):
                        self.state["webhook_avatar_url"] = clean_url
                    elif reset_avatar:
                        self.state["webhook_avatar_url"] = ""
                    self._save()
                return {
                    "status": "bot_not_ready",
                    "synced": False,
                    "profileId": profile_id,
                    "warnings": ["bot_not_ready"],
                }

            await self.snapshot_original_avatar(bot)

            target_guilds: List[discord.Guild] = []
            requested_gid, _ = get_effective_guild_id(guild_id)
            if requested_gid and requested_gid.isdigit():
                matched = discord.utils.get(bot.guilds, id=int(requested_gid))
                if matched:
                    target_guilds = [matched]
            if not target_guilds:
                target_guilds = list(getattr(bot, "guilds", []) or [])

            desired_nick: Optional[str] = clean_nick if clean_nick else None
            updated_guilds = 0
            nick_forbidden = False
            nick_error = False

            for guild in target_guilds:
                me = getattr(guild, "me", None)
                if me is None:
                    continue
                current_nick = getattr(me, "nick", None)
                if (current_nick or "") == (desired_nick or ""):
                    continue
                try:
                    await me.edit(nick=desired_nick, reason="Resonance character profile sync")
                    updated_guilds += 1
                except discord.Forbidden:
                    nick_forbidden = True
                    bot_telemetry.emit(
                        "DISCORD",
                        f"Missing 'Change Nickname' permission in '{guild.name}' (re-invite bot or grant permission)",
                        "WARN",
                    )
                except discord.HTTPException as exc:
                    nick_error = True
                    bot_telemetry.emit(
                        "DISCORD",
                        f"Failed to update nickname in '{guild.name}': HTTP {exc.status}",
                        "WARN",
                    )
                except Exception as exc:
                    nick_error = True
                    bot_telemetry.emit(
                        "DISCORD",
                        f"Failed to update nickname in '{guild.name}': {exc}",
                        "WARN",
                    )

            if nick_forbidden:
                warnings.append("nick_forbidden")
            elif nick_error:
                warnings.append("nick_error")

            if updated_guilds > 0:
                nick_status = "updated"
                nick_label = clean_nick or "(default bot username)"
                bot_telemetry.emit(
                    "DISCORD",
                    f"Updated bot nickname -> '{nick_label}' across {updated_guilds} server(s)",
                    "INFO",
                )
            elif nick_forbidden:
                nick_status = "forbidden"
            elif nick_error:
                nick_status = "error"
            else:
                nick_status = "unchanged"

            avatar_status = "unchanged"
            target_bytes: Optional[bytes] = None
            target_hash: Optional[str] = None
            target_is_custom = False
            should_attempt_avatar = False

            if avatar_data:
                try:
                    target_bytes = decode_avatar_data_uri(avatar_data)
                    target_hash = hashlib.sha256(target_bytes).hexdigest()
                    target_is_custom = True
                    should_attempt_avatar = True
                except Exception as exc:
                    avatar_status = "invalid"
                    warnings.append("avatar_invalid")
                    bot_telemetry.emit("DISCORD", f"Rejected invalid avatar upload: {exc}", "WARN")
            elif clean_url:
                try:
                    target_bytes = await self._download_avatar_url(clean_url)
                    target_hash = hashlib.sha256(target_bytes).hexdigest()
                    target_is_custom = True
                    should_attempt_avatar = True
                except Exception as exc:
                    avatar_status = "fetch_failed"
                    warnings.append("avatar_fetch_failed")
                    bot_telemetry.emit("DISCORD", f"Could not fetch character avatar URL: {exc}", "WARN")
            elif reset_avatar or (not avatar_data and not clean_url):
                target_is_custom = False
                if self._default_avatar_path.exists():
                    target_bytes = self._default_avatar_path.read_bytes()
                    target_hash = hashlib.sha256(target_bytes).hexdigest()
                    should_attempt_avatar = True
                elif self.state.get("default_avatar_sha256") == "none":
                    target_bytes = None
                    target_hash = "none"
                    should_attempt_avatar = True

            if should_attempt_avatar and target_hash is not None:
                prev_hash = str(self.state.get("last_avatar_sha256") or "")
                if prev_hash == target_hash:
                    avatar_status = "unchanged"
                    with self._lock:
                        self.state["has_custom_avatar"] = target_is_custom
                else:
                    try:
                        await bot.user.edit(avatar=target_bytes)
                        avatar_status = "updated" if target_is_custom else "restored"
                        with self._lock:
                            self.state["last_avatar_sha256"] = target_hash
                            self.state["has_custom_avatar"] = target_is_custom
                        self._default_url_probe = ("", False, 0.0)
                        action_label = (
                            f"Updated bot Discord avatar for '{clean_name or profile_id}'"
                            if target_is_custom
                            else "Restored original default bot Discord avatar"
                        )
                        bot_telemetry.emit("DISCORD", action_label, "INFO")
                    except discord.HTTPException as exc:
                        err_lower = str(exc).lower()
                        if exc.status == 429 or "too fast" in err_lower or "rate limit" in err_lower:
                            avatar_status = "rate_limited"
                            warnings.append("avatar_rate_limited")
                            bot_telemetry.emit(
                                "DISCORD",
                                "Discord rate-limited bot avatar edit (cooldown active); nickname & webhook updated",
                                "WARN",
                            )
                        else:
                            avatar_status = "error"
                            warnings.append("avatar_error")
                            bot_telemetry.emit(
                                "DISCORD",
                                f"Discord rejected bot avatar edit (HTTP {exc.status}): {exc}",
                                "WARN",
                            )
                    except Exception as exc:
                        avatar_status = "error"
                        warnings.append("avatar_error")
                        bot_telemetry.emit("DISCORD", f"Bot avatar edit error: {exc}", "WARN")

            live_avatar_url = self.get_bot_avatar_url()
            with self._lock:
                default_name = (
                    self.state.get("default_bot_username")
                    or (bot.user.name if bot.user else "Resonance")
                    or "Resonance"
                )
                wh_user = safe_username(clean_nick or clean_name or default_name)

                if target_is_custom and avatar_status in ("rate_limited", "error") and clean_url.startswith("http"):
                    wh_avatar = clean_url
                elif target_is_custom and avatar_status == "fetch_failed":
                    wh_avatar = clean_url if clean_url.startswith("https://") else live_avatar_url
                else:
                    wh_avatar = live_avatar_url

                self.state["active_profile_id"] = profile_id
                self.state["active_profile_name"] = clean_name
                self.state["active_nickname"] = clean_nick
                self.state["webhook_username"] = wh_user
                self.state["webhook_avatar_url"] = wh_avatar
                self._save()

            return {
                "status": "ok",
                "synced": True,
                "profileId": profile_id,
                "nickname": {
                    "status": nick_status,
                    "applied": clean_nick,
                    "updatedGuilds": updated_guilds,
                },
                "avatar": {
                    "status": avatar_status,
                    "hasCustomAvatar": bool(self.state.get("has_custom_avatar", False)),
                },
                "webhook": {
                    "username": wh_user,
                    "avatarUrl": wh_avatar,
                },
                "warnings": warnings,
            }


bot_identity = BotIdentityManager(IDENTITY_STATE_PATH, DEFAULT_AVATAR_PATH)
