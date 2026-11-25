import { getApiBase, showToast } from "./state.js";

let roleSyncDirty = false;
let lastRoleSyncPayload = null;

function formatSyncCounts(result) {
  if (!result || typeof result !== "object") return "";
  const added = Number(result.added || 0);
  const removed = Number(result.removed || 0);
  const errors = Number(result.errors || 0);
  const parts = [`+${added} granted`, `-${removed} removed`];
  if (errors > 0) parts.push(`${errors} error(s)`);
  return parts.join(", ");
}

function updateRoleSyncHints() {
  const chSelect = document.getElementById("selectRoleSyncChannel");
  const roleSelect = document.getElementById("selectRoleSyncRole");
  const chHint = document.getElementById("roleSyncChannelIdHint");
  const roleHint = document.getElementById("roleSyncRoleIdHint");

  if (chSelect && chHint) {
    const cid = chSelect.value.trim();
    chHint.textContent = cid ? `ID: ${cid}` : 'Fallback: "Chat"';
  }
  if (roleSelect && roleHint) {
    const rid = roleSelect.value.trim();
    roleHint.textContent = rid ? `ID: ${rid}` : 'Fallback: "@Chatting"';
  }
}

export function renderRoleSyncCard(payload, forceOverwriteSelection = false) {
  if (!payload || typeof payload !== "object") return;
  lastRoleSyncPayload = payload;

  const cfg = payload.config || {};
  const diag = payload.diagnostics || {};
  const guilds = Array.isArray(payload.guilds) ? payload.guilds : [];

  const chkEnabled = document.getElementById("chkRoleSyncEnabled");
  const toggleText = document.getElementById("roleSyncToggleText");
  const statusBadge = document.getElementById("roleSyncStatusBadge");
  const diagBanner = document.getElementById("roleSyncDiagBanner");
  const guildField = document.getElementById("roleSyncGuildField");
  const guildSelect = document.getElementById("selectRoleSyncGuild");
  const guildHint = document.getElementById("roleSyncGuildIdHint");
  const chSelect = document.getElementById("selectRoleSyncChannel");
  const roleSelect = document.getElementById("selectRoleSyncRole");
  const lastSummaryEl = document.getElementById("roleSyncLastSummary");
  const manualSyncBtn = document.getElementById("btnManualRoleSync");

  const enabled = cfg.vc_role_sync_enabled !== false;
  if (chkEnabled) chkEnabled.checked = enabled;
  if (toggleText) toggleText.textContent = enabled ? "Enabled" : "Disabled";

  if (manualSyncBtn) {
    manualSyncBtn.disabled = !payload.botReady || !diag.guildId;
  }

  if (guildField && guildSelect) {
    if (guilds.length > 1) {
      guildField.style.display = "flex";
      const currentGuildVal = (!forceOverwriteSelection && roleSyncDirty && guildSelect.value)
        ? guildSelect.value
        : (cfg.vc_role_guild_id || diag.guildId || "");
      guildSelect.innerHTML = "";
      guilds.forEach((g) => {
        const opt = document.createElement("option");
        opt.value = g.id;
        opt.textContent = `${g.name} (${g.id})`;
        guildSelect.appendChild(opt);
      });
      if (currentGuildVal) guildSelect.value = currentGuildVal;
      if (guildHint) guildHint.textContent = guildSelect.value ? `ID: ${guildSelect.value}` : "Auto";
    } else {
      guildField.style.display = "none";
      if (guildHint) guildHint.textContent = diag.guildId ? `ID: ${diag.guildId}` : "Auto";
    }
  }

  if (chSelect) {
    const prevVal = chSelect.value;
    const savedCid = (cfg.vc_role_channel_id || "").trim();
    const defaultName = (cfg.vc_role_channel_name || "Chat").trim();
    const channels = Array.isArray(diag.voiceChannels) ? diag.voiceChannels : [];

    chSelect.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = `Auto-match by name ("${defaultName}")`;
    chSelect.appendChild(autoOpt);

    let defaultMatchedId = "";
    channels.forEach((ch) => {
      const opt = document.createElement("option");
      opt.value = ch.id;
      const prefix = ch.type === "stage" ? "Stage" : "VC";
      const occ = ch.humanCount === 1 ? "1 user" : `${ch.humanCount} users`;
      opt.textContent = `${prefix}: #${ch.name} (${occ}) — ${ch.id}`;
      chSelect.appendChild(opt);
      if (!defaultMatchedId && ch.isDefaultMatch) {
        defaultMatchedId = ch.id;
      }
    });

    if (savedCid && !channels.some((c) => c.id === savedCid)) {
      const missingOpt = document.createElement("option");
      missingOpt.value = savedCid;
      missingOpt.textContent = `Saved Channel ID (${savedCid}) — Not Found`;
      chSelect.appendChild(missingOpt);
    }

    if (!forceOverwriteSelection && roleSyncDirty && prevVal) {
      chSelect.value = prevVal;
    } else {
      chSelect.value = savedCid || defaultMatchedId || "";
    }
  }

  if (roleSelect) {
    const prevVal = roleSelect.value;
    const savedRid = (cfg.vc_role_id || "").trim();
    const defaultRoleName = (cfg.vc_role_name || "Chatting").trim();
    const roles = Array.isArray(diag.roles) ? diag.roles : [];

    roleSelect.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = `Auto-match by name ("@${defaultRoleName}")`;
    roleSelect.appendChild(autoOpt);

    let defaultMatchedRoleId = "";
    roles.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.id;
      let suffix = "";
      if (r.managed) suffix = " [Managed]";
      else if (r.aboveBot) suffix = " [Above Bot Role]";
      opt.textContent = `@${r.name}${suffix} — ${r.id}`;
      roleSelect.appendChild(opt);
      if (!defaultMatchedRoleId && r.isDefaultMatch) {
        defaultMatchedRoleId = r.id;
      }
    });

    if (savedRid && !roles.some((r) => r.id === savedRid)) {
      const missingOpt = document.createElement("option");
      missingOpt.value = savedRid;
      missingOpt.textContent = `Saved Role ID (${savedRid}) — Not Found`;
      roleSelect.appendChild(missingOpt);
    }

    if (!forceOverwriteSelection && roleSyncDirty && prevVal) {
      roleSelect.value = prevVal;
    } else {
      roleSelect.value = savedRid || defaultMatchedRoleId || "";
    }
  }

  updateRoleSyncHints();

  const code = diag.statusCode || "disconnected";
  if (statusBadge && diagBanner) {
    diagBanner.className = "diag-banner";
    if (!enabled) {
      statusBadge.className = "badge";
      statusBadge.textContent = "Disabled";
      diagBanner.textContent = "Automatic VC role sync is paused. Toggle Enabled to resume granting and removing the participant role.";
    } else if (!payload.botReady || !diag.guildId) {
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Waiting for Server";
      diagBanner.className = "diag-banner warn";
      diagBanner.textContent = "Waiting for Discord gateway connection and server membership before voice channels and roles can be inspected.";
    } else if (code === "missing_permission") {
      statusBadge.className = "badge danger";
      statusBadge.textContent = "Needs Manage Roles";
      diagBanner.className = "diag-banner danger";
      diagBanner.textContent = `Bot lacks the "Manage Roles" permission in "${diag.guildName}". Grant Manage Roles to the bot's role in Server Settings → Roles, or leave and re-invite using the updated Invite to Server link.`;
    } else if (code === "missing_channel") {
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Channel Missing";
      diagBanner.className = "diag-banner warn";
      diagBanner.textContent = diag.channelMatchMode === "id_not_found"
        ? `Saved Channel ID (${diag.resolvedChannelId}) was not found in "${diag.guildName}". Select a voice channel from the dropdown and click Save & Sync.`
        : `No voice channel named "${diag.resolvedChannelName || "Chat"}" was found in "${diag.guildName}". Select your target voice channel below and click Save & Sync.`;
    } else if (code === "missing_role") {
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Role Missing";
      diagBanner.className = "diag-banner warn";
      diagBanner.textContent = diag.roleMatchMode === "id_not_found"
        ? `Saved Role ID (${diag.resolvedRoleId}) was not found in "${diag.guildName}". Select a role from the dropdown and click Save & Sync.`
        : `No role named "@${diag.resolvedRoleName || "Chatting"}" was found in "${diag.guildName}". Create the role in Discord or pick an existing role below.`;
    } else if (code === "hierarchy_blocked") {
      statusBadge.className = "badge danger";
      statusBadge.textContent = "Hierarchy Blocked";
      diagBanner.className = "diag-banner danger";
      diagBanner.textContent = diag.roleManaged
        ? `Role "@${diag.resolvedRoleName}" is managed by an integration and cannot be assigned by bots.`
        : `Bot's highest role ("${diag.botTopRoleName || "Bot"}") must be positioned ABOVE "@${diag.resolvedRoleName}" in Discord Server Settings → Roles.`;
    } else {
      statusBadge.className = "badge ok";
      statusBadge.textContent = `Active (${diag.currentHumanCount || 0} in VC)`;
      diagBanner.className = "diag-banner ok";
      const chModeLabel = diag.channelMatchMode === "id" ? "Channel ID" : "Name fallback";
      diagBanner.textContent = `Ready in "${diag.guildName}": tracking #${diag.resolvedChannelName} (${chModeLabel}: ${diag.resolvedChannelId}) → @${diag.resolvedRoleName} (${diag.resolvedRoleId}). Currently ${diag.currentHumanCount || 0} human(s) in VC.`;
    }
  }

  if (lastSummaryEl) {
    const last = payload.lastSync;
    if (last && last.ts) {
      const timeStr = new Date(last.ts * 1000).toTimeString().slice(0, 8);
      lastSummaryEl.textContent = `Last sync ${timeStr} (${last.reason || "sync"}): ${formatSyncCounts(last)}`;
    } else {
      lastSummaryEl.textContent = "";
    }
  }
}

