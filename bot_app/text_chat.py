import asyncio
from collections import deque
from contextlib import nullcontext
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple

import discord

from .audio import audio_hub
from .settings import (
    bot_config,
    clamp_context_limit,
    get_effective_guild_id,
    logger,
    normalize_channel_id_list,
    runtime_state,
)
from .telemetry import bot_telemetry

MAX_DISCORD_REPLY_LEN = 1950

_BASE_WAKE_PHRASES: Tuple[str, ...] = (
    "hey resonance",
    "hey res",
    "hey rez",
    "hi resonance",
    "hi res",
    "hi rez",
    "hej resonance",
    "hej res",
    "hej rez",
    "yo res",
    "yo rez",
)


def _fold_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def split_discord_reply(text: str, limit: int = MAX_DISCORD_REPLY_LEN) -> List[str]:
    clean = str(text or "").strip()
    if not clean:
        return []
    cap = max(200, min(int(limit), 2000))
    chunks: List[str] = []
    remaining = clean
    while remaining:
        if len(remaining) <= cap:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, cap)
        if split_at < cap // 3:
            split_at = remaining.rfind(" ", 0, cap)
        if split_at < cap // 3:
            split_at = cap
        part = remaining[:split_at].strip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].strip()
    return chunks


def get_allowed_channel_ids() -> List[str]:
    return normalize_channel_id_list(bot_config.get("text_chat_channel_ids", []))


def is_channel_allowed(channel: Any, allowed_ids: Optional[Iterable[str]] = None) -> Tuple[bool, Optional[str]]:
    ids = set(normalize_channel_id_list(list(allowed_ids) if allowed_ids is not None else get_allowed_channel_ids()))
    if not ids or channel is None:
        return False, None
    cid = str(getattr(channel, "id", "") or "").strip()
    if cid and cid in ids:
        return True, cid
    parent_id = str(getattr(channel, "parent_id", "") or "").strip()
    if parent_id and parent_id in ids:
        return True, parent_id
    return False, None


def allow_text_chat_channel(channel_id: Any, *, actor: str = "", channel_name: str = "") -> Tuple[bool, List[str]]:
    normalized = normalize_channel_id_list([str(channel_id or "").strip()])
    if not normalized:
        return False, get_allowed_channel_ids()
    cid = normalized[0]
    current = get_allowed_channel_ids()
    if cid in current:
        return False, current
    updated = [*current, cid]
    bot_config.update({"text_chat_channel_ids": updated})
    label = f"#{channel_name} ({cid})" if channel_name else cid
    bot_telemetry.emit("CHAT", f"Allowed text-chat channel {label}" + (f" by {actor}" if actor else ""), "INFO")
    return True, get_allowed_channel_ids()


def disallow_text_chat_channel(channel_id: Any, *, actor: str = "", channel_name: str = "") -> Tuple[bool, List[str]]:
    normalized = normalize_channel_id_list([str(channel_id or "").strip()])
    if not normalized:
        return False, get_allowed_channel_ids()
    cid = normalized[0]
    current = get_allowed_channel_ids()
    if cid not in current:
        return False, current
    updated = [item for item in current if item != cid]
    bot_config.update({"text_chat_channel_ids": updated})
    label = f"#{channel_name} ({cid})" if channel_name else cid
    bot_telemetry.emit("CHAT", f"Removed text-chat channel {label}" + (f" by {actor}" if actor else ""), "INFO")
    return True, get_allowed_channel_ids()


def clear_text_chat_channels(*, actor: str = "") -> int:
    current = get_allowed_channel_ids()
    if not current:
        return 0
    bot_config.update({"text_chat_channel_ids": []})
    bot_telemetry.emit(
        "CHAT",
        f"Cleared {len(current)} allowed text-chat channel(s)" + (f" by {actor}" if actor else ""),
        "INFO",
    )
    return len(current)


def inspect_text_channel_permissions(channel: Any) -> Tuple[bool, bool, List[str]]:
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None) if guild is not None else None
    if me is None or not hasattr(channel, "permissions_for"):
        return True, True, []
    perms = channel.permissions_for(me)
    if bool(getattr(perms, "administrator", False)):
        return True, True, []
    can_view = bool(getattr(perms, "view_channel", True))
    can_send = can_view and bool(getattr(perms, "send_messages", True))
    can_history = can_view and bool(getattr(perms, "read_message_history", True))
    missing: List[str] = []
    if not can_view:
        missing.append("View Channel")
    if not bool(getattr(perms, "send_messages", True)):
        missing.append("Send Messages")
    if not bool(getattr(perms, "read_message_history", True)):
        missing.append("Read Message History")
    return can_send, can_history, missing


