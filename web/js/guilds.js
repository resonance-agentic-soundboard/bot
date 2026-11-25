import { BOT_STATE, getApiBase, showToast } from "./state.js";

let armedLeaveGuildId = null;
let armedLeaveTimer = null;
let reloadHealthFn = async () => {};
let refreshLogsFn = async () => {};

function disarmLeaveServer() {
  if (armedLeaveTimer) {
    clearTimeout(armedLeaveTimer);
    armedLeaveTimer = null;
  }
  if (!armedLeaveGuildId) return;
  armedLeaveGuildId = null;
  document.querySelectorAll(".btn-leave-guild").forEach((btn) => {
    btn.classList.remove("btn-danger-armed");
    btn.classList.add("btn-danger");
    btn.textContent = btn.dataset.defaultLabel || "Leave Server";
  });
}

async function performLeaveGuild(guildId, guildName, btn) {
  disarmLeaveServer();
  btn.disabled = true;
  btn.textContent = "Leaving...";
  try {
    const res = await fetch(`${getApiBase()}/api/guilds/${encodeURIComponent(guildId)}/leave`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      showToast(`Left server "${guildName}" — Invite button re-enabled`, 3500);
      BOT_STATE.lastGuildSignature = null;
      await reloadHealthFn();
    } else {
      showToast(data.detail || `Failed to leave "${guildName}"`, 4000);
      btn.disabled = false;
      btn.textContent = btn.dataset.defaultLabel || "Leave Server";
    }
  } catch (err) {
    showToast("Error leaving server: " + err.message, 4000);
    btn.disabled = false;
    btn.textContent = btn.dataset.defaultLabel || "Leave Server";
  }
}

