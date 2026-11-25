import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import voice_recv

from .audio import audio_hub, mixer, store
from .dave_patch import get_vc_diag_snapshot
from .reminders_ui import RemindAboutModal
from .soundboard_panel import SoundboardPanelError, soundboard_panel_manager
from .telemetry import bot_telemetry
from .text_chat import (
    allow_text_chat_channel,
    clear_text_chat_channels,
    disallow_text_chat_channel,
    get_allowed_channel_ids,
    inspect_text_channel_permissions,
)
from .settings import bot_config
from .vc_control import (
    VcControlError,
    get_channel_missing_permissions,
    join_voice_channel,
    leave_voice_channel,
)
from .vc_listener import ensure_listening
from .vc_stats import vc_rx_stats


def format_vc_status_message(
    vc: Optional[voice_recv.VoiceRecvClient],
    *,
    cached_count: int,
    catalog_count: int,
    agent_connected: bool,
    transcription_muted: bool,
    active_streams: int,
    rx_snap: Dict[str, Any],
    vc_diag: Dict[str, Any],
) -> str:
    if vc:
        mode = vc_diag.get("voiceMode") or "?"
        dave_v = vc_diag.get("daveProtocolVersion") or 0
        dave_ready = vc_diag.get("daveReady")
        dave_tag = f"DAVE v{dave_v}" + (" ready" if dave_ready else (" pending" if dave_v else " off"))
        vc_status = f"Connected to **{vc.channel.name}** (`{mode}`, {dave_tag})"
    else:
        vc_status = "Disconnected (use `/join`)"

    if not agent_connected:
        stt_status = "Agent Offline"
    elif transcription_muted:
        stt_status = "Muted (use `/listen` to resume)"
    else:
        stt_status = "Active"

    router_alive = vc_diag.get("vcRouterAlive")
    router_tag = "Alive" if router_alive else ("Dead" if router_alive is False else "N/A")
    deaf_flags: List[str] = []
    if vc_diag.get("vcDeaf"):
        deaf_flags.append("Server-Deaf")
    if vc_diag.get("vcSelfDeaf"):
        deaf_flags.append("Self-Deaf")
    deaf_tag = f" • ⚠️ **{' / '.join(deaf_flags)}**" if deaf_flags else ""

    lines = [
        f"**VC:** {vc_status}",
        (
            f"**Listening:** {'Yes' if (vc and vc.is_listening()) else 'No'} "
            f"(Router: {router_tag} • Agent connected: {'Yes' if agent_connected else 'No'}{deaf_tag})"
        ),
        f"**Transcription:** {stt_status}",
        (
            f"**VC Receive:** {rx_snap['vcRxPackets']} pkts "
            f"({rx_snap['vcRxVoicePackets']} voiced, {rx_snap['vcDaveErrors']} DAVE errs)"
        ),
        (
            f"**VC Pipeline:** Raw UDP {rx_snap['vcRawUdpRxPackets']} ({rx_snap['vcRawUdpRxRtp']} RTP) • "
            f"Transport errs {rx_snap['vcTransportDecryptErrors']} • "
            f"Reader/Router errs {rx_snap['vcReaderErrors']}/{rx_snap['vcRouterErrors']} • "
            f"Drops (unmapped={rx_snap['vcUnmappedSsrcDrops']}, userNone={rx_snap['vcUserNoneDrops']}, "
            f"opus={rx_snap['vcOpusErrors']}, emptyPCM={rx_snap['vcEmptyPcmDrops']})"
        ),
    ]
    last_err = (
        rx_snap.get("vcLastReaderError")
        or rx_snap.get("vcLastTransportError")
        or rx_snap.get("vcLastDaveError")
        or rx_snap.get("vcLastRouterError")
    )
    if last_err:
        lines.append(f"**Last VC Error:** `{str(last_err)[:140]}`")
    lines.append(f"**Cached Sounds:** {cached_count} / {catalog_count} cataloged")
    lines.append(f"**Active Streams:** {active_streams}")
    return "\n".join(lines)


