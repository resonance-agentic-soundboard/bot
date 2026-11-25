import re
from typing import Any, Dict, List, Optional, Tuple

try:
    import discord
except Exception:  # pragma: no cover - optional in minimal test environments
    discord = None  # type: ignore[assignment]

from .settings import bot_config, format_reminder_due_at
from .telemetry import bot_telemetry


def extract_message_excerpt(message: Any, max_len: int = 220) -> str:
    raw = str(getattr(message, "content", "") or "")
    collapsed = re.sub(r"\s+", " ", raw).strip()
    if collapsed:
        return collapsed if len(collapsed) <= max_len else (collapsed[: max_len - 3].rstrip() + "...")

    attachments = getattr(message, "attachments", None) or []
    if attachments:
        first_name = str(getattr(attachments[0], "filename", "") or "attachment")
        label = f"[Attachment: {first_name}]"
        return label[:max_len]

    embeds = getattr(message, "embeds", None) or []
    if embeds:
        title = str(getattr(embeds[0], "title", "") or getattr(embeds[0], "description", "") or "Embed")
        title_clean = re.sub(r"\s+", " ", title).strip()
        label = f"[Embed: {title_clean}]"
        return label if len(label) <= max_len else (label[: max_len - 3].rstrip() + "...")

    stickers = getattr(message, "stickers", None) or []
    if stickers:
        s_name = str(getattr(stickers[0], "name", "") or "sticker")
        return f"[Sticker: {s_name}]"[:max_len]

    return "Discord message"


def build_mention_summary(
    mention_targets: Optional[Dict[str, Any]],
    fallback_user_id: str,
    fallback_user_name: str,
    delivery_mode: str = "channel_reply",
) -> Tuple[str, Dict[str, Any]]:
    targets = mention_targets if isinstance(mention_targets, dict) else {}
    uid_clean = str(fallback_user_id or "").strip()

    if delivery_mode == "dm_private":
        ping = f"<@{uid_clean}>" if uid_clean.isdigit() else f"**{fallback_user_name or 'User'}**"
        allowed = {
            "users": [uid_clean] if uid_clean.isdigit() else [],
            "roles": [],
            "everyone": False,
        }
        return ping, allowed

    role_ids: List[str] = []
    for rid in targets.get("roleIds") or []:
        s = str(rid).strip()
        if s.isdigit() and s not in role_ids:
            role_ids.append(s)

    user_ids: List[str] = []
    for uid in targets.get("userIds") or []:
        s = str(uid).strip()
        if s.isdigit() and s not in user_ids:
            user_ids.append(s)

    mention_here = bool(targets.get("mentionHere", False))

    parts: List[str] = []
    for rid in role_ids:
        parts.append(f"<@&{rid}>")
    for uid in user_ids:
        parts.append(f"<@{uid}>")
    if mention_here:
        parts.append("@here")

    if not parts:
        if uid_clean.isdigit():
            parts.append(f"<@{uid_clean}>")
            user_ids.append(uid_clean)
        else:
            parts.append(f"**{fallback_user_name or 'User'}**")

    allowed = {
        "users": user_ids,
        "roles": role_ids,
        "everyone": mention_here,
    }
    return " ".join(parts), allowed


def build_confirmation_reply_text(
    *,
    reminder_id: Any,
    due_at_utc: float,
    task: str,
    invoker_id: str,
    invoker_name: str,
    mention_targets: Optional[Dict[str, Any]],
) -> str:
    due_epoch = int(due_at_utc)
    ping_preview, _ = build_mention_summary(
        mention_targets,
        fallback_user_id=invoker_id,
        fallback_user_name=invoker_name,
        delivery_mode="channel_reply",
    )
    invoker_tag = f"<@{invoker_id}>" if str(invoker_id).isdigit() else f"**{invoker_name}**"
    lines = [
        f"⏰ **Reminder #{reminder_id} scheduled** for <t:{due_epoch}:F> (<t:{due_epoch}:R>)",
        f"• **About:** {task}",
        f"• **Will notify:** {ping_preview} *(requested by {invoker_tag})*",
    ]
    return "\n".join(lines)[:1950]


