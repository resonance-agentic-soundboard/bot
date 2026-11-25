import { getAgentApiBase, showToast } from "./state.js";

const agentWakeState = {
  online: false,
  isAwake: false,
  transcriptionMuted: false,
  busy: false,
  muteBusy: false,
};

export function renderBotAgentControls(snap) {
  if (!snap || typeof snap !== "object") return;
  const btnBotWake = document.getElementById("btnBotWake");
  const btnBotMute = document.getElementById("btnBotMute");

  const online = Boolean(snap.online);
  const isMuted = online && Boolean(snap.transcriptionMuted);
  const isAwake = online && !isMuted && Boolean(snap.isAwake);
  agentWakeState.online = online;
  agentWakeState.isAwake = isAwake;
  agentWakeState.transcriptionMuted = isMuted;

  if (btnBotWake) {
    if (!online) {
      btnBotWake.disabled = true;
      btnBotWake.className = "btn";
      btnBotWake.textContent = "Agent Offline";
      btnBotWake.title = "Agent service is offline";
    } else if (isMuted) {
      btnBotWake.disabled = true;
      btnBotWake.className = "btn";
      btnBotWake.textContent = "Muted";
      btnBotWake.title = "Transcription is muted — click Listen or run /listen first";
    } else {
      btnBotWake.disabled = agentWakeState.busy;
      if (isAwake) {
        btnBotWake.className = "btn btn-warn";
        btnBotWake.textContent = "Sleep";
        btnBotWake.title = "Agent is awake — click to put to sleep";
      } else {
        btnBotWake.className = "btn btn-sky";
        btnBotWake.textContent = "Wake";
        btnBotWake.title = "Agent is sleeping — click to wake";
      }
    }
  }

  if (btnBotMute) {
    if (!online) {
      btnBotMute.disabled = true;
      btnBotMute.className = "btn";
      btnBotMute.textContent = "Mute";
      btnBotMute.title = "Agent service is offline";
    } else {
      btnBotMute.disabled = agentWakeState.muteBusy;
      if (isMuted) {
        btnBotMute.className = "btn btn-primary";
        btnBotMute.textContent = "Listen";
        btnBotMute.title = "Transcription is muted (/mute) — click to resume listening (/listen)";
      } else {
        btnBotMute.className = "btn";
        btnBotMute.textContent = "Mute";
        btnBotMute.title = "Transcription is active — click to pause STT (/mute)";
      }
    }
  }
}

export async function pollAgentState() {
  try {
    const res = await fetch(`${getAgentApiBase()}/api/health`);
    if (!res.ok) {
      renderBotAgentControls({ online: false, isAwake: false, transcriptionMuted: false });
      return;
    }
    const data = await res.json();
    const ear = data?.ear || {};
    const transcriptionMuted = Boolean(ear.transcriptionMuted);
    const isAwake = !transcriptionMuted && Boolean(ear.conversingUser || Number(ear.conversingRemainingSec) > 0);
    renderBotAgentControls({ online: true, isAwake, transcriptionMuted });
  } catch (e) {
    renderBotAgentControls({ online: false, isAwake: false, transcriptionMuted: false });
  }
}

export function initAgentControls() {
  const btnBotWake = document.getElementById("btnBotWake");
  const btnBotMute = document.getElementById("btnBotMute");

  window.addEventListener("resonance:agent_state", (e) => {
    renderBotAgentControls(e.detail);
  });

  if (btnBotWake) {
    btnBotWake.addEventListener("click", async () => {
      if (!agentWakeState.online || agentWakeState.busy || agentWakeState.transcriptionMuted) return;
      const targetAction = agentWakeState.isAwake ? "sleep" : "wake";
      const nextAwake = targetAction === "wake";
      agentWakeState.busy = true;
      btnBotWake.disabled = true;

      try {
        const res = await fetch(`${getAgentApiBase()}/api/${targetAction}`, { method: "POST" });
        if (res.ok) {
          renderBotAgentControls({ online: true, isAwake: nextAwake, transcriptionMuted: false });
          showToast(nextAwake ? "Agent awakened (listening)" : "Agent put to sleep");
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: "RESONANCE_AGENT_STATE_CHANGED" }, "*");
          }
        } else {
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: "RESONANCE_TOGGLE_AGENT", action: targetAction }, "*");
          }
          showToast(nextAwake ? "Wake signal dispatched" : "Sleep signal dispatched");
        }
      } catch (e) {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage({ type: "RESONANCE_TOGGLE_AGENT", action: targetAction }, "*");
        }
        showToast(nextAwake ? "Wake signal dispatched to shell" : "Sleep signal dispatched to shell");
      } finally {
        setTimeout(() => {
          agentWakeState.busy = false;
          btnBotWake.disabled = !agentWakeState.online || agentWakeState.transcriptionMuted;
          if (!window.__RESONANCE_PARENT_CONNECTED) {
            pollAgentState();
          }
        }, 600);
      }
    });
  }

  if (btnBotMute) {
    btnBotMute.addEventListener("click", async () => {
      if (!agentWakeState.online || agentWakeState.muteBusy) return;
      const targetAction = agentWakeState.transcriptionMuted ? "listen" : "mute";
      const nextMuted = targetAction === "mute";
      agentWakeState.muteBusy = true;
      btnBotMute.disabled = true;

      try {
        const res = await fetch(`${getAgentApiBase()}/api/${targetAction}`, { method: "POST" });
        if (res.ok) {
          renderBotAgentControls({
            online: true,
            isAwake: nextMuted ? false : agentWakeState.isAwake,
            transcriptionMuted: nextMuted,
          });
          showToast(
            nextMuted
              ? "Transcription muted — reminders, greetings & SFX stay active"
              : "Transcription resumed — listening for wake phrases"
          );
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: "RESONANCE_AGENT_STATE_CHANGED" }, "*");
          }
        } else {
          if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: "RESONANCE_TOGGLE_MUTE", action: targetAction }, "*");
          }
          showToast(nextMuted ? "Mute signal dispatched" : "Listen signal dispatched");
        }
      } catch (e) {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage({ type: "RESONANCE_TOGGLE_MUTE", action: targetAction }, "*");
        }
        showToast(nextMuted ? "Mute signal dispatched to shell" : "Listen signal dispatched to shell");
      } finally {
        setTimeout(() => {
          agentWakeState.muteBusy = false;
          btnBotMute.disabled = !agentWakeState.online;
          if (!window.__RESONANCE_PARENT_CONNECTED) {
            pollAgentState();
          }
        }, 600);
      }
    });
  }
}
