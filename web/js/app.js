import { initAgentControls, pollAgentState, renderBotAgentControls } from "./agent_controls.js";
import { initBrowserAudioCard, refreshBrowserStreamCard } from "./browser_audio_ui.js";
import { applyConfigToDom, initConfigControls } from "./config_panel.js";
import { initGuildControls, renderServerOnboarding } from "./guilds.js";
import { initBotLogs, refreshBotLogs } from "./logs.js";
import { initRoleSyncControls, loadRoleSyncOptions } from "./role_sync.js";
import {
  initSoundboardPanelControls,
  loadKnownMembersForBlocklist,
  loadSoundboardPanelStatus,
} from "./soundboard_panel.js";
import { BOT_STATE, getApiBase, showToast } from "./state.js";
import { initTextChatControls, loadTextChatOptions } from "./text_chat.js";
import { initBotConfigTransfer } from "./transfer_modal.js";
import {
  initVoiceControls,
  loadVoiceChannels,
  syncVoiceControlsFromHealth,
} from "./voice_controls.js";

async function loadHealthOnly() {
  const api = getApiBase();
  try {
    const res = await fetch(`${api}/api/health`);
    if (res.ok) {
      const data = await res.json();
      BOT_STATE.lastBotHealth = data;
      document.getElementById("gatewayStatusBadge").className = "badge ok";
      document.getElementById("gatewayStatusBadge").textContent = `Gateway Live (${api.replace(/^https?:\/\//, "")})`;

      if (data.botUser) {
        document.getElementById("botUsername").textContent = data.botUser;
      }
      if (data.botAvatarUrl) {
        document.getElementById("botAvatarImg").src = data.botAvatarUrl;
      }

      const vcPill = document.getElementById("vcStatusPill");
      const vcDetails = document.getElementById("botVcDetails");
      if (data.vcConnected) {
        vcPill.className = "badge ok";
        vcPill.textContent = `VC: ${data.channelName || "Connected"}`;
        vcDetails.textContent = `Connected to voice channel "${data.channelName || "VC"}". DAVE E2EE & PCM receiver active.`;
      } else {
        vcPill.className = "badge warn";
        vcPill.textContent = "VC: Idle";
        vcDetails.textContent = "Not connected to a voice channel. Select a channel below or run /join in Discord.";
      }

      const activeLabels = [];
      if (data.ttsSpeaking) activeLabels.push("TTS");
      if (data.browserStreamActive) activeLabels.push("Stream");
      const activeCount = typeof data.activeAudioTracks === "number" ? data.activeAudioTracks : (data.ttsSpeaking ? 1 : 0);
      document.getElementById("statActiveTracks").textContent = activeLabels.length
        ? `${activeCount} (${activeLabels.join(" + ")})`
        : String(activeCount);
      document.getElementById("statCachedSounds").textContent = data.cachedSounds || 0;
      document.getElementById("statCatalogCount").textContent = data.catalogCount || 0;

      const prevSig = BOT_STATE.lastGuildSignature;
      renderServerOnboarding(data);
      if (prevSig !== BOT_STATE.lastGuildSignature) {
        loadRoleSyncOptions(false);
        loadSoundboardPanelStatus(false);
        loadTextChatOptions();
        loadKnownMembersForBlocklist();
      }
      syncVoiceControlsFromHealth();
      refreshBrowserStreamCard();
    } else {
      BOT_STATE.lastBotHealth = null;
      document.getElementById("gatewayStatusBadge").className = "badge danger";
      document.getElementById("gatewayStatusBadge").textContent = "Gateway Error";
      syncVoiceControlsFromHealth();
      refreshBrowserStreamCard();
    }
  } catch (e) {
    BOT_STATE.lastBotHealth = null;
    document.getElementById("gatewayStatusBadge").className = "badge danger";
    document.getElementById("gatewayStatusBadge").textContent = "Offline / Unreachable";
    syncVoiceControlsFromHealth();
    refreshBrowserStreamCard();
  }
}

