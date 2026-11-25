import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import discord

from .settings import ROLE_SYNC_STATE_PATH, bot_config, get_effective_guild_id, logger
from .telemetry import bot_telemetry, emit_vc_warn_throttled


class VoiceRoleSyncManager:
    """
    Synchronizes a configurable Discord role (default @Chatting) with human occupants of a
    configurable voice channel (favouring Channel ID, defaulting to 'Chat' when ID is unset),
    regardless of whether the bot itself is connected to a voice channel.
    """

    def __init__(self, state_path: Path) -> None:
        self._state_path = state_path
        self._lock = threading.Lock()
        self._sync_lock: Optional[asyncio.Lock] = None
        self._bot: Optional[discord.Client] = None
        self.state: Dict[str, Any] = self._load()
        self.last_sync_summary: Optional[Dict[str, Any]] = None

    def bind_bot(self, client: discord.Client) -> None:
        self._bot = client

    def _get_sync_lock(self) -> asyncio.Lock:
        if self._sync_lock is None:
            self._sync_lock = asyncio.Lock()
        return self._sync_lock

    def _load(self) -> Dict[str, Any]:
        default_state: Dict[str, Any] = {"guilds": {}}
        if self._state_path.exists():
            try:
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("guilds"), dict):
                    return raw
            except Exception as exc:
                logger.warning("Failed to read %s: %s", self._state_path, exc)
        return default_state

    def _save(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(self.state, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to save %s: %s", self._state_path, exc)

    def _get_tracked_ids(self, guild_id: int, role_id: int) -> Set[int]:
        gid = str(guild_id)
        rid = str(role_id)
        with self._lock:
            g_entry = self.state.get("guilds", {}).get(gid, {})
            if not isinstance(g_entry, dict):
                return set()
            roles_map = g_entry.get("roles", {})
            if not isinstance(roles_map, dict):
                return set()
            raw_ids = roles_map.get(rid, [])
            return {int(x) for x in raw_ids if str(x).isdigit()}

    def _set_tracked_ids(self, guild_id: int, role_id: int, member_ids: Set[int]) -> None:
        gid = str(guild_id)
        rid = str(role_id)
        with self._lock:
            guilds = self.state.setdefault("guilds", {})
            g_entry = guilds.setdefault(gid, {})
            roles_map = g_entry.setdefault("roles", {})
            if member_ids:
                roles_map[rid] = sorted(str(uid) for uid in member_ids)
            else:
                roles_map.pop(rid, None)
            self._save()

    def _record_grant(self, guild_id: int, role_id: int, user_id: int) -> None:
        ids = self._get_tracked_ids(guild_id, role_id)
        if user_id not in ids:
            ids.add(user_id)
            self._set_tracked_ids(guild_id, role_id, ids)

    def _record_revoke(self, guild_id: int, role_id: int, user_id: int) -> None:
        ids = self._get_tracked_ids(guild_id, role_id)
        if user_id in ids:
            ids.discard(user_id)
            self._set_tracked_ids(guild_id, role_id, ids)

    def _all_tracked_role_ids(self, guild_id: int) -> List[int]:
        gid = str(guild_id)
        with self._lock:
            g_entry = self.state.get("guilds", {}).get(gid, {})
            roles_map = g_entry.get("roles", {}) if isinstance(g_entry, dict) else {}
            if not isinstance(roles_map, dict):
                return []
            return [int(rid) for rid in roles_map.keys() if str(rid).isdigit()]

    @staticmethod
    def _configured_guild_id() -> str:
        vc_gid = str(bot_config.get("vc_role_guild_id", "") or "").strip()
        if vc_gid:
            return vc_gid
        eff_gid, _ = get_effective_guild_id()
        return str(eff_gid or "").strip()

    def resolve_target_guilds(self, guild_id_override: Optional[str] = None) -> List[discord.Guild]:
        guilds = list(getattr(self._bot, "guilds", []) or []) if self._bot else []
        if not guilds:
            return []
        target_gid = str(guild_id_override or self._configured_guild_id() or "").strip()
        if target_gid.isdigit():
            matched = discord.utils.get(guilds, id=int(target_gid))
            if matched is not None:
                return [matched]
        return guilds

    def is_guild_in_scope(self, guild: Optional[discord.Guild]) -> bool:
        if guild is None:
            return False
        target_gid = self._configured_guild_id()
        if target_gid.isdigit():
            return guild.id == int(target_gid)
        return True

    @staticmethod
    def _voice_channels_for_guild(guild: discord.Guild) -> List[Any]:
        channels: List[Any] = list(getattr(guild, "voice_channels", []) or [])
        channels.extend(list(getattr(guild, "stage_channels", []) or []))
        channels.sort(key=lambda ch: (getattr(ch, "position", 0), str(getattr(ch, "name", "")).lower()))
        return channels

    def resolve_target_channel(self, guild: discord.Guild) -> Tuple[Optional[Any], str]:
        cfg_cid = str(bot_config.get("vc_role_channel_id", "") or "").strip()
        cfg_cname = str(bot_config.get("vc_role_channel_name", "Chat") or "Chat").strip()
        voice_channels = self._voice_channels_for_guild(guild)

        if cfg_cid.isdigit():
            cid_int = int(cfg_cid)
            for ch in voice_channels:
                if ch.id == cid_int:
                    return ch, "id"
            return None, "id_not_found"

        if cfg_cname:
            needle = cfg_cname.lower()
            for ch in voice_channels:
                if str(getattr(ch, "name", "")).strip().lower() == needle:
                    return ch, "name_default"
        return None, "not_found"

    def resolve_target_role(self, guild: discord.Guild) -> Tuple[Optional[discord.Role], str]:
        cfg_rid = str(bot_config.get("vc_role_id", "") or "").strip()
        cfg_rname = str(bot_config.get("vc_role_name", "Chatting") or "Chatting").strip()
        roles = [r for r in (getattr(guild, "roles", []) or []) if not r.is_default()]

        if cfg_rid.isdigit():
            rid_int = int(cfg_rid)
            role = guild.get_role(rid_int)
            if role is not None and not role.is_default():
                return role, "id"
            return None, "id_not_found"

        if cfg_rname:
            needle = cfg_rname.lstrip("@").strip().lower()
            for role in roles:
                if not role.managed and str(role.name).strip().lower() == needle:
                    return role, "name_default"
        return None, "not_found"

    def inspect_guild(self, guild: Optional[discord.Guild]) -> Dict[str, Any]:
        enabled = bool(bot_config.get("vc_role_sync_enabled", True))
        cfg_cid = str(bot_config.get("vc_role_channel_id", "") or "").strip()
        cfg_cname = str(bot_config.get("vc_role_channel_name", "Chat") or "Chat").strip()
        cfg_rid = str(bot_config.get("vc_role_id", "") or "").strip()
        cfg_rname = str(bot_config.get("vc_role_name", "Chatting") or "Chatting").strip()
        bot_ready = bool(self._bot and self._bot.is_ready())

        if guild is None:
            return {
                "guildId": None,
                "guildName": None,
                "enabled": enabled,
                "botReady": bot_ready,
                "botHasManageRoles": False,
                "botTopRoleName": None,
                "botTopRolePosition": 0,
                "channelFound": False,
                "channelMatchMode": "disconnected",
                "resolvedChannelId": cfg_cid or None,
                "resolvedChannelName": cfg_cname or None,
                "currentHumanCount": 0,
                "roleFound": False,
                "roleMatchMode": "disconnected",
                "resolvedRoleId": cfg_rid or None,
                "resolvedRoleName": cfg_rname or None,
                "resolvedRolePosition": None,
                "roleManaged": False,
                "roleHierarchyBlocked": False,
                "roleAssignable": False,
                "statusCode": "disconnected",
                "voiceChannels": [],
                "roles": [],
            }

        me = getattr(guild, "me", None)
        bot_has_manage_roles = bool(me and me.guild_permissions.manage_roles)
        bot_top_role = getattr(me, "top_role", None) if me else None
        bot_top_pos = int(getattr(bot_top_role, "position", 0)) if bot_top_role else 0

        target_ch, ch_mode = self.resolve_target_channel(guild)
        target_role, role_mode = self.resolve_target_role(guild)

        role_managed = bool(target_role and target_role.managed)
        role_hierarchy_blocked = bool(
            target_role and bot_top_role is not None and target_role >= bot_top_role
        )
        role_assignable = bool(
            target_role
            and bot_has_manage_roles
            and not role_managed
            and not target_role.is_default()
            and not role_hierarchy_blocked
        )

        voice_channels_list: List[Dict[str, Any]] = []
        for ch in self._voice_channels_for_guild(guild):
            human_count = sum(1 for m in (getattr(ch, "members", []) or []) if not getattr(m, "bot", False))
            is_stage = isinstance(ch, discord.StageChannel)
            voice_channels_list.append(
                {
                    "id": str(ch.id),
                    "name": ch.name,
                    "type": "stage" if is_stage else "voice",
                    "humanCount": human_count,
                    "isDefaultMatch": str(ch.name).strip().lower() == (cfg_cname or "Chat").lower(),
                }
            )

        roles_list: List[Dict[str, Any]] = []
        sorted_roles = sorted(
            [r for r in (getattr(guild, "roles", []) or []) if not r.is_default()],
            key=lambda r: (-r.position, r.name.lower()),
        )
        for r in sorted_roles:
            above_bot = bool(bot_top_role is not None and r >= bot_top_role)
            assignable = bool(bot_has_manage_roles and not r.managed and not above_bot)
            roles_list.append(
                {
                    "id": str(r.id),
                    "name": r.name,
                    "position": r.position,
                    "color": f"#{r.color.value:06x}" if r.color and r.color.value else "#94a3b8",
                    "managed": bool(r.managed),
                    "aboveBot": above_bot,
                    "assignable": assignable,
                    "isDefaultMatch": (not r.managed) and str(r.name).strip().lower() == (cfg_rname or "Chatting").lstrip("@").lower(),
                }
            )

        current_humans = (
            sum(1 for m in (getattr(target_ch, "members", []) or []) if not getattr(m, "bot", False))
            if target_ch is not None
            else 0
        )

        if not enabled:
            status_code = "disabled"
        elif not bot_has_manage_roles:
            status_code = "missing_permission"
        elif target_ch is None:
            status_code = "missing_channel"
        elif target_role is None:
            status_code = "missing_role"
        elif role_managed or role_hierarchy_blocked:
            status_code = "hierarchy_blocked"
        else:
            status_code = "active"

        return {
            "guildId": str(guild.id),
            "guildName": guild.name,
            "enabled": enabled,
            "botReady": bot_ready,
            "botHasManageRoles": bot_has_manage_roles,
            "botTopRoleName": bot_top_role.name if bot_top_role else None,
            "botTopRolePosition": bot_top_pos,
            "channelFound": target_ch is not None,
            "channelMatchMode": ch_mode,
            "resolvedChannelId": str(target_ch.id) if target_ch else (cfg_cid or None),
            "resolvedChannelName": target_ch.name if target_ch else (cfg_cname or None),
            "currentHumanCount": current_humans,
            "roleFound": target_role is not None,
            "roleMatchMode": role_mode,
            "resolvedRoleId": str(target_role.id) if target_role else (cfg_rid or None),
            "resolvedRoleName": target_role.name if target_role else (cfg_rname or None),
            "resolvedRolePosition": target_role.position if target_role else None,
            "roleManaged": role_managed,
            "roleHierarchyBlocked": role_hierarchy_blocked,
            "roleAssignable": role_assignable,
            "statusCode": status_code,
            "voiceChannels": voice_channels_list,
            "roles": roles_list,
        }

    def _has_members_intent(self) -> bool:
        intents = getattr(self._bot, "intents", None) if self._bot else None
        return bool(getattr(intents, "members", False))

    async def _fetch_fresh_member(
        self,
        guild: discord.Guild,
        user_id: int,
    ) -> Tuple[Optional[discord.Member], str]:
        try:
            member = await guild.fetch_member(user_id)
            return member, "ok"
        except discord.NotFound:
            return None, "not_found"
        except discord.HTTPException:
            return None, "http_error"

    def _can_manage_role(self, guild: discord.Guild, role: discord.Role) -> Tuple[bool, str]:
        me = getattr(guild, "me", None)
        if me is None:
            return False, "bot_member_unavailable"
        if not me.guild_permissions.manage_roles:
            return False, "missing_manage_roles"
        if role.managed or role.is_default():
            return False, "unassignable_role"
        if me.top_role is not None and role >= me.top_role:
            return False, "role_hierarchy_blocked"
        return True, "ok"

    async def _grant_role(
        self,
        member: discord.Member,
        role: discord.Role,
        channel_name: str,
        reason: str,
        *,
        member_is_fresh: bool = False,
    ) -> str:
        if getattr(member, "bot", False):
            return "ignored_bot"
        has_cached_role = role in getattr(member, "roles", ())
        is_tracked = member.id in self._get_tracked_ids(member.guild.id, role.id)
        if has_cached_role:
            if self._has_members_intent() or member_is_fresh or is_tracked:
                self._record_grant(member.guild.id, role.id, member.id)
                return "unchanged"
            fresh_member, fetch_status = await self._fetch_fresh_member(member.guild, member.id)
            if fetch_status == "not_found":
                return "error"
            if fetch_status == "ok" and fresh_member is not None:
                if role in getattr(fresh_member, "roles", ()):
                    self._record_grant(member.guild.id, role.id, member.id)
                    return "unchanged"
                member = fresh_member
        try:
            await member.add_roles(role, reason=reason)
            self._record_grant(member.guild.id, role.id, member.id)
            bot_telemetry.emit(
                "DISCORD",
                f"Granted @{role.name} to {member.display_name} (entered #{channel_name})",
                "INFO",
            )
            return "added"
        except discord.Forbidden:
            emit_vc_warn_throttled(
                f"role_grant_forbidden:{member.guild.id}:{role.id}",
                "DISCORD",
                f"Cannot grant @{role.name} in '{member.guild.name}' — missing Manage Roles or bot role is below @{role.name}",
                interval=15.0,
                level="WARN",
            )
            return "error"
        except discord.HTTPException as exc:
            emit_vc_warn_throttled(
                f"role_grant_http:{member.guild.id}:{role.id}",
                "DISCORD",
                f"Failed to grant @{role.name} to {member.display_name}: HTTP {exc.status}",
                interval=10.0,
                level="WARN",
            )
            return "error"

    async def _revoke_role(
        self,
        member: discord.Member,
        role: discord.Role,
        reason: str,
        *,
        member_is_fresh: bool = False,
    ) -> str:
        if getattr(member, "bot", False):
            return "ignored_bot"
        has_cached_role = role in getattr(member, "roles", ())
        is_tracked = member.id in self._get_tracked_ids(member.guild.id, role.id)
        if not has_cached_role and not is_tracked:
            if self._has_members_intent() or member_is_fresh:
                self._record_revoke(member.guild.id, role.id, member.id)
                return "unchanged"
            fresh_member, fetch_status = await self._fetch_fresh_member(member.guild, member.id)
            if fetch_status == "not_found":
                self._record_revoke(member.guild.id, role.id, member.id)
                return "unchanged"
            if fetch_status == "http_error":
                return "error"
            if fresh_member is not None:
                if role not in getattr(fresh_member, "roles", ()):
                    self._record_revoke(member.guild.id, role.id, member.id)
                    return "unchanged"
                member = fresh_member
        try:
            await member.remove_roles(role, reason=reason)
            self._record_revoke(member.guild.id, role.id, member.id)
            bot_telemetry.emit(
                "DISCORD",
                f"Removed @{role.name} from {member.display_name} ({reason})",
                "INFO",
            )
            return "removed"
        except discord.Forbidden:
            emit_vc_warn_throttled(
                f"role_revoke_forbidden:{member.guild.id}:{role.id}",
                "DISCORD",
                f"Cannot remove @{role.name} in '{member.guild.name}' — missing Manage Roles or bot role is below @{role.name}",
                interval=15.0,
                level="WARN",
            )
            return "error"
        except discord.HTTPException as exc:
            emit_vc_warn_throttled(
                f"role_revoke_http:{member.guild.id}:{role.id}",
                "DISCORD",
                f"Failed to remove @{role.name} from {member.display_name}: HTTP {exc.status}",
                interval=10.0,
                level="WARN",
            )
            return "error"

    async def handle_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if getattr(member, "bot", False):
            return
        if not bot_config.get("vc_role_sync_enabled", True):
            return
        guild = getattr(member, "guild", None)
        if not self.is_guild_in_scope(guild):
            return

        before_ch_id = before.channel.id if before and before.channel else None
        after_ch_id = after.channel.id if after and after.channel else None
        if before_ch_id == after_ch_id:
            return

        async with self._get_sync_lock():
            if not bot_config.get("vc_role_sync_enabled", True):
                return
            target_ch, _ = self.resolve_target_channel(guild)
            target_role, _ = self.resolve_target_role(guild)
            if target_ch is None or target_role is None:
                return

            was_in_target = before_ch_id == target_ch.id
            is_in_target = after_ch_id == target_ch.id
            if not was_in_target and not is_in_target:
                return

            can_manage, block_reason = self._can_manage_role(guild, target_role)
            if not can_manage:
                emit_vc_warn_throttled(
                    f"role_sync_blocked:{guild.id}:{block_reason}",
                    "DISCORD",
                    f"VC role sync blocked in '{guild.name}' ({block_reason}) for @{target_role.name}",
                    interval=15.0,
                    level="WARN",
                )
                return

            if not was_in_target and is_in_target:
                await self._grant_role(
                    member,
                    target_role,
                    target_ch.name,
                    reason=f"Joined #{target_ch.name} voice channel",
                )
            elif was_in_target and not is_in_target:
                detail = (
                    f"moved to #{after.channel.name}"
                    if after and after.channel
                    else f"left #{target_ch.name}"
                )
                await self._revoke_role(
                    member,
                    target_role,
                    reason=detail,
                )

    async def revoke_tracked_roles_for_guild(
        self,
        guild: discord.Guild,
        *,
        exclude_role_id: Optional[int] = None,
        reason: str = "VC role sync disabled or target changed",
    ) -> int:
        removed_count = 0
        for rid in self._all_tracked_role_ids(guild.id):
            if exclude_role_id is not None and rid == exclude_role_id:
                continue
            role = guild.get_role(rid)
            tracked_ids = self._get_tracked_ids(guild.id, rid)
            if role is None:
                self._set_tracked_ids(guild.id, rid, set())
                continue
            can_manage, _ = self._can_manage_role(guild, role)
            if not can_manage:
                continue
            for uid in list(tracked_ids):
                member = guild.get_member(uid)
                member_is_fresh = False
                if member is None:
                    member, fetch_status = await self._fetch_fresh_member(guild, uid)
                    if fetch_status == "not_found":
                        self._record_revoke(guild.id, rid, uid)
                        continue
                    if member is None:
                        continue
                    member_is_fresh = True
                outcome = await self._revoke_role(
                    member,
                    role,
                    reason=reason,
                    member_is_fresh=member_is_fresh,
                )
                if outcome == "removed":
                    removed_count += 1
        return removed_count

    async def reconcile_guild(
        self,
        guild: discord.Guild,
        *,
        reason: str = "sync",
    ) -> Dict[str, Any]:
        async with self._get_sync_lock():
            enabled = bool(bot_config.get("vc_role_sync_enabled", True))
            if not enabled:
                removed = await self.revoke_tracked_roles_for_guild(
                    guild,
                    reason="VC role auto-sync disabled",
                )
                return {
                    "guildId": str(guild.id),
                    "guildName": guild.name,
                    "status": "disabled",
                    "added": 0,
                    "removed": removed,
                    "unchanged": 0,
                    "errors": 0,
                }

            target_ch, ch_mode = self.resolve_target_channel(guild)
            target_role, role_mode = self.resolve_target_role(guild)

            if target_ch is None or target_role is None:
                return {
                    "guildId": str(guild.id),
                    "guildName": guild.name,
                    "status": "unconfigured",
                    "channelMatchMode": ch_mode,
                    "roleMatchMode": role_mode,
                    "added": 0,
                    "removed": 0,
                    "unchanged": 0,
                    "errors": 0,
                }

            can_manage, block_reason = self._can_manage_role(guild, target_role)
            if not can_manage:
                emit_vc_warn_throttled(
                    f"reconcile_blocked:{guild.id}:{block_reason}",
                    "DISCORD",
                    f"Skipped VC role sync ({reason}) in '{guild.name}': {block_reason} for @{target_role.name}",
                    interval=15.0,
                    level="WARN",
                )
                return {
                    "guildId": str(guild.id),
                    "guildName": guild.name,
                    "status": block_reason,
                    "channelId": str(target_ch.id),
                    "channelName": target_ch.name,
                    "roleId": str(target_role.id),
                    "roleName": target_role.name,
                    "added": 0,
                    "removed": 0,
                    "unchanged": 0,
                    "errors": 1,
                }

            removed = await self.revoke_tracked_roles_for_guild(
                guild,
                exclude_role_id=target_role.id,
                reason="target role changed",
            )
            added = 0
            unchanged = 0
            errors = 0

            desired_members: Dict[int, discord.Member] = {}
            for m in list(getattr(target_ch, "members", []) or []):
                if not getattr(m, "bot", False):
                    desired_members[m.id] = m

            for m in desired_members.values():
                outcome = await self._grant_role(
                    m,
                    target_role,
                    target_ch.name,
                    reason=f"Active in #{target_ch.name} ({reason})",
                )
                if outcome == "added":
                    added += 1
                elif outcome == "unchanged":
                    unchanged += 1
                elif outcome == "error":
                    errors += 1

            candidate_members: Dict[int, discord.Member] = {}
            freshly_fetched_ids: Set[int] = set()
            for m in list(getattr(target_role, "members", []) or []):
                if not getattr(m, "bot", False) and m.id not in desired_members:
                    candidate_members[m.id] = m

            for vc in self._voice_channels_for_guild(guild):
                if vc.id == target_ch.id:
                    continue
                for m in list(getattr(vc, "members", []) or []):
                    if not getattr(m, "bot", False) and m.id not in desired_members:
                        candidate_members[m.id] = m

            tracked_ids = self._get_tracked_ids(guild.id, target_role.id)
            for uid in list(tracked_ids):
                if uid in desired_members or uid in candidate_members:
                    continue
                m = guild.get_member(uid)
                if m is None:
                    m, fetch_status = await self._fetch_fresh_member(guild, uid)
                    if fetch_status == "not_found":
                        self._record_revoke(guild.id, target_role.id, uid)
                        continue
                    if m is None:
                        errors += 1
                        continue
                    freshly_fetched_ids.add(uid)
                if m is not None and not getattr(m, "bot", False):
                    candidate_members[uid] = m

            for m in candidate_members.values():
                outcome = await self._revoke_role(
                    m,
                    target_role,
                    reason=f"not in #{target_ch.name} ({reason})",
                    member_is_fresh=(m.id in freshly_fetched_ids),
                )
                if outcome == "removed":
                    removed += 1
                elif outcome == "error":
                    errors += 1

            if added or removed or reason == "manual_sync":
                bot_telemetry.emit(
                    "DISCORD",
                    f"VC role sync ({reason}) for #{target_ch.name} -> @{target_role.name}: +{added} granted, -{removed} removed, {len(desired_members)} active",
                    "INFO",
                )

            return {
                "guildId": str(guild.id),
                "guildName": guild.name,
                "status": "ok",
                "channelId": str(target_ch.id),
                "channelName": target_ch.name,
                "roleId": str(target_role.id),
                "roleName": target_role.name,
                "activeParticipants": len(desired_members),
                "added": added,
                "removed": removed,
                "unchanged": unchanged,
                "errors": errors,
            }

    async def reconcile_all(self, *, reason: str = "sync") -> Dict[str, Any]:
        if not self._bot or not self._bot.is_ready():
            return {"status": "bot_not_ready", "results": [], "ts": time.time()}
        guilds = self.resolve_target_guilds()
        results: List[Dict[str, Any]] = []
        for g in guilds:
            try:
                res = await self.reconcile_guild(g, reason=reason)
                results.append(res)
            except Exception as exc:
                logger.exception("VC role reconcile failed for guild %s", g.id)
                bot_telemetry.emit("DISCORD", f"VC role sync failed in '{g.name}': {exc}", "ERROR")
                results.append(
                    {
                        "guildId": str(g.id),
                        "guildName": g.name,
                        "status": "error",
                        "error": str(exc),
                        "added": 0,
                        "removed": 0,
                        "unchanged": 0,
                        "errors": 1,
                    }
                )
        summary = {
            "status": "ok",
            "reason": reason,
            "ts": time.time(),
            "added": sum(int(r.get("added", 0)) for r in results),
            "removed": sum(int(r.get("removed", 0)) for r in results),
            "unchanged": sum(int(r.get("unchanged", 0)) for r in results),
            "errors": sum(int(r.get("errors", 0)) for r in results),
            "results": results,
        }
        self.last_sync_summary = summary
        return summary


role_sync_manager = VoiceRoleSyncManager(ROLE_SYNC_STATE_PATH)
