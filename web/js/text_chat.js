import { BOT_STATE, getApiBase, showToast } from "./state.js";

let lastTextChatPayload = null;

function esc(str) {
  const div = document.createElement("div");
  div.textContent = String(str ?? "");
  return div.innerHTML;
}

async function saveTextChatConfigPatch(patch, successToast = "") {
  try {
    const res = await fetch(`${getApiBase()}/api/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.detail || "Failed to save text chat settings", 4000);
      return false;
    }
    if (data.config) {
      BOT_STATE.lastLoadedBotConfig = data.config;
    }
    if (successToast) {
      showToast(successToast);
    }
    await loadTextChatOptions(false);
    return true;
  } catch (err) {
    showToast("Error saving text chat settings: " + err.message, 4000);
    return false;
  }
}

export function renderTextChatCard(payload) {
  if (!payload || typeof payload !== "object") return;
  lastTextChatPayload = payload;

  const badge = document.getElementById("textChatStatusBadge");
  const banner = document.getElementById("textChatDiagBanner");
  const chkEnabled = document.getElementById("chkTextChatEnabled");
  const toggleText = document.getElementById("textChatToggleText");
  const chkReply = document.getElementById("chkTextChatReplyFollowup");
  const selLimit = document.getElementById("selectTextChatContextLimit");
  const selChannel = document.getElementById("selectTextChatChannel");
  const btnAdd = document.getElementById("btnAddTextChatChannel");
  const btnClear = document.getElementById("btnClearTextChatChannels");
  const countHint = document.getElementById("textChatAllowedCountHint");
  const listEl = document.getElementById("textChatAllowedList");

  const cfg = payload.config || {};
  const enabled = cfg.text_chat_enabled !== false;
  const replyFollowup = cfg.text_chat_reply_followup !== false;
  const ctxLimit = Number.isFinite(Number(cfg.text_chat_context_limit))
    ? Number(cfg.text_chat_context_limit)
    : 10;
  const allowedIds = Array.isArray(cfg.text_chat_channel_ids) ? cfg.text_chat_channel_ids : [];
  const channels = Array.isArray(payload.channels) ? payload.channels : [];
  const channelById = new Map(channels.map((ch) => [ch.id, ch]));

  if (chkEnabled) chkEnabled.checked = enabled;
  if (toggleText) toggleText.textContent = enabled ? "Enabled" : "Disabled";
  if (chkReply) chkReply.checked = replyFollowup;
  if (selLimit) {
    const valStr = String(ctxLimit);
    if (!Array.from(selLimit.options).some((opt) => opt.value === valStr)) {
      const customOpt = document.createElement("option");
      customOpt.value = valStr;
      customOpt.textContent = `Last ${valStr} message(s)`;
      selLimit.appendChild(customOpt);
    }
    selLimit.value = valStr;
  }

  if (selChannel) {
    const prevVal = selChannel.value;
    selChannel.innerHTML = "";
    const available = channels.filter((ch) => !allowedIds.includes(ch.id));

    if (!payload.botReady && channels.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Waiting for Discord server...";
      selChannel.appendChild(opt);
      selChannel.disabled = true;
    } else if (channels.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No text channels found in server";
      selChannel.appendChild(opt);
      selChannel.disabled = true;
    } else if (available.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "All visible text channels are already allowlisted";
      selChannel.appendChild(opt);
      selChannel.disabled = true;
    } else {
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Select a Discord text channel to allow...";
      selChannel.appendChild(placeholder);

      available.forEach((ch) => {
        const opt = document.createElement("option");
        opt.value = ch.id;
        const catPrefix = ch.categoryName ? `${ch.categoryName} / ` : "";
        const permNote = (ch.missingPermissions || []).length
          ? ` [Missing: ${ch.missingPermissions.join(", ")}]`
          : "";
        opt.textContent = `#${ch.name} (${catPrefix}${ch.id})${permNote}`;
        selChannel.appendChild(opt);
      });

      selChannel.disabled = false;
      if (prevVal && available.some((c) => c.id === prevVal)) {
        selChannel.value = prevVal;
      }
    }
  }

  if (btnAdd) {
    btnAdd.disabled = !selChannel || selChannel.disabled || !selChannel.value;
  }
  if (btnClear) {
    btnClear.disabled = allowedIds.length === 0;
  }
  if (countHint) {
    countHint.textContent = `${allowedIds.length} channel${allowedIds.length === 1 ? "" : "s"}`;
  }

  if (badge && banner) {
    if (!enabled) {
      badge.className = "badge";
      badge.textContent = "Disabled";
      banner.className = "diag-banner";
      banner.textContent = "Text Chat is disabled. Toggle Enabled above to respond to @Res, replies, or 'hey res' / 'hey rez' in allowlisted channels.";
    } else if (!payload.botReady) {
      badge.className = "badge warn";
      badge.textContent = "Waiting for Server";
      banner.className = "diag-banner warn";
      banner.textContent = "Connect the Discord Bot to inspect server text channels and enable chat replies.";
    } else if (!payload.messageContentIntentEnabled) {
      badge.className = "badge warn";
      badge.textContent = `${allowedIds.length} Channel${allowedIds.length === 1 ? "" : "s"} · @Mention Only`;
      banner.className = "diag-banner warn";
      banner.textContent =
        "Message Content Intent is OFF — @Res mentions still work, but 'hey res' / 'hey rez' wake phrases, reply follow-ups, and recent channel history require enabling Message Content Intent in the Discord Developer Portal and clicking Reconnect.";
    } else if (allowedIds.length === 0) {
      badge.className = "badge warn";
      badge.textContent = "No Channels Allowed";
      banner.className = "diag-banner warn";
      banner.textContent = "No channels allowlisted yet. Pick a text channel below and click Allow Channel, or run /chat-channel inside Discord.";
    } else {
      const anyMissing = allowedIds.some((cid) => {
        const ch = channelById.get(cid);
        return ch && Array.isArray(ch.missingPermissions) && ch.missingPermissions.length > 0;
      });
      if (anyMissing) {
        badge.className = "badge warn";
        badge.textContent = `${allowedIds.length} Active · Check Perms`;
        banner.className = "diag-banner warn";
        banner.textContent = "Some allowlisted channels are missing Send Messages or Read Message History permissions (see channel rows below).";
      } else {
        badge.className = "badge ok";
        badge.textContent = `${allowedIds.length} Active Channel${allowedIds.length === 1 ? "" : "s"}`;
        banner.className = "diag-banner ok";
        const vcTxt = payload.vcConnected
          ? `VC soundboard ready (${payload.vcChannelName || "VC"})`
          : "text-only mode (join VC for soundboard clips)";
        banner.textContent =
          `Listening in ${allowedIds.length} channel${allowedIds.length === 1 ? "" : "s"} for @Res mentions` +
          (replyFollowup ? ", direct replies" : "") +
          `, and "hey res" / "hey rez" (${vcTxt}).`;
      }
    }
  }

  if (listEl) {
    if (allowedIds.length === 0) {
      listEl.innerHTML =
        '<span class="bot-vc-text">No channels are allowlisted yet. Add a channel above or use <code>/chat-channel</code> in Discord.</span>';
    } else {
      listEl.innerHTML = "";
      allowedIds.forEach((cid) => {
        const ch = channelById.get(cid);
        const row = document.createElement("div");
        row.className = "sb-blocked-row";

        const info = document.createElement("div");
        info.className = "sb-blocked-info";

        const nameHtml = ch
          ? `<span class="sb-blocked-name">#${esc(ch.name)}</span>`
          : `<span class="sb-blocked-name">Channel ${esc(cid)}</span>`;
        const catPart = ch?.categoryName ? `· ${esc(ch.categoryName)}` : "";
        const permPart = ch && Array.isArray(ch.missingPermissions) && ch.missingPermissions.length > 0
          ? `<span class="sb-blocked-reason" style="color: var(--amber);">· Missing: ${esc(ch.missingPermissions.join(", "))}</span>`
          : (!ch && payload.botReady ? `<span class="sb-blocked-reason">· Not visible in connected servers</span>` : "");

        info.innerHTML =
          nameHtml +
          `<span class="sb-blocked-id">${esc(cid)}</span>` +
          (catPart ? `<span class="sb-blocked-reason">${catPart}</span>` : "") +
          permPart;

        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "btn btn-sm";
        removeBtn.textContent = "Remove";
        removeBtn.addEventListener("click", async () => {
          removeBtn.disabled = true;
          const nextIds = allowedIds.filter((id) => id !== cid);
          await saveTextChatConfigPatch(
            { text_chat_channel_ids: nextIds },
            `Removed ${ch ? "#" + ch.name : cid} from text chat`
          );
        });

        row.appendChild(info);
        row.appendChild(removeBtn);
        listEl.appendChild(row);
      });
    }
  }
}