def build_due_reply_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    item_id = data.get("id")
    task = str(data.get("task") or "Reminder").strip()
    user_id = str(data.get("userId") or "").strip()
    user_name = str(data.get("userName") or "User").strip()
    delivery_mode = str(data.get("deliveryMode") or "channel_reply").strip()
    vc_spoken_live = bool(data.get("vcSpokenLive", False))
    due_display = format_reminder_due_at(data.get("dueAt"), data.get("dueAtUtc"))
    mention_targets = data.get("mentionTargets") if isinstance(data.get("mentionTargets"), dict) else {}
    msg_author = str(data.get("messageAuthorName") or "").strip()
    msg_excerpt = str(data.get("messageExcerpt") or "").strip()
    msg_url = str(data.get("messageUrl") or "").strip()

    ping_text, allowed_spec = build_mention_summary(
        mention_targets,
        fallback_user_id=user_id,
        fallback_user_name=user_name,
        delivery_mode=delivery_mode,
    )
    requester_tag = f"<@{user_id}>" if user_id.isdigit() else f"**{user_name}**"

    if delivery_mode == "dm_private":
        footer_note = "Private DM reminder (Remind Me Only)"
    elif vc_spoken_live:
        footer_note = "Replied here & spoken aloud in voice channel"
    else:
        footer_note = "Channel message reminder"

    embed_fields: List[Dict[str, Any]] = [
        {"name": "Notifying", "value": ping_text, "inline": True},
        {"name": "Requested By", "value": requester_tag, "inline": True},
        {"name": "Scheduled For", "value": due_display, "inline": True},
    ]
    if msg_excerpt:
        quote_val = f'> "{msg_excerpt}"'
        if msg_author:
            quote_val += f"\n— **{msg_author}**"
        if msg_url:
            quote_val += f" ([Jump to message]({msg_url}))"
        embed_fields.append({"name": "Original Message", "value": quote_val[:1024], "inline": False})
    elif msg_url:
        embed_fields.append({"name": "Original Message", "value": f"[Jump to message]({msg_url})", "inline": False})

    embed_dict: Dict[str, Any] = {
        "title": f"⏰ Reminder #{item_id}",
        "description": f"**{task}**",
        "color": 0x10B981,
        "fields": embed_fields,
        "footer": {"text": f"Resonance Reminder System • {footer_note}"},
    }

    content = f"⏰ {ping_text} — **{task}**"
    if delivery_mode == "dm_private" and msg_url:
        content += f"\n{msg_url}"

    return {
        "content": content[:1950],
        "embed": embed_dict,
        "allowed_mentions": allowed_spec,
    }


