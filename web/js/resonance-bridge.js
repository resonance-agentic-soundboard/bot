/**
 * Resonance Bridge: Zero-dependency theme & endpoint sync for Bot submodule.
 * Shared protocol contract across all standalone Resonance module containers.
 */
(function initResonanceBridge(hooks) {
  window.__RESONANCE_PARENT_CONNECTED = false;

  const isEmbedded = () => Boolean(window.parent && window.parent !== window);

  const applyThemeTokens = (theme) => {
    if (!theme || typeof theme !== "object") return;
    const root = document.documentElement;
    for (const [token, value] of Object.entries(theme)) {
      if (token.startsWith("--") && typeof value === "string") {
        root.style.setProperty(token, value);
      }
    }
  };

  const applyEndpoints = (endpoints) => {
    if (!endpoints || typeof endpoints !== "object") return;
    window.__RESONANCE_ENDPOINTS = Object.assign(
      window.__RESONANCE_ENDPOINTS || {},
      endpoints
    );
  };

  if (typeof hooks?.onInit === "function") {
    hooks.onInit({ isEmbedded });
  }

  window.addEventListener("message", (event) => {
    const data = event.data;
    if (!data || typeof data !== "object") return;

    if (data.type === "RESONANCE_SYNC") {
      window.__RESONANCE_PARENT_CONNECTED = true;
      applyThemeTokens(data.theme);
      applyEndpoints(data.endpoints);
      if (data.agent && typeof data.agent === "object") {
        window.__RESONANCE_AGENT_STATE = data.agent;
      }
      if (data.stream && typeof data.stream === "object") {
        window.__RESONANCE_STREAM_STATE = data.stream;
      }
      if (typeof hooks?.onSync === "function") {
        hooks.onSync(data);
      }
      window.dispatchEvent(new CustomEvent("resonance:sync", { detail: data }));
      if (data.agent && typeof data.agent === "object") {
        window.dispatchEvent(new CustomEvent("resonance:agent_state", { detail: data.agent }));
      }
      if (data.stream && typeof data.stream === "object") {
        window.dispatchEvent(new CustomEvent("resonance:stream_state", { detail: data.stream }));
      }
      return;
    }

    if (data.type === "RESONANCE_AGENT_STATE" && data.agent && typeof data.agent === "object") {
      window.__RESONANCE_PARENT_CONNECTED = true;
      window.__RESONANCE_AGENT_STATE = data.agent;
      window.dispatchEvent(new CustomEvent("resonance:agent_state", { detail: data.agent }));
      return;
    }

    if (data.type === "RESONANCE_STREAM_STATE" && data.stream && typeof data.stream === "object") {
      window.__RESONANCE_PARENT_CONNECTED = true;
      window.__RESONANCE_STREAM_STATE = data.stream;
      window.dispatchEvent(new CustomEvent("resonance:stream_state", { detail: data.stream }));
      return;
    }

    if (data.type === "RESONANCE_STREAM_LEVEL" && data.level && typeof data.level === "object") {
      window.dispatchEvent(new CustomEvent("resonance:stream_level", { detail: data.level }));
      return;
    }

    if (typeof hooks?.onMessage === "function") {
      hooks.onMessage(data);
    }
  });

  if (isEmbedded()) {
    try {
      window.parent.postMessage({ type: "RESONANCE_MODULE_READY" }, "*");
    } catch (e) {}
  }
})({});
