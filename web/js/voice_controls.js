import { BOT_STATE, getApiBase, showToast } from "./state.js";

let lastChannelsPayload = null;
let selectedChannelId = "";
let selectionDirty = false;
let vcActionBusy = null; // "join" | "leave" | null
let reloadAllFn = async () => {};

function getChannelsList() {
  return Array.isArray(lastChannelsPayload?.channels) ? lastChannelsPayload.channels : [];
}

function formatChannelLabel(ch, includeGuildPrefix = false) {
  const prefix = ch.type === "stage" ? "Stage: " : "";
  const occ = ch.humanCount === 1 ? "1 user" : `${Number(ch.humanCount || 0)} users`;
  const activeTag = ch.botConnected ? " · Bot Here" : "";
  const permTag = !ch.canJoin && Array.isArray(ch.missingPermissions) && ch.missingPermissions.length
    ? ` [Missing ${ch.missingPermissions.join("/")}]`
    : "";
  const guildPrefix = includeGuildPrefix && ch.guildName ? `${ch.guildName} / ` : "";
  return `${guildPrefix}${prefix}#${ch.name} (${occ})${activeTag}${permTag}`;
}

function updateVoiceButtons() {
  const select = document.getElementById("selectVoiceChannel");
  const joinBtn = document.getElementById("btnJoinVoiceChannel");
  const leaveBtn = document.getElementById("btnLeaveVoiceChannel");
  const countHint = document.getElementById("vcChannelCountHint");
  if (!select || !joinBtn || !leaveBtn) return;

  const health = BOT_STATE.lastBotHealth;
  const payload = lastChannelsPayload;
  const channels = getChannelsList();

  const botReady = Boolean(payload?.botReady ?? health?.botReady);
  const vcConnected = Boolean(health?.vcConnected ?? payload?.vcConnected);
  const activeChannelId = health?.channelId || payload?.channelId || "";
  const activeChannelName = health?.channelName || payload?.channelName || "";

  const currentId = select.value || "";
  const selectedChannel = channels.find((ch) => ch.id === currentId) || null;

  if (countHint) {
    if (!botReady) {
      if (health?.discordTokenConfigured === false) {
        countHint.textContent = "Bot token required";
      } else if (health?.botError) {
        countHint.textContent = "Gateway error";
      } else if (health?.gatewayPhase === "fallback_retry") {
        countHint.textContent = "Retrying default intents...";
      } else if (health?.gatewayPhase === "connected") {
        countHint.textContent = "Gateway handshaking...";
      } else {
        countHint.textContent = "Gateway connecting...";
      }
    } else if (channels.length === 0) {
      countHint.textContent = "No voice channels";
    } else {
      const totalHumans = channels.reduce((sum, ch) => sum + Number(ch.humanCount || 0), 0);
      const chWord = channels.length === 1 ? "channel" : "channels";
      const userWord = totalHumans === 1 ? "user" : "users";
      countHint.textContent = `${channels.length} ${chWord} · ${totalHumans} ${userWord} in VC`;
    }
  }

  select.disabled = Boolean(vcActionBusy) || !botReady || channels.length === 0;

  if (vcActionBusy === "join") {
    joinBtn.disabled = true;
    joinBtn.textContent = vcConnected ? "Moving..." : "Joining...";
    joinBtn.title = "Connecting bot to voice channel...";
  } else if (!botReady || !selectedChannel) {
    joinBtn.disabled = true;
    joinBtn.textContent = "Join VC";
    joinBtn.title = botReady ? "Select a voice channel to join" : "Waiting for Discord gateway connection";
  } else if (!selectedChannel.canJoin) {
    joinBtn.disabled = true;
    joinBtn.textContent = vcConnected ? "Move to VC" : "Join VC";
    const missing = (selectedChannel.missingPermissions || []).join(", ") || "voice permissions";
    joinBtn.title = `Bot lacks ${missing} in #${selectedChannel.name}`;
  } else if (vcConnected && activeChannelId && selectedChannel.id === activeChannelId) {
    joinBtn.disabled = true;
    joinBtn.textContent = "Connected";
    joinBtn.title = `Already connected to #${selectedChannel.name}`;
  } else if (vcConnected) {
    joinBtn.disabled = false;
    joinBtn.textContent = "Move to VC";
    joinBtn.title = `Move bot from #${activeChannelName || "current VC"} to #${selectedChannel.name}`;
  } else {
    joinBtn.disabled = false;
    joinBtn.textContent = "Join VC";
    joinBtn.title = `Send bot into #${selectedChannel.name}`;
  }

  if (vcActionBusy === "leave") {
    leaveBtn.disabled = true;
    leaveBtn.textContent = "Leaving...";
    leaveBtn.title = "Disconnecting bot from voice channel...";
  } else if (vcConnected) {
    leaveBtn.disabled = false;
    leaveBtn.textContent = "Leave VC";
    leaveBtn.title = activeChannelName
      ? `Disconnect bot from #${activeChannelName}`
      : "Disconnect bot from voice channel";
  } else {
    leaveBtn.disabled = true;
    leaveBtn.textContent = "Leave VC";
    leaveBtn.title = "Bot is not currently in a voice channel";
  }
}