export function renderServerOnboarding(health) {
  const guildBadge = document.getElementById("guildStatusBadge");
  const guildSourceMeta = document.getElementById("guildIdSourceMeta");
  const guildRow = document.getElementById("guildListRow");
  const inviteBtn = document.getElementById("btnInviteBot");
  const inviteLabel = document.getElementById("btnInviteBotLabel");
  const permBanner = document.getElementById("guildPermissionsBanner");
  const guildTargetHint = document.getElementById("guildTargetHint");
  const inviteSourceHint = document.getElementById("inviteSourceHint");
  if (!guildBadge || !guildRow || !inviteBtn) return;

  const guilds = Array.isArray(health?.guilds) ? health.guilds : [];
  const guildCount = typeof health?.guildCount === "number" ? health.guildCount : guilds.length;
  const inviteUrl = health?.botInviteUrl || "";
  const inviteSource = health?.inviteUrlSource || null;
  const effectiveGuildId = health?.effectiveGuildId || "";
  const guildIdSource = health?.guildIdSource || "none";
  const permsInt = health?.requiredPermissionsInt || "372263936";

  const guildsWithMissingPerms = guilds.filter(
    (g) => Array.isArray(g.missingPermissions) && g.missingPermissions.length > 0
  );
  const hasMissingPerms = guildsWithMissingPerms.length > 0;

  if (guildSourceMeta) {
    const sourceLabelMap = {
      ui_override: "UI Override",
      env: ".env",
      auto_detected: "Auto-detected",
      none: "Auto-detect",
    };
    const srcText = sourceLabelMap[guildIdSource] || "Auto-detect";
    guildSourceMeta.textContent = effectiveGuildId
      ? `Target ID: ${effectiveGuildId} · ${srcText}`
      : srcText;
  }

  if (guildTargetHint) {
    if (guildIdSource === "ui_override") {
      guildTargetHint.textContent = `Override: ${effectiveGuildId}`;
    } else if (guildIdSource === "env") {
      guildTargetHint.textContent = `.env: ${effectiveGuildId}`;
    } else if (guildIdSource === "auto_detected" && effectiveGuildId) {
      guildTargetHint.textContent = `Detected: ${effectiveGuildId}`;
    } else {
      guildTargetHint.textContent = "Auto-detect on join";
    }
  }

  if (inviteSourceHint) {
    const invLabel = inviteSource === "ui_override"
      ? "Install Link (UI)"
      : inviteSource === "env"
        ? "Install Link (.env)"
        : inviteSource === "auto"
          ? "Auto OAuth2"
          : "Waiting for ID";
    inviteSourceHint.textContent = `${invLabel} · Perms ${permsInt}`;
  }

  if (inviteLabel) {
    inviteLabel.textContent = guildCount >= 1
      ? "Re-invite / Update Permissions"
      : "Invite to Server";
  }

  if (inviteUrl) {
    inviteBtn.setAttribute("href", inviteUrl);
    inviteBtn.setAttribute("aria-disabled", "false");
    inviteBtn.classList.remove("btn-disabled");
    if (hasMissingPerms) {
      inviteBtn.classList.remove("btn-discord");
      inviteBtn.classList.add("btn-warn");
      inviteBtn.title = "Re-invite Resonance Bot to grant missing server permissions (Voice, Role Sync, Send Messages, Embed Links)";
    } else {
      inviteBtn.classList.remove("btn-warn");
      inviteBtn.classList.add("btn-discord");
      const srcDesc = inviteSource === "ui_override" || inviteSource === "env"
        ? "via configured Install Link / OAuth URL"
        : "auto-generated from bot application ID";
      inviteBtn.title = guildCount >= 1
        ? `Re-invite or add Resonance Bot to a Discord server (${srcDesc}, permissions ${permsInt})`
        : `Invite Resonance Bot to your Discord server (${srcDesc}, permissions ${permsInt})`;
    }
  } else {
    inviteBtn.removeAttribute("href");
    inviteBtn.setAttribute("aria-disabled", "true");
    inviteBtn.classList.remove("btn-warn");
    inviteBtn.classList.add("btn-discord", "btn-disabled");
    inviteBtn.title = "Waiting for Discord bot token connection or a custom Install Link";
  }

  if (permBanner) {
    const closeSuffix = [];
    if (health?.lastCloseCode) {
      closeSuffix.push(`close code ${health.lastCloseCode}`);
    }
    if (typeof health?.reconnectAttempts === "number" && health.reconnectAttempts > 0 && !health?.botReady) {
      closeSuffix.push(`attempt #${health.reconnectAttempts}`);
    }
    const diagHint = closeSuffix.length ? ` (${closeSuffix.join(" · ")})` : "";

    if (health?.botError) {
      permBanner.style.display = "block";
      permBanner.className = "diag-banner danger";
      permBanner.textContent = `Discord gateway error${diagHint}: ${health.botError} — Click "Reconnect" to retry or "Test Gateway" to inspect REST, Portal intents, DNS, TLS, and WebSocket connectivity.`;
    } else if (health?.intentFallbackActive || health?.botWarning) {
      permBanner.style.display = "block";
      permBanner.className = "diag-banner warn";
      const warnParts = [
        health?.botWarning ||
          "Server Members Intent is disabled in the Discord Developer Portal — running with default intents (enable 'Server Members Intent' under Bot -> Privileged Gateway Intents, then click Reconnect).",
      ];
      if (hasMissingPerms) {
        const details = guildsWithMissingPerms
          .map((g) => `${g.name || g.id}: missing ${g.missingPermissions.join(", ")}`)
          .join(" · ");
        warnParts.push(`Also missing server permissions (${details}).`);
      }
      permBanner.textContent = warnParts.join(" ");
    } else if (hasMissingPerms) {
      permBanner.style.display = "block";
      permBanner.className = "diag-banner warn";
      const details = guildsWithMissingPerms
        .map((g) => `${g.name || g.id}: missing ${g.missingPermissions.join(", ")}`)
        .join(" · ");
      permBanner.textContent = `Permission update needed (${details}). Click "Re-invite / Update Permissions" to grant required permissions (${permsInt}).`;
    } else if (!health?.botReady && health?.lastCloseReason) {
      permBanner.style.display = "block";
      permBanner.className = "diag-banner warn";
      permBanner.textContent = `Gateway reconnect in progress${diagHint}: ${health.lastCloseReason}`;
    } else {
      permBanner.style.display = "none";
      permBanner.className = "diag-banner";
      permBanner.textContent = "";
    }
  }

  if (health?.lastGatewayProbe) {
    renderGatewayDiagnostics(health.lastGatewayProbe);
  }

  if (guildCount >= 1) {
    guildBadge.className = hasMissingPerms || health?.intentFallbackActive ? "badge warn" : "badge ok";
    guildBadge.textContent = guildCount === 1 ? "1 Server Connected" : `${guildCount} Servers Connected`;
  } else if (health?.discordTokenConfigured === false) {
    guildBadge.className = "badge warn";
    guildBadge.textContent = "Token Required";
  } else if (health?.botError) {
    guildBadge.className = "badge danger";
    guildBadge.textContent = "Gateway Error";
  } else if (health?.gatewayPhase === "fallback_retry") {
    guildBadge.className = "badge warn";
    guildBadge.textContent = "Retrying Fallback...";
  } else if (health?.gatewayPhase === "connected") {
    guildBadge.className = "badge";
    guildBadge.textContent = "Handshaking...";
  } else if (health?.botReady) {
    guildBadge.className = "badge warn";
    guildBadge.textContent = "Not Installed";
  } else {
    guildBadge.className = "badge";
    guildBadge.textContent = "Gateway Connecting...";
  }

  const sig = [
    health?.botReady ? "1" : "0",
    health?.botError || "",
    health?.gatewayPhase || "",
    String(health?.reconnectAttempts || 0),
    effectiveGuildId,
    guilds.map((g) => `${g.id}:${g.name}:${(g.missingPermissions || []).join(",")}`).join("|"),
  ].join("::");
  if (sig === BOT_STATE.lastGuildSignature) {
    return;
  }
  BOT_STATE.lastGuildSignature = sig;
  guildRow.innerHTML = "";

  if (guildCount === 0) {
    const empty = document.createElement("span");
    empty.className = "bot-vc-text";
    if (health?.botReady) {
      empty.textContent = "Not added to any Discord server yet. Optionally enter a Server ID below or click Invite to Server.";
    } else if (health?.botError) {
      empty.textContent = "Discord gateway connection stopped on error — review banner below or run Test Gateway.";
    } else if (health?.gatewayPhase === "fallback_retry") {
      empty.textContent = "Retrying Discord gateway with default intents...";
    } else {
      empty.textContent = inviteUrl
        ? "Waiting for Discord gateway connection — Install Link is ready if you want to invite first."
        : "Waiting for Discord gateway connection...";
    }
    guildRow.appendChild(empty);
    return;
  }

  guilds.forEach((g) => {
    const chip = document.createElement("div");
    chip.className = "guild-chip";

    const nameEl = document.createElement("span");
    nameEl.className = "guild-chip-name";
    nameEl.textContent = g.name || `Server ${g.id}`;
    chip.appendChild(nameEl);

    const metaParts = [`ID ${g.id}`];
    if (typeof g.memberCount === "number" && g.memberCount > 0) {
      metaParts.push(`${g.memberCount} members`);
    }
    const metaEl = document.createElement("span");
    metaEl.className = "guild-chip-meta";
    metaEl.textContent = metaParts.join(" · ");
    chip.appendChild(metaEl);

    if (Array.isArray(g.missingPermissions) && g.missingPermissions.length > 0) {
      const warnEl = document.createElement("span");
      warnEl.className = "guild-chip-perm-warn";
      warnEl.textContent = `Missing ${g.missingPermissions.length} perm(s)`;
      warnEl.title = `Missing: ${g.missingPermissions.join(", ")}`;
      chip.appendChild(warnEl);
    }

    const leaveBtn = document.createElement("button");
    leaveBtn.type = "button";
    const defaultLabel = guildCount > 1 ? "Leave" : "Leave Server";
    leaveBtn.dataset.guildId = g.id;
    leaveBtn.dataset.defaultLabel = defaultLabel;
    leaveBtn.className = "btn btn-sm btn-danger btn-leave-guild";
    leaveBtn.textContent = defaultLabel;
    leaveBtn.title = `Disconnect bot from ${g.name || "this server"} (click twice to confirm)`;

    if (armedLeaveGuildId === g.id) {
      leaveBtn.classList.remove("btn-danger");
      leaveBtn.classList.add("btn-danger-armed");
      leaveBtn.textContent = "Confirm Leave?";
    }

    leaveBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (armedLeaveGuildId === g.id) {
        performLeaveGuild(g.id, g.name || g.id, leaveBtn);
      } else {
        disarmLeaveServer();
        armedLeaveGuildId = g.id;
        leaveBtn.classList.remove("btn-danger");
        leaveBtn.classList.add("btn-danger-armed");
        leaveBtn.textContent = "Confirm Leave?";
        armedLeaveTimer = setTimeout(() => disarmLeaveServer(), 5000);
      }
    });

    chip.appendChild(leaveBtn);
    guildRow.appendChild(chip);
  });
}