export async function loadRoleSyncOptions(forceOverwriteSelection = false) {
  try {
    const guildSelect = document.getElementById("selectRoleSyncGuild");
    const guildQuery = guildSelect && guildSelect.value ? `?guild_id=${encodeURIComponent(guildSelect.value)}` : "";
    const res = await fetch(`${getApiBase()}/api/role-sync/options${guildQuery}`);
    if (!res.ok) return;
    const data = await res.json();
    renderRoleSyncCard(data, forceOverwriteSelection);
  } catch (e) {}
}

export function initRoleSyncControls() {
  document.getElementById("selectRoleSyncChannel")?.addEventListener("change", () => {
    roleSyncDirty = true;
    updateRoleSyncHints();
  });

  document.getElementById("selectRoleSyncRole")?.addEventListener("change", () => {
    roleSyncDirty = true;
    updateRoleSyncHints();
  });

  document.getElementById("selectRoleSyncGuild")?.addEventListener("change", () => {
    roleSyncDirty = true;
    loadRoleSyncOptions(false);
  });

  document.getElementById("chkRoleSyncEnabled")?.addEventListener("change", async (e) => {
    const enabled = Boolean(e.target.checked);
    const toggleText = document.getElementById("roleSyncToggleText");
    if (toggleText) toggleText.textContent = enabled ? "Enabled" : "Disabled";

    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ vc_role_sync_enabled: enabled }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        const counts = data.roleSyncResult ? ` (${formatSyncCounts(data.roleSyncResult)})` : "";
        showToast(`VC role auto-sync ${enabled ? "enabled" : "disabled"}${counts}`);
        await loadRoleSyncOptions(false);
      } else {
        showToast(data.detail || "Failed to update VC role sync state", 4000);
      }
    } catch (err) {
      showToast("Error updating VC role sync: " + err.message, 4000);
    }
  });

  document.getElementById("btnSaveRoleSync")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnSaveRoleSync");
    const enabled = document.getElementById("chkRoleSyncEnabled")?.checked !== false;
    const guildSelect = document.getElementById("selectRoleSyncGuild");
    const chSelect = document.getElementById("selectRoleSyncChannel");
    const roleSelect = document.getElementById("selectRoleSyncRole");

    const channelId = (chSelect?.value || "").trim();
    const roleId = (roleSelect?.value || "").trim();
    const guildId = (guildSelect && guildSelect.offsetParent !== null) ? (guildSelect.value || "").trim() : "";

    const channels = lastRoleSyncPayload?.diagnostics?.voiceChannels || [];
    const roles = lastRoleSyncPayload?.diagnostics?.roles || [];
    const matchedCh = channels.find((c) => c.id === channelId);
    const matchedRole = roles.find((r) => r.id === roleId);

    const payload = {
      vc_role_sync_enabled: enabled,
      vc_role_channel_id: channelId,
      vc_role_id: roleId,
    };
    if (guildId) payload.vc_role_guild_id = guildId;
    if (matchedCh?.name) payload.vc_role_channel_name = matchedCh.name;
    if (matchedRole?.name) payload.vc_role_name = matchedRole.name;

    if (btn) btn.disabled = true;
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        roleSyncDirty = false;
        const counts = data.roleSyncResult ? ` (${formatSyncCounts(data.roleSyncResult)})` : "";
        showToast(`VC role sync settings saved${counts}`, 3500);
        await loadRoleSyncOptions(true);
      } else {
        showToast(data.detail || "Failed to save VC role sync settings", 4000);
      }
    } catch (err) {
      showToast("Error saving VC role sync: " + err.message, 4000);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.getElementById("btnManualRoleSync")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnManualRoleSync");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Syncing...";
    }
    try {
      const res = await fetch(`${getApiBase()}/api/role-sync/sync`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        if (data.options) renderRoleSyncCard(data.options, false);
        showToast(`Synced VC roles: ${formatSyncCounts(data.result)}`, 3500);
      } else {
        showToast(data.detail || "Role sync failed", 4000);
      }
    } catch (err) {
      showToast("Error syncing VC roles: " + err.message, 4000);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Sync Now";
      }
    }
  });

  document.getElementById("btnResetRoleSync")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnResetRoleSync");
    if (btn) btn.disabled = true;
    try {
      const res = await fetch(`${getApiBase()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_vc_role_config: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        roleSyncDirty = false;
        showToast("Reset VC role sync to defaults (Chat → @Chatting)");
        await loadRoleSyncOptions(true);
      } else {
        showToast(data.detail || "Failed to reset defaults", 4000);
      }
    } catch (err) {
      showToast("Error resetting VC role sync: " + err.message, 4000);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
}
