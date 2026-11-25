import { getApiBase, showToast } from "./state.js";

let sbPanelDirty = false;
let lastPanelPayload = null;

function esc(str) {
  const div = document.createElement("div");
  div.textContent = String(str ?? "");
  return div.innerHTML;
}

function updateChannelHint() {
  const sel = document.getElementById("selectSbPanelChannel");
  const hint = document.getElementById("sbPanelChannelHint");
  if (!sel || !hint) return;
  const val = sel.value.trim();
  hint.textContent = val ? `ID: ${val}` : "Select channel";
}

export function renderSoundboardPanelCard(payload, forceOverwriteSelection = false) {
  if (!payload || typeof payload !== "object") return;
  lastPanelPayload = payload;

  const badge = document.getElementById("sbPanelStatusBadge");
  const banner = document.getElementById("sbPanelDiagBanner");
  const metaStrip = document.getElementById("sbPanelMetaSummary");
  const chkThread = document.getElementById("chkSbThreadLog");
  const threadText = document.getElementById("sbThreadLogText");
  const chSelect = document.getElementById("selectSbPanelChannel");
  const btnPost = document.getElementById("btnPostSbPanel");
  const btnRefresh = document.getElementById("btnRefreshSbPanel");
  const btnRemove = document.getElementById("btnRemoveSbPanel");
  const blockedCountHint = document.getElementById("sbBlockedCountHint");
  const blockedListEl = document.getElementById("sbBlockedUsersList");

  const threadEnabled = payload.threadLogEnabled !== false;
  if (chkThread) chkThread.checked = threadEnabled;
  if (threadText) threadText.textContent = threadEnabled ? "Audit Thread" : "Thread Off";

  const channels = Array.isArray(payload.channels) ? payload.channels : [];
  if (chSelect) {
    const prevVal = chSelect.value;
    const savedCid = (payload.channelId || "").trim();
    chSelect.innerHTML = "";

    if (!payload.botReady || channels.length === 0) {
      const opt = document.createElement("option");
      opt.value = savedCid;
      opt.textContent = payload.botReady
        ? "No text channels found in server"
        : "Waiting for Discord server...";
      chSelect.appendChild(opt);
    } else {
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Select a Discord text channel...";
      chSelect.appendChild(placeholder);

      channels.forEach((ch) => {
        const opt = document.createElement("option");
        opt.value = ch.id;
        const catPrefix = ch.categoryName ? `${ch.categoryName} / ` : "";
        const permNote = !ch.canPost
          ? ` [Missing: ${(ch.missingPost || []).join(", ")}]`
          : (!ch.canThread ? " [No Thread Perms]" : "");
        opt.textContent = `#${ch.name} (${catPrefix}${ch.id})${permNote}`;
        chSelect.appendChild(opt);
      });

      if (savedCid && !channels.some((c) => c.id === savedCid)) {
        const missingOpt = document.createElement("option");
        missingOpt.value = savedCid;
        missingOpt.textContent = `Saved Channel (${savedCid}) — Not Found`;
        chSelect.appendChild(missingOpt);
      }
    }

    if (!forceOverwriteSelection && sbPanelDirty && prevVal) {
      chSelect.value = prevVal;
    } else if (savedCid) {
      chSelect.value = savedCid;
    }
    chSelect.disabled = !payload.botReady || channels.length === 0;
    updateChannelHint();
  }

  const isLive = Boolean(payload.channelId && payload.messageId);
  if (btnPost) btnPost.disabled = !payload.botReady || !(chSelect?.value || payload.channelId);
  if (btnRefresh) btnRefresh.disabled = !payload.botReady || !isLive;
  if (btnRemove) btnRemove.disabled = !isLive;

  const selectedCh = channels.find((c) => c.id === (chSelect?.value || payload.channelId)) || payload.selectedChannelPermissions;
  const emulationLabel = selectedCh
    ? (selectedCh.canManageWebhooks ? "Webhook user emulation ready" : "Bot fallback (grant Manage Webhooks for user avatars)")
    : "Pending channel selection";

  if (metaStrip) {
    const profileLabel = esc(payload.profileLabel || "All Cached Sounds");
    const cachedCount = Number(payload.cachedProfileCount || 0);
    const totalCount = Number(payload.cachedTotalCount || 0);
    const roleGate = esc(payload.roleGateName || "@Chatting");
    const pageInfo = `Page ${Number(payload.page || 0) + 1}/${Number(payload.totalPages || 1)}`;
    metaStrip.innerHTML =
      `<span>Profile: <strong>${profileLabel}</strong></span>` +
      `<span>·</span>` +
      `<span><strong>${cachedCount}</strong> cached for profile (${totalCount} total)</span>` +
      `<span>·</span>` +
      `<span>Gate: <strong>${roleGate}</strong></span>` +
      `<span>·</span>` +
      `<span>${pageInfo}</span>` +
      `<span>·</span>` +
      `<span>${esc(emulationLabel)}</span>`;
  }

  const code = payload.statusCode || "disconnected";
  if (badge && banner) {
    banner.className = "diag-banner";
    if (code === "disconnected") {
      badge.className = "badge warn";
      badge.textContent = "Waiting for Server";
      banner.className = "diag-banner warn";
      banner.textContent = "Connect the Discord Bot to inspect text channels and post the Soundboard panel.";
    } else if (code === "missing_permission") {
      badge.className = "badge danger";
      badge.textContent = "Missing Permissions";
      banner.className = "diag-banner danger";
      const missing = (selectedCh?.missingPost || []).join(", ") || "Send Messages / Embed Links";
      banner.textContent = `Bot lacks ${missing} in #${selectedCh?.name || payload.channelId}. Update channel permissions before posting.`;
    } else if (code === "channel_missing") {
      badge.className = "badge warn";
      badge.textContent = "Channel Missing";
      banner.className = "diag-banner warn";
      banner.textContent = `Saved channel (${payload.channelId}) was not found in "${payload.guildName}". Select a text channel and click Post / Update Panel.`;
    } else if (code === "live") {
      badge.className = "badge ok";
      badge.textContent = `Live in #${payload.channelName || payload.channelId}`;
      banner.className = "diag-banner ok";
      const threadState = threadEnabled
        ? (payload.threadId
          ? `Activity log thread active (${payload.threadId})`
          : (selectedCh && !selectedCh.canThread
            ? `Thread inactive — grant Create Public Threads & Send Messages in Threads`
            : "Thread will be created on next update"))
        : "Activity log thread disabled";
      banner.textContent = `Panel live in #${payload.channelName || payload.channelId} (Message ${payload.messageId}) · ${threadState}.`;
    } else if (code === "no_cached_sounds") {
      badge.className = "badge warn";
      badge.textContent = "No Cached Sounds";
      banner.className = "diag-banner warn";
      banner.textContent = `Ready to post, but "${payload.profileLabel || "Active Profile"}" has 0 cached sounds on the Bot. Open Soundboard → Settings → Sync Library to Bot.`;
    } else {
      badge.className = "badge";
      badge.textContent = "Not Posted";
      banner.textContent = `Select a Discord text channel below and click Post / Update Panel to publish the ${payload.roleGateName || "@Chatting"}-gated Soundboard.`;
    }
  }

  const blocked = Array.isArray(payload.blockedUsers) ? payload.blockedUsers : [];
  if (blockedCountHint) {
    blockedCountHint.textContent = `${blocked.length} blocked`;
  }
  if (blockedListEl) {
    if (blocked.length === 0) {
      blockedListEl.innerHTML = '<span class="bot-vc-text">No members are currently blocked from using the Discord Soundboard.</span>';
    } else {
      blockedListEl.innerHTML = "";
      blocked.forEach((entry) => {
        const row = document.createElement("div");
        row.className = "sb-blocked-row";

        const info = document.createElement("div");
        info.className = "sb-blocked-info";
        const reasonPart = entry.reason ? `· ${esc(entry.reason)}` : "";
        const byPart = entry.blockedBy ? `· by ${esc(entry.blockedBy)}` : "";
        info.innerHTML =
          `<span class="sb-blocked-name">${esc(entry.displayName || entry.userId)}</span>` +
          `<span class="sb-blocked-id">${esc(entry.userId)}</span>` +
          (reasonPart || byPart ? `<span class="sb-blocked-reason">${reasonPart} ${byPart}</span>` : "");

        const unblockBtn = document.createElement("button");
        unblockBtn.type = "button";
        unblockBtn.className = "btn btn-sm";
        unblockBtn.textContent = "Unblock";
        unblockBtn.addEventListener("click", async () => {
          unblockBtn.disabled = true;
          try {
            const res = await fetch(`${getApiBase()}/api/soundboard/block/${encodeURIComponent(entry.userId)}`, {
              method: "DELETE",
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
              showToast(`Unblocked ${entry.displayName || entry.userId}`);
              await loadSoundboardPanelStatus(false);
            } else {
              showToast(data.detail || "Failed to unblock user", 4000);
            }
          } catch (err) {
            showToast("Error unblocking user: " + err.message, 4000);
          } finally {
            unblockBtn.disabled = false;
          }
        });

        row.appendChild(info);
        row.appendChild(unblockBtn);
        blockedListEl.appendChild(row);
      });
    }
  }
}

export async function loadKnownMembersForBlocklist() {
  const select = document.getElementById("selectSbBlockMember");
  if (!select) return;
  try {
    const res = await fetch(`${getApiBase()}/api/members?limit=500`);
    if (!res.ok) return;
    const data = await res.json();
    const members = Array.isArray(data.members) ? data.members : [];
    const prevVal = select.value;

    select.innerHTML = "";
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = members.length
      ? "Select known member (or enter User ID)..."
      : "No cached members yet (enter User ID)...";
    select.appendChild(defOpt);

    members.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.userId;
      opt.dataset.displayName = m.displayName || m.username || m.userId;
      const vcTag = m.inSameVc ? " [In VC]" : "";
      const handleTag = m.username && m.username !== m.displayName ? ` (@${m.username})` : "";
      opt.textContent = `${m.displayName}${handleTag}${vcTag} — ${m.userId}`;
      select.appendChild(opt);
    });

    if (prevVal && members.some((m) => m.userId === prevVal)) {
      select.value = prevVal;
    }
  } catch (e) {}
}