export function renderGatewayDiagnostics(probe) {
  const panel = document.getElementById("gatewayDiagPanel");
  if (!panel) return;
  if (!probe || !Array.isArray(probe.steps) || probe.steps.length === 0) {
    panel.style.display = "none";
    panel.innerHTML = "";
    return;
  }

  panel.style.display = "flex";
  panel.innerHTML = "";

  const header = document.createElement("div");
  header.className = "gateway-diag-header";

  const title = document.createElement("span");
  title.className = "gateway-diag-title";
  title.textContent = "Gateway Connectivity Diagnostics";

  const rightMeta = document.createElement("div");
  rightMeta.style.display = "flex";
  rightMeta.style.alignItems = "center";
  rightMeta.style.gap = "8px";

  const overallBadge = document.createElement("span");
  overallBadge.className = probe.overallOk ? "badge ok" : "badge warn";
  overallBadge.style.padding = "2px 7px";
  overallBadge.style.fontSize = "10px";
  overallBadge.textContent = probe.overallOk ? "All Checks Passed" : "Issues Detected";
  rightMeta.appendChild(overallBadge);

  if (probe.checkedAt) {
    const ts = document.createElement("span");
    ts.className = "mono-hint";
    ts.textContent = new Date(probe.checkedAt * 1000).toTimeString().slice(0, 8);
    rightMeta.appendChild(ts);
  }

  header.appendChild(title);
  header.appendChild(rightMeta);
  panel.appendChild(header);

  const stepsRow = document.createElement("div");
  stepsRow.className = "gateway-diag-steps";

  probe.steps.forEach((step) => {
    const card = document.createElement("div");
    card.className = `gateway-diag-step ${step.ok ? "ok" : "fail"}`;

    const top = document.createElement("div");
    top.className = "gateway-diag-step-top";

    const lbl = document.createElement("span");
    lbl.textContent = step.label || step.key || "Check";

    const badge = document.createElement("span");
    badge.className = step.ok ? "badge ok" : "badge danger";
    badge.style.padding = "1px 6px";
    badge.style.fontSize = "10px";
    const latText = typeof step.latencyMs === "number" && step.latencyMs > 0 ? ` · ${step.latencyMs}ms` : "";
    badge.textContent = `${step.ok ? "OK" : "FAIL"}${latText}`;

    top.appendChild(lbl);
    top.appendChild(badge);
    card.appendChild(top);

    if (step.detail) {
      const detail = document.createElement("div");
      detail.className = "gateway-diag-step-detail";
      detail.textContent = step.detail;
      card.appendChild(detail);
    }

    if (step.remediation) {
      const fix = document.createElement("div");
      fix.className = "gateway-diag-step-fix";
      fix.textContent = step.remediation;
      card.appendChild(fix);
    }

    stepsRow.appendChild(card);
  });

  panel.appendChild(stepsRow);
}