export function renderVoiceChannels(payload, forceSelectActive = false) {
  if (!payload || typeof payload !== "object") return;
  lastChannelsPayload = payload;

  const select = document.getElementById("selectVoiceChannel");
  if (!select) return;

  const channels = getChannelsList();
  const botReady = Boolean(payload.botReady);
  const activeChannelId = payload.channelId || BOT_STATE.lastBotHealth?.channelId || "";

  const prevValue = selectedChannelId || select.value || "";
  select.innerHTML = "";

  if (!botReady || channels.length === 0) {
    const health = BOT_STATE.lastBotHealth;
    const opt = document.createElement("option");
    opt.value = "";
    if (botReady) {
      opt.textContent = "No voice channels available in connected server(s)";
    } else if (health?.discordTokenConfigured === false) {
      opt.textContent = "Discord Bot Token required to load channels";
    } else if (health?.botError) {
      opt.textContent = "Discord Gateway error — see banner below";
    } else if (health?.gatewayPhase === "fallback_retry") {
      opt.textContent = "Retrying Discord Gateway with default intents...";
    } else {
      opt.textContent = "Waiting for Discord Gateway connection...";
    }
    select.appendChild(opt);
    selectedChannelId = "";
    selectionDirty = false;
    updateVoiceButtons();
    return;
  }

  const guildIds = Array.from(new Set(channels.map((ch) => ch.guildId).filter(Boolean)));
  const multiGuild = guildIds.length > 1;

  if (multiGuild) {
    guildIds.forEach((gid) => {
      const groupChannels = channels.filter((ch) => ch.guildId === gid);
      const groupLabel = groupChannels[0]?.guildName || `Server ${gid}`;
      const optgroup = document.createElement("optgroup");
      optgroup.label = groupLabel;
      groupChannels.forEach((ch) => {
        const opt = document.createElement("option");
        opt.value = ch.id;
        opt.textContent = formatChannelLabel(ch, false);
        optgroup.appendChild(opt);
      });
      select.appendChild(optgroup);
    });
  } else {
    channels.forEach((ch) => {
      const opt = document.createElement("option");
      opt.value = ch.id;
      opt.textContent = formatChannelLabel(ch, false);
      select.appendChild(opt);
    });
  }

  let nextId = "";
  if (!forceSelectActive && selectionDirty && prevValue && channels.some((ch) => ch.id === prevValue)) {
    nextId = prevValue;
  } else if (activeChannelId && channels.some((ch) => ch.id === activeChannelId)) {
    nextId = activeChannelId;
  } else if (prevValue && channels.some((ch) => ch.id === prevValue)) {
    nextId = prevValue;
  } else {
    const firstJoinable = channels.find((ch) => ch.canJoin) || channels[0];
    nextId = firstJoinable ? firstJoinable.id : "";
  }

  select.value = nextId;
  selectedChannelId = nextId;
  if (forceSelectActive) {
    selectionDirty = false;
  }
  updateVoiceButtons();
}

export function syncVoiceControlsFromHealth() {
  updateVoiceButtons();
}

export async function loadVoiceChannels(forceSelectActive = false) {
  try {
    const res = await fetch(`${getApiBase()}/api/voice/channels`);
    if (!res.ok) return;
    const data = await res.json();
    renderVoiceChannels(data, forceSelectActive);
  } catch (e) {}
}

export function initVoiceControls({ reloadAll } = {}) {
  if (typeof reloadAll === "function") {
    reloadAllFn = reloadAll;
  }

  const select = document.getElementById("selectVoiceChannel");
  const joinBtn = document.getElementById("btnJoinVoiceChannel");
  const leaveBtn = document.getElementById("btnLeaveVoiceChannel");
  if (!select || !joinBtn || !leaveBtn) return;

  select.addEventListener("change", () => {
    selectedChannelId = select.value || "";
    selectionDirty = true;
    updateVoiceButtons();
  });

  joinBtn.addEventListener("click", async () => {
    const channelId = (select.value || "").trim();
    if (!channelId || vcActionBusy) return;

    vcActionBusy = "join";
    updateVoiceButtons();
    try {
      const res = await fetch(`${getApiBase()}/api/voice/join`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channelId }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        selectionDirty = false;
        selectedChannelId = data.channelId || channelId;
        const chName = data.channelName || "voice channel";
        if (data.status === "moved") {
          showToast(`Moved bot to #${chName}`, 3200);
        } else if (data.status === "already_connected") {
          showToast(`Already connected to #${chName}`, 2800);
        } else {
          showToast(`Bot joined #${chName}`, 3200);
        }
        await reloadAllFn(true);
      } else {
        showToast(data.detail || "Failed to join voice channel", 4000);
        await loadVoiceChannels(false);
      }
    } catch (err) {
      showToast("Error joining voice channel: " + err.message, 4000);
    } finally {
      vcActionBusy = null;
      updateVoiceButtons();
    }
  });

  leaveBtn.addEventListener("click", async () => {
    if (vcActionBusy) return;
    vcActionBusy = "leave";
    updateVoiceButtons();
    try {
      const res = await fetch(`${getApiBase()}/api/voice/leave`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        selectionDirty = false;
        const chName = data.channelName || "voice channel";
        showToast(`Disconnected bot from #${chName}`, 3200);
        await reloadAllFn(true);
      } else {
        showToast(data.detail || "Failed to leave voice channel", 4000);
        await loadVoiceChannels(false);
      }
    } catch (err) {
      showToast("Error leaving voice channel: " + err.message, 4000);
    } finally {
      vcActionBusy = null;
      updateVoiceButtons();
    }
  });
}