def build_text_chat_options_payload(bot_obj: Any, guild_id: Optional[str] = None) -> Dict[str, Any]:
    allowed_ids = get_allowed_channel_ids()
    allowed_set = set(allowed_ids)
    effective_gid, _ = get_effective_guild_id(guild_id)
    guilds_list = list(getattr(bot_obj, "guilds", []) or [])
    if effective_gid:
        guilds_list.sort(key=lambda g: (0 if str(getattr(g, "id", "")) == effective_gid else 1, str(getattr(g, "name", "")).lower()))
    else:
        guilds_list.sort(key=lambda g: str(getattr(g, "name", "")).lower())

    channels_payload: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    guild_summaries: List[Dict[str, Any]] = []

    for guild in guilds_list:
        gid = str(getattr(guild, "id", "") or "")
        gname = str(getattr(guild, "name", gid) or gid)
        guild_summaries.append({"id": gid, "name": gname})
        if guild_id and str(guild_id).strip() and gid != str(guild_id).strip():
            continue

        text_channels = list(getattr(guild, "text_channels", []) or [])
        text_channels.sort(key=lambda ch: (getattr(ch, "position", 0), str(getattr(ch, "name", "")).lower()))
        for ch in text_channels:
            cid = str(getattr(ch, "id", "") or "")
            if not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            can_send, can_history, missing = inspect_text_channel_permissions(ch)
            cat = getattr(ch, "category", None)
            channels_payload.append(
                {
                    "id": cid,
                    "name": str(getattr(ch, "name", cid) or cid),
                    "guildId": gid,
                    "guildName": gname,
                    "categoryName": str(cat.name) if cat else None,
                    "allowed": cid in allowed_set,
                    "canSend": can_send,
                    "canReadHistory": can_history,
                    "missingPermissions": missing,
                }
            )

    orphan_ids = [cid for cid in allowed_ids if cid not in seen_ids]
    msg_intent = (
        bot_obj.message_content_intent_enabled()
        if hasattr(bot_obj, "message_content_intent_enabled")
        else bool(getattr(getattr(bot_obj, "intents", None), "message_content", False))
    )
    vc = bot_obj.get_connected_vc() if hasattr(bot_obj, "get_connected_vc") else None

    return {
        "botReady": bool(bot_obj.is_ready()) if hasattr(bot_obj, "is_ready") else False,
        "messageContentIntentEnabled": bool(msg_intent),
        "messageContentFallbackActive": bool(getattr(runtime_state, "message_content_fallback_active", False)),
        "vcConnected": vc is not None,
        "vcChannelName": getattr(getattr(vc, "channel", None), "name", None) if vc else None,
        "guilds": guild_summaries,
        "channels": channels_payload,
        "orphanAllowedChannelIds": orphan_ids,
        "config": {
            "text_chat_enabled": bool(bot_config.get("text_chat_enabled", True)),
            "text_chat_channel_ids": allowed_ids,
            "text_chat_reply_followup": bool(bot_config.get("text_chat_reply_followup", True)),
            "text_chat_context_limit": clamp_context_limit(bot_config.get("text_chat_context_limit", 10)),
        },
    }


def _build_wake_prefixes(
    characters: Optional[List[Dict[str, Any]]] = None,
    active_character_id: str = "",
) -> List[str]:
    phrases: List[str] = list(_BASE_WAKE_PHRASES)
    seen = {p for p in phrases}

    def _add(raw_name: str) -> None:
        folded = _fold_text(raw_name)
        if len(folded) < 2:
            return
        for greeting in ("hey", "hi", "hej"):
            candidate = f"{greeting} {folded}"
            if candidate not in seen:
                seen.add(candidate)
                phrases.append(candidate)

    if characters:
        active_char = next(
            (c for c in characters if (active_character_id and str(c.get("id") or "") == active_character_id) or c.get("active")),
            None,
        )
        if active_char:
            _add(str(active_char.get("name") or ""))
            _add(str(active_char.get("discordNickname") or ""))

    phrases.sort(key=len, reverse=True)
    return phrases


def _strip_leading_wake_phrase(raw_text: str, wake_prefixes: List[str]) -> Optional[str]:
    text = str(raw_text or "").lstrip()
    if not text:
        return None
    folded = _fold_text(text)
    if not folded:
        return None

    for prefix in wake_prefixes:
        if not folded.startswith(prefix):
            continue
        remainder_folded = folded[len(prefix) :]
        if remainder_folded and remainder_folded[0].isalnum():
            # Avoid matching unrelated words like "hey reset" or "hey residents"
            continue
        # Walk raw text forward matching folded prefix length robustly (handle accents/case)
        consumed = 0
        built = ""
        while consumed < len(text) and len(built) < len(prefix):
            ch = text[consumed]
            consumed += 1
            decomposed = unicodedata.normalize("NFKD", ch)
            built += "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
        rest = text[consumed:]
        rest = re.sub(r"^[\s,:;.!\-—]+", "", rest).strip()
        return rest or "hey"
    return None


