export const BOT_STATE = {
  lastBotHealth: null,
  lastLoadedBotConfig: null,
  lastGuildSignature: null,
};

export function getApiBase() {
  if (window.__RESONANCE_ENDPOINTS && window.__RESONANCE_ENDPOINTS.bot) {
    return window.__RESONANCE_ENDPOINTS.bot.replace(/\/+$/, "");
  }
  const origin = window.location.origin.replace(/\/+$/, "");
  if (window.location.protocol === "https:" || window.location.pathname.startsWith("/modules/")) {
    return `${origin}/proxy/bot`;
  }
  const host = window.location.hostname || "127.0.0.1";
  if (window.location.port === "8440") {
    return `http://${host}:8443`;
  }
  return origin;
}

export function getAgentApiBase() {
  if (window.__RESONANCE_ENDPOINTS && window.__RESONANCE_ENDPOINTS.agent) {
    return window.__RESONANCE_ENDPOINTS.agent.replace(/\/+$/, "");
  }
  if (window.location.protocol === "https:" || window.location.pathname.startsWith("/modules/")) {
    return `${window.location.origin.replace(/\/+$/, "")}/proxy/agent`;
  }
  const host = window.location.hostname || "127.0.0.1";
  return `http://${host}:8444`;
}

export function showToast(msg, duration = 3000) {
  const toast = document.getElementById("toast");
  if (!toast) return;
  toast.textContent = msg;
  toast.style.display = "block";
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => {
    toast.style.display = "none";
  }, duration);
}
