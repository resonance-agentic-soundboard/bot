import { BOT_STATE, getApiBase, showToast } from "./state.js";

let renderStreamCardFn = () => {};

export function refreshBrowserStreamCard() {
  renderStreamCardFn();
}

export function initBrowserAudioCard() {
  const statusBadge = document.getElementById("streamStatusBadge");
  const readinessBanner = document.getElementById("streamReadinessBanner");
  const sourceSelect = document.getElementById("selectStreamSource");
  const deviceRow = document.getElementById("streamDeviceRow");
  const deviceSelect = document.getElementById("selectStreamDevice");
  const deviceHint = document.getElementById("streamDeviceHint");
  const refreshDevicesBtn = document.getElementById("btnRefreshStreamDevices");
  const deviceTip = document.getElementById("streamDeviceTip");
  const toggleBtn = document.getElementById("btnStreamToggle");
  const muteBtn = document.getElementById("btnStreamMute");
  const volSlider = document.getElementById("sliderBrowserStreamVol");
  const volLabel = document.getElementById("labelBrowserStreamVol");
  const levelFill = document.getElementById("streamLevelFill");
  const levelDb = document.getElementById("streamLevelDb");
  const bufferMsEl = document.getElementById("streamBufferMs");
  const packetsEl = document.getElementById("streamPacketsSent");
  const droppedEl = document.getElementById("streamDroppedFrames");

  if (!toggleBtn) return;

  function getParentShell() {
    try {
      if (window.parent && window.parent !== window && window.parent.shell && window.parent.shell.browserAudio) {
        return window.parent.shell;
      }
    } catch (e) {}
    return null;
  }

  let localRedirector = null;
  let currentStreamState = window.__RESONANCE_STREAM_STATE || null;

  if (sourceSelect && typeof window.BrowserAudioRedirector?.getPreferredSource === "function") {
    sourceSelect.value = window.BrowserAudioRedirector.getPreferredSource();
  }

  function ensureLocalRedirector() {
    if (!localRedirector && typeof window.BrowserAudioRedirector === "function") {
      localRedirector = new window.BrowserAudioRedirector({
        onStateChange: (snap) => {
          currentStreamState = snap;
          renderStreamCard();
        },
        onLevel: (lvl) => {
          renderStreamLevel(lvl);
        },
      });
    }
    return localRedirector;
  }

  function getActiveSnapshot() {
    const parentShell = getParentShell();
    if (parentShell?.browserAudio) {
      return parentShell.browserAudio.getSnapshot();
    }
    if (currentStreamState) {
      return currentStreamState;
    }
    if (localRedirector) {
      return localRedirector.getSnapshot();
    }
    const caps = typeof window.BrowserAudioRedirector === "function"
      ? window.BrowserAudioRedirector.getCapabilities()
      : { isSecureContext: window.isSecureContext, hasDisplayMedia: false, hasUserMedia: false, isFirefox: false, supported: false };
    const preferredSource = typeof window.BrowserAudioRedirector?.getPreferredSource === "function"
      ? window.BrowserAudioRedirector.getPreferredSource()
      : "display";
    const preferredDeviceId = typeof window.BrowserAudioRedirector?.getPreferredDeviceId === "function"
      ? window.BrowserAudioRedirector.getPreferredDeviceId()
      : "default";
    const preferredDeviceLabel = typeof window.BrowserAudioRedirector?.getPreferredDeviceLabel === "function"
      ? window.BrowserAudioRedirector.getPreferredDeviceLabel()
      : "System Default Audio Input";
    return {
      status: "idle",
      active: false,
      muted: false,
      sourceType: preferredSource,
      deviceId: preferredDeviceId,
      deviceLabel: preferredDeviceLabel,
      rms: 0,
      db: -60,
      bufferedMs: 0,
      droppedFrames: 0,
      packetsSent: 0,
      vcConnected: false,
      channelName: null,
      error: null,
      ...caps,
    };
  }

  function getSelectedSource(snap) {
    if (sourceSelect && sourceSelect.value) {
      return sourceSelect.value;
    }
    return snap?.sourceType || window.BrowserAudioRedirector?.getPreferredSource?.() || "display";
  }

  function getSelectedDevice() {
    if (deviceSelect && deviceSelect.selectedOptions && deviceSelect.selectedOptions[0]) {
      const opt = deviceSelect.selectedOptions[0];
      return {
        deviceId: opt.value || "default",
        deviceLabel: opt.dataset.rawLabel || opt.textContent || "System Default Audio Input",
      };
    }
    return {
      deviceId: window.BrowserAudioRedirector?.getPreferredDeviceId?.() || "default",
      deviceLabel: window.BrowserAudioRedirector?.getPreferredDeviceLabel?.() || "System Default Audio Input",
    };
  }

  function syncDeviceRowVisibility(sourceType, snap) {
    if (!deviceRow) return;
    const show = sourceType === "virtual_cable";
    deviceRow.style.display = show ? "block" : "none";
    if (deviceTip && snap) {
      deviceTip.style.display = snap.isMac || snap.isFirefox ? "block" : "none";
    }
  }

  async function loadInputDevices({ requestPermission = false } = {}) {
    if (!deviceSelect || typeof window.BrowserAudioRedirector?.listAudioInputDevices !== "function") {
      return;
    }
    try {
      const result = await window.BrowserAudioRedirector.listAudioInputDevices({ requestPermission });
      if (result.error) {
        if (deviceHint) deviceHint.textContent = result.error;
        return;
      }

      const savedId = window.BrowserAudioRedirector.getPreferredDeviceId();
      deviceSelect.innerHTML = "";

      const defaultOpt = document.createElement("option");
      defaultOpt.value = "default";
      defaultOpt.textContent = "System Default Audio Input";
      defaultOpt.dataset.rawLabel = "System Default Audio Input";
      deviceSelect.appendChild(defaultOpt);

      const seen = new Set(["default"]);
      for (const dev of result.devices) {
        if (!dev.deviceId || seen.has(dev.deviceId)) continue;
        seen.add(dev.deviceId);
        const opt = document.createElement("option");
        opt.value = dev.deviceId;
        opt.dataset.rawLabel = dev.rawLabel || dev.label;
        opt.textContent = dev.isVirtual ? `${dev.label} [Loopback]` : dev.label;
        deviceSelect.appendChild(opt);
      }

      if (savedId && seen.has(savedId)) {
        deviceSelect.value = savedId;
      } else {
        deviceSelect.value = "default";
      }

      const virtualCount = result.devices.filter((d) => d.isVirtual).length;
      if (deviceHint) {
        if (!result.labelsUnlocked && result.devices.length > 0) {
          deviceHint.textContent = "Click Unlock Names to reveal device labels";
        } else if (result.devices.length === 0) {
          deviceHint.textContent = "No audio input devices found";
        } else if (virtualCount > 0) {
          deviceHint.textContent = `${result.devices.length} inputs (${virtualCount} virtual/loopback)`;
        } else {
          deviceHint.textContent = `${result.devices.length} audio inputs`;
        }
      }
      if (refreshDevicesBtn) {
        refreshDevicesBtn.textContent = !result.labelsUnlocked && result.devices.length > 0
          ? "Unlock Names"
          : "Refresh Devices";
      }

      const selected = getSelectedDevice();
      window.BrowserAudioRedirector.setPreferredDevice(selected.deviceId, selected.deviceLabel);
      renderStreamCard();
    } catch (err) {
      if (deviceHint) {
        deviceHint.textContent = "Permission blocked or unavailable";
      }
      if (requestPermission) {
        showToast(err?.message || "Could not unlock audio input devices", 4500);
      }
    }
  }

  function renderStreamLevel(lvl) {
    if (!lvl) return;
    const rms = Number(lvl.rms || 0);
    const db = typeof lvl.db === "number" ? lvl.db : -60;
    const norm = Math.max(0, Math.min(1, (db + 60) / 60));
    if (levelFill) {
      levelFill.style.transform = `scaleX(${rms > 0.0005 ? norm.toFixed(3) : 0})`;
    }
    if (levelDb) {
      levelDb.textContent = `${db} dB`;
    }
    if (bufferMsEl && typeof lvl.bufferedMs === "number") {
      bufferMsEl.textContent = `${lvl.bufferedMs} ms`;
    }
    if (packetsEl && typeof lvl.packetsSent === "number") {
      packetsEl.textContent = String(lvl.packetsSent);
    }
    if (droppedEl && typeof lvl.droppedFrames === "number") {
      droppedEl.textContent = String(lvl.droppedFrames);
    }
  }

  function renderStreamCard() {
    const snap = getActiveSnapshot();
    const health = BOT_STATE.lastBotHealth;
    const botOnline = Boolean(health);
    const vcConnected = Boolean(health?.vcConnected || snap.vcConnected);
    const remoteActive = Boolean(health?.browserStreamActive);
    const busy = Boolean(snap.active || snap.status === "requesting" || snap.status === "connecting");

    const activeSource = snap.active && snap.sourceType ? snap.sourceType : getSelectedSource(snap);
    if (sourceSelect && sourceSelect.value !== activeSource) {
      sourceSelect.value = activeSource;
    }
    if (sourceSelect) {
      sourceSelect.disabled = busy;
    }
    if (deviceSelect) {
      deviceSelect.disabled = busy;
    }
    if (refreshDevicesBtn) {
      refreshDevicesBtn.disabled = busy;
    }
    syncDeviceRowVisibility(activeSource, snap);

    const selectedDevice = getSelectedDevice();
    const channelLabel = snap.channelName || health?.channelName || "VC";

    if (snap.active) {
      toggleBtn.disabled = false;
      toggleBtn.className = "btn btn-danger";
      toggleBtn.textContent = "Stop Streaming";
      muteBtn.disabled = false;
      muteBtn.className = snap.muted ? "btn btn-warn" : "btn";
      muteBtn.textContent = snap.muted ? "Unmute Stream" : "Mute Stream";

      const srcDesc = snap.sourceType === "virtual_cable"
        ? `from "${snap.deviceLabel || selectedDevice.deviceLabel}"`
        : "from browser tab/system";

      if (snap.muted) {
        statusBadge.className = "badge warn";
        statusBadge.textContent = "Muted";
        readinessBanner.className = "diag-banner warn";
        readinessBanner.textContent = `Stream capture is paused/muted while connected to #${channelLabel}. Click Unmute Stream to resume audio transmission.`;
      } else {
        statusBadge.className = "badge ok";
        statusBadge.textContent = `Live → #${channelLabel}`;
        readinessBanner.className = "diag-banner ok";
        readinessBanner.textContent = `Streaming 48 kHz stereo PCM ${srcDesc} into Discord voice channel #${channelLabel}. Remains active while switching Resonance tabs.`;
      }

      renderStreamLevel({
        rms: snap.rms || 0,
        db: typeof snap.db === "number" ? snap.db : -60,
        bufferedMs: snap.bufferedMs || 0,
        packetsSent: snap.packetsSent || 0,
        droppedFrames: snap.droppedFrames || 0,
      });
      return;
    }

    muteBtn.disabled = true;
    muteBtn.className = "btn";
    muteBtn.textContent = "Mute Stream";
    renderStreamLevel({
      rms: 0,
      db: -60,
      bufferedMs: remoteActive ? (health?.browserStreamBufferedMs || 0) : 0,
      packetsSent: remoteActive ? (health?.browserStreamPackets || 0) : (snap.packetsSent || 0),
      droppedFrames: remoteActive ? (health?.browserStreamDroppedFrames || 0) : (snap.droppedFrames || 0),
    });

    if (snap.status === "requesting" || snap.status === "connecting") {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-sky";
      toggleBtn.textContent = snap.status === "requesting" ? "Waiting for Permission..." : "Connecting...";
      statusBadge.className = "badge warn";
      statusBadge.textContent = snap.status === "requesting" ? "Authorize Audio" : "Connecting...";
      readinessBanner.className = "diag-banner";
      readinessBanner.textContent = activeSource === "virtual_cable"
        ? `Allow audio input access in the browser prompt to start streaming from "${selectedDevice.deviceLabel}".`
        : "Choose a browser tab or screen in the browser prompt and make sure 'Share tab audio' or 'Share system audio' is enabled.";
      return;
    }

    if (!snap.isSecureContext) {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-primary";
      toggleBtn.textContent = "Start Streaming";
      statusBadge.className = "badge danger";
      statusBadge.textContent = "HTTPS Required";
      readinessBanner.className = "diag-banner danger";
      readinessBanner.textContent = "Browser audio capture requires a secure context (https:// or http://localhost). Open Resonance over HTTPS or localhost to stream browser audio.";
      return;
    }

    if (activeSource === "display" && !snap.hasDisplayMedia) {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-primary";
      toggleBtn.textContent = "Unsupported Source";
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Use Input Device";
      readinessBanner.className = "diag-banner warn";
      readinessBanner.textContent = "This browser does not expose getDisplayMedia(). Switch Audio Capture Source to 'Virtual Audio Cable / Input Device'.";
      return;
    }

    if (activeSource === "virtual_cable" && !snap.hasUserMedia) {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-primary";
      toggleBtn.textContent = "Unsupported Browser";
      statusBadge.className = "badge danger";
      statusBadge.textContent = "Unsupported";
      readinessBanner.className = "diag-banner danger";
      readinessBanner.textContent = "This browser does not expose navigator.mediaDevices.getUserMedia() for audio input capture.";
      return;
    }

    if (!botOnline) {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-primary";
      toggleBtn.textContent = "Start Streaming";
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Gateway Offline";
      readinessBanner.className = "diag-banner warn";
      readinessBanner.textContent = "Waiting for Discord Bot Gateway connection before browser audio streaming can begin.";
      return;
    }

    if (!vcConnected) {
      toggleBtn.disabled = true;
      toggleBtn.className = "btn btn-primary";
      toggleBtn.textContent = "Start Streaming";
      statusBadge.className = "badge warn";
      statusBadge.textContent = "VC Required";
      readinessBanner.className = "diag-banner warn";
      readinessBanner.textContent = "Bot is not connected to a Discord voice channel. Run /join in your Discord server first.";
      return;
    }

    toggleBtn.disabled = false;
    toggleBtn.className = "btn btn-primary";
    toggleBtn.textContent = remoteActive ? "Take Over Stream" : "Start Streaming";

    if (snap.status === "error" && snap.error) {
      statusBadge.className = "badge danger";
      statusBadge.textContent = "Stream Error";
      readinessBanner.className = "diag-banner danger";
      readinessBanner.textContent = snap.error;
    } else if (remoteActive) {
      statusBadge.className = "badge ok";
      statusBadge.textContent = "External Stream Live";
      readinessBanner.className = "diag-banner ok";
      readinessBanner.textContent = `Another dashboard session is currently streaming audio to #${channelLabel}. Click Take Over Stream to replace it with audio from this browser.`;
    } else if (activeSource === "display" && snap.isFirefox) {
      statusBadge.className = "badge warn";
      statusBadge.textContent = "Firefox Note";
      readinessBanner.className = "diag-banner warn";
      readinessBanner.textContent = "Firefox does not support tab/system audio in screen sharing ('The object can not be found here'). Switch Audio Capture Source to 'Virtual Audio Cable / Input Device' (e.g. BlackHole on macOS) or use Chrome/Edge.";
    } else if (activeSource === "virtual_cable") {
      statusBadge.className = "badge";
      statusBadge.textContent = "Idle";
      readinessBanner.className = "diag-banner";
      readinessBanner.textContent = `Ready to stream 48 kHz stereo PCM from "${selectedDevice.deviceLabel}" into #${channelLabel}. Click Start Streaming to begin.`;
    } else {
      statusBadge.className = "badge";
      statusBadge.textContent = "Idle";
      readinessBanner.className = "diag-banner";
      readinessBanner.textContent = `Ready to stream into #${channelLabel}. Click Start Streaming, pick a browser tab or screen, and enable 'Share tab audio' or 'Share system audio'.`;
    }
  }

  renderStreamCardFn = renderStreamCard;

  sourceSelect?.addEventListener("change", () => {
    const nextSource = sourceSelect.value === "virtual_cable" ? "virtual_cable" : "display";
    window.BrowserAudioRedirector?.setPreferredSource?.(nextSource);
    const parentShell = getParentShell();
    if (parentShell?.browserAudio?.setSelectedSource) {
      parentShell.browserAudio.setSelectedSource(nextSource);
    } else if (localRedirector?.setSelectedSource) {
      localRedirector.setSelectedSource(nextSource);
    }
    if (nextSource === "virtual_cable") {
      loadInputDevices({ requestPermission: false });
    }
    renderStreamCard();
  });

  deviceSelect?.addEventListener("change", () => {
    const dev = getSelectedDevice();
    window.BrowserAudioRedirector?.setPreferredDevice?.(dev.deviceId, dev.deviceLabel);
    const parentShell = getParentShell();
    if (parentShell?.browserAudio?.setSelectedDevice) {
      parentShell.browserAudio.setSelectedDevice(dev.deviceId, dev.deviceLabel);
    } else if (localRedirector?.setSelectedDevice) {
      localRedirector.setSelectedDevice(dev.deviceId, dev.deviceLabel);
    }
    renderStreamCard();
  });

  refreshDevicesBtn?.addEventListener("click", async () => {
    refreshDevicesBtn.disabled = true;
    try {
      await loadInputDevices({ requestPermission: true });
      showToast("Audio input device list updated");
    } finally {
      const snap = getActiveSnapshot();
      const busy = Boolean(snap.active || snap.status === "requesting" || snap.status === "connecting");
      refreshDevicesBtn.disabled = busy;
    }
  });

  if (navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === "function") {
    navigator.mediaDevices.addEventListener("devicechange", () => {
      loadInputDevices({ requestPermission: false });
    });
  }

  toggleBtn.addEventListener("click", () => {
    const snap = getActiveSnapshot();
    const parentShell = getParentShell();
    const sourceType = getSelectedSource(snap);
    const dev = getSelectedDevice();
    const vol = volSlider ? parseFloat(volSlider.value) : 1.0;

    if (snap.active) {
      if (parentShell) {
        parentShell.stopBrowserStream();
      } else if (window.__RESONANCE_PARENT_CONNECTED && window.parent !== window) {
        window.parent.postMessage({ type: "RESONANCE_STREAM_STOP" }, "*");
      } else {
        localRedirector?.stop("user_stop");
      }
      return;
    }

    const startOpts = {
      botUrl: getApiBase(),
      sourceType,
      deviceId: dev.deviceId,
      deviceLabel: dev.deviceLabel,
      volume: vol,
    };

    if (parentShell) {
      parentShell
        .startBrowserStream(startOpts)
        .then(() => {
          if (sourceType === "virtual_cable") {
            loadInputDevices({ requestPermission: false });
          }
        })
        .catch((err) => {
          if (!(sourceType === "display" && (err?.name === "NotAllowedError" || err?.name === "AbortError"))) {
            showToast(err?.message || "Failed to start browser audio stream", 4500);
          }
        });
      return;
    }

    const r = ensureLocalRedirector();
    if (!r) {
      showToast("Browser audio engine failed to load", 4000);
      return;
    }
    r.start(startOpts)
      .then(() => {
        if (sourceType === "virtual_cable") {
          loadInputDevices({ requestPermission: false });
        }
      })
      .catch((err) => {
        if (!(sourceType === "display" && (err?.name === "NotAllowedError" || err?.name === "AbortError"))) {
          showToast(err?.message || "Failed to start browser audio stream", 4500);
        }
      });
  });

  muteBtn?.addEventListener("click", () => {
    const snap = getActiveSnapshot();
    if (!snap.active) return;
    const nextMuted = !snap.muted;
    const parentShell = getParentShell();
    if (parentShell) {
      parentShell.setBrowserStreamMuted(nextMuted);
    } else if (window.__RESONANCE_PARENT_CONNECTED && window.parent !== window) {
      window.parent.postMessage({ type: "RESONANCE_STREAM_SET_MUTE", muted: nextMuted }, "*");
    } else if (localRedirector) {
      localRedirector.setMuted(nextMuted);
    }
  });

  let streamVolTimer = null;
  volSlider?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    if (volLabel) volLabel.textContent = `${Math.round(val * 100)}%`;

    const parentShell = getParentShell();
    if (parentShell) {
      parentShell.setBrowserStreamVolume(val);
    } else if (window.__RESONANCE_PARENT_CONNECTED && window.parent !== window) {
      window.parent.postMessage({ type: "RESONANCE_STREAM_SET_VOLUME", volume: val }, "*");
    } else if (localRedirector) {
      localRedirector.setVolume(val);
    }

    clearTimeout(streamVolTimer);
    streamVolTimer = setTimeout(async () => {
      try {
        await fetch(`${getApiBase()}/api/config`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ browser_stream_volume: val }),
        });
        showToast(`Browser stream gain set to ${Math.round(val * 100)}%`);
      } catch (err) {}
    }, 250);
  });

  window.addEventListener("resonance:stream_state", (e) => {
    currentStreamState = e.detail;
    renderStreamCard();
  });

  window.addEventListener("resonance:stream_level", (e) => {
    renderStreamLevel(e.detail);
  });

  if (getSelectedSource(getActiveSnapshot()) === "virtual_cable") {
    loadInputDevices({ requestPermission: false });
  }
  renderStreamCard();
}