def _fold_character_search(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Resonance — User Guide",
        description=(
            "Your voice-channel companion for live conversation, personas, reminders, "
            "and soundboard moments. Everything below is available directly in Discord."
        ),
        color=discord.Color(0x10B981),
    )
    embed.add_field(
        name="Voice & Channel Controls",
        value=(
            "• `/join` — Summon Resonance to your current voice channel (or move it there).\n"
            "• `/leave` — Disconnect Resonance from voice chat and stop active audio.\n"
            "• `/status` — Check voice connection, listening/mute state, and cached sounds."
        ),
        inline=False,
    )
    embed.add_field(
        name="Privacy, Personas & Reminders",
        value=(
            "• `/mute` — Pause voice transcription (reminders, join greetings, and SFX stay active).\n"
            "• `/listen` — Resume voice transcription in the voice channel.\n"
            "• `/character [name]` — List characters or switch voice & persona (supports autocomplete).\n"
            "• `/gratification <target> <message>` — Silently queue a spoken greeting for someone's next VC join.\n"
            "• `/urgent <request>` — Tell someone currently in VC something right now (e.g. `tell alex I'll be in in 5 mins`).\n"
            "• **Apps → Remind About This** — Right-click any message to remind roles or members later by replying to it."
        ),
        inline=False,
    )
    embed.add_field(
        name="Voice Chat Features",
        value=(
            "• **Wake & Sleep** — Say Resonance's wake phrase to start talking, or a sleep phrase to end the turn.\n"
            "• **Reminders** — Ask in voice to set, list, or cancel reminders (spoken in VC when due, or posted if away).\n"
            "• **Voice Greetings** — Ask to leave a message for someone and Resonance will speak it when they next join VC.\n"
            "• **Soundboard & Characters** — Ask to play soundboard clips, use the channel Soundboard Panel (`@Chatting`), or switch characters mid-conversation.\n"
            "• **Answers & Context** — Ask questions with live web lookup or follow up on recent voice-channel context."
        ),
        inline=False,
    )
    embed.add_field(
        name="Text Chat & @Mention Mode",
        value=(
            "• **Natural Chat** — Tag `@Res`, reply to Resonance's message, or start with `hey res` / `hey rez` in allowed channels.\n"
            "• **Full Tool Access** — Ask it to search the web, queue a `/gratification` for someone, set reminders, switch characters, mute/unmute, or play VC soundboard clips.\n"
            "• `/chat-channel` — Allow, remove, or list channels where Resonance responds in text chat."
        ),
        inline=False,
    )
    embed.set_footer(
        text="Private to you • Use /status anytime to check live connection & mute state"
    )
    return embed


def _is_soundboard_moderator(member: Any) -> bool:
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return bool(
        getattr(perms, "administrator", False)
        or getattr(perms, "manage_guild", False)
        or getattr(perms, "moderate_members", False)
    )


def _is_chat_channel_moderator(member: Any) -> bool:
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return bool(
        getattr(perms, "administrator", False)
        or getattr(perms, "manage_guild", False)
        or getattr(perms, "manage_channels", False)
    )


def _serialize_vc_member(member: Any) -> Dict[str, Any]:
    mid = getattr(member, "id", None)
    return {
        "userId": str(mid or ""),
        "displayName": str(
            getattr(member, "display_name", None)
            or getattr(member, "global_name", None)
            or getattr(member, "name", None)
            or mid
            or ""
        ).strip(),
        "username": str(getattr(member, "name", "") or "").strip(),
        "globalName": str(getattr(member, "global_name", "") or "").strip(),
        "nickname": str(getattr(member, "nick", "") or "").strip(),
        "inSameVc": True,
    }