export function initGuildControls({ reloadHealth, refreshLogs } = {}) {
  if (typeof reloadHealth === "function") {
    reloadHealthFn = reloadHealth;
  }
  if (typeof refreshLogs === "function") {
    refreshLogsFn = refreshLogs;
  }
  document.addEventListener("click", (e) => {
    if (armedLeaveGuildId && !e.target.closest?.(".btn-leave-guild")) {
      disarmLeaveServer();
    }
  });

  document.getElementById("btnInviteBot")?.addEventListener("click", (e) => {
    const link = e.currentTarget;
    if (link.getAttribute("aria-disabled") === "true" || !link.getAttribute("href")) {
      e.preventDefault();
    }
  });

  document.getElementById("btnTestGateway")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnTestGateway");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Probing...";
    try {
      const res = await fetch(`${getApiBase()}/api/gateway/diagnose`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        renderGatewayDiagnostics(data);
        showToast(
          data.overallOk
            ? "Gateway probe passed all checks"
            : "Gateway probe detected issues — check diagnostics panel",
          3600
        );
        await refreshLogsFn();
      } else {
        showToast(data.detail || "Gateway probe failed", 4000);
      }
    } catch (err) {
      showToast("Error running gateway diagnostics: " + err.message, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "Test Gateway";
    }
  });

  document.getElementById("btnReconnectGateway")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnReconnectGateway");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Reconnecting...";
    try {
      const res = await fetch(`${getApiBase()}/api/gateway/reconnect`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        showToast("Restarting Discord Gateway connection...", 3200);
        BOT_STATE.lastGuildSignature = null;
        setTimeout(async () => {
          await reloadHealthFn();
          await refreshLogsFn();
        }, 1200);
        setTimeout(async () => {
          await reloadHealthFn();
          await refreshLogsFn();
        }, 3000);
      } else {
        showToast(data.detail || "Reconnect failed", 4000);
      }
    } catch (err) {
      showToast("Error reconnecting gateway: " + err.message, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "Reconnect";
    }
  });
}