export async function loadTextChatOptions() {
  try {
    const res = await fetch(`${getApiBase()}/api/text-chat/options`);
    if (!res.ok) return;
    const data = await res.json();
    renderTextChatCard(data);
  } catch (e) {}
}

export function initTextChatControls() {
  const chkEnabled = document.getElementById("chkTextChatEnabled");
  const chkReply = document.getElementById("chkTextChatReplyFollowup");
  const selLimit = document.getElementById("selectTextChatContextLimit");
  const selChannel = document.getElementById("selectTextChatChannel");
  const btnAdd = document.getElementById("btnAddTextChatChannel");
  const btnClear = document.getElementById("btnClearTextChatChannels");

  chkEnabled?.addEventListener("change", async () => {
    const toggleText = document.getElementById("textChatToggleText");
    if (toggleText) toggleText.textContent = chkEnabled.checked ? "Enabled" : "Disabled";
    await saveTextChatConfigPatch(
      { text_chat_enabled: Boolean(chkEnabled.checked) },
      `Text Chat ${chkEnabled.checked ? "enabled" : "disabled"}`
    );
  });

  chkReply?.addEventListener("change", async () => {
    await saveTextChatConfigPatch(
      { text_chat_reply_followup: Boolean(chkReply.checked) },
      `Reply follow-ups ${chkReply.checked ? "enabled" : "disabled"}`
    );
  });

  selLimit?.addEventListener("change", async () => {
    const limitVal = parseInt(selLimit.value || "10", 10);
    await saveTextChatConfigPatch(
      { text_chat_context_limit: Number.isFinite(limitVal) ? limitVal : 10 },
      `Channel context window set to ${limitVal} message(s)`
    );
  });

  selChannel?.addEventListener("change", () => {
    if (btnAdd) {
      btnAdd.disabled = !selChannel.value.trim();
    }
  });

  btnAdd?.addEventListener("click", async () => {
    const cid = (selChannel?.value || "").trim();
    if (!cid) return;
    const current = Array.isArray(lastTextChatPayload?.config?.text_chat_channel_ids)
      ? lastTextChatPayload.config.text_chat_channel_ids
      : [];
    if (current.includes(cid)) return;
    btnAdd.disabled = true;
    const chObj = (lastTextChatPayload?.channels || []).find((c) => c.id === cid);
    await saveTextChatConfigPatch(
      { text_chat_channel_ids: [...current, cid] },
      `Allowed #${chObj?.name || cid} for text chat`
    );
  });

  btnClear?.addEventListener("click", async () => {
    btnClear.disabled = true;
    await saveTextChatConfigPatch(
      { text_chat_channel_ids: [] },
      "Cleared allowed text-chat channels"
    );
  });
}
