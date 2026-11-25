import { getApiBase, showToast } from "./state.js";

export function applyConfigToDom(cfg) {
  if (!cfg || typeof cfg !== "object") return;
  const trStatus = document.getElementById("transcriptWebhookStatus");
  if (trStatus) {
    if (cfg.discord_webhook_url_set) {
      trStatus.textContent = `(Saved: ${cfg.discord_webhook_url_masked})`;
      trStatus.style.color = "var(--brand)";
    } else {
      trStatus.textContent = "(Not Set)";
      trStatus.style.color = "var(--text-dim)";
    }
  }

  const remStatus = document.getElementById("reminderWebhookStatus");
  if (remStatus) {
    if (cfg.reminder_webhook_url_set) {
      remStatus.textContent = `(Saved: ${cfg.reminder_webhook_url_masked})`;
      remStatus.style.color = "var(--brand)";
    } else {
      remStatus.textContent = "(Not Set)";
      remStatus.style.color = "var(--text-dim)";
    }
  }

  const chkMention = document.getElementById("chkReminderMentionUser");
  if (chkMention) {
    chkMention.checked = cfg.reminder_mention_user !== false;
  }

  const chkRemEph = document.getElementById("chkReminderConfirmEphemeral");
  if (chkRemEph) {
    chkRemEph.checked = Boolean(cfg.reminder_confirm_ephemeral);
  }

  if (typeof cfg.default_sfx_volume === "number") {
    const el = document.getElementById("sliderSfxVol");
    const lbl = document.getElementById("labelSfxVol");
    if (el) el.value = cfg.default_sfx_volume;
    if (lbl) lbl.textContent = `${Math.round(cfg.default_sfx_volume * 100)}%`;
  }
  if (typeof cfg.default_tts_volume === "number") {
    const el = document.getElementById("sliderTtsVol");
    const lbl = document.getElementById("labelTtsVol");
    if (el) el.value = cfg.default_tts_volume;
    if (lbl) lbl.textContent = `${Math.round(cfg.default_tts_volume * 100)}%`;
  }
  if (typeof cfg.browser_stream_volume === "number") {
    const sVolEl = document.getElementById("sliderBrowserStreamVol");
    const sLblEl = document.getElementById("labelBrowserStreamVol");
    if (sVolEl) sVolEl.value = cfg.browser_stream_volume;
    if (sLblEl) sLblEl.textContent = `${Math.round(cfg.browser_stream_volume * 100)}%`;
  }

  const gidInput = document.getElementById("inputDiscordGuildId");
  if (gidInput && document.activeElement !== gidInput) {
    gidInput.value = cfg.discord_guild_id || "";
    if (cfg.auto_detected_guild_id && !cfg.discord_guild_id) {
      gidInput.placeholder = `Auto-detected: ${cfg.auto_detected_guild_id}`;
    } else if (cfg.env_guild_id && !cfg.discord_guild_id) {
      gidInput.placeholder = `.env: ${cfg.env_guild_id}`;
    } else {
      gidInput.placeholder = "Auto-detect on join (or paste Server ID)";
    }
  }

  const inviteInput = document.getElementById("inputBotInviteUrl");
  if (inviteInput && document.activeElement !== inviteInput) {
    inviteInput.value = cfg.discord_bot_invite_url || "";
    if (cfg.env_invite_url && !cfg.discord_bot_invite_url) {
      inviteInput.placeholder = `Using .env Install Link (${cfg.env_invite_url})`;
    } else {
      inviteInput.placeholder = "Auto-generated from bot token (or paste Install Link)";
    }
  }
  const tokHint = document.getElementById("discordTokenStatusHint");
  const tokInput = document.getElementById("inputDiscordToken");
  if (tokHint) {
    if (cfg.discord_token_set) {
      const src = cfg.discord_token_source === "env" ? ".env" : "Saved";
      tokHint.textContent = `${src}: ${cfg.discord_token_masked || "Configured"}`;
      tokHint.style.color = "var(--brand)";
    } else {
      tokHint.textContent = "Not Configured";
      tokHint.style.color = "var(--warn, #f59e0b)";
    }
  }
  if (tokInput && document.activeElement !== tokInput) {
    tokInput.placeholder = cfg.discord_token_set
      ? `Token configured (${cfg.discord_token_masked || "hidden"}) — paste to replace`
      : "Paste Discord Bot Token (or set DISCORD_TOKEN in .env)";
  }
}