def _strip_bot_mentions(text: str, bot_id: int) -> str:
    cleaned = re.sub(rf"<@!?{int(bot_id)}>", " ", str(text or ""))
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def _extract_mentions_and_normalize_text(
    text: str,
    message: Any,
    bot_id: int,
    vc_member_ids: set[int],
) -> Tuple[str, List[Dict[str, Any]]]:
    mentioned_users: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    id_to_name: Dict[str, str] = {}

    for m in getattr(message, "mentions", []) or []:
        mid = getattr(m, "id", None)
        if mid is None or int(mid) == int(bot_id):
            continue
        if getattr(m, "bot", False):
            continue
        uid = str(mid)
        display_name = str(
            getattr(m, "display_name", None)
            or getattr(m, "global_name", None)
            or getattr(m, "name", None)
            or uid
        ).strip()
        id_to_name[uid] = display_name
        if uid not in seen_ids:
            seen_ids.add(uid)
            mentioned_users.append(
                {
                    "userId": uid,
                    "displayName": display_name,
                    "username": str(getattr(m, "name", "") or "").strip(),
                    "globalName": str(getattr(m, "global_name", "") or "").strip(),
                    "nickname": str(getattr(m, "nick", "") or "").strip(),
                    "inSameVc": int(mid) in vc_member_ids,
                }
            )

    def _replace_user_tag(match: re.Match[str]) -> str:
        uid = match.group(1)
        if int(uid) == int(bot_id):
            return " "
        name = id_to_name.get(uid)
        if name:
            return f"@{name}"
        return match.group(0)

    normalized = re.sub(r"<@!?(\d+)>", _replace_user_tag, str(text or ""))
    normalized = re.sub(r"[ \t]+", " ", normalized).strip()
    return normalized, mentioned_users


def detect_text_chat_trigger(
    message: Any,
    bot_user: Any,
    *,
    characters: Optional[List[Dict[str, Any]]] = None,
    active_character_id: str = "",
    reply_followup_enabled: bool = True,
    replied_message: Any = None,
) -> Optional[Tuple[str, str]]:
    if not message or not bot_user:
        return None
    if getattr(message, "guild", None) is None:
        return None
    author = getattr(message, "author", None)
    if author is None or getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return None

    bot_id = getattr(bot_user, "id", None)
    if bot_id is None or getattr(author, "id", None) == bot_id:
        return None

    raw_content = str(getattr(message, "content", "") or "")
    has_direct_mention = any(
        getattr(m, "id", None) == bot_id for m in (getattr(message, "mentions", []) or [])
    ) or bool(re.search(rf"<@!?{int(bot_id)}>", raw_content))

    if has_direct_mention:
        cleaned = _strip_bot_mentions(raw_content, int(bot_id))
        return ("mention", cleaned or "hey")

    if reply_followup_enabled:
        ref = getattr(message, "reference", None)
        resolved = replied_message or (getattr(ref, "resolved", None) if ref else None)
        rep_author = getattr(resolved, "author", None) if resolved is not None else None
        if rep_author is not None and getattr(rep_author, "id", None) == bot_id:
            cleaned = _strip_bot_mentions(raw_content, int(bot_id))
            if cleaned:
                return ("reply", cleaned)

    wake_prefixes = _build_wake_prefixes(characters=characters, active_character_id=active_character_id)
    wake_prompt = _strip_leading_wake_phrase(raw_content, wake_prefixes)
    if wake_prompt is not None:
        return ("wake", wake_prompt)

    return None