export async function loadSoundboardPanelStatus(forceOverwriteSelection = false) {
  try {
    const res = await fetch(`${getApiBase()}/api/soundboard/panel`);
    if (!res.ok) return;
    const data = await res.json();
    renderSoundboardPanelCard(data, forceOverwriteSelection);
  } catch (e) {}
}

export function initSoundboardPanelControls() {
  const chSelect = document.getElementById("selectSbPanelChannel");
  const btnPost = document.getElementById("btnPostSbPanel");
  const btnRefresh = document.getElementById("btnRefreshSbPanel");
  const btnRemove = document.getElementById("btnRemoveSbPanel");
  const chkThread = document.getElementById("chkSbThreadLog");
  const memberSelect = document.getElementById("selectSbBlockMember");
  const userIdInput = document.getElementById("inputSbBlockUserId");
  const reasonInput = document.getElementById("inputSbBlockReason");
  const btnBlock = document.getElementById("btnSbBlockUser");

  chSelect?.addEventListener("change", () => {
    sbPanelDirty = true;
    updateChannelHint();
    if (btnPost) {
      btnPost.disabled = !lastPanelPayload?.botReady || !chSelect.value.trim();
    }
  });

  memberSelect?.addEventListener("change", () => {
    if (memberSelect.value && userIdInput) {
      userIdInput.value = memberSelect.value;
    }
  });

  btnPost?.addEventListener("click", async () => {
    const channelId = (chSelect?.value || "").trim();
    if (!channelId) {
      showToast("Select a Discord text channel first", 3500);
      return;
    }
    btnPost.disabled = true;
    btnPost.textContent = "Posting...";
    try {
      const res = await fetch(`${getApiBase()}/api/soundboard/panel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channelId,
          threadLogEnabled: chkThread ? chkThread.checked : true,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        sbPanelDirty = false;
        if (data.panel) renderSoundboardPanelCard(data.panel, true);
        showToast(`Soundboard panel ${data.status || "posted"} in #${data.channelName || channelId}`, 3500);
      } else {
        showToast(data.detail || "Failed to post Soundboard panel", 4500);
      }
    } catch (err) {
      showToast("Error posting Soundboard panel: " + err.message, 4000);
    } finally {
      btnPost.textContent = "Post / Update Panel";
      await loadSoundboardPanelStatus(false);
    }
  });

  chkThread?.addEventListener("change", async () => {
    const threadText = document.getElementById("sbThreadLogText");
    if (threadText) threadText.textContent = chkThread.checked ? "Audit Thread" : "Thread Off";
    const channelId = (chSelect?.value || lastPanelPayload?.channelId || "").trim();
    if (!channelId || !lastPanelPayload?.messageId) return;
    try {
      const res = await fetch(`${getApiBase()}/api/soundboard/panel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channelId,
          threadLogEnabled: chkThread.checked,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (data.panel) renderSoundboardPanelCard(data.panel, false);
        showToast(`Soundboard activity thread ${chkThread.checked ? "enabled" : "disabled"}`);
      }
    } catch (err) {}
  });

  btnRefresh?.addEventListener("click", async () => {
    btnRefresh.disabled = true;
    btnRefresh.textContent = "Refreshing...";
    try {
      const res = await fetch(`${getApiBase()}/api/soundboard/panel/refresh`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (data.panel) renderSoundboardPanelCard(data.panel, false);
        showToast("Refreshed Discord Soundboard panel");
      } else {
        showToast(data.detail || "Failed to refresh panel", 4000);
      }
    } catch (err) {
      showToast("Error refreshing panel: " + err.message, 4000);
    } finally {
      btnRefresh.textContent = "Refresh Panel";
      await loadSoundboardPanelStatus(false);
    }
  });

  btnRemove?.addEventListener("click", async () => {
    btnRemove.disabled = true;
    try {
      const res = await fetch(`${getApiBase()}/api/soundboard/panel`, { method: "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (data.panel) renderSoundboardPanelCard(data.panel, false);
        showToast("Removed Soundboard panel from Discord channel");
      } else {
        showToast(data.detail || "Failed to remove panel", 4000);
      }
    } catch (err) {
      showToast("Error removing panel: " + err.message, 4000);
    } finally {
      await loadSoundboardPanelStatus(false);
    }
  });

  btnBlock?.addEventListener("click", async () => {
    const selectedOpt = memberSelect?.selectedOptions?.[0];
    const uid = (userIdInput?.value || memberSelect?.value || "").trim();
    if (!uid) {
      showToast("Select a member or enter a Discord User ID to block", 3500);
      return;
    }
    const displayName = (selectedOpt && selectedOpt.value === uid)
      ? (selectedOpt.dataset.displayName || "")
      : "";
    const reason = (reasonInput?.value || "").trim();

    btnBlock.disabled = true;
    try {
      const res = await fetch(`${getApiBase()}/api/soundboard/block`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ userId: uid, displayName, reason }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (userIdInput) userIdInput.value = "";
        if (reasonInput) reasonInput.value = "";
        if (memberSelect) memberSelect.value = "";
        showToast(`Blocked ${data.entry?.displayName || uid} from Soundboard`);
        await loadSoundboardPanelStatus(false);
      } else {
        showToast(data.detail || "Failed to block user", 4000);
      }
    } catch (err) {
      showToast("Error blocking user: " + err.message, 4000);
    } finally {
      btnBlock.disabled = false;
    }
  });
}
