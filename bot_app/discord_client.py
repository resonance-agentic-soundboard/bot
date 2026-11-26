import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import voice_recv

from .audio import audio_hub
from .dave_patch import apply_dave_voice_recv_patch, log_voice_patch_status
from .extensions import bot_extensions
from .identity import bot_identity
from .role_sync import role_sync_manager
from .settings import (
    DISCORD_GUILD_ID,
    REQUIRED_GUILD_PERMISSIONS,
    bot_config,
    build_discord_invite_url,
    get_effective_guild_id,
    logger,
    runtime_state,
)
from .soundboard_panel import soundboard_panel_manager
from .telemetry import bot_telemetry, install_voice_logging_bridge
from .text_chat import text_chat_manager
from .vc_listener import (
    bind_bot as bind_vc_listener_bot,
    reattach_listening_if_lost,
    recover_listener_after_state_change,
)
from .vc_stats import SyntheticVcUser

install_voice_logging_bridge()
apply_dave_voice_recv_patch()
log_voice_patch_status()


class ResonanceBot(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.active_vc: Optional[voice_recv.VoiceRecvClient] = None
        self._vc_user_cache: Dict[int, Any] = {}
        self._startup_synced_guild_id: Optional[str] = None

    def members_intent_enabled(self) -> bool:
        conn = getattr(self, "_connection", None)
        priv_intents = getattr(conn, "_intents", None) if conn is not None else None
        if priv_intents is not None and hasattr(priv_intents, "members"):
            return bool(priv_intents.members)
        return bool(getattr(getattr(self, "intents", None), "members", False))

    def set_members_intent(self, enabled: bool) -> bool:
        target = bool(enabled)
        conn = getattr(self, "_connection", None)
        if conn is not None:
            priv_intents = getattr(conn, "_intents", None)
            if priv_intents is not None and hasattr(priv_intents, "members"):
                priv_intents.members = target
                return True
            pub_intents = getattr(conn, "intents", None)
            if pub_intents is not None and hasattr(pub_intents, "members"):
                pub_intents.members = target
                return True
        return False

    def message_content_intent_enabled(self) -> bool:
        conn = getattr(self, "_connection", None)
        priv_intents = getattr(conn, "_intents", None) if conn is not None else None
        if priv_intents is not None and hasattr(priv_intents, "message_content"):
            return bool(priv_intents.message_content)
        return bool(getattr(getattr(self, "intents", None), "message_content", False))

    def set_message_content_intent(self, enabled: bool) -> bool:
        target = bool(enabled)
        conn = getattr(self, "_connection", None)
        if conn is not None:
            priv_intents = getattr(conn, "_intents", None)
            if priv_intents is not None and hasattr(priv_intents, "message_content"):
                priv_intents.message_content = target
                return True
            pub_intents = getattr(conn, "intents", None)
            if pub_intents is not None and hasattr(pub_intents, "message_content"):
                pub_intents.message_content = target
                return True
        return False

    def cache_vc_member(self, member: Any) -> None:
        uid = getattr(member, "id", None)
        if uid is not None and not getattr(member, "bot", False):
            self._vc_user_cache[int(uid)] = member

    def resolve_vc_user(
        self,
        vc: Any,
        *,
        ssrc: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> Optional[Any]:
        uid = user_id
        if uid is None and vc is not None and ssrc is not None:
            getter = getattr(vc, "_get_id_from_ssrc", None)
            if callable(getter):
                try:
                    uid = getter(ssrc)
                except Exception:
                    uid = None
        if uid is None:
            return None

        uid_int = int(uid)
        ch = getattr(vc, "channel", None) if vc is not None else None
        if ch is not None:
            for m in getattr(ch, "members", []) or []:
                if getattr(m, "id", None) == uid_int:
                    self.cache_vc_member(m)
                    return m

        guild = getattr(vc, "guild", None) if vc is not None else None
        if guild is not None and hasattr(guild, "get_member"):
            m = guild.get_member(uid_int)
            if m is not None:
                self.cache_vc_member(m)
                return m

        u = self.get_user(uid_int) if hasattr(self, "get_user") else None
        if u is not None:
            self.cache_vc_member(u)
            return u

        cached = self._vc_user_cache.get(uid_int)
        if cached is not None:
            return cached

        return SyntheticVcUser(uid_int)

    def refresh_auto_detected_guild(self) -> Optional[str]:
        guilds = list(getattr(self, "guilds", []) or [])
        if not guilds:
            runtime_state.auto_detected_guild_id = None
            return None

        guild_ids = [str(g.id) for g in guilds]
        vc = self.get_connected_vc()
        vc_gid = str(vc.guild.id) if (vc and vc.guild) else None
        prev_gid = runtime_state.auto_detected_guild_id

        if vc_gid and vc_gid in guild_ids:
            chosen_gid = vc_gid
        elif prev_gid and prev_gid in guild_ids:
            chosen_gid = prev_gid
        else:
            chosen_gid = guild_ids[0]

        runtime_state.auto_detected_guild_id = chosen_gid
        explicit_gid = str(bot_config.get("discord_guild_id", "") or DISCORD_GUILD_ID or "").strip()
        if not explicit_gid and chosen_gid != prev_gid:
            chosen_guild = next((g for g in guilds if str(g.id) == chosen_gid), None)
            gname = chosen_guild.name if chosen_guild else chosen_gid
            logger.info("Auto-detected target Discord server '%s' (ID: %s)", gname, chosen_gid)
            bot_telemetry.emit(
                "DISCORD",
                f"Auto-detected target server '{gname}' (ID: {chosen_gid})",
                "INFO",
            )
        return chosen_gid

    async def sync_commands_to_guild(self, guild_id: str, *, reason: str = "guild") -> bool:
        clean_gid = str(guild_id or "").strip()
        if not clean_gid.isdigit():
            return False
        try:
            guild_obj = discord.Object(id=int(clean_gid))
            self.tree.copy_global_to(guild=guild_obj)
            await self.tree.sync(guild=guild_obj)
            self._startup_synced_guild_id = clean_gid
            logger.info("Synced slash commands to guild %s (%s)", clean_gid, reason)
            bot_telemetry.emit(
                "DISCORD",
                f"Synced slash commands to server {clean_gid} ({reason})",
                "INFO",
            )
            return True
        except Exception as exc:
            logger.warning("Guild slash sync (%s) failed for %s: %s", reason, clean_gid, exc)
            bot_telemetry.emit(
                "DISCORD",
                f"Guild slash command sync failed for {clean_gid}: {exc}",
                "WARN",
            )
            return False

    async def setup_hook(self) -> None:
        try:
            explicit_gid = str(bot_config.get("discord_guild_id", "") or DISCORD_GUILD_ID or "").strip()
            if explicit_gid.isdigit():
                await self.sync_commands_to_guild(explicit_gid, reason="startup_configured")
            else:
                await self.tree.sync()
                logger.info("Synced slash commands globally")
                bot_telemetry.emit("DISCORD", "Synced slash commands globally", "INFO")
        except Exception as exc:
            logger.error("Slash command sync failed: %s", exc)
            bot_telemetry.emit("DISCORD", f"Slash command sync failed: {exc}", "ERROR")

    async def on_connect(self) -> None:
        runtime_state.gateway_phase = "connected"
        runtime_state.bot_error = None
        bot_telemetry.emit(
            "DISCORD",
            f"Gateway WebSocket connected (awaiting READY, membersIntent={self.members_intent_enabled()})",
            "INFO",
        )

    async def on_ready(self) -> None:
        runtime_state.gateway_phase = "ready"
        runtime_state.bot_error = None
        runtime_state.last_ready_at = time.time()
        runtime_state.reconnect_attempts = 0
        runtime_state.last_close_code = None
        runtime_state.last_close_reason = None
        guild_count = len(getattr(self, "guilds", []) or [])
        logger.info("Logged in to Discord as %s (ID: %s)", self.user, self.user.id)
        bot_telemetry.emit(
            "DISCORD",
            f"Connected to Discord as {self.user} (ID: {self.user.id}, servers: {guild_count}, "
            f"membersIntent={self.members_intent_enabled()}, msgContentIntent={self.message_content_intent_enabled()})",
            "INFO",
        )
        self.refresh_auto_detected_guild()
        effective_gid, gid_source = get_effective_guild_id()
        if (
            effective_gid
            and effective_gid != self._startup_synced_guild_id
            and any(str(g.id) == effective_gid for g in (getattr(self, "guilds", []) or []))
        ):
            await self.sync_commands_to_guild(effective_gid, reason=gid_source)
        try:
            await bot_identity.snapshot_original_avatar(self)
        except Exception as exc:
            logger.debug("Original bot avatar snapshot skipped: %s", exc)
        asyncio.create_task(role_sync_manager.reconcile_all(reason="startup"))
        asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="startup"))

    async def on_disconnect(self) -> None:
        ws = getattr(self, "ws", None)
        close_code = getattr(ws, "_close_code", None) if ws is not None else None
        if close_code is None and ws is not None:
            close_code = getattr(ws, "close_code", None)
        if close_code is not None:
            runtime_state.last_close_code = int(close_code)
        runtime_state.last_disconnect_at = time.time()
        runtime_state.reconnect_attempts += 1
        if runtime_state.gateway_phase not in ("error", "fallback_retry", "stopped"):
            runtime_state.gateway_phase = "connecting"

        code_txt = f"closeCode={runtime_state.last_close_code}" if runtime_state.last_close_code else "closeCode=none"
        stage_txt = "after READY" if self.is_ready() else "before READY"
        bot_telemetry.emit(
            "DISCORD",
            f"Discord gateway disconnected {stage_txt} (attempt #{runtime_state.reconnect_attempts}, {code_txt}, membersIntent={self.members_intent_enabled()})",
            "WARN",
        )

    async def on_resumed(self) -> None:
        runtime_state.gateway_phase = "ready"
        runtime_state.bot_error = None
        runtime_state.reconnect_attempts = 0
        bot_telemetry.emit("DISCORD", "Discord gateway session resumed", "INFO")
        self.refresh_auto_detected_guild()
        asyncio.create_task(role_sync_manager.reconcile_all(reason="resumed"))

    async def on_guild_join(self, guild: discord.Guild) -> None:
        logger.info("Joined Discord server '%s' (ID: %s)", guild.name, guild.id)
        bot_telemetry.emit("DISCORD", f"Joined server '{guild.name}' (ID: {guild.id})", "INFO")
        self.refresh_auto_detected_guild()
        explicit_gid = str(bot_config.get("discord_guild_id", "") or DISCORD_GUILD_ID or "").strip()
        if not explicit_gid or explicit_gid == str(guild.id):
            await self.sync_commands_to_guild(str(guild.id), reason="guild_join")
        asyncio.create_task(role_sync_manager.reconcile_guild(guild, reason="guild_join"))
        await bot_extensions.dispatch_discord_event("guild_join", guild)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        logger.info("Removed from Discord server '%s' (ID: %s)", guild.name, guild.id)
        bot_telemetry.emit("DISCORD", f"Disconnected from server '{guild.name}' (ID: {guild.id})", "WARN")
        if runtime_state.auto_detected_guild_id == str(guild.id):
            runtime_state.auto_detected_guild_id = None
        if self._startup_synced_guild_id == str(guild.id):
            self._startup_synced_guild_id = None
        self.refresh_auto_detected_guild()
        await bot_extensions.dispatch_discord_event("guild_remove", guild)

    async def on_entitlement_create(self, entitlement: Any) -> None:
        await bot_extensions.dispatch_discord_event("entitlement_create", entitlement)

    async def on_entitlement_update(self, entitlement: Any) -> None:
        await bot_extensions.dispatch_discord_event("entitlement_update", entitlement)

    async def on_entitlement_delete(self, entitlement: Any) -> None:
        await bot_extensions.dispatch_discord_event("entitlement_delete", entitlement)

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if not self.user:
            return
        if member.id == self.user.id:
            ch_name = (
                after.channel.name if (after and after.channel)
                else (before.channel.name if (before and before.channel) else "VC")
            )
            if before.channel and not after.channel:
                bot_telemetry.emit("VC", f"Disconnected from #{before.channel.name}", "WARN")
                asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="vc_disconnect"))
                asyncio.create_task(
                    bot_extensions.dispatch_discord_event(
                        "bot_vc_disconnect",
                        {
                            "guildId": str(member.guild.id) if member.guild else "",
                            "channelId": str(before.channel.id),
                        },
                    )
                )
            elif not before.channel and after.channel:
                asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="vc_connect"))
            elif before.channel and after.channel and before.channel.id != after.channel.id:
                bot_telemetry.emit("VC", f"Voice channel moved #{before.channel.name} -> #{after.channel.name}", "INFO")
                asyncio.create_task(recover_listener_after_state_change("bot_channel_move"))
                asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="vc_move"))
            if bool(getattr(after, "deaf", False)) and not bool(getattr(before, "deaf", False)):
                bot_telemetry.emit(
                    "VC",
                    f"Bot was SERVER-DEAFENED in #{ch_name} — Discord stops inbound VC audio while deafened!",
                    "WARN",
                )
            elif bool(getattr(before, "deaf", False)) and not bool(getattr(after, "deaf", False)):
                bot_telemetry.emit("VC", f"Bot server-deaf removed in #{ch_name}", "INFO")
                asyncio.create_task(recover_listener_after_state_change("bot_undeafened"))
            if bool(getattr(after, "self_deaf", False)) and not bool(getattr(before, "self_deaf", False)):
                bot_telemetry.emit(
                    "VC",
                    f"Bot is SELF-DEAFENED in #{ch_name} — Discord stops inbound VC audio while self-deafened!",
                    "WARN",
                )
            elif bool(getattr(before, "self_deaf", False)) and not bool(getattr(after, "self_deaf", False)):
                bot_telemetry.emit("VC", f"Bot self-deaf removed in #{ch_name}", "INFO")
                asyncio.create_task(recover_listener_after_state_change("bot_self_undeafened"))
            return

        if getattr(member, "bot", False):
            return

        self.cache_vc_member(member)

        try:
            await role_sync_manager.handle_voice_state_update(member, before, after)
        except Exception as exc:
            logger.exception("VC role sync error during voice state update")
            bot_telemetry.emit(
                "DISCORD",
                f"VC role sync error during voice state update: {type(exc).__name__}: {exc}",
                "WARN",
            )

        vc = self.get_connected_vc()
        if (
            vc
            and vc.channel
            and after.channel
            and after.channel.id == vc.channel.id
            and (before.channel is None or before.channel.id != vc.channel.id)
        ):
            bot_telemetry.emit("VC", f"{member.display_name} joined #{vc.channel.name}", "INFO")
            reattach_listening_if_lost(vc, "member_join")
            audio_hub.send_control(
                "event.vc_member_join",
                {
                    "userId": str(member.id),
                    "userName": member.display_name,
                    "channelId": str(vc.channel.id),
                    "channelName": vc.channel.name,
                    "guildId": str(member.guild.id) if member.guild else "",
                    "fromJoinEvent": True,
                },
            )

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if getattr(interaction, "type", None) != discord.InteractionType.component:
            return
        try:
            await soundboard_panel_manager.handle_component_interaction(interaction)
        except Exception as exc:
            logger.exception("Soundboard component interaction failed")
            bot_telemetry.emit("DISCORD", f"Soundboard panel interaction error: {exc}", "WARN")
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "⚠️ Something went wrong handling that Soundboard button.",
                        ephemeral=True,
                    )
            except Exception:
                pass

    async def _run_text_chat_message(self, message: discord.Message) -> None:
        try:
            await text_chat_manager.handle_message(message)
        except Exception as exc:
            logger.exception("Unhandled error in text-chat message handler")
            bot_telemetry.emit("CHAT", f"Text-chat error: {type(exc).__name__}: {exc}", "WARN")

    async def on_message(self, message: discord.Message) -> None:
        asyncio.create_task(self._run_text_chat_message(message))

    def get_connected_vc(self) -> Optional[voice_recv.VoiceRecvClient]:
        if self.active_vc and self.active_vc.is_connected():
            return self.active_vc
        for vc in self.voice_clients:
            if vc.is_connected() and isinstance(vc, voice_recv.VoiceRecvClient):
                self.active_vc = vc
                return vc
        self.active_vc = None
        return None

    def collect_known_members(
        self,
        *,
        guild_id: Optional[str] = None,
        limit: int = 1000,
    ) -> List[Dict[str, Any]]:
        vc = self.get_connected_vc()
        vc_channel = getattr(vc, "channel", None) if vc else None
        vc_guild = getattr(vc, "guild", None) if vc else None
        vc_member_ids = {
            int(getattr(m, "id"))
            for m in (getattr(vc_channel, "members", []) or [])
            if getattr(m, "id", None) is not None and not getattr(m, "bot", False)
        }

        target_guilds: List[Any] = list(getattr(self, "guilds", []) or [])
        wanted_gid = str(guild_id or "").strip()
        if wanted_gid:
            matched = [g for g in target_guilds if str(getattr(g, "id", "")) == wanted_gid]
            if matched:
                target_guilds = matched
        elif vc_guild is not None:
            vc_gid = getattr(vc_guild, "id", None)
            target_guilds = sorted(
                target_guilds,
                key=lambda g: 0 if getattr(g, "id", None) == vc_gid else 1,
            )

        by_id: Dict[str, Dict[str, Any]] = {}

        def _upsert(member: Any, *, source_priority: str, guild_obj: Any = None) -> None:
            if member is None or getattr(member, "bot", False):
                return
            raw_id = getattr(member, "id", None)
            if raw_id is None:
                return
            uid = str(raw_id)
            in_same_vc = int(raw_id) in vc_member_ids
            display_name = str(
                getattr(member, "display_name", None)
                or getattr(member, "global_name", None)
                or getattr(member, "name", None)
                or uid
            ).strip()
            username = str(getattr(member, "name", None) or "").strip()
            global_name = str(getattr(member, "global_name", None) or "").strip()
            nickname = str(getattr(member, "nick", None) or "").strip()
            g_obj = guild_obj or getattr(member, "guild", None)
            gid = str(getattr(g_obj, "id", "") or "") if g_obj else ""
            gname = str(getattr(g_obj, "name", "") or "") if g_obj else ""

            priority_rank = {"vc_live": 3, "guild_member": 2, "vc_cache": 1}.get(source_priority, 0)
            existing = by_id.get(uid)
            if existing is not None:
                existing["inSameVc"] = bool(existing["inSameVc"] or in_same_vc)
                if priority_rank <= existing["_rank"]:
                    return

            by_id[uid] = {
                "userId": uid,
                "displayName": display_name,
                "username": username,
                "globalName": global_name,
                "nickname": nickname,
                "guildId": gid,
                "guildName": gname,
                "inSameVc": in_same_vc,
                "sourcePriority": source_priority,
                "_rank": priority_rank,
            }

        if vc_channel is not None:
            for m in getattr(vc_channel, "members", []) or []:
                _upsert(m, source_priority="vc_live", guild_obj=vc_guild)

        for g in target_guilds:
            for m in getattr(g, "members", []) or []:
                _upsert(m, source_priority="guild_member", guild_obj=g)

        for m in (self._vc_user_cache or {}).values():
            _upsert(m, source_priority="vc_cache")

        items = sorted(
            by_id.values(),
            key=lambda item: (-int(item["_rank"]), not bool(item["inSameVc"]), item["displayName"].lower()),
        )
        cap = max(1, min(int(limit), 5000))
        out: List[Dict[str, Any]] = []
        for item in items[:cap]:
            cleaned = dict(item)
            cleaned.pop("_rank", None)
            out.append(cleaned)
        return out