def build_urgent_control_payload(
    *,
    request_text: str,
    user_id: str,
    user_name: str,
    guild: Any,
    vc: Any,
) -> Dict[str, Any]:
    vc_channel = getattr(vc, "channel", None) if vc else None
    vc_members: List[Dict[str, Any]] = []
    vc_by_id: Dict[str, Dict[str, Any]] = {}
    for m in (getattr(vc_channel, "members", []) or []):
        if getattr(m, "id", None) is None or getattr(m, "bot", False):
            continue
        item = _serialize_vc_member(m)
        vc_members.append(item)
        vc_by_id[item["userId"]] = item

    mentioned_users: List[Dict[str, Any]] = []
    seen_mentions: set[str] = set()
    id_to_name: Dict[str, str] = {}

    for match in re.finditer(r"<@!?(\d{15,22})>", str(request_text or "")):
        uid = match.group(1)
        if uid in seen_mentions:
            continue
        seen_mentions.add(uid)
        vc_entry = vc_by_id.get(uid)
        if vc_entry is not None:
            id_to_name[uid] = vc_entry["displayName"]
            mentioned_users.append(dict(vc_entry))
            continue
        member = guild.get_member(int(uid)) if (guild is not None and hasattr(guild, "get_member")) else None
        if member is not None and not getattr(member, "bot", False):
            entry = _serialize_vc_member(member)
            entry["inSameVc"] = False
            id_to_name[uid] = entry["displayName"]
            mentioned_users.append(entry)

    def _replace_tag(m_obj: re.Match[str]) -> str:
        uid = m_obj.group(1)
        disp = id_to_name.get(uid)
        return f"@{disp}" if disp else m_obj.group(0)

    cleaned_request = re.sub(r"<@!?(\d{15,22})>", _replace_tag, str(request_text or ""))
    cleaned_request = re.sub(r"[ \t]+", " ", cleaned_request).strip()

    return {
        "request": cleaned_request,
        "userId": str(user_id or ""),
        "userName": str(user_name or "User").strip() or "User",
        "guildId": str(getattr(guild, "id", "") or ""),
        "vcConnected": vc is not None,
        "vcChannelName": str(getattr(vc_channel, "name", "") or "") if vc_channel else "",
        "vcMembers": vc_members,
        "mentionedUsers": mentioned_users,
    }