export function initConfigControls({ reloadConfig }) {
  const reload = typeof reloadConfig === "function" ? reloadConfig : async () => {};

  document.getElementById("btnSaveTranscriptWebhook")?.addEventListener("click", async () => {
    const val = document.getElementById("inputTranscriptWebhook")?.value.trim();
    if (!val) {
      showToast("Enter a webhook URL first");
      return;
    }
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ discord_webhook_url: val }),
      });
      if (res.ok) {
        document.getElementById("inputTranscriptWebhook").value = "";
        showToast("Transcript webhook URL saved!");
        reload();
      } else {
        showToast("Failed to save webhook");
      }
    } catch (e) {
      showToast("Error saving webhook: " + e.message);
    }
  });

  document.getElementById("btnClearTranscriptWebhook")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_discord_webhook_url: true }),
      });
      if (res.ok) {
        document.getElementById("inputTranscriptWebhook").value = "";
        showToast("Transcript webhook URL cleared");
        reload();
      }
    } catch (e) {
      showToast("Error: " + e.message);
    }
  });

  document.getElementById("btnTestTranscriptWebhook")?.addEventListener("click", async () => {
    const custom = document.getElementById("inputTranscriptWebhook")?.value.trim();
    const btn = document.getElementById("btnTestTranscriptWebhook");
    btn.disabled = true;
    btn.textContent = "Sending...";
    try {
      const res = await fetch(`${getApiBase()}/api/webhooks/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: "transcript", webhook_url: custom || undefined }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast("✓ Test ping sent to Discord transcript channel!");
      } else {
        showToast(data.detail || "Webhook test failed", 4000);
      }
    } catch (e) {
      showToast("Error testing webhook: " + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Send Test Ping";
    }
  });

  document.getElementById("btnSaveReminderWebhook")?.addEventListener("click", async () => {
    const val = document.getElementById("inputReminderWebhook")?.value.trim();
    const mention = Boolean(document.getElementById("chkReminderMentionUser")?.checked);
    const ephemeralConfirm = Boolean(document.getElementById("chkReminderConfirmEphemeral")?.checked);
    const payload = {
      reminder_mention_user: mention,
      reminder_confirm_ephemeral: ephemeralConfirm,
    };
    if (val) payload.reminder_webhook_url = val;

    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        document.getElementById("inputReminderWebhook").value = "";
        showToast("Reminder webhook saved!");
        reload();
      } else {
        showToast("Failed to save reminder webhook");
      }
    } catch (e) {
      showToast("Error: " + e.message);
    }
  });

  document.getElementById("btnClearReminderWebhook")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_reminder_webhook_url: true }),
      });
      if (res.ok) {
        document.getElementById("inputReminderWebhook").value = "";
        showToast("Reminder webhook cleared");
        reload();
      }
    } catch (e) {
      showToast("Error: " + e.message);
    }
  });

  document.getElementById("btnTestReminderWebhook")?.addEventListener("click", async () => {
    const custom = document.getElementById("inputReminderWebhook")?.value.trim();
    const btn = document.getElementById("btnTestReminderWebhook");
    btn.disabled = true;
    btn.textContent = "Sending...";
    try {
      const res = await fetch(`${getApiBase()}/api/webhooks/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: "reminder", webhook_url: custom || undefined }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast("✓ Test reminder card sent to Discord!");
      } else {
        showToast(data.detail || "Reminder test failed", 4000);
      }
    } catch (e) {
      showToast("Error testing webhook: " + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Send Test Card";
    }
  });

  document.getElementById("chkReminderMentionUser")?.addEventListener("change", async (e) => {
    try {
      await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reminder_mention_user: e.target.checked }),
      });
      showToast(`User pings: ${e.target.checked ? "Enabled" : "Disabled"}`);
    } catch (err) {}
  });

  document.getElementById("chkReminderConfirmEphemeral")?.addEventListener("change", async (e) => {
    try {
      await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reminder_confirm_ephemeral: e.target.checked }),
      });
      showToast(`Message-reminder confirmations: ${e.target.checked ? "Ephemeral (private)" : "Public channel reply"}`);
    } catch (err) {}
  });

  let sfxVolTimer = null;
  document.getElementById("sliderSfxVol")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    const lbl = document.getElementById("labelSfxVol");
    if (lbl) lbl.textContent = `${Math.round(val * 100)}%`;
    clearTimeout(sfxVolTimer);
    sfxVolTimer = setTimeout(async () => {
      try {
        await fetch(`${getApiBase()}/api/config`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ default_sfx_volume: val }),
        });
        showToast(`Default SFX volume set to ${Math.round(val * 100)}%`);
      } catch (err) {}
    }, 250);
  });

  let ttsVolTimer = null;
  document.getElementById("sliderTtsVol")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    const lbl = document.getElementById("labelTtsVol");
    if (lbl) lbl.textContent = `${Math.round(val * 100)}%`;
    clearTimeout(ttsVolTimer);
    ttsVolTimer = setTimeout(async () => {
      try {
        await fetch(`${getApiBase()}/api/config`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ default_tts_volume: val }),
        });
        showToast(`Discord TTS gain set to ${Math.round(val * 100)}%`);
      } catch (err) {}
    }, 250);
  });

  document.getElementById("btnSaveDiscordGuildId")?.addEventListener("click", async () => {
    const input = document.getElementById("inputDiscordGuildId");
    const val = (input?.value || "").trim();
    if (val && !/^\d{15,22}$/.test(val)) {
      showToast("Enter a valid numeric Discord Server ID (15-22 digits) or click Auto", 4000);
      return;
    }
    try {
      const payload = val ? { discord_guild_id: val } : { clear_discord_guild_id: true };
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast(val ? `Target Server ID set to ${val}` : "Target Server ID reset to Auto-detect");
        reload();
      } else {
        showToast(data.detail || "Failed to update Target Server ID", 4000);
      }
    } catch (err) {
      showToast("Error saving Target Server ID: " + err.message, 4000);
    }
  });

  document.getElementById("btnAutoDiscordGuildId")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_discord_guild_id: true }),
      });
      if (res.ok) {
        const input = document.getElementById("inputDiscordGuildId");
        if (input) input.value = "";
        showToast("Target Server ID set to Auto-detect on join");
        reload();
      } else {
        const data = await res.json().catch(() => ({}));
        showToast(data.detail || "Failed to reset Target Server ID", 4000);
      }
    } catch (err) {
      showToast("Error: " + err.message, 4000);
    }
  });

  document.getElementById("btnSaveBotInviteUrl")?.addEventListener("click", async () => {
    const input = document.getElementById("inputBotInviteUrl");
    const val = (input?.value || "").trim();
    if (val && !/^https?:\/\//i.test(val)) {
      showToast("Enter a valid http:// or https:// Discord Install Link", 4000);
      return;
    }
    try {
      const payload = val ? { discord_bot_invite_url: val } : { clear_discord_bot_invite_url: true };
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast(val ? "Custom Install Link saved" : "Reverted to auto-generated OAuth invite URL");
        reload();
      } else {
        showToast(data.detail || "Failed to save Install Link", 4000);
      }
    } catch (err) {
      showToast("Error saving Install Link: " + err.message, 4000);
    }
  });

  document.getElementById("btnClearBotInviteUrl")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_discord_bot_invite_url: true }),
      });
      if (res.ok) {
        const input = document.getElementById("inputBotInviteUrl");
        if (input) input.value = "";
        showToast("Invite URL set to auto-generated OAuth2");
        reload();
      } else {
        const data = await res.json().catch(() => ({}));
        showToast(data.detail || "Failed to clear custom Install Link", 4000);
      }
    } catch (err) {
      showToast("Error: " + err.message, 4000);
    }
  });

  document.getElementById("btnSaveDiscordToken")?.addEventListener("click", async () => {
    const input = document.getElementById("inputDiscordToken");
    const val = (input?.value || "").trim();
    if (!val) {
      showToast("Paste a Discord Bot Token first", 3500);
      return;
    }
    const btn = document.getElementById("btnSaveDiscordToken");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Connecting...";
    }
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ discord_token: val }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (input) input.value = "";
        showToast("Discord Bot Token saved — connecting to gateway...");
        setTimeout(() => reload(), 1200);
      } else {
        showToast(data.detail || "Failed to save Discord Bot Token", 4000);
      }
    } catch (err) {
      showToast("Error saving token: " + err.message, 4000);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Connect";
      }
    }
  });

  document.getElementById("btnClearDiscordToken")?.addEventListener("click", async () => {
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_discord_token: true }),
      });
      if (res.ok) {
        const input = document.getElementById("inputDiscordToken");
        if (input) input.value = "";
        showToast("Saved UI bot token cleared");
        reload();
      } else {
        const data = await res.json().catch(() => ({}));
        showToast(data.detail || "Failed to clear token", 4000);
      }
    } catch (err) {
      showToast("Error: " + err.message, 4000);
    }
  });
}