bot = ResonanceBot()
bot_identity.bind_bot(bot)
role_sync_manager.bind_bot(bot)
soundboard_panel_manager.bind_bot(bot)
text_chat_manager.bind_bot(bot)
bind_vc_listener_bot(bot)


def inspect_guild_permissions(guild: Any) -> Tuple[List[str], bool]:
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None) if me is not None else None
    if perms is None:
        return [], True
    if bool(getattr(perms, "administrator", False)):
        return [], True
    missing = [
        label
        for attr, label, _ in REQUIRED_GUILD_PERMISSIONS
        if not bool(getattr(perms, attr, False))
    ]
    return missing, len(missing) == 0


def resolve_bot_invite_url() -> Tuple[Optional[str], Optional[str]]:
    effective_gid, _ = get_effective_guild_id()
    client_id = getattr(bot, "application_id", None) or (bot.user.id if bot.user else None)
    return build_discord_invite_url(client_id=client_id, guild_id=effective_gid)


def serialize_guilds() -> List[Dict[str, Any]]:
    effective_gid, _ = get_effective_guild_id()
    items: List[Dict[str, Any]] = []
    for g in getattr(bot, "guilds", []) or []:
        icon_url = str(g.icon.url) if getattr(g, "icon", None) else None
        missing_perms, has_all_perms = inspect_guild_permissions(g)
        items.append(
            {
                "id": str(g.id),
                "name": g.name,
                "memberCount": getattr(g, "member_count", None),
                "iconUrl": icon_url,
                "missingPermissions": missing_perms,
                "hasAllPermissions": has_all_perms,
                "isEffectiveTarget": str(g.id) == (effective_gid or ""),
            }
        )
    return items