async function loadStatusAndConfig() {
  const api = getApiBase();
  await loadHealthOnly();

  try {
    const res = await fetch(`${api}/api/config`);
    if (res.ok) {
      const cfg = await res.json();
      BOT_STATE.lastLoadedBotConfig = cfg;
      applyConfigToDom(cfg);
    }
  } catch (e) {}
}

initGuildControls({ reloadHealth: loadHealthOnly, refreshLogs: refreshBotLogs });
initVoiceControls({
  reloadAll: async (forceSelectActive = true) => {
    await loadHealthOnly();
    await loadVoiceChannels(forceSelectActive);
    await loadRoleSyncOptions(false);
  },
});
initAgentControls();
initBotLogs();
initRoleSyncControls();
initSoundboardPanelControls();
initTextChatControls();
initBrowserAudioCard();
initConfigControls({ reloadConfig: loadStatusAndConfig });
initBotConfigTransfer({
  reloadAll: async () => {
    await loadStatusAndConfig();
    await loadVoiceChannels(false);
    await loadRoleSyncOptions(true);
    await loadSoundboardPanelStatus(true);
    await loadTextChatOptions();
    await loadKnownMembersForBlocklist();
  },
});

document.getElementById("refreshBtn")?.addEventListener("click", () => {
  loadStatusAndConfig();
  loadVoiceChannels(false);
  loadRoleSyncOptions(true);
  loadSoundboardPanelStatus(true);
  loadTextChatOptions();
  loadKnownMembersForBlocklist();
  pollAgentState();
  refreshBotLogs();
  showToast("Refreshed status & logs");
});

document.getElementById("btnResetListener")?.addEventListener("click", async () => {
  const btn = document.getElementById("btnResetListener");
  btn.disabled = true;
  try {
    const res = await fetch(`${getApiBase()}/api/voice/reset-listener`, { method: "POST" });
    if (res.ok) {
      showToast("Voice receiver listener cycled successfully");
    } else {
      const data = await res.json().catch(() => ({}));
      showToast(data.detail || "Reset listener failed", 4000);
    }
  } catch (err) {
    showToast("Error: " + err.message);
  } finally {
    btn.disabled = false;
    loadStatusAndConfig();
  }
});

let lastSyncedBotEndpoint = "";
window.addEventListener("resonance:sync", (e) => {
  const nextBot = e.detail?.endpoints?.bot || "";
  loadStatusAndConfig();
  loadVoiceChannels(false);
  loadRoleSyncOptions(false);
  loadSoundboardPanelStatus(false);
  loadTextChatOptions();
  loadKnownMembersForBlocklist();
  if (e.detail?.agent) {
    renderBotAgentControls(e.detail.agent);
  } else {
    pollAgentState();
  }
  if (e.detail?.stream) {
    window.__RESONANCE_STREAM_STATE = e.detail.stream;
    refreshBrowserStreamCard();
  }
  if (nextBot && nextBot !== lastSyncedBotEndpoint) {
    lastSyncedBotEndpoint = nextBot;
    refreshBotLogs();
  }
});

// Initial Load (one-shot snapshot; Live Logs stay OFF by default)
loadStatusAndConfig();
loadVoiceChannels(true);
loadRoleSyncOptions(true);
loadSoundboardPanelStatus(true);
loadTextChatOptions();
loadKnownMembersForBlocklist();
if (window.__RESONANCE_AGENT_STATE) {
  renderBotAgentControls(window.__RESONANCE_AGENT_STATE);
} else {
  pollAgentState();
}
refreshBotLogs();

// Background health sync
setInterval(() => {
  loadHealthOnly();
  loadVoiceChannels(false);
  loadSoundboardPanelStatus(false);
  loadTextChatOptions();
  if (!window.__RESONANCE_PARENT_CONNECTED) {
    pollAgentState();
  }
}, 4000);