def register_commands(bot: Any) -> None:
    if getattr(bot, "_resonance_commands_registered", False):
        return
    bot._resonance_commands_registered = True

    @bot.tree.command(name="join", description="Summon Resonance Soundboard & Voice Agent to your voice channel")
    async def cmd_join(interaction: discord.Interaction) -> None:
        if not interaction.user or not isinstance(interaction.user, discord.Member) or not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return

        voice_state = interaction.user.voice
        if not voice_state or not voice_state.channel:
            await interaction.response.send_message(
                "You need to be in a voice channel first!", ephemeral=True
            )
            return

        target_channel = voice_state.channel
        missing = get_channel_missing_permissions(target_channel)
        if missing:
            bot_telemetry.emit(
                "VC",
                f"/join denied on #{target_channel.name}: missing {', '.join(missing)}",
                "WARN",
            )
            await interaction.response.send_message(
                f"Missing permissions in **{target_channel.name}**: {', '.join(f'**{m}**' for m in missing)}.",
                ephemeral=True,
            )
            return

        bot.cache_vc_member(interaction.user)
        vc = bot.get_connected_vc()
        if vc and vc.channel.id == target_channel.id:
            ensure_listening(vc)
            await interaction.response.send_message(
                f"Already connected to **{target_channel.name}**.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            requester = interaction.user.display_name
            await join_voice_channel(
                target_channel,
                actor=requester,
                notify_members=True,
            )
            await interaction.followup.send(
                f"Connected to **{target_channel.name}** — listening for wake word & ready for soundboard triggers!"
            )
        except VcControlError:
            await interaction.followup.send(
                f"Failed to join **{target_channel.name}**."
            )
        except Exception as exc:
            bot_telemetry.emit("VC", f"Failed to join #{target_channel.name}: {type(exc).__name__}: {exc}", "ERROR")
            await interaction.followup.send(
                f"Failed to join **{target_channel.name}** (`{type(exc).__name__}`)."
            )

    @bot.tree.command(name="leave", description="Disconnect Resonance Soundboard from voice")
    async def cmd_leave(interaction: discord.Interaction) -> None:
        requester = interaction.user.display_name if interaction.user else "operator"
        try:
            res = await leave_voice_channel(actor=requester, reason="vc_leave")
            await interaction.response.send_message(
                f"Disconnected from **{res['channelName']}**.",
                ephemeral=True,
            )
        except VcControlError as exc:
            if exc.status_code == 409:
                await interaction.response.send_message("Not currently in a voice channel.", ephemeral=True)
            else:
                await interaction.response.send_message(exc.detail, ephemeral=True)

    @bot.tree.command(name="status", description="Check Resonance Soundboard bot & cache status")
    async def cmd_status(interaction: discord.Interaction) -> None:
        vc = bot.get_connected_vc()
        cached_count = sum(1 for item in store.manifest.values() if item.get("cached"))
        msg = format_vc_status_message(
            vc,
            cached_count=cached_count,
            catalog_count=len(store.manifest),
            agent_connected=audio_hub.has_clients(),
            transcription_muted=audio_hub.agent_transcription_muted,
            active_streams=mixer.active_count(),
            rx_snap=vc_rx_stats.snapshot(),
            vc_diag=get_vc_diag_snapshot(vc),
        )
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(
        name="gratification",
        description="Silently queue a spoken greeting for someone the next time they join VC",
    )
    @app_commands.describe(
        target="Member to deliver the message to when they next join VC",
        message="What Resonance should tell them when they join",
    )
    async def cmd_gratification(
        interaction: discord.Interaction,
        target: discord.Member,
        message: str,
    ) -> None:
        if not interaction.guild or not interaction.user:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return

        if getattr(target, "bot", False):
            await interaction.response.send_message("You can't queue a gratification for a bot.", ephemeral=True)
            return

        clean_msg = (message or "").strip()
        if not clean_msg:
            await interaction.response.send_message("Enter a message to queue.", ephemeral=True)
            return
        if len(clean_msg) > 400:
            await interaction.response.send_message(
                f"Keep messages under 400 characters (yours is {len(clean_msg)}).",
                ephemeral=True,
            )
            return

        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — try again once it's connected.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        vc = bot.get_connected_vc()
        target_in_same_vc = bool(
            vc
            and vc.channel
            and (
                any(m.id == target.id for m in (getattr(vc.channel, "members", []) or []))
                or (target.voice and target.voice.channel and target.voice.channel.id == vc.channel.id)
            )
        )

        resp = await audio_hub.request_control(
            "cmd.gratification",
            {
                "targetUserId": str(target.id),
                "targetUserName": target.display_name,
                "senderUserId": str(interaction.user.id),
                "senderUserName": interaction.user.display_name,
                "message": clean_msg,
                "guildId": str(interaction.guild.id),
                "channelId": str(vc.channel.id) if (vc and vc.channel) else "default",
                "requireJoinEvent": target_in_same_vc,
            },
            timeout=4.5,
        )

        if not resp or not resp.get("ok"):
            err_msg = (resp or {}).get("error") or "Resonance Agent did not respond in time."
            await interaction.followup.send(f"Could not queue gratification: {err_msg}", ephemeral=True)
            return

        replaced = bool(resp.get("replaced"))
        expiry_h = int(resp.get("expiryHours") or 72)
        verb = "Updated your silent greeting" if replaced else "Queued silently"
        bot_telemetry.emit(
            "VC",
            f"{'Updated' if replaced else 'Queued'} silent /gratification for {target.display_name}",
            "INFO",
        )
        await interaction.followup.send(
            f"{verb} for **{target.display_name}** — Resonance will speak it the next time they join VC (expires in {expiry_h}h).",
            ephemeral=True,
        )

    @bot.tree.command(
        name="urgent",
        description="Speak a message right now to someone currently in Resonance's voice channel",
    )
    @app_commands.describe(
        request="Natural request, e.g. \"tell alex that i'll be in in 5 mins\"",
    )
    async def cmd_urgent(
        interaction: discord.Interaction,
        request: str,
    ) -> None:
        if not interaction.guild or not interaction.user:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return

        clean_req = (request or "").strip()
        if not clean_req:
            await interaction.response.send_message(
                "Enter who to tell and what to say (e.g. `tell alex that i'll be in in 5 mins`).",
                ephemeral=True,
            )
            return
        if len(clean_req) > 500:
            await interaction.response.send_message(
                f"Keep your request under 500 characters (yours is {len(clean_req)}).",
                ephemeral=True,
            )
            return

        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — try again once it's connected.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        actor = interaction.user.display_name if hasattr(interaction.user, "display_name") else str(interaction.user)
        vc = bot.get_connected_vc()
        payload = build_urgent_control_payload(
            request_text=clean_req,
            user_id=str(interaction.user.id),
            user_name=actor,
            guild=interaction.guild,
            vc=vc,
        )

        resp = await audio_hub.request_control("cmd.urgent", payload, timeout=30.0)
        if not resp:
            await interaction.followup.send(
                "Resonance Agent timed out before completing that request — try again in a moment.",
                ephemeral=True,
            )
            return

        if not resp.get("ok"):
            err = str(resp.get("error") or "Could not deliver that message right now.").strip()
            await interaction.followup.send(err[:1950], ephemeral=True)
            return

        reply_text = str(resp.get("reply") or "").strip() or "Done."
        bot_telemetry.emit(
            "CHAT",
            f"/urgent from {actor}: status={resp.get('status') or 'ok'}",
            "INFO",
        )
        await interaction.followup.send(reply_text[:1950], ephemeral=True)

    @bot.tree.command(
        name="mute",
        description="Pause voice transcription (reminders, join greetings, and soundboard stay active)",
    )
    async def cmd_mute(interaction: discord.Interaction) -> None:
        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — nothing is being transcribed.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        actor = interaction.user.display_name if interaction.user else "Discord user"
        resp = await audio_hub.request_control(
            "cmd.mute",
            {
                "userId": str(interaction.user.id) if interaction.user else "",
                "userName": actor,
            },
            timeout=4.0,
        )
        if not resp or not resp.get("ok"):
            await interaction.followup.send(
                "Resonance Agent did not respond — try again in a moment.",
                ephemeral=True,
            )
            return

        if resp.get("changed", True):
            bot_telemetry.emit("VOICE", f"Transcription muted via /mute (by {actor})", "INFO")
            await interaction.followup.send(
                "Transcription **muted** — Resonance is no longer transcribing voice chat. Reminders, join greetings, and soundboard SFX remain active. Use `/listen` to resume.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "Transcription is already **muted**. Use `/listen` to resume.",
                ephemeral=True,
            )

    @bot.tree.command(
        name="listen",
        description="Resume voice transcription in the voice channel",
    )
    async def cmd_listen(interaction: discord.Interaction) -> None:
        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — try again once it's connected.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        actor = interaction.user.display_name if interaction.user else "Discord user"
        resp = await audio_hub.request_control(
            "cmd.listen",
            {
                "userId": str(interaction.user.id) if interaction.user else "",
                "userName": actor,
            },
            timeout=4.0,
        )
        if not resp or not resp.get("ok"):
            await interaction.followup.send(
                "Resonance Agent did not respond — try again in a moment.",
                ephemeral=True,
            )
            return

        if resp.get("changed", True):
            bot_telemetry.emit("VOICE", f"Transcription resumed via /listen (by {actor})", "INFO")
            await interaction.followup.send(
                "Transcription **resumed** — Resonance is listening for wake phrases again.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "Resonance is already **listening**.",
                ephemeral=True,
            )

    @bot.tree.command(
        name="character",
        description="List available character profiles or switch Resonance to another character",
    )
    @app_commands.describe(
        name="Character profile to switch to (leave blank to see all available characters)",
    )
    async def cmd_character(
        interaction: discord.Interaction,
        name: Optional[str] = None,
    ) -> None:
        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — try again once it's connected.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        actor = interaction.user.display_name if interaction.user else "Discord user"
        query = (name or "").strip()

        if not query:
            resp = await audio_hub.request_control("cmd.list_characters", {}, timeout=4.0)
            if not resp or not resp.get("ok"):
                await interaction.followup.send(
                    "Resonance Agent did not respond — try again in a moment.",
                    ephemeral=True,
                )
                return

            chars = resp.get("characters") or []
            rem = int(resp.get("cooldownRemainingSec") or 0)
            cd_sec = int(resp.get("cooldownSec") or 0)
            lines: List[str] = ["**Available Character Profiles:**"]
            for c in chars:
                marker = "★ " if c.get("active") else "• "
                c_name = str(c.get("name") or c.get("id") or "Unnamed")
                c_nick = str(c.get("discordNickname") or "").strip()
                nick_tag = f" *(nick: {c_nick})*" if c_nick and c_nick.lower() != c_name.lower() else ""
                active_tag = " — **Active**" if c.get("active") else ""
                lines.append(f"{marker}**{c_name}**{nick_tag}{active_tag}")

            if rem > 0:
                lines.append(f"\n⏳ Switch cooldown active: **{rem}s** remaining (to prevent spam).")
            elif cd_sec > 0:
                lines.append(f"\nUse `/character name:<profile>` to switch (a **{cd_sec}s** switch cooldown applies).")
            else:
                lines.append("\nUse `/character name:<profile>` to switch.")

            await interaction.followup.send("\n".join(lines)[:1950], ephemeral=True)
            return

        resp = await audio_hub.request_control(
            "cmd.switch_character",
            {
                "character": query,
                "userId": str(interaction.user.id) if interaction.user else "",
                "userName": actor,
            },
            timeout=12.0,
        )
        if not resp:
            await interaction.followup.send(
                "Resonance Agent did not respond in time — try again in a moment.",
                ephemeral=True,
            )
            return

        if not resp.get("ok"):
            code = resp.get("code") or ""
            if code == "cooldown":
                rem = int(resp.get("cooldownRemainingSec") or 0)
                await interaction.followup.send(
                    f"⏳ Character switching is on cooldown for **{rem}s** to prevent spam — please wait before switching again.",
                    ephemeral=True,
                )
                return
            if code == "in_progress":
                await interaction.followup.send(
                    "⏳ A character sign-off handoff is already in progress — try again in a few seconds.",
                    ephemeral=True,
                )
                return
            if code == "ambiguous":
                matches = [str(m.get("name") or m.get("id") or "") for m in (resp.get("matches") or []) if m]
                await interaction.followup.send(
                    f"Multiple characters matched **{query}**: {', '.join(f'**{m}**' for m in matches)}. Pick one from autocomplete.",
                    ephemeral=True,
                )
                return
            if code == "not_found":
                avail = [str(c.get("name") or c.get("id") or "") for c in (resp.get("characters") or []) if c]
                avail_text = f"\nAvailable: {', '.join(avail)}" if avail else ""
                await interaction.followup.send(
                    f"No character profile matched **{query}**.{avail_text}",
                    ephemeral=True,
                )
                return

            await interaction.followup.send(
                f"Could not switch character: {resp.get('error') or 'Unknown error.'}",
                ephemeral=True,
            )
            return

        prof_name = str(resp.get("profileName") or query)
        prof_nick = str(resp.get("discordNickname") or "").strip()
        cd_sec = int(resp.get("cooldownSec") or 0)

        if resp.get("alreadyActive"):
            rem = int(resp.get("cooldownRemainingSec") or 0)
            rem_note = f" (Switch cooldown: {rem}s remaining.)" if rem > 0 else ""
            await interaction.followup.send(
                f"Resonance is already active as **{prof_name}**.{rem_note}",
                ephemeral=True,
            )
            return

        nick_clause = f" *(nickname: {prof_nick})*" if prof_nick and prof_nick.lower() != prof_name.lower() else ""
        parts = [f"🎭 Switched active character to **{prof_name}**{nick_clause}."]
        if cd_sec > 0:
            parts.append(f"⏳ A **{cd_sec}s switch cooldown** is now active to prevent spam.")

        discord_sync = resp.get("discordSync") if isinstance(resp.get("discordSync"), dict) else {}
        warnings = [str(w).strip() for w in (discord_sync.get("warnings") or []) if str(w).strip()]
        if warnings:
            parts.append(
                f"⚠️ Note: {'; '.join(warnings)} (voice, persona, and transcript webhook switched right away)."
            )

        bot_telemetry.emit("VOICE", f"Character switched via /character -> '{prof_name}' (by {actor})", "INFO")
        await interaction.followup.send("\n".join(parts)[:1950], ephemeral=True)

    @cmd_character.autocomplete("name")
    async def cmd_character_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> List[app_commands.Choice[str]]:
        chars, active_id = audio_hub.get_cached_characters()
        if not chars and audio_hub.has_clients():
            resp = await audio_hub.request_control("cmd.list_characters", {}, timeout=1.5)
            if resp and resp.get("ok") and isinstance(resp.get("characters"), list):
                chars = resp["characters"]
                active_id = str(resp.get("activeCharacterId") or "")

        needle = _fold_character_search(current)
        choices: List[Tuple[int, app_commands.Choice[str]]] = []
        for c in chars:
            cid = str(c.get("id") or "")
            cname = str(c.get("name") or cid)
            cnick = str(c.get("discordNickname") or "").strip()
            if not cid:
                continue
            haystack = _fold_character_search(f"{cname} {cnick} {cid}")
            if needle and needle not in haystack:
                continue

            is_active = (cid == active_id) or bool(c.get("active"))
            nick_part = f" ({cnick})" if cnick and cnick.lower() != cname.lower() else ""
            label = f"★ {cname}{nick_part} — Active" if is_active else f"{cname}{nick_part}"
            sort_rank = 0 if is_active else (1 if needle and _fold_character_search(cname).startswith(needle) else 2)
            choices.append((sort_rank, app_commands.Choice(name=label[:100], value=cid[:100])))

        choices.sort(key=lambda item: (item[0], item[1].name.lower()))
        return [choice for _, choice in choices[:25]]

    @bot.tree.command(
        name="help",
        description="Show a private guide to Resonance's commands and voice features",
    )
    async def cmd_help(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_help_embed(), ephemeral=True)

    @bot.tree.context_menu(name="Remind About This")
    async def ctx_remind_about_this(
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        if not interaction.guild or not interaction.user:
            await interaction.response.send_message(
                "Run this inside a server channel.",
                ephemeral=True,
            )
            return

        if not audio_hub.has_clients():
            await interaction.response.send_message(
                "Resonance Agent is currently offline — try again once it's connected.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(RemindAboutModal(message))

    @bot.tree.command(
        name="soundboard-block",
        description="Block a member from using the Discord Soundboard channel panel (Moderator only)",
    )
    @app_commands.describe(
        member="Server member to block from using the Discord Soundboard",
        reason="Optional reason recorded for moderators",
    )
    async def cmd_soundboard_block(
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Optional[str] = None,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        if not _is_soundboard_moderator(interaction.user):
            await interaction.response.send_message(
                "🔒 Only moderators (`Manage Server` or `Moderate Members`) can block Soundboard access.",
                ephemeral=True,
            )
            return
        if getattr(member, "bot", False):
            await interaction.response.send_message("Bots cannot trigger the Soundboard panel.", ephemeral=True)
            return

        try:
            entry = soundboard_panel_manager.block_user(
                user_id=str(member.id),
                display_name=member.display_name,
                reason=reason or "",
                blocked_by=interaction.user.display_name,
            )
            reason_note = f" (Reason: {entry['reason']})" if entry.get("reason") else ""
            await interaction.response.send_message(
                f"⛔ Blocked **{entry['displayName']}** (`{entry['userId']}`) from using the Discord Soundboard{reason_note}.",
                ephemeral=True,
            )
        except SoundboardPanelError as exc:
            await interaction.response.send_message(exc.detail, ephemeral=True)

    @bot.tree.command(
        name="soundboard-unblock",
        description="Restore a member's access to the Discord Soundboard channel panel (Moderator only)",
    )
    @app_commands.describe(
        member="Server member to unblock from the Discord Soundboard",
    )
    async def cmd_soundboard_unblock(
        interaction: discord.Interaction,
        member: discord.Member,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        if not _is_soundboard_moderator(interaction.user):
            await interaction.response.send_message(
                "🔒 Only moderators (`Manage Server` or `Moderate Members`) can unblock Soundboard access.",
                ephemeral=True,
            )
            return

        removed = soundboard_panel_manager.unblock_user(str(member.id))
        if removed:
            await interaction.response.send_message(
                f"✅ Restored Discord Soundboard access for **{member.display_name}** (`{member.id}`).",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"**{member.display_name}** is not currently blocked from the Discord Soundboard.",
                ephemeral=True,
            )

    @bot.tree.command(
        name="chat-channel",
        description="Manage text channels where @Res / 'hey res' chat is enabled (Moderator only)",
    )
    @app_commands.describe(
        action="Action to perform on the text-chat channel allowlist",
        channel="Target text channel (defaults to the current channel)",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Allow Channel", value="allow"),
            app_commands.Choice(name="Disallow Channel", value="disallow"),
            app_commands.Choice(name="List Allowed Channels", value="list"),
            app_commands.Choice(name="Clear Allowlist", value="clear"),
        ]
    )
    async def cmd_chat_channel(
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        channel: Optional[discord.TextChannel] = None,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        if not _is_chat_channel_moderator(interaction.user):
            await interaction.response.send_message(
                "🔒 Only moderators (`Manage Channels` or `Manage Server`) can configure Resonance text-chat channels.",
                ephemeral=True,
            )
            return

        act = action.value
        actor = interaction.user.display_name
        enabled_globally = bool(bot_config.get("text_chat_enabled", True))
        disabled_note = "" if enabled_globally else "\n⚠️ **Note:** Text Chat is currently toggled OFF in the Bot Gateway UI."

        if act == "list":
            allowed = get_allowed_channel_ids()
            if not allowed:
                await interaction.response.send_message(
                    f"No text channels are currently allowlisted for `@Res` / `hey res` chat. Use `/chat-channel action:Allow Channel` to add one.{disabled_note}",
                    ephemeral=True,
                )
                return
            lines = [f"• <#{cid}> (`{cid}`)" for cid in allowed]
            await interaction.response.send_message(
                "**Allowed Resonance Text-Chat Channels:**\n" + "\n".join(lines) + disabled_note,
                ephemeral=True,
            )
            return

        if act == "clear":
            cleared = clear_text_chat_channels(actor=actor)
            await interaction.response.send_message(
                f"🧹 Cleared **{cleared}** allowlisted text-chat channel(s)." if cleared else "Text-chat allowlist was already empty.",
                ephemeral=True,
            )
            return

        target_ch = channel
        if target_ch is None:
            cur_ch = interaction.channel
            parent = getattr(cur_ch, "parent", None) if cur_ch is not None else None
            target_ch = parent if parent is not None else cur_ch

        if target_ch is None or getattr(target_ch, "id", None) is None:
            await interaction.response.send_message("Select a valid text channel.", ephemeral=True)
            return

        cid = str(target_ch.id)
        cname = str(getattr(target_ch, "name", cid) or cid)

        if act == "allow":
            changed, _updated = allow_text_chat_channel(cid, actor=actor, channel_name=cname)
            _can_send, _can_history, missing = inspect_text_channel_permissions(target_ch)
            perm_warn = (
                f"\n⚠️ Missing permissions in <#{cid}>: {', '.join(f'**{m}**' for m in missing)}."
                if missing
                else ""
            )
            if changed:
                await interaction.response.send_message(
                    f"✅ Enabled Resonance text chat (`@Res`, replies, `hey res` / `hey rez`) in <#{cid}>.{perm_warn}{disabled_note}",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    f"<#{cid}> is already allowlisted for Resonance text chat.{perm_warn}{disabled_note}",
                    ephemeral=True,
                )
            return

        if act == "disallow":
            changed, _updated = disallow_text_chat_channel(cid, actor=actor, channel_name=cname)
            if changed:
                await interaction.response.send_message(
                    f"🚫 Removed <#{cid}> from the Resonance text-chat allowlist.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    f"<#{cid}> was not in the Resonance text-chat allowlist.",
                    ephemeral=True,
                )