if discord is not None and hasattr(discord, "ui"):

    class RemindTargetPickerView(discord.ui.View):
        def __init__(
            self,
            *,
            invoker_id: str,
            invoker_name: str,
            guild_id: str,
            channel_id: str,
            message_id: str,
            message_url: str,
            message_author_id: str,
            message_author_name: str,
            message_author_is_bot: bool,
            message_excerpt: str,
            task_note: str,
            due_at_utc: float,
            formatted_local: str,
            timezone_name: str,
        ) -> None:
            super().__init__(timeout=300)
            self.invoker_id = invoker_id
            self.invoker_name = invoker_name
            self.guild_id = guild_id
            self.channel_id = channel_id
            self.message_id = message_id
            self.message_url = message_url
            self.message_author_id = message_author_id
            self.message_author_name = message_author_name
            self.message_author_is_bot = message_author_is_bot
            self.message_excerpt = message_excerpt
            self.task_note = task_note
            self.due_at_utc = due_at_utc
            self.formatted_local = formatted_local
            self.timezone_name = timezone_name

            self.delivery_mode: str = "channel_reply"
            self.selected_user_ids: List[str] = []
            self.selected_role_ids: List[str] = []
            self.selected_labels: List[str] = []
            self.include_author: bool = False
            self.mention_here: bool = False
            self._finalized: bool = False

            self._sync_component_states()

        def _can_include_author(self) -> bool:
            return (
                bool(self.message_author_id)
                and self.message_author_id.isdigit()
                and not self.message_author_is_bot
                and self.message_author_id != self.invoker_id
            )

        def _effective_mention_targets(self) -> Dict[str, Any]:
            if self.delivery_mode == "dm_private":
                return {
                    "userIds": [self.invoker_id] if self.invoker_id.isdigit() else [],
                    "roleIds": [],
                    "mentionHere": False,
                    "labels": [self.invoker_name],
                }

            user_ids = list(self.selected_user_ids)
            role_ids = list(self.selected_role_ids)
            labels = list(self.selected_labels)

            if self.include_author and self._can_include_author():
                if self.message_author_id not in user_ids:
                    user_ids.append(self.message_author_id)
                    if self.message_author_name and self.message_author_name not in labels:
                        labels.append(self.message_author_name)

            if not user_ids and not role_ids and not self.mention_here:
                if self.invoker_id.isdigit():
                    user_ids.append(self.invoker_id)
                if self.invoker_name and self.invoker_name not in labels:
                    labels.append(self.invoker_name)

            return {
                "userIds": user_ids,
                "roleIds": role_ids,
                "mentionHere": self.mention_here,
                "labels": labels,
            }

        def build_preview_embed(self) -> discord.Embed:
            due_epoch = int(self.due_at_utc)
            targets = self._effective_mention_targets()
            ping_preview, _ = build_mention_summary(
                targets,
                fallback_user_id=self.invoker_id,
                fallback_user_name=self.invoker_name,
                delivery_mode=self.delivery_mode,
            )
            ephemeral_cfg = bool(bot_config.get("reminder_confirm_ephemeral", False))

            if self.delivery_mode == "dm_private":
                delivery_desc = "Private DM to you (no public channel reply or VC readout)"
            else:
                confirm_style = "ephemeral confirmation" if ephemeral_cfg else "public confirmation reply"
                delivery_desc = f"Public reply to original message + VC readout if active ({confirm_style})"

            embed = discord.Embed(
                title="⏰ Schedule Message Reminder",
                description=f"**Topic / Note:** {self.task_note}",
                color=discord.Color(0x10B981) if self.delivery_mode == "channel_reply" else discord.Color(0x38BDF8),
            )
            embed.add_field(
                name="When",
                value=f"<t:{due_epoch}:F> (<t:{due_epoch}:R>)",
                inline=False,
            )
            embed.add_field(
                name="Recipients",
                value=ping_preview,
                inline=False,
            )
            embed.add_field(
                name="Delivery Mode",
                value=delivery_desc,
                inline=False,
            )
            if self.message_excerpt:
                embed.add_field(
                    name=f"Target Message (by {self.message_author_name or 'User'})",
                    value=f'> "{self.message_excerpt[:240]}"',
                    inline=False,
                )
            embed.set_footer(text="Select roles or members below, then click Confirm & Schedule.")
            return embed

        def _sync_component_states(self) -> None:
            is_private = self.delivery_mode == "dm_private"
            self.mention_select.disabled = is_private or self._finalized
            self.btn_mode.disabled = self._finalized
            self.btn_author.disabled = is_private or self._finalized or (not self._can_include_author())
            self.btn_here.disabled = is_private or self._finalized
            self.btn_confirm.disabled = self._finalized
            self.btn_cancel.disabled = self._finalized

            if is_private:
                self.btn_mode.label = "Mode: Remind Me Only"
                self.btn_mode.style = discord.ButtonStyle.secondary
            else:
                self.btn_mode.label = "Mode: Broadcast Public"
                self.btn_mode.style = discord.ButtonStyle.primary

            self.btn_author.style = (
                discord.ButtonStyle.success if self.include_author and not is_private else discord.ButtonStyle.secondary
            )
            self.btn_here.style = (
                discord.ButtonStyle.success if self.mention_here and not is_private else discord.ButtonStyle.secondary
            )

        @discord.ui.select(
            cls=discord.ui.MentionableSelect,
            placeholder="Tag roles or members to notify (optional — defaults to you)",
            min_values=0,
            max_values=10,
            row=0,
        )
        async def mention_select(
            self,
            interaction: discord.Interaction,
            select: discord.ui.MentionableSelect,
        ) -> None:
            u_ids: List[str] = []
            r_ids: List[str] = []
            labels: List[str] = []
            for val in select.values:
                if isinstance(val, discord.Role):
                    rid = str(val.id)
                    if rid not in r_ids:
                        r_ids.append(rid)
                    rname = f"@{val.name}" if val.name else f"Role {rid}"
                    if rname not in labels:
                        labels.append(rname)
                else:
                    uid = str(getattr(val, "id", "") or "")
                    if uid and uid.isdigit() and not getattr(val, "bot", False):
                        if uid not in u_ids:
                            u_ids.append(uid)
                        uname = str(getattr(val, "display_name", None) or getattr(val, "name", None) or uid)
                        if uname not in labels:
                            labels.append(uname)

            self.selected_user_ids = u_ids
            self.selected_role_ids = r_ids
            self.selected_labels = labels
            self._sync_component_states()
            await interaction.response.edit_message(embed=self.build_preview_embed(), view=self)

        @discord.ui.button(label="Mode: Broadcast Public", style=discord.ButtonStyle.primary, row=1)
        async def btn_mode(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            self.delivery_mode = "dm_private" if self.delivery_mode == "channel_reply" else "channel_reply"
            self._sync_component_states()
            await interaction.response.edit_message(embed=self.build_preview_embed(), view=self)

        @discord.ui.button(label="Include Author", style=discord.ButtonStyle.secondary, row=1)
        async def btn_author(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            self.include_author = not self.include_author
            self._sync_component_states()
            await interaction.response.edit_message(embed=self.build_preview_embed(), view=self)

        @discord.ui.button(label="Ping @here", style=discord.ButtonStyle.secondary, row=1)
        async def btn_here(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            self.mention_here = not self.mention_here
            self._sync_component_states()
            await interaction.response.edit_message(embed=self.build_preview_embed(), view=self)

        @discord.ui.button(label="Confirm & Schedule", style=discord.ButtonStyle.success, row=2)
        async def btn_confirm(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            from .audio import audio_hub

            if not audio_hub.has_clients():
                await interaction.response.edit_message(
                    content="Resonance Agent went offline — please try again once it's connected.",
                    embed=None,
                    view=None,
                )
                return

            await interaction.response.defer()
            targets = self._effective_mention_targets()
            resp = await audio_hub.request_control(
                "cmd.create_message_reminder",
                {
                    "userId": self.invoker_id,
                    "userName": self.invoker_name,
                    "guildId": self.guild_id,
                    "sourceChannelId": self.channel_id,
                    "sourceMessageId": self.message_id,
                    "messageUrl": self.message_url,
                    "messageAuthorId": self.message_author_id,
                    "messageAuthorName": self.message_author_name,
                    "messageExcerpt": self.message_excerpt,
                    "task": self.task_note,
                    "dueAtUtc": self.due_at_utc,
                    "deliveryMode": self.delivery_mode,
                    "mentionTargets": targets,
                },
                timeout=6.0,
            )

            if not resp or not resp.get("ok"):
                err = (resp or {}).get("error") or "Resonance Agent did not respond in time."
                await interaction.edit_original_response(
                    content=f"Could not schedule reminder: {err}",
                    embed=None,
                    view=None,
                )
                return

            self._finalized = True
            self.stop()
            reminder = resp.get("reminder") if isinstance(resp.get("reminder"), dict) else {}
            rid = reminder.get("id", "?")
            due_epoch = int(self.due_at_utc)
            ephemeral_cfg = bool(bot_config.get("reminder_confirm_ephemeral", False))
            should_post_public = (self.delivery_mode == "channel_reply") and (not ephemeral_cfg)

            public_note = ""
            if should_post_public:
                confirm_text = build_confirmation_reply_text(
                    reminder_id=rid,
                    due_at_utc=self.due_at_utc,
                    task=self.task_note,
                    invoker_id=self.invoker_id,
                    invoker_name=self.invoker_name,
                    mention_targets=targets,
                )
                channel = interaction.channel
                if channel is not None and hasattr(channel, "send"):
                    ref = discord.MessageReference(
                        message_id=int(self.message_id),
                        channel_id=int(self.channel_id),
                        fail_if_not_exists=False,
                    )
                    try:
                        await channel.send(
                            content=confirm_text,
                            reference=ref,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        public_note = "Public confirmation posted in the channel."
                    except discord.HTTPException:
                        try:
                            await channel.send(
                                content=f"{confirm_text}\n{self.message_url}",
                                allowed_mentions=discord.AllowedMentions.none(),
                            )
                            public_note = "Public confirmation posted in the channel."
                        except Exception as exc:
                            bot_telemetry.emit(
                                "WEBHOOK",
                                f"Public confirmation reply failed for reminder #{rid}: {exc}",
                                "WARN",
                            )
                            public_note = "Scheduled, though I lacked permission to post the public channel confirmation."

            ping_preview, _ = build_mention_summary(
                targets,
                fallback_user_id=self.invoker_id,
                fallback_user_name=self.invoker_name,
                delivery_mode=self.delivery_mode,
            )
            bot_telemetry.emit(
                "DISCORD",
                f"Scheduled {self.delivery_mode} reminder #{rid} by {self.invoker_name} for <t:{due_epoch}:f>",
                "INFO",
            )

            done_embed = discord.Embed(
                title=f"✅ Reminder #{rid} Scheduled",
                description=f"**{self.task_note}**",
                color=discord.Color(0x10B981),
            )
            done_embed.add_field(name="When", value=f"<t:{due_epoch}:F> (<t:{due_epoch}:R>)", inline=False)
            done_embed.add_field(name="Recipients", value=ping_preview, inline=False)
            if self.delivery_mode == "dm_private":
                done_embed.set_footer(text="Remind Me Only — kept private; I'll DM you when it triggers.")
            elif public_note:
                done_embed.set_footer(text=public_note)
            else:
                done_embed.set_footer(text="Confirmation kept private (ephemeral). I'll reply to the message when due.")

            await interaction.edit_original_response(content=None, embed=done_embed, view=None)

        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=2)
        async def btn_cancel(
            self,
            interaction: discord.Interaction,
            button: discord.ui.Button,
        ) -> None:
            self._finalized = True
            self.stop()
            await interaction.response.edit_message(
                content="Reminder setup cancelled.",
                embed=None,
                view=None,
            )

        async def on_timeout(self) -> None:
            self._finalized = True
            self._sync_component_states()

    class RemindAboutModal(discord.ui.Modal, title="Remind About This Message"):
        when_input = discord.ui.TextInput(
            label="When should Resonance remind?",
            placeholder="e.g. in 2 days, tomorrow at 7pm, Friday 8pm, 36h",
            required=True,
            max_length=120,
        )
        note_input = discord.ui.TextInput(
            label="Reminder note (optional)",
            style=discord.TextStyle.paragraph,
            placeholder="Optional — e.g. 'Let's check if everyone is free to play this'",
            required=False,
            max_length=400,
        )

        def __init__(self, target_message: discord.Message) -> None:
            super().__init__()
            self.target_message = target_message

        async def on_submit(self, interaction: discord.Interaction) -> None:
            from .audio import audio_hub

            if not audio_hub.has_clients():
                await interaction.response.send_message(
                    "Resonance Agent is currently offline — try again once it's connected.",
                    ephemeral=True,
                )
                return

            when_text = str(self.when_input.value or "").strip()
            note_text = str(self.note_input.value or "").strip()
            await interaction.response.defer(ephemeral=True)

            resp = await audio_hub.request_control(
                "cmd.parse_reminder_time",
                {"whenText": when_text},
                timeout=12.0,
            )
            if not resp or not resp.get("ok"):
                err = (resp or {}).get("error") or "Resonance Agent did not respond in time."
                await interaction.followup.send(err, ephemeral=True)
                return

            due_at_utc = float(resp["dueAtUtc"])
            formatted_local = str(resp.get("formattedLocal") or "")
            tz_name = str(resp.get("timezone") or "")

            msg = self.target_message
            excerpt = extract_message_excerpt(msg)
            task_note = note_text or excerpt
            author = getattr(msg, "author", None)
            author_id = str(getattr(author, "id", "") or "")
            author_name = str(
                getattr(author, "display_name", None)
                or getattr(author, "global_name", None)
                or getattr(author, "name", None)
                or "User"
            )
            author_is_bot = bool(getattr(author, "bot", False))

            view = RemindTargetPickerView(
                invoker_id=str(interaction.user.id) if interaction.user else "",
                invoker_name=interaction.user.display_name if interaction.user else "User",
                guild_id=str(interaction.guild.id) if interaction.guild else "",
                channel_id=str(msg.channel.id),
                message_id=str(msg.id),
                message_url=str(getattr(msg, "jump_url", "") or ""),
                message_author_id=author_id,
                message_author_name=author_name,
                message_author_is_bot=author_is_bot,
                message_excerpt=excerpt,
                task_note=task_note,
                due_at_utc=due_at_utc,
                formatted_local=formatted_local,
                timezone_name=tz_name,
            )
            await interaction.followup.send(embed=view.build_preview_embed(), view=view, ephemeral=True)
