import asyncio
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

try:
    import discord
except Exception:  # pragma: no cover - optional in minimal test environments
    discord = None  # type: ignore[assignment]

from .identity import safe_username
from .role_sync import role_sync_manager
from .settings import (
    SOUNDBOARD_PANEL_STATE_PATH,
    bot_config,
    clamp_volume,
    get_effective_guild_id,
    logger,
)
from .sound_store import SoundStore, store as default_store
from .telemetry import bot_telemetry

CUSTOM_ID_PREFIX = "res_sb:"
PANEL_PAGE_SIZE = 15
PANEL_THREAD_NAME = "Soundboard Activity Log"
PANEL_WEBHOOK_NAME = "Resonance Soundboard Log"


def _token_for_sound_id(sound_id: str) -> str:
    raw = str(sound_id or "")
    candidate = f"{CUSTOM_ID_PREFIX}play:{raw}"
    if len(candidate) <= 100:
        return raw
    return "h:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _truncate_label(text: str, limit: int = 80) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return "Sound"
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


class SoundboardPanelError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SoundboardPanelManager:
    """
    Manages the zero-exposure native Discord Soundboard panel message,
    attached activity-log thread (with user-emulated webhook posts and
    Bot-authored fallback), @Chatting role gating, and per-user blocklist.
    """

    def __init__(
        self,
        state_path: Path,
        *,
        sound_store: Optional[SoundStore] = None,
    ) -> None:
        self._state_path = state_path
        self._store = sound_store or default_store
        self._lock = threading.Lock()
        self._panel_lock: Optional[asyncio.Lock] = None
        self._bot: Optional[Any] = None
        self._token_to_sound_id: Dict[str, str] = {}
        self.state: Dict[str, Any] = self._load()

    def bind_bot(self, client: Any) -> None:
        self._bot = client

    def _get_panel_lock(self) -> asyncio.Lock:
        if self._panel_lock is None:
            self._panel_lock = asyncio.Lock()
        return self._panel_lock

    def _default_state(self) -> Dict[str, Any]:
        return {
            "profiles": [],
            "activeProfileId": "",
            "activeProfileName": "",
            "guildId": "",
            "channelId": "",
            "messageId": "",
            "threadId": "",
            "threadLogEnabled": True,
            "webhookUrl": "",
            "activeFilters": [],
            "page": 0,
            "blockedUsers": [],
        }

    def _load(self) -> Dict[str, Any]:
        state = self._default_state()
        if self._state_path.exists():
            try:
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in state:
                        if key in raw and raw[key] is not None:
                            state[key] = raw[key]
            except Exception as exc:
                logger.warning("Failed to read %s: %s", self._state_path, exc)
        if not isinstance(state.get("profiles"), list):
            state["profiles"] = []
        if not isinstance(state.get("activeFilters"), list):
            state["activeFilters"] = []
        if not isinstance(state.get("blockedUsers"), list):
            state["blockedUsers"] = []
        try:
            state["page"] = max(0, int(state.get("page") or 0))
        except (TypeError, ValueError):
            state["page"] = 0
        state["threadLogEnabled"] = bool(state.get("threadLogEnabled", True))
        return state

    def _save(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(self.state, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to save %s: %s", self._state_path, exc)

    # ------------------------------------------------------------------
    # Profile & Sound Manifest Filtering
    # ------------------------------------------------------------------

    def sync_profile_state(
        self,
        *,
        profiles: Optional[List[Dict[str, Any]]] = None,
        active_profile_id: Optional[str] = None,
        active_profile_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            prev_id = str(self.state.get("activeProfileId") or "")
            prev_name = str(self.state.get("activeProfileName") or "")

            if profiles is not None:
                normalized_profiles: List[Dict[str, str]] = []
                seen_ids = set()
                for entry in profiles:
                    if not isinstance(entry, dict):
                        continue
                    pid = str(entry.get("id") or "").strip()
                    pname = str(entry.get("name") or pid).strip()
                    if pid and pid not in seen_ids:
                        seen_ids.add(pid)
                        normalized_profiles.append({"id": pid, "name": pname or pid})
                self.state["profiles"] = normalized_profiles

            resolved_id = str(active_profile_id).strip() if active_profile_id is not None else prev_id
            resolved_name = str(active_profile_name).strip() if active_profile_name is not None else prev_name

            if resolved_id and not resolved_name:
                for p in self.state.get("profiles", []):
                    if p.get("id") == resolved_id:
                        resolved_name = str(p.get("name") or "")
                        break

            profile_changed = (resolved_id != prev_id) or (resolved_name != prev_name)
            self.state["activeProfileId"] = resolved_id
            self.state["activeProfileName"] = resolved_name
            if profile_changed:
                self.state["page"] = 0
                self.state["activeFilters"] = []
            self._save()

            return {
                "changed": profile_changed,
                "activeProfileId": resolved_id,
                "activeProfileName": resolved_name,
                "profileCount": len(self.state.get("profiles", [])),
            }

    def _sound_matches_active_profile(self, item: Dict[str, Any], active_id: str, active_name: str) -> bool:
        targets = {x.strip().lower() for x in (active_id, active_name) if x and x.strip()}
        if not targets:
            return True
        raw_profs = item.get("profiles")
        if not isinstance(raw_profs, list) or not raw_profs:
            return True
        cleaned = [str(p or "").strip() for p in raw_profs if str(p or "").strip()]
        if not cleaned or "*" in cleaned:
            return True
        return any(p.lower() in targets for p in cleaned)

    def _is_entry_cached_and_ready(self, item: Dict[str, Any]) -> bool:
        if not isinstance(item, dict) or not item.get("cached"):
            return False
        sound_id = str(item.get("soundId") or "").strip()
        if not sound_id:
            return False
        try:
            cached_path = self._store.resolve_cached_file(sound_id)
            return cached_path is not None and cached_path.exists()
        except Exception:
            return False

    def get_profile_cached_sounds(self) -> List[Dict[str, Any]]:
        with self._lock:
            active_id = str(self.state.get("activeProfileId") or "").strip()
            active_name = str(self.state.get("activeProfileName") or "").strip()

        results: List[Dict[str, Any]] = []
        for item in self._store.manifest.values():
            if not self._is_entry_cached_and_ready(item):
                continue
            if not self._sound_matches_active_profile(item, active_id, active_name):
                continue
            results.append(item)
        return results

    def compute_board_slice(self) -> Dict[str, Any]:
        profile_sounds = self.get_profile_cached_sounds()

        categories: Dict[str, int] = {}
        tags: Dict[str, int] = {}
        for item in profile_sounds:
            cat = str(item.get("category") or "General").strip() or "General"
            categories[cat] = categories.get(cat, 0) + 1
            raw_tags = item.get("tags") or []
            if isinstance(raw_tags, list):
                for raw_t in raw_tags:
                    t = str(raw_t or "").strip()
                    if t:
                        tags[t] = tags.get(t, 0) + 1

        valid_tokens: Dict[str, str] = {}
        for cat in sorted(categories.keys(), key=str.lower):
            valid_tokens[f"cat:{cat}"] = cat
        for tag in sorted(tags.keys(), key=str.lower):
            valid_tokens[f"tag:{tag}"] = tag

        with self._lock:
            raw_filters = [str(f) for f in (self.state.get("activeFilters") or []) if str(f) in valid_tokens]
            if len(raw_filters) != len(self.state.get("activeFilters") or []):
                self.state["activeFilters"] = raw_filters
                self._save()
            active_filters = list(raw_filters)
            requested_page = int(self.state.get("page") or 0)
            active_profile_id = str(self.state.get("activeProfileId") or "")
            active_profile_name = str(self.state.get("activeProfileName") or "")
            thread_log_enabled = bool(self.state.get("threadLogEnabled", True))

        selected_cats = {f[4:].lower() for f in active_filters if f.startswith("cat:")}
        selected_tags = [f[4:].lower() for f in active_filters if f.startswith("tag:")]

        filtered_sounds: List[Dict[str, Any]] = []
        for item in profile_sounds:
            cat = (str(item.get("category") or "General").strip() or "General").lower()
            if selected_cats and cat not in selected_cats:
                continue
            item_tags = {
                str(t or "").strip().lower()
                for t in (item.get("tags") or [])
                if str(t or "").strip()
            }
            if selected_tags and not all(req in item_tags for req in selected_tags):
                continue
            filtered_sounds.append(item)

        total_filtered = len(filtered_sounds)
        total_pages = max(1, (total_filtered + PANEL_PAGE_SIZE - 1) // PANEL_PAGE_SIZE)
        page = max(0, min(requested_page, total_pages - 1))
        if page != requested_page:
            with self._lock:
                self.state["page"] = page
                self._save()

        start_idx = page * PANEL_PAGE_SIZE
        end_idx = min(start_idx + PANEL_PAGE_SIZE, total_filtered)
        page_sounds = filtered_sounds[start_idx:end_idx]

        for item in page_sounds:
            sid = str(item.get("soundId") or "")
            if sid:
                self._token_to_sound_id[_token_for_sound_id(sid)] = sid

        filter_options: List[Dict[str, Any]] = []
        seen_option_tokens = set()

        def _append_opt(token: str, kind: str, label: str, count: int) -> None:
            if len(filter_options) >= 25 or token in seen_option_tokens:
                return
            seen_option_tokens.add(token)
            filter_options.append(
                {
                    "token": token,
                    "kind": kind,
                    "label": _truncate_label(f"{'Cat' if kind == 'cat' else 'Tag'}: {label}", 95),
                    "description": f"{count} cached sound{'s' if count != 1 else ''}",
                    "selected": token in active_filters,
                }
            )

        for tok in active_filters:
            if tok.startswith("cat:"):
                lbl = tok[4:]
                _append_opt(tok, "cat", lbl, categories.get(lbl, 0))
            elif tok.startswith("tag:"):
                lbl = tok[4:]
                _append_opt(tok, "tag", lbl, tags.get(lbl, 0))

        for cat in sorted(categories.keys(), key=str.lower):
            _append_opt(f"cat:{cat}", "cat", cat, categories[cat])
        for tag in sorted(tags.keys(), key=str.lower):
            _append_opt(f"tag:{tag}", "tag", tag, tags[tag])

        return {
            "activeProfileId": active_profile_id,
            "activeProfileName": active_profile_name,
            "profileLabel": active_profile_name or active_profile_id or "All Cached Sounds",
            "profileTotal": len(profile_sounds),
            "filteredTotal": total_filtered,
            "page": page,
            "totalPages": total_pages,
            "startIdx": start_idx,
            "endIdx": end_idx,
            "pageSounds": page_sounds,
            "activeFilters": active_filters,
            "filterOptions": filter_options,
            "threadLogEnabled": thread_log_enabled,
        }

    def _resolve_sound_id_from_token(self, token: str) -> Optional[str]:
        if token in self._token_to_sound_id:
            return self._token_to_sound_id[token]
        if token in self._store.manifest:
            return token
        for sid in self._store.manifest.keys():
            if _token_for_sound_id(sid) == token:
                self._token_to_sound_id[token] = sid
                return sid
        return None

    # ------------------------------------------------------------------
    # Guild, Channel, Role & Permission Inspection
    # ------------------------------------------------------------------

    def _resolve_target_guild(self, guild_id_override: Optional[str] = None) -> Optional[Any]:
        guilds = list(getattr(self._bot, "guilds", []) or []) if self._bot else []
        if not guilds:
            return None
        with self._lock:
            saved_gid = str(self.state.get("guildId") or "").strip()
        eff_gid, _ = get_effective_guild_id()
        candidate_gid = str(guild_id_override or saved_gid or eff_gid or "").strip()
        if candidate_gid.isdigit():
            for g in guilds:
                if getattr(g, "id", None) == int(candidate_gid):
                    return g
        return guilds[0]

    def _resolve_channel_in_guild(self, guild: Any, channel_id: str) -> Optional[Any]:
        if guild is None or not str(channel_id or "").isdigit():
            return None
        cid = int(channel_id)
        ch = guild.get_channel(cid) if hasattr(guild, "get_channel") else None
        if ch is not None:
            return ch
        for tc in list(getattr(guild, "text_channels", []) or []):
            if getattr(tc, "id", None) == cid:
                return tc
        return None

    async def _fetch_text_channel(self, channel_id: str) -> Optional[Any]:
        if not self._bot or not str(channel_id or "").isdigit():
            return None
        cid = int(channel_id)
        ch = self._bot.get_channel(cid) if hasattr(self._bot, "get_channel") else None
        if ch is not None:
            return ch
        for g in getattr(self._bot, "guilds", []) or []:
            candidate = self._resolve_channel_in_guild(g, str(cid))
            if candidate is not None:
                return candidate
        if hasattr(self._bot, "fetch_channel"):
            try:
                return await self._bot.fetch_channel(cid)
            except Exception:
                return None
        return None

    def inspect_channel_permissions(self, channel: Any) -> Dict[str, Any]:
        guild = getattr(channel, "guild", None)
        me = getattr(guild, "me", None) if guild is not None else None
        perms = channel.permissions_for(me) if (me is not None and hasattr(channel, "permissions_for")) else None
        if perms is None:
            return {
                "canPost": True,
                "missingPost": [],
                "canThread": True,
                "missingThread": [],
                "canManageWebhooks": False,
            }

        is_admin = bool(getattr(perms, "administrator", False))
        if is_admin:
            return {
                "canPost": True,
                "missingPost": [],
                "canThread": True,
                "missingThread": [],
                "canManageWebhooks": True,
            }

        missing_post = [
            label
            for attr, label in (
                ("view_channel", "View Channel"),
                ("send_messages", "Send Messages"),
                ("embed_links", "Embed Links"),
                ("read_message_history", "Read Message History"),
            )
            if not bool(getattr(perms, attr, True))
        ]
        missing_thread = [
            label
            for attr, label in (
                ("create_public_threads", "Create Public Threads"),
                ("send_messages_in_threads", "Send Messages in Threads"),
            )
            if not bool(getattr(perms, attr, True))
        ]
        can_wh = bool(getattr(perms, "manage_webhooks", False))
        return {
            "canPost": len(missing_post) == 0,
            "missingPost": missing_post,
            "canThread": len(missing_thread) == 0,
            "missingThread": missing_thread,
            "canManageWebhooks": can_wh,
        }

    def serialize_text_channels(self, guild: Any) -> List[Dict[str, Any]]:
        if guild is None:
            return []
        raw_channels = list(getattr(guild, "text_channels", []) or [])
        raw_channels.sort(
            key=lambda ch: (
                getattr(getattr(ch, "category", None), "position", -1),
                getattr(ch, "position", 0),
                str(getattr(ch, "name", "")).lower(),
            )
        )
        out: List[Dict[str, Any]] = []
        for ch in raw_channels:
            perm_info = self.inspect_channel_permissions(ch)
            cat = getattr(ch, "category", None)
            out.append(
                {
                    "id": str(ch.id),
                    "name": str(getattr(ch, "name", ch.id)),
                    "categoryName": str(cat.name) if cat else None,
                    **perm_info,
                }
            )
        return out

    # ------------------------------------------------------------------
    # Discord Embed & Interactive Component View Builder
    # ------------------------------------------------------------------

    def build_panel_embed_and_view(self, guild: Optional[Any]) -> Tuple[Any, Optional[Any], Dict[str, Any]]:
        board = self.compute_board_slice()

        vc = self._bot.get_connected_vc() if (self._bot and hasattr(self._bot, "get_connected_vc")) else None
        if vc and getattr(vc, "channel", None):
            if guild is None or (getattr(vc, "guild", None) and vc.guild.id == guild.id):
                vc_label = f"Connected (#{vc.channel.name})"
                vc_ok = True
            else:
                vc_label = "Connected in another server"
                vc_ok = False
        else:
            vc_label = "Not in VC (use /join)"
            vc_ok = False

        target_role = None
        if guild is not None:
            target_role, _ = role_sync_manager.resolve_target_role(guild)
        role_label = f"@{target_role.name}" if target_role else f"@{bot_config.get('vc_role_name', 'Chatting') or 'Chatting'}"

        active_filters = board["activeFilters"]
        if active_filters:
            pretty_filters = []
            for f in active_filters[:4]:
                pretty_filters.append(f[4:] if ":" in f else f)
            if len(active_filters) > 4:
                pretty_filters.append(f"+{len(active_filters) - 4} more")
            filter_label = ", ".join(pretty_filters)
        else:
            filter_label = "All Sounds"

        filtered_total = board["filteredTotal"]
        profile_total = board["profileTotal"]
        if filtered_total > 0:
            range_line = (
                f"Showing **{board['startIdx'] + 1}–{board['endIdx']}** of **{filtered_total}** "
                f"cached sound{'s' if filtered_total != 1 else ''} · Click a button to play in VC."
            )
        elif profile_total > 0:
            range_line = (
                "No sounds match the selected Category/Tag filters. "
                "Click **Clear Filters** below to restore all sounds."
            )
        else:
            range_line = (
                "No cached sounds found for this profile yet. "
                "Open Resonance Soundboard → **Settings → Sync Library to Bot**."
            )

        embed_dict = {
            "title": f"🎛️ Soundboard — {board['profileLabel']}",
            "description": (
                f"**Filter:** {filter_label}  •  **VC:** {vc_label}  •  **Gate:** {role_label}\n"
                f"{range_line}"
            ),
            "color": 0x10B981 if (vc_ok and filtered_total > 0) else 0xF59E0B,
            "footer": {
                "text": (
                    f"Page {board['page'] + 1}/{board['totalPages']} • "
                    + (
                        "Every trigger logged in attached thread"
                        if board["threadLogEnabled"]
                        else "Role-gated native Discord panel"
                    )
                )
            },
        }

        if discord is None or not hasattr(discord, "Embed"):
            return embed_dict, None, board

        embed = discord.Embed(
            title=embed_dict["title"],
            description=embed_dict["description"],
            color=discord.Color(embed_dict["color"]),
        )
        embed.set_footer(text=embed_dict["footer"]["text"])

        if not hasattr(discord, "ui"):
            return embed, None, board

        view = discord.ui.View(timeout=None)

        # Row 0: Category / Tag Multi-Select Dropdown
        if board["filterOptions"]:
            select_options = [
                discord.SelectOption(
                    label=opt["label"][:100],
                    value=opt["token"][:100],
                    description=opt["description"][:100],
                    default=bool(opt["selected"]),
                )
                for opt in board["filterOptions"][:25]
            ]
            filter_select = discord.ui.Select(
                custom_id=f"{CUSTOM_ID_PREFIX}filter",
                placeholder="Filter by Category or Tag (Multi-Select)...",
                min_values=0,
                max_values=len(select_options),
                options=select_options,
                row=0,
            )
            view.add_item(filter_select)

        # Rows 1-3: Up to 15 sound buttons
        for idx, item in enumerate(board["pageSounds"][:PANEL_PAGE_SIZE]):
            sound_id = str(item.get("soundId") or "")
            token = _token_for_sound_id(sound_id)
            title = _truncate_label(str(item.get("title") or sound_id), 80)
            row = 1 + (idx // 5)
            view.add_item(
                discord.ui.Button(
                    label=title,
                    style=discord.ButtonStyle.secondary,
                    custom_id=f"{CUSTOM_ID_PREFIX}play:{token}",
                    row=row,
                )
            )

        # Row 4: Pagination, Refresh, Clear Filters, Stop
        view.add_item(
            discord.ui.Button(
                label="◀ Prev",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{CUSTOM_ID_PREFIX}page:prev",
                disabled=(board["page"] <= 0),
                row=4,
            )
        )
        view.add_item(
            discord.ui.Button(
                label=f"Page {board['page'] + 1}/{board['totalPages']}",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{CUSTOM_ID_PREFIX}refresh",
                row=4,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="Next ▶",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{CUSTOM_ID_PREFIX}page:next",
                disabled=(board["page"] + 1 >= board["totalPages"]),
                row=4,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="Clear Filters",
                style=discord.ButtonStyle.secondary,
                custom_id=f"{CUSTOM_ID_PREFIX}clear",
                disabled=(len(active_filters) == 0),
                row=4,
            )
        )
        view.add_item(
            discord.ui.Button(
                label="⏹ Stop",
                style=discord.ButtonStyle.danger,
                custom_id=f"{CUSTOM_ID_PREFIX}stop",
                row=4,
            )
        )

        return embed, view, board

    # ------------------------------------------------------------------
    # Persistent Panel & Attached Audit Thread Lifecycle
    # ------------------------------------------------------------------

    async def _ensure_attached_thread(self, msg: Any, channel: Any) -> Optional[Any]:
        with self._lock:
            enabled = bool(self.state.get("threadLogEnabled", True))
            existing_tid = str(self.state.get("threadId") or "").strip()

        if not enabled or msg is None:
            return None

        # Check if the panel message already has an attached thread object
        msg_thread = getattr(msg, "thread", None)
        if msg_thread is not None:
            with self._lock:
                self.state["threadId"] = str(msg_thread.id)
                self._save()
            return msg_thread

        # Check stored threadId if it is still reachable in Discord
        if existing_tid.isdigit():
            ch = await self._fetch_text_channel(existing_tid)
            if ch is not None and getattr(ch, "parent_id", None) == getattr(channel, "id", None):
                return ch

        perm_info = self.inspect_channel_permissions(channel)
        if not perm_info["canThread"]:
            bot_telemetry.emit(
                "DISCORD",
                f"Cannot create Soundboard Activity Log thread in #{getattr(channel, 'name', '?')} — missing {', '.join(perm_info['missingThread'])}",
                "WARN",
            )
            return None

        if not hasattr(msg, "create_thread"):
            return None

        thread = None
        for archive_mins in (10080, 1440):
            try:
                thread = await msg.create_thread(
                    name=PANEL_THREAD_NAME,
                    auto_archive_duration=archive_mins,
                    reason="Resonance Soundboard Activity Log thread",
                )
                break
            except Exception as exc:
                if archive_mins == 1440:
                    bot_telemetry.emit(
                        "DISCORD",
                        f"Could not create Soundboard Activity Log thread in #{getattr(channel, 'name', '?')}: {exc}",
                        "WARN",
                    )

        if thread is not None:
            with self._lock:
                self.state["threadId"] = str(thread.id)
                self._save()
            bot_telemetry.emit(
                "DISCORD",
                f"Created attached thread '{PANEL_THREAD_NAME}' ({thread.id}) on Soundboard panel",
                "INFO",
            )
        return thread

    async def post_or_update_panel(
        self,
        *,
        guild_id: Optional[str] = None,
        channel_id: Optional[str] = None,
        thread_log_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if not self._bot or not self._bot.is_ready():
            raise SoundboardPanelError(409, "Discord gateway is not connected yet.")

        async with self._get_panel_lock():
            with self._lock:
                target_cid = str(channel_id if channel_id is not None else self.state.get("channelId") or "").strip()
                prev_cid = str(self.state.get("channelId") or "").strip()
                prev_mid = str(self.state.get("messageId") or "").strip()
                if thread_log_enabled is not None:
                    self.state["threadLogEnabled"] = bool(thread_log_enabled)
                    self._save()

            if not target_cid.isdigit():
                raise SoundboardPanelError(400, "Select a valid Discord text channel first.")

            target_ch = await self._fetch_text_channel(target_cid)
            if target_ch is None:
                raise SoundboardPanelError(404, f"Discord text channel {target_cid} was not found.")

            guild = getattr(target_ch, "guild", None) or self._resolve_target_guild(guild_id)
            perm_info = self.inspect_channel_permissions(target_ch)
            if not perm_info["canPost"]:
                missing = ", ".join(perm_info["missingPost"])
                raise SoundboardPanelError(
                    403,
                    f"Missing required permissions in #{getattr(target_ch, 'name', target_cid)}: {missing}.",
                )

            channel_changed = bool(prev_cid and prev_cid != target_cid)
            if channel_changed and prev_mid.isdigit():
                old_ch = await self._fetch_text_channel(prev_cid)
                if old_ch is not None and hasattr(old_ch, "fetch_message"):
                    try:
                        old_msg = await old_ch.fetch_message(int(prev_mid))
                        await old_msg.delete()
                    except Exception:
                        pass
                with self._lock:
                    self.state["messageId"] = ""
                    self.state["threadId"] = ""
                    self.state["webhookUrl"] = ""
                    self._save()
                prev_mid = ""

            embed, view, board = self.build_panel_embed_and_view(guild)
            send_kwargs: Dict[str, Any] = {"embed": embed}
            if view is not None:
                send_kwargs["view"] = view

            msg = None
            reused_existing = False
            if prev_mid.isdigit() and not channel_changed and hasattr(target_ch, "fetch_message"):
                try:
                    existing_msg = await target_ch.fetch_message(int(prev_mid))
                    await existing_msg.edit(**send_kwargs)
                    msg = existing_msg
                    reused_existing = True
                except Exception:
                    msg = None

            if msg is None:
                try:
                    msg = await target_ch.send(**send_kwargs)
                except Exception as exc:
                    raise SoundboardPanelError(500, f"Failed to post panel message: {exc}") from exc

            with self._lock:
                self.state["guildId"] = str(guild.id) if guild else ""
                self.state["channelId"] = str(target_ch.id)
                self.state["messageId"] = str(msg.id)
                if not reused_existing:
                    self.state["threadId"] = ""
                self._save()

            thread = await self._ensure_attached_thread(msg, target_ch)

            action_word = "Updated" if reused_existing else "Posted"
            bot_telemetry.emit(
                "DISCORD",
                f"{action_word} Soundboard panel in #{getattr(target_ch, 'name', target_ch.id)} (profile='{board['profileLabel']}', sounds={board['filteredTotal']})",
                "INFO",
            )
            return {
                "status": "updated" if reused_existing else "posted",
                "guildId": str(guild.id) if guild else None,
                "channelId": str(target_ch.id),
                "channelName": str(getattr(target_ch, "name", target_ch.id)),
                "messageId": str(msg.id),
                "threadId": str(thread.id) if thread else (self.state.get("threadId") or None),
                "threadMissingPermissions": perm_info["missingThread"],
                "webhookEmulationReady": perm_info["canManageWebhooks"],
            }

    async def refresh_live_panel(self, *, reason: str = "sync") -> bool:
        if not self._bot or not self._bot.is_ready():
            return False
        with self._lock:
            cid = str(self.state.get("channelId") or "").strip()
            mid = str(self.state.get("messageId") or "").strip()
        if not cid.isdigit() or not mid.isdigit():
            return False

        async with self._get_panel_lock():
            ch = await self._fetch_text_channel(cid)
            if ch is None or not hasattr(ch, "fetch_message"):
                return False
            try:
                msg = await ch.fetch_message(int(mid))
            except Exception as exc:
                logger.debug("Live Soundboard panel fetch failed (%s): %s", reason, exc)
                return False

            guild = getattr(ch, "guild", None)
            embed, view, _ = self.build_panel_embed_and_view(guild)
            kwargs: Dict[str, Any] = {"embed": embed}
            if view is not None:
                kwargs["view"] = view
            try:
                await msg.edit(**kwargs)
                return True
            except Exception as exc:
                logger.debug("Live Soundboard panel edit failed (%s): %s", reason, exc)
                return False

    async def remove_panel(self) -> Dict[str, Any]:
        async with self._get_panel_lock():
            with self._lock:
                cid = str(self.state.get("channelId") or "").strip()
                mid = str(self.state.get("messageId") or "").strip()
                tid = str(self.state.get("threadId") or "").strip()

            deleted_message = False
            if self._bot and self._bot.is_ready() and cid.isdigit() and mid.isdigit():
                ch = await self._fetch_text_channel(cid)
                if ch is not None and hasattr(ch, "fetch_message"):
                    try:
                        msg = await ch.fetch_message(int(mid))
                        await msg.delete()
                        deleted_message = True
                    except Exception:
                        pass
                if tid.isdigit():
                    th = await self._fetch_text_channel(tid)
                    if th is not None and hasattr(th, "edit"):
                        try:
                            await th.edit(archived=True)
                        except Exception:
                            pass

            with self._lock:
                self.state["messageId"] = ""
                self.state["threadId"] = ""
                self._save()

            bot_telemetry.emit("DISCORD", "Removed Soundboard channel panel", "INFO")
            return {"status": "removed", "deletedMessage": deleted_message}

    # ------------------------------------------------------------------
    # Audit Log Thread Posting (Webhook User Emulation + Bot Fallback)
    # ------------------------------------------------------------------

    async def _resolve_or_create_channel_webhook(self, channel: Any) -> str:
        with self._lock:
            cached = str(self.state.get("webhookUrl") or "").strip()
        if cached:
            return cached

        perm_info = self.inspect_channel_permissions(channel)
        if not perm_info["canManageWebhooks"]:
            return ""

        if not hasattr(channel, "webhooks"):
            return ""

        try:
            hooks = await channel.webhooks()
            for wh in hooks or []:
                if getattr(wh, "name", None) == PANEL_WEBHOOK_NAME and getattr(wh, "url", None):
                    url = str(wh.url)
                    with self._lock:
                        self.state["webhookUrl"] = url
                        self._save()
                    return url
        except Exception as exc:
            logger.debug("Could not list webhooks in #%s: %s", getattr(channel, "name", "?"), exc)

        if hasattr(channel, "create_webhook"):
            try:
                wh = await channel.create_webhook(
                    name=PANEL_WEBHOOK_NAME,
                    reason="Resonance Soundboard activity thread user emulation",
                )
                url = str(getattr(wh, "url", "") or "")
                if url:
                    with self._lock:
                        self.state["webhookUrl"] = url
                        self._save()
                    bot_telemetry.emit(
                        "DISCORD",
                        f"Created auto-managed webhook '{PANEL_WEBHOOK_NAME}' in #{getattr(channel, 'name', '?')}",
                        "INFO",
                    )
                    return url
            except Exception as exc:
                logger.debug("Could not create webhook in #%s: %s", getattr(channel, "name", "?"), exc)
        return ""

    async def _post_webhook_to_thread(self, webhook_url: str, thread_id: int, payload: Dict[str, Any]) -> int:
        separator = "&" if "?" in webhook_url else "?"
        target_url = f"{webhook_url}{separator}thread_id={thread_id}"
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(target_url, json=payload)
                return int(resp.status_code)
        except Exception as exc:
            logger.debug("Soundboard audit webhook post failed: %s", exc)
            return 0

    async def log_soundboard_action(
        self,
        *,
        guild: Any,
        channel: Any,
        panel_message: Any,
        member: Any,
        verb: str,
        target_label: str,
    ) -> bool:
        with self._lock:
            enabled = bool(self.state.get("threadLogEnabled", True))
            thread_id = str(self.state.get("threadId") or "").strip()

        if not enabled:
            return False

        thread = None
        if thread_id.isdigit():
            thread = await self._fetch_text_channel(thread_id)

        if thread is None and panel_message is not None and channel is not None:
            thread = await self._ensure_attached_thread(panel_message, channel)

        if thread is None:
            return False

        if getattr(thread, "archived", False) and hasattr(thread, "edit"):
            try:
                await thread.edit(archived=False)
            except Exception as exc:
                logger.debug("Could not unarchive Soundboard thread %s: %s", getattr(thread, "id", "?"), exc)

        display_name = str(
            getattr(member, "display_name", None)
            or getattr(member, "global_name", None)
            or getattr(member, "name", None)
            or f"User-{getattr(member, 'id', '?')}"
        ).strip()
        handle = str(getattr(member, "name", "") or "").strip()
        handle_note = f" · `@{handle}`" if handle else ""
        emulated_text = f"{verb} **{target_label}**{handle_note}"[:1900]

        parent_ch = getattr(thread, "parent", None) or channel
        webhook_url = await self._resolve_or_create_channel_webhook(parent_ch) if parent_ch is not None else ""

        if webhook_url:
            avatar_asset = getattr(member, "display_avatar", None)
            avatar_url = str(getattr(avatar_asset, "url", "") or "") if avatar_asset else ""
            wh_payload: Dict[str, Any] = {
                "content": emulated_text,
                "username": safe_username(display_name),
                "allowed_mentions": {"parse": []},
            }
            if avatar_url.startswith("http"):
                wh_payload["avatar_url"] = avatar_url

            status = await self._post_webhook_to_thread(webhook_url, int(thread.id), wh_payload)
            if status in (200, 204):
                return True
            if status in (401, 404):
                with self._lock:
                    self.state["webhookUrl"] = ""
                    self._save()
                if parent_ch is not None:
                    retry_url = await self._resolve_or_create_channel_webhook(parent_ch)
                    if retry_url:
                        status2 = await self._post_webhook_to_thread(retry_url, int(thread.id), wh_payload)
                        if status2 in (200, 204):
                            return True

        # Fallback: post directly to thread as Bot
        if hasattr(thread, "send"):
            icon = "⏹️" if verb == "stopped" else "🔊"
            bot_handle = f" (`@{handle}`)" if handle else ""
            fallback_text = f"{icon} **{display_name}**{bot_handle} {verb} **{target_label}**"[:1900]
            try:
                allowed = (
                    discord.AllowedMentions.none()
                    if (discord is not None and hasattr(discord, "AllowedMentions"))
                    else None
                )
                kwargs: Dict[str, Any] = {"content": fallback_text}
                if allowed is not None:
                    kwargs["allowed_mentions"] = allowed
                await thread.send(**kwargs)
                return True
            except Exception as exc:
                logger.debug("Fallback thread.send failed: %s", exc)
        return False

    # ------------------------------------------------------------------
    # Blocklist & Moderation
    # ------------------------------------------------------------------

    def is_user_blocked(self, user_id: Any) -> Optional[Dict[str, Any]]:
        uid = str(user_id or "").strip()
        if not uid:
            return None
        with self._lock:
            for entry in self.state.get("blockedUsers", []):
                if str(entry.get("userId") or "") == uid:
                    return dict(entry)
        return None

    def list_blocked_users(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self.state.get("blockedUsers", [])]

    def block_user(
        self,
        *,
        user_id: str,
        display_name: str = "",
        reason: str = "",
        blocked_by: str = "Operator",
    ) -> Dict[str, Any]:
        uid = str(user_id or "").strip()
        if not uid.isdigit():
            raise SoundboardPanelError(400, "Invalid Discord user ID.")

        resolved_name = str(display_name or "").strip()
        if not resolved_name and self._bot:
            for g in getattr(self._bot, "guilds", []) or []:
                m = g.get_member(int(uid)) if hasattr(g, "get_member") else None
                if m is not None:
                    resolved_name = str(getattr(m, "display_name", None) or getattr(m, "name", "") or "").strip()
                    break
        if not resolved_name:
            resolved_name = f"User-{uid[-4:]}"

        entry = {
            "userId": uid,
            "displayName": resolved_name,
            "reason": str(reason or "").strip()[:200],
            "blockedBy": str(blocked_by or "Operator").strip()[:80],
            "blockedAt": time.time(),
        }

        with self._lock:
            existing = [
                e for e in self.state.get("blockedUsers", []) if str(e.get("userId") or "") != uid
            ]
            existing.insert(0, entry)
            self.state["blockedUsers"] = existing
            self._save()

        bot_telemetry.emit(
            "DISCORD",
            f"Blocked {resolved_name} ({uid}) from Discord Soundboard (by {entry['blockedBy']})",
            "WARN",
        )
        return entry

    def unblock_user(self, user_id: str) -> bool:
        uid = str(user_id or "").strip()
        if not uid:
            return False
        removed_name = ""
        with self._lock:
            prev = self.state.get("blockedUsers", [])
            kept = []
            for e in prev:
                if str(e.get("userId") or "") == uid:
                    removed_name = str(e.get("displayName") or uid)
                else:
                    kept.append(e)
            changed = len(kept) != len(prev)
            if changed:
                self.state["blockedUsers"] = kept
                self._save()
        if changed:
            bot_telemetry.emit("DISCORD", f"Unblocked {removed_name} ({uid}) on Discord Soundboard", "INFO")
        return changed

    # ------------------------------------------------------------------
    # Discord Component Interaction Handler
    # ------------------------------------------------------------------

    async def _send_ephemeral(self, interaction: Any, content: str) -> None:
        resp = getattr(interaction, "response", None)
        if resp is not None and not resp.is_done():
            await resp.send_message(content, ephemeral=True)
        elif hasattr(interaction, "followup"):
            await interaction.followup.send(content, ephemeral=True)

    async def _member_has_target_role(self, guild: Any, user: Any, target_role: Any) -> bool:
        roles = list(getattr(user, "roles", []) or [])
        if any(getattr(r, "id", None) == target_role.id for r in roles):
            return True
        # Fallback if member object came without full cached role list
        if not roles and hasattr(guild, "fetch_member") and getattr(user, "id", None):
            try:
                fresh = await guild.fetch_member(int(user.id))
                fresh_roles = list(getattr(fresh, "roles", []) or [])
                return any(getattr(r, "id", None) == target_role.id for r in fresh_roles)
            except Exception:
                return False
        return False

    async def handle_component_interaction(self, interaction: Any) -> bool:
        data = getattr(interaction, "data", None) or {}
        custom_id = str(data.get("custom_id") or "")
        if not custom_id.startswith(CUSTOM_ID_PREFIX):
            return False

        guild = getattr(interaction, "guild", None)
        user = getattr(interaction, "user", None)
        if guild is None or user is None:
            await self._send_ephemeral(interaction, "Run soundboard controls inside a Discord server.")
            return True

        blocked = self.is_user_blocked(getattr(user, "id", ""))
        if blocked is not None:
            reason_note = f" Reason: {blocked['reason']}" if blocked.get("reason") else ""
            await self._send_ephemeral(
                interaction,
                f"⛔ Your Discord Soundboard access has been restricted by a moderator.{reason_note}",
            )
            return True

        target_role, _ = role_sync_manager.resolve_target_role(guild)
        if target_role is None:
            cfg_role = str(bot_config.get("vc_role_name", "Chatting") or "Chatting").strip()
            await self._send_ephemeral(
                interaction,
                f"⚠️ Role gate **@{cfg_role}** was not found in this server. Check Bot Gateway → VC Role Auto-Sync.",
            )
            return True

        has_role = await self._member_has_target_role(guild, user, target_role)
        if not has_role:
            await self._send_ephemeral(
                interaction,
                f"🔒 You need the **@{target_role.name}** role to use the Soundboard (join the tracked voice channel first).",
            )
            return True

        action = custom_id[len(CUSTOM_ID_PREFIX) :]

        # Keep stored guild/channel/message synchronized if user clicks an existing panel
        msg_obj = getattr(interaction, "message", None)
        ch_obj = getattr(interaction, "channel", None)
        if ch_obj is not None and msg_obj is not None:
            with self._lock:
                changed_ids = False
                if str(getattr(guild, "id", "")) and self.state.get("guildId") != str(guild.id):
                    self.state["guildId"] = str(guild.id)
                    changed_ids = True
                if str(getattr(ch_obj, "id", "")) and self.state.get("channelId") != str(ch_obj.id):
                    self.state["channelId"] = str(ch_obj.id)
                    changed_ids = True
                if str(getattr(msg_obj, "id", "")) and self.state.get("messageId") != str(msg_obj.id):
                    self.state["messageId"] = str(msg_obj.id)
                    changed_ids = True
                if changed_ids:
                    self._save()

        if action.startswith("play:"):
            token = action[len("play:") :]
            sound_id = self._resolve_sound_id_from_token(token)
            if not sound_id:
                await self._send_ephemeral(
                    interaction,
                    "⚠️ That sound button is out of date. Click **Page** to refresh the panel.",
                )
                return True

            vc = self._bot.get_connected_vc() if (self._bot and hasattr(self._bot, "get_connected_vc")) else None
            if not vc or (getattr(vc, "guild", None) and vc.guild.id != guild.id):
                await self._send_ephemeral(
                    interaction,
                    "🎙️ Bot is not currently connected to a voice channel here — run `/join` first.",
                )
                return True

            cached_file = self._store.resolve_cached_file(sound_id)
            if not cached_file or not cached_file.exists():
                await self._send_ephemeral(
                    interaction,
                    "⚠️ Audio file is not cached on the Bot yet. Re-sync from Soundboard first.",
                )
                return True

            from .audio import mixer
            from .vc_listener import ensure_vc_playing_mixer

            manifest_entry = self._store.manifest.get(sound_id, {})
            manifest_vol = float(manifest_entry.get("volume", 1.0)) if isinstance(manifest_entry, dict) else 1.0
            sfx_master = float(bot_config.get("default_sfx_volume", 1.0))
            effective_vol = clamp_volume(manifest_vol * sfx_master)
            title = (manifest_entry.get("title") if isinstance(manifest_entry, dict) else None) or sound_id

            mixer.add_track(
                filepath=cached_file,
                sound_id=sound_id,
                volume=effective_vol,
                stack_mode=False,
            )
            ensure_vc_playing_mixer(vc, "SFX")

            await interaction.response.defer()
            bot_telemetry.emit(
                "SFX",
                f"Discord panel play \"{title}\" ({sound_id}) by {getattr(user, 'display_name', user.id)}",
                "INFO",
            )
            asyncio.create_task(
                self.log_soundboard_action(
                    guild=guild,
                    channel=ch_obj,
                    panel_message=msg_obj,
                    member=user,
                    verb="demanded",
                    target_label=str(title),
                )
            )
            return True

        if action == "stop":
            from .audio import browser_stream_manager, mixer

            await browser_stream_manager.stop_active("discord_panel_stop")
            mixer.stop_all()
            await interaction.response.defer()
            bot_telemetry.emit(
                "SFX",
                f"Discord panel Stop All triggered by {getattr(user, 'display_name', user.id)}",
                "INFO",
            )
            asyncio.create_task(
                self.log_soundboard_action(
                    guild=guild,
                    channel=ch_obj,
                    panel_message=msg_obj,
                    member=user,
                    verb="stopped",
                    target_label="All Playback",
                )
            )
            return True

        if action == "filter":
            values = [str(v) for v in (data.get("values") or []) if str(v)]
            with self._lock:
                self.state["activeFilters"] = values
                self.state["page"] = 0
                self._save()
        elif action == "page:prev":
            with self._lock:
                self.state["page"] = max(0, int(self.state.get("page") or 0) - 1)
                self._save()
        elif action == "page:next":
            with self._lock:
                self.state["page"] = int(self.state.get("page") or 0) + 1
                self._save()
        elif action == "clear":
            with self._lock:
                self.state["activeFilters"] = []
                self.state["page"] = 0
                self._save()
        elif action == "refresh":
            pass
        else:
            return False

        embed, view, _ = self.build_panel_embed_and_view(guild)
        edit_kwargs: Dict[str, Any] = {"embed": embed}
        if view is not None:
            edit_kwargs["view"] = view
        await interaction.response.edit_message(**edit_kwargs)
        return True

    # ------------------------------------------------------------------
    # Dashboard API Snapshot
    # ------------------------------------------------------------------

    def get_panel_status_payload(self, guild_id_override: Optional[str] = None) -> Dict[str, Any]:
        bot_ready = bool(self._bot and self._bot.is_ready())
        guild = self._resolve_target_guild(guild_id_override) if bot_ready else None
        channels = self.serialize_text_channels(guild) if guild is not None else []
        board = self.compute_board_slice()

        with self._lock:
            state_copy = {
                "guildId": str(self.state.get("guildId") or ""),
                "channelId": str(self.state.get("channelId") or ""),
                "messageId": str(self.state.get("messageId") or ""),
                "threadId": str(self.state.get("threadId") or ""),
                "threadLogEnabled": bool(self.state.get("threadLogEnabled", True)),
                "profiles": list(self.state.get("profiles") or []),
                "activeProfileId": str(self.state.get("activeProfileId") or ""),
                "activeProfileName": str(self.state.get("activeProfileName") or ""),
                "activeFilters": list(self.state.get("activeFilters") or []),
                "page": int(self.state.get("page") or 0),
                "blockedUsers": [dict(u) for u in (self.state.get("blockedUsers") or [])],
            }

        selected_ch = next((c for c in channels if c["id"] == state_copy["channelId"]), None)
        target_role = None
        if guild is not None:
            target_role, _ = role_sync_manager.resolve_target_role(guild)
        role_name = (
            f"@{target_role.name}"
            if target_role is not None
            else f"@{str(bot_config.get('vc_role_name', 'Chatting') or 'Chatting').lstrip('@')}"
        )

        is_posted = bool(state_copy["channelId"] and state_copy["messageId"])
        if not bot_ready or guild is None:
            status_code = "disconnected"
        elif is_posted and selected_ch is None:
            status_code = "channel_missing"
        elif selected_ch is not None and not selected_ch["canPost"]:
            status_code = "missing_permission"
        elif is_posted:
            status_code = "live"
        elif board["profileTotal"] == 0:
            status_code = "no_cached_sounds"
        else:
            status_code = "not_posted"

        return {
            "botReady": bot_ready,
            "statusCode": status_code,
            "guildId": str(guild.id) if guild else (state_copy["guildId"] or None),
            "guildName": str(guild.name) if guild else None,
            "roleGateName": role_name,
            "channelName": selected_ch["name"] if selected_ch else None,
            "selectedChannelPermissions": selected_ch,
            "channels": channels,
            "profileLabel": board["profileLabel"],
            "cachedProfileCount": board["profileTotal"],
            "cachedTotalCount": sum(
                1 for item in self._store.manifest.values() if self._is_entry_cached_and_ready(item)
            ),
            "filteredCount": board["filteredTotal"],
            "page": board["page"],
            "totalPages": board["totalPages"],
            **state_copy,
        }


soundboard_panel_manager = SoundboardPanelManager(SOUNDBOARD_PANEL_STATE_PATH)