class TextChatManager:
    def __init__(self) -> None:
        self._bot: Any = None
        self._recent_ids: deque[str] = deque(maxlen=250)
        self._seen_ids: set[str] = set()
        self._channel_locks: Dict[str, asyncio.Lock] = {}

    def bind_bot(self, bot_obj: Any) -> None:
        self._bot = bot_obj

    def _get_channel_lock(self, channel_id: str) -> asyncio.Lock:
        lock = self._channel_locks.get(channel_id)
        if lock is None:
            lock = asyncio.Lock()
            self._channel_locks[channel_id] = lock
        return lock

    def _mark_seen(self, message_id: str) -> bool:
        if not message_id:
            return False
        if message_id in self._seen_ids:
            return True
        if len(self._recent_ids) == self._recent_ids.maxlen:
            oldest = self._recent_ids.popleft()
            self._seen_ids.discard(oldest)
        self._recent_ids.append(message_id)
        self._seen_ids.add(message_id)
        return False

    async def _resolve_replied_message(self, message: Any) -> Any:
        ref = getattr(message, "reference", None)
        if ref is None:
            return None
        resolved = getattr(ref, "resolved", None)
        if resolved is not None:
            return resolved
        msg_id = getattr(ref, "message_id", None)
        channel = getattr(message, "channel", None)
        if msg_id and channel is not None and hasattr(channel, "fetch_message"):
            try:
                return await channel.fetch_message(msg_id)
            except Exception:
                return None
        return None

    async def _fetch_recent_messages(
        self,
        channel: Any,
        *,
        before_message: Any,
        limit: int,
        bot_id: int,
    ) -> List[Dict[str, Any]]:
        cap = clamp_context_limit(limit, default=10)
        if cap <= 0 or channel is None or not hasattr(channel, "history"):
            return []
        collected: List[Dict[str, Any]] = []
        try:
            async for hist_msg in channel.history(limit=cap, before=before_message):
                raw = str(getattr(hist_msg, "content", "") or "").strip()
                if not raw:
                    continue
                clean = _strip_bot_mentions(raw, bot_id)
                for m in getattr(hist_msg, "mentions", []) or []:
                    mid = getattr(m, "id", None)
                    if mid is None or int(mid) == bot_id:
                        continue
                    disp = str(
                        getattr(m, "display_name", None)
                        or getattr(m, "global_name", None)
                        or getattr(m, "name", None)
                        or mid
                    ).strip()
                    clean = re.sub(rf"<@!?{int(mid)}>", f"@{disp}", clean)
                author = getattr(hist_msg, "author", None)
                author_name = str(
                    getattr(author, "display_name", None)
                    or getattr(author, "global_name", None)
                    or getattr(author, "name", None)
                    or "User"
                ).strip()
                collected.append(
                    {
                        "author": author_name,
                        "isBot": bool(getattr(author, "bot", False)),
                        "content": clean[:400],
                    }
                )
        except Exception as exc:
            logger.debug("Text-chat history fetch skipped in #%s: %s", getattr(channel, "name", "?"), exc)
        collected.reverse()
        return collected

    async def _send_reply_chunks(self, message: Any, reply_text: str) -> None:
        chunks = split_discord_reply(reply_text, limit=MAX_DISCORD_REPLY_LEN)
        if not chunks:
            return
        allowed_mentions = discord.AllowedMentions(
            everyone=False,
            roles=False,
            users=False,
            replied_user=True,
        )
        channel = getattr(message, "channel", None)
        for idx, chunk in enumerate(chunks):
            try:
                if idx == 0 and hasattr(message, "reply"):
                    await message.reply(chunk, mention_author=False, allowed_mentions=allowed_mentions)
                elif channel is not None and hasattr(channel, "send"):
                    if idx == 0 and hasattr(discord, "MessageReference"):
                        ref = discord.MessageReference.from_message(message, fail_if_not_exists=False)
                        await channel.send(chunk, reference=ref, allowed_mentions=allowed_mentions)
                    else:
                        await channel.send(chunk, allowed_mentions=allowed_mentions)
            except Exception as exc:
                logger.warning("Failed sending text-chat reply chunk %d: %s", idx + 1, exc)
                if idx == 0 and channel is not None and hasattr(channel, "send"):
                    try:
                        await channel.send(chunk, allowed_mentions=allowed_mentions)
                    except Exception:
                        pass

    async def handle_message(self, message: Any) -> Optional[str]:
        if not bool(bot_config.get("text_chat_enabled", True)):
            return None
        bot_obj = self._bot
        bot_user = getattr(bot_obj, "user", None) if bot_obj is not None else None
        if not bot_obj or not bot_user:
            return None

        allowed, _matched_cid = is_channel_allowed(getattr(message, "channel", None))
        if not allowed:
            return None

        msg_id = str(getattr(message, "id", "") or "").strip()
        replied_message = await self._resolve_replied_message(message)
        characters, active_char_id = audio_hub.get_cached_characters()
        reply_followup = bool(bot_config.get("text_chat_reply_followup", True))

        triggered = detect_text_chat_trigger(
            message,
            bot_user,
            characters=characters,
            active_character_id=active_char_id,
            reply_followup_enabled=reply_followup,
            replied_message=replied_message,
        )
        if not triggered:
            return None

        if msg_id and self._mark_seen(msg_id):
            return None

        trigger_type, raw_prompt = triggered
        channel = getattr(message, "channel", None)
        guild = getattr(message, "guild", None)
        author = getattr(message, "author", None)
        channel_id = str(getattr(channel, "id", "") or "")
        channel_name = str(getattr(channel, "name", "") or "")
        author_name = str(
            getattr(author, "display_name", None)
            or getattr(author, "global_name", None)
            or getattr(author, "name", None)
            or "User"
        ).strip()

        if not audio_hub.has_clients():
            await self._send_reply_chunks(
                message,
                "Resonance Agent is currently offline — try again once it is connected.",
            )
            return None

        vc = bot_obj.get_connected_vc() if hasattr(bot_obj, "get_connected_vc") else None
        vc_channel = getattr(vc, "channel", None) if vc else None
        vc_members_list: List[Dict[str, Any]] = []
        vc_member_ids: set[int] = set()
        for m in (getattr(vc_channel, "members", []) or []):
            mid = getattr(m, "id", None)
            if mid is None or getattr(m, "bot", False):
                continue
            vc_member_ids.add(int(mid))
            vc_members_list.append(
                {
                    "userId": str(mid),
                    "displayName": str(
                        getattr(m, "display_name", None)
                        or getattr(m, "global_name", None)
                        or getattr(m, "name", None)
                        or mid
                    ).strip(),
                    "username": str(getattr(m, "name", "") or "").strip(),
                    "globalName": str(getattr(m, "global_name", "") or "").strip(),
                    "nickname": str(getattr(m, "nick", "") or "").strip(),
                    "inSameVc": True,
                }
            )
        bot_id = int(getattr(bot_user, "id"))
        prompt, mentioned_users = _extract_mentions_and_normalize_text(
            raw_prompt,
            message,
            bot_id,
            vc_member_ids,
        )
        if not prompt:
            prompt = "hey"

        ctx_limit = clamp_context_limit(bot_config.get("text_chat_context_limit", 10))
        recent_messages = await self._fetch_recent_messages(
            channel,
            before_message=message,
            limit=ctx_limit,
            bot_id=bot_id,
        )

        reply_context: Optional[Dict[str, Any]] = None
        if replied_message is not None:
            rep_author = getattr(replied_message, "author", None)
            rep_content = _strip_bot_mentions(
                str(getattr(replied_message, "content", "") or "").strip(),
                bot_id,
            )
            if rep_content:
                reply_context = {
                    "author": str(
                        getattr(rep_author, "display_name", None)
                        or getattr(rep_author, "global_name", None)
                        or getattr(rep_author, "name", None)
                        or "User"
                    ).strip(),
                    "content": rep_content[:400],
                }

        bot_telemetry.emit(
            "CHAT",
            f"Text-chat turn ({trigger_type}) from {author_name} in #{channel_name or channel_id}",
            "INFO",
        )

        payload: Dict[str, Any] = {
            "userId": str(getattr(author, "id", "") or ""),
            "userName": author_name,
            "prompt": prompt,
            "triggerType": trigger_type,
            "channelId": channel_id,
            "channelName": channel_name,
            "guildId": str(getattr(guild, "id", "") or ""),
            "messageId": msg_id,
            "messageUrl": str(getattr(message, "jump_url", "") or ""),
            "messageExcerpt": prompt[:300],
            "recentMessages": recent_messages,
            "replyContext": reply_context,
            "mentionedUsers": mentioned_users,
            "vcConnected": vc is not None,
            "vcChannelName": getattr(vc_channel, "name", "") if vc_channel else "",
            "vcMembers": vc_members_list,
        }

        lock = self._get_channel_lock(channel_id or "default")
        async with lock:
            typing_ctx = channel.typing() if (channel is not None and hasattr(channel, "typing")) else nullcontext()
            async with typing_ctx:
                resp = await audio_hub.request_control(
                    "cmd.discord_text_turn",
                    payload,
                    timeout=45.0,
                )

        if not resp:
            await self._send_reply_chunks(
                message,
                "Resonance Agent timed out before finishing that reply — try again in a moment.",
            )
            return None

        if not resp.get("ok"):
            err = str(resp.get("error") or "Unknown agent error").strip()
            bot_telemetry.emit("CHAT", f"Text-chat turn error: {err}", "WARN")
            await self._send_reply_chunks(message, f"Couldn't complete that right now: {err[:200]}")
            return None

        reply_text = str(resp.get("reply") or "").strip()
        if not reply_text:
            return None

        await self._send_reply_chunks(message, reply_text)
        return reply_text


text_chat_manager = TextChatManager()
