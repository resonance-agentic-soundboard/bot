/**
 * Shared Browser Audio Redirect Engine for Resonance Shell & Bot Gateway.
 * Captures browser tab/screen/system audio via getDisplayMedia, encodes
 * 48kHz 16-bit stereo PCM frames via AudioWorklet (with ScriptProcessor fallback),
 * and streams over WebSocket to the Bot Gateway's SoundboardMixer.
 */
(function (global) {
  const TARGET_SAMPLE_RATE = 48000;
  const CHANNELS = 2;
  const FRAME_SAMPLES = 960; // 20ms @ 48kHz per channel

  const STORAGE_SOURCE_KEY = "resonance_stream_source";
  const STORAGE_DEVICE_ID_KEY = "resonance_stream_device_id";
  const STORAGE_DEVICE_LABEL_KEY = "resonance_stream_device_label";

  const VIRTUAL_DEVICE_REGEX = /blackhole|soundflower|loopback|cable|vb-audio|voicemeeter|monitor|virtual|aggregate|multi-output|stereo mix/i;

  const AUDIO_SOURCES = [
    {
      id: "virtual_cable",
      label: "Virtual Audio Cable / Input Device",
      enabled: true,
      description: "Captures audio from a virtual loopback cable (e.g. BlackHole, VB-Cable), system monitor, or microphone.",
    },
    {
      id: "display",
      label: "Browser Tab / System Audio",
      enabled: true,
      description: "Captures audio from a browser tab, window, or system output via screen/tab share (Chromium/Edge).",
    },
  ];

  const WORKLET_CODE = `
class ResonancePcmProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.inputRate = opts.inputRate || sampleRate || 48000;
    this.targetRate = 48000;
    this.frameSamples = 960;
    this.leftBuf = new Float32Array(this.frameSamples);
    this.rightBuf = new Float32Array(this.frameSamples);
    this.writeIdx = 0;
    this.ratio = this.inputRate / this.targetRate;
    this.resamplePos = 0;
    this.prevL = 0;
    this.prevR = 0;
  }

  _emitFrame() {
    const out = new Int16Array(this.frameSamples * 2);
    let sumSq = 0;
    let peak = 0;
    for (let i = 0; i < this.frameSamples; i++) {
      let l = this.leftBuf[i];
      let r = this.rightBuf[i];
      if (l > 1) l = 1; else if (l < -1) l = -1;
      if (r > 1) r = 1; else if (r < -1) r = -1;
      const absL = l < 0 ? -l : l;
      const absR = r < 0 ? -r : r;
      if (absL > peak) peak = absL;
      if (absR > peak) peak = absR;
      sumSq += (l * l + r * r) * 0.5;
      out[i * 2] = l < 0 ? (l * 32768) | 0 : (l * 32767) | 0;
      out[i * 2 + 1] = r < 0 ? (r * 32768) | 0 : (r * 32767) | 0;
    }
    const rms = Math.sqrt(sumSq / this.frameSamples);
    this.port.postMessage({ buffer: out.buffer, rms, peak }, [out.buffer]);
    this.writeIdx = 0;
  }

  _pushSample(l, r) {
    this.leftBuf[this.writeIdx] = l;
    this.rightBuf[this.writeIdx] = r;
    this.writeIdx++;
    if (this.writeIdx >= this.frameSamples) {
      this._emitFrame();
    }
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || input.length === 0) {
      return true;
    }
    const ch0 = input[0];
    const ch1 = input.length > 1 ? input[1] : ch0;
    if (!ch0 || ch0.length === 0) {
      return true;
    }

    if (this.inputRate === this.targetRate) {
      for (let i = 0; i < ch0.length; i++) {
        this._pushSample(ch0[i], ch1[i]);
      }
    } else {
      const len = ch0.length;
      while (this.resamplePos < len) {
        const idx0 = Math.floor(this.resamplePos);
        const frac = this.resamplePos - idx0;
        const l0 = idx0 >= 0 ? ch0[idx0] : this.prevL;
        const r0 = idx0 >= 0 ? ch1[idx0] : this.prevR;
        const l1 = idx0 + 1 < len ? ch0[idx0 + 1] : ch0[len - 1];
        const r1 = idx0 + 1 < len ? ch1[idx0 + 1] : ch1[len - 1];
        this._pushSample(l0 + (l1 - l0) * frac, r0 + (r1 - r0) * frac);
        this.resamplePos += this.ratio;
      }
      this.resamplePos -= len;
      this.prevL = ch0[len - 1];
      this.prevR = ch1[len - 1];
    }
    return true;
  }
}
registerProcessor("resonance-pcm-processor", ResonancePcmProcessor);
`;

  function buildWsUrl(botBaseUrl) {
    const raw = String(botBaseUrl || "").trim().replace(/\/+$/, "");
    let base = raw;
    if (!base) {
      const origin = global.location?.origin || "http://127.0.0.1:8443";
      base = origin.replace(/\/+$/, "");
    }
    const wsBase = base.replace(/^https:\/\//i, "wss://").replace(/^http:\/\//i, "ws://");
    if (/\/api\/bot$/i.test(wsBase)) {
      return `${wsBase}/ws/browser-audio`;
    }
    return `${wsBase}/ws/browser-audio`;
  }

  function rmsToDb(rms) {
    if (!rms || rms <= 0.00001) return -60;
    const db = 20 * Math.log10(rms);
    return Math.max(-60, Math.min(0, Math.round(db)));
  }

  function safeStorageGet(key) {
    try {
      return global.localStorage ? global.localStorage.getItem(key) : null;
    } catch (e) {
      return null;
    }
  }

  function safeStorageSet(key, val) {
    try {
      if (!global.localStorage) return;
      if (val === null || val === undefined || val === "") {
        global.localStorage.removeItem(key);
      } else {
        global.localStorage.setItem(key, String(val));
      }
    } catch (e) {}
  }

  function formatCaptureError(err, sourceType, caps, hadExplicitDevice = false) {
    const name = err?.name || "";
    const rawMsg = String(err?.message || "").trim();

    if (sourceType === "display") {
      if (name === "NotFoundError") {
        if (caps.isFirefox) {
          return "Firefox does not support capturing tab or system audio via screen sharing ('The object can not be found here'). Switch Audio Capture Source to 'Virtual Audio Cable / Input Device' (e.g. BlackHole on macOS) or open Resonance in Chrome/Edge.";
        }
        return "No audio-capable screen, window, or tab source was found. Try sharing a browser tab with 'Share tab audio' checked, or switch to 'Virtual Audio Cable / Input Device'.";
      }
      if (name === "NotReadableError") {
        return "Could not capture audio from the selected display source. On macOS, check Screen & System Audio Recording permissions in System Settings -> Privacy & Security, or use Virtual Audio Cable.";
      }
      if (name === "OverconstrainedError") {
        return "Browser rejected the display audio constraints. Try switching to 'Virtual Audio Cable / Input Device' or sharing a browser tab.";
      }
      return rawMsg || "Failed to capture browser tab or system audio.";
    }

    if (name === "NotFoundError" || name === "OverconstrainedError") {
      if (hadExplicitDevice) {
        return "Selected audio input device was not found or is disconnected. Click Refresh Devices or choose another input device.";
      }
      return "No microphone or virtual audio cable input device was detected by the browser.";
    }
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      return "Audio input permission was dismissed or blocked. Allow audio input access for this site in your browser's address bar permissions, then try again.";
    }
    if (name === "NotReadableError" || name === "AbortError") {
      return "Could not open the selected audio input device (it may be in use exclusively by another app or unavailable).";
    }
    return rawMsg || "Failed to capture audio from the selected input device.";
  }

  class BrowserAudioRedirector {
    constructor(options = {}) {
      this._onStateChange = typeof options.onStateChange === "function" ? options.onStateChange : null;
      this._onLevel = typeof options.onLevel === "function" ? options.onLevel : null;
      this._ws = null;
      this._stream = null;
      this._audioCtx = null;
      this._sourceNode = null;
      this._workletNode = null;
      this._fallbackNode = null;
      this._muteGainNode = null;
      this._workletUrl = null;
      this._stopping = false;
      this._attemptId = 0;

      this._state = {
        status: "idle", // idle | requesting | connecting | live | error
        active: false,
        muted: false,
        sourceType: BrowserAudioRedirector.getPreferredSource(),
        deviceId: BrowserAudioRedirector.getPreferredDeviceId(),
        deviceLabel: BrowserAudioRedirector.getPreferredDeviceLabel(),
        volume: 1.0,
        rms: 0,
        peak: 0,
        db: -60,
        bufferedMs: 0,
        droppedFrames: 0,
        packetsSent: 0,
        vcConnected: false,
        channelName: null,
        error: null,
      };
    }

    static getSources() {
      return AUDIO_SOURCES.slice();
    }

    static getCapabilities() {
      const secure = Boolean(global.isSecureContext);
      const md = global.navigator && global.navigator.mediaDevices;
      const hasDisplayMedia = Boolean(md && typeof md.getDisplayMedia === "function");
      const hasUserMedia = Boolean(md && typeof md.getUserMedia === "function");
      const hasEnumerateDevices = Boolean(md && typeof md.enumerateDevices === "function");
      const ua = String(global.navigator?.userAgent || "");
      const isFirefox = /firefox/i.test(ua);
      const isMac = /macintosh|mac os x/i.test(ua);
      return {
        isSecureContext: secure,
        hasDisplayMedia,
        hasUserMedia,
        hasEnumerateDevices,
        isFirefox,
        isMac,
        supported: secure && (hasDisplayMedia || hasUserMedia),
      };
    }

    static getPreferredSource() {
      const saved = safeStorageGet(STORAGE_SOURCE_KEY);
      if (saved === "display" || saved === "virtual_cable") {
        return saved;
      }
      const caps = BrowserAudioRedirector.getCapabilities();
      if (caps.isFirefox && caps.hasUserMedia) {
        return "virtual_cable";
      }
      return caps.hasDisplayMedia ? "display" : "virtual_cable";
    }

    static setPreferredSource(sourceType) {
      const normalized = sourceType === "virtual_cable" ? "virtual_cable" : "display";
      safeStorageSet(STORAGE_SOURCE_KEY, normalized);
      return normalized;
    }

    static getPreferredDeviceId() {
      return safeStorageGet(STORAGE_DEVICE_ID_KEY) || "default";
    }

    static getPreferredDeviceLabel() {
      return safeStorageGet(STORAGE_DEVICE_LABEL_KEY) || "System Default Audio Input";
    }

    static setPreferredDevice(deviceId, deviceLabel) {
      const id = String(deviceId || "default").trim() || "default";
      const label = String(deviceLabel || "").trim() || (id === "default" ? "System Default Audio Input" : "Audio Input Device");
      safeStorageSet(STORAGE_DEVICE_ID_KEY, id);
      safeStorageSet(STORAGE_DEVICE_LABEL_KEY, label);
      return { deviceId: id, deviceLabel: label };
    }

    static async listAudioInputDevices({ requestPermission = false } = {}) {
      const caps = BrowserAudioRedirector.getCapabilities();
      if (!caps.isSecureContext) {
        return {
          devices: [],
          labelsUnlocked: false,
          error: "HTTPS or localhost is required to list audio devices.",
        };
      }
      if (!caps.hasEnumerateDevices) {
        return {
          devices: [],
          labelsUnlocked: false,
          error: "Browser does not support mediaDevices.enumerateDevices().",
        };
      }

      if (requestPermission && caps.hasUserMedia) {
        let probeStream = null;
        try {
          probeStream = await global.navigator.mediaDevices.getUserMedia({
            audio: {
              echoCancellation: false,
              noiseSuppression: false,
              autoGainControl: false,
            },
            video: false,
          });
        } catch (err) {
          throw new Error(formatCaptureError(err, "virtual_cable", caps, false));
        } finally {
          if (probeStream) {
            try {
              probeStream.getTracks().forEach((t) => t.stop());
            } catch (e) {}
          }
        }
      }

      const all = await global.navigator.mediaDevices.enumerateDevices();
      const inputs = (Array.isArray(all) ? all : []).filter((d) => d && d.kind === "audioinput");
      const labelsUnlocked = inputs.some((d) => Boolean(d.label && d.label.trim()));
      const devices = inputs.map((d, idx) => {
        const rawLabel = (d.label || "").trim();
        const isVirtual = Boolean(rawLabel && VIRTUAL_DEVICE_REGEX.test(rawLabel));
        return {
          deviceId: d.deviceId || `input-${idx}`,
          label: rawLabel || `Audio Input #${idx + 1} (grant access to view name)`,
          rawLabel,
          groupId: d.groupId || "",
          isVirtual,
        };
      });

      return {
        devices,
        labelsUnlocked,
        error: null,
      };
    }

    getSnapshot() {
      const caps = BrowserAudioRedirector.getCapabilities();
      return {
        ...this._state,
        ...caps,
        sources: BrowserAudioRedirector.getSources(),
      };
    }

    setSelectedSource(sourceType) {
      const normalized = BrowserAudioRedirector.setPreferredSource(sourceType);
      this._state.sourceType = normalized;
      if (this._state.status === "error") {
        this._state.status = "idle";
        this._state.error = null;
      }
      this._emitState();
      return normalized;
    }

    setSelectedDevice(deviceId, deviceLabel) {
      const saved = BrowserAudioRedirector.setPreferredDevice(deviceId, deviceLabel);
      this._state.deviceId = saved.deviceId;
      this._state.deviceLabel = saved.deviceLabel;
      if (this._state.status === "error") {
        this._state.status = "idle";
        this._state.error = null;
      }
      this._emitState();
      return saved;
    }

    clearError() {
      if (this._state.status === "error" || this._state.error) {
        this._state.status = "idle";
        this._state.error = null;
        this._emitState();
      }
    }

    _emitState() {
      if (this._onStateChange) {
        try {
          this._onStateChange(this.getSnapshot());
        } catch (e) {}
      }
    }

    _emitLevel(rms, peak) {
      const db = rmsToDb(rms);
      this._state.rms = rms;
      this._state.peak = peak;
      this._state.db = db;
      if (this._onLevel) {
        try {
          this._onLevel({
            rms,
            peak,
            db,
            bufferedMs: this._state.bufferedMs,
            packetsSent: this._state.packetsSent,
            droppedFrames: this._state.droppedFrames,
          });
        } catch (e) {}
      }
    }

    start({ botUrl, sourceType, deviceId, deviceLabel, volume = 1.0 } = {}) {
      const caps = BrowserAudioRedirector.getCapabilities();
      const targetSource = sourceType === "virtual_cable" || sourceType === "display"
        ? sourceType
        : BrowserAudioRedirector.getPreferredSource();
      const targetDeviceId = deviceId !== undefined && deviceId !== null
        ? String(deviceId).trim() || "default"
        : BrowserAudioRedirector.getPreferredDeviceId();
      const targetDeviceLabel = deviceLabel
        ? String(deviceLabel).trim()
        : BrowserAudioRedirector.getPreferredDeviceLabel();

      if (!caps.isSecureContext) {
        const msg = "Browser audio capture requires HTTPS or localhost (secure context).";
        this._state.status = "error";
        this._state.error = msg;
        this._emitState();
        return Promise.reject(new Error(msg));
      }

      if (targetSource === "display" && !caps.hasDisplayMedia) {
        const msg = "This browser does not support tab/system audio capture (getDisplayMedia). Switch to 'Virtual Audio Cable / Input Device'.";
        this._state.status = "error";
        this._state.error = msg;
        this._emitState();
        return Promise.reject(new Error(msg));
      }

      if (targetSource === "virtual_cable" && !caps.hasUserMedia) {
        const msg = "This browser does not expose navigator.mediaDevices.getUserMedia() for audio input capture.";
        this._state.status = "error";
        this._state.error = msg;
        this._emitState();
        return Promise.reject(new Error(msg));
      }

      if (this._state.active || this._state.status === "requesting" || this._state.status === "connecting") {
        return this.stop("restarting").then(() =>
          this.start({
            botUrl,
            sourceType: targetSource,
            deviceId: targetDeviceId,
            deviceLabel: targetDeviceLabel,
            volume,
          })
        );
      }

      BrowserAudioRedirector.setPreferredSource(targetSource);
      if (targetSource === "virtual_cable") {
        BrowserAudioRedirector.setPreferredDevice(targetDeviceId, targetDeviceLabel);
      }

      this._stopping = false;
      const attemptId = ++this._attemptId;
      this._state.status = "requesting";
      this._state.sourceType = targetSource;
      this._state.deviceId = targetDeviceId;
      this._state.deviceLabel = targetDeviceLabel;
      const parsedVol = Number(volume);
      this._state.volume = Number.isFinite(parsedVol) ? Math.max(0, Math.min(1.5, parsedVol)) : 1.0;
      this._state.error = null;
      this._state.packetsSent = 0;
      this._state.bufferedMs = 0;
      this._state.droppedFrames = 0;
      this._emitState();

      const hasExplicitDevice = targetSource === "virtual_cable" && targetDeviceId && targetDeviceId !== "default";

      // Invoke capture API synchronously inside the user gesture turn before any await
      let capturePromise;
      try {
        if (targetSource === "virtual_cable") {
          const audioConstraints = {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
            channelCount: { ideal: CHANNELS },
            sampleRate: { ideal: TARGET_SAMPLE_RATE },
          };
          if (hasExplicitDevice) {
            audioConstraints.deviceId = { exact: targetDeviceId };
          }
          capturePromise = global.navigator.mediaDevices.getUserMedia({
            audio: audioConstraints,
            video: false,
          });
        } else {
          capturePromise = global.navigator.mediaDevices.getDisplayMedia({
            video: true,
            audio: {
              echoCancellation: false,
              noiseSuppression: false,
              autoGainControl: false,
            },
          });
        }
      } catch (err) {
        const msg = formatCaptureError(err, targetSource, caps, hasExplicitDevice);
        this._state.status = "error";
        this._state.error = msg;
        this._emitState();
        return Promise.reject(new Error(msg));
      }

      return capturePromise
        .then(async (stream) => {
          if (this._stopping || attemptId !== this._attemptId) {
            stream.getTracks().forEach((t) => t.stop());
            return false;
          }

          // Discard video immediately for display capture; we only pipe audio
          stream.getVideoTracks().forEach((track) => {
            try {
              track.stop();
              stream.removeTrack(track);
            } catch (e) {}
          });

          const audioTracks = stream.getAudioTracks();
          if (!audioTracks || audioTracks.length === 0) {
            stream.getTracks().forEach((t) => t.stop());
            const msg = targetSource === "display"
              ? (caps.isFirefox
                  ? "No audio track was captured. Firefox does not include system/tab audio in screen sharing—switch Audio Capture Source to 'Virtual Audio Cable / Input Device' (e.g. BlackHole on macOS) or use Chrome/Edge."
                  : "No audio track shared. Re-open the picker and enable 'Share tab audio' or 'Share system audio'.")
              : "No audio track was returned by the selected input device.";
            this._state.status = "error";
            this._state.error = msg;
            this._emitState();
            throw new Error(msg);
          }

          const trackLabel = String(audioTracks[0]?.label || "").trim();
          const resolvedDeviceLabel = targetSource === "virtual_cable"
            ? (trackLabel || targetDeviceLabel || "Audio Input")
            : (trackLabel || "Browser Tab / System Audio");
          this._state.deviceLabel = resolvedDeviceLabel;
          if (targetSource === "virtual_cable" && trackLabel) {
            BrowserAudioRedirector.setPreferredDevice(targetDeviceId, trackLabel);
          }

          this._stream = stream;
          audioTracks[0].addEventListener("ended", () => {
            if (this._stream === stream && !this._stopping && attemptId === this._attemptId) {
              this.stop("capture_ended");
            }
          });

          this._state.status = "connecting";
          this._emitState();

          await this._connectAndPipeline({
            botUrl,
            sourceType: targetSource,
            deviceLabel: resolvedDeviceLabel,
            volume: this._state.volume,
            attemptId,
          });
          return true;
        })
        .catch((err) => {
          if (attemptId !== this._attemptId) {
            return false;
          }
          const isDisplayCancel =
            targetSource === "display" &&
            (err?.name === "NotAllowedError" || err?.name === "AbortError");
          this._cleanupResources();
          if (isDisplayCancel && !this._state.error) {
            this._state.status = "idle";
            this._state.active = false;
            this._state.error = null;
          } else {
            const friendly = this._state.error || formatCaptureError(err, targetSource, caps, hasExplicitDevice);
            this._state.status = "error";
            this._state.active = false;
            this._state.error = friendly;
            this._emitState();
            const wrapped = new Error(friendly);
            wrapped.name = err?.name || "CaptureError";
            wrapped.cause = err;
            throw wrapped;
          }
          this._emitState();
          throw err;
        });
    }

    async _connectAndPipeline({ botUrl, sourceType, deviceLabel, volume, attemptId }) {
      const wsUrl = buildWsUrl(botUrl);
      const ws = new WebSocket(wsUrl);
      ws.binaryType = "arraybuffer";
      this._ws = ws;

      await new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
          if (!settled) {
            settled = true;
            reject(new Error("Timed out connecting to Bot Gateway WebSocket."));
          }
        }, 6000);

        ws.onopen = () => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          resolve();
        };

        ws.onerror = () => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          reject(new Error(`Could not connect WebSocket to ${wsUrl}`));
        };

        ws.onclose = (ev) => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            reject(new Error(ev?.reason || "Bot Gateway closed the stream connection."));
          }
        };
      });

      if (this._stopping || attemptId !== this._attemptId || this._ws !== ws) {
        try { ws.close(); } catch (e) {}
        return;
      }

      ws.onmessage = (ev) => {
        if (typeof ev.data !== "string") return;
        let msg = null;
        try {
          msg = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        if (!msg || typeof msg !== "object") return;

        if (msg.type === "status") {
          this._state.vcConnected = Boolean(msg.vcConnected);
          this._state.channelName = msg.channelName || null;
          this._state.bufferedMs = Number(msg.bufferedMs || 0);
          this._state.droppedFrames = Number(msg.droppedFrames || 0);
          if (typeof msg.muted === "boolean") {
            this._state.muted = msg.muted;
          }
          if (msg.error) {
            this._state.error = msg.error;
            if (!msg.active) {
              this._state.status = "error";
              this._state.active = false;
              this._emitState();
              this.stop("server_rejected");
              return;
            }
          }
          this._emitState();
        } else if (msg.type === "stopped" || msg.type === "replaced") {
          const reasonMsg = msg.error || msg.reason || "Stream stopped by Bot Gateway.";
          this._state.error = msg.type === "replaced" || msg.error ? reasonMsg : null;
          this.stop(msg.type);
        }
      };

      ws.onclose = () => {
        if (!this._stopping && attemptId === this._attemptId && this._ws === ws) {
          this.stop("ws_closed");
        }
      };

      ws.send(
        JSON.stringify({
          type: "hello",
          sourceType,
          deviceLabel: deviceLabel || "",
          sampleRate: TARGET_SAMPLE_RATE,
          channels: CHANNELS,
        })
      );
      if (typeof volume === "number") {
        ws.send(JSON.stringify({ type: "volume", volume }));
      }

      const AudioCtx = global.AudioContext || global.webkitAudioContext;
      let ctx;
      try {
        ctx = new AudioCtx({ sampleRate: TARGET_SAMPLE_RATE, latencyHint: "interactive" });
      } catch (e) {
        ctx = new AudioCtx({ latencyHint: "interactive" });
      }
      this._audioCtx = ctx;
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      if (this._stopping || attemptId !== this._attemptId || this._ws !== ws) {
        this._cleanupResources();
        return;
      }

      const srcNode = ctx.createMediaStreamSource(this._stream);
      this._sourceNode = srcNode;

      // Silent sink so Web Audio graph pulls samples without echoing back through local speakers
      const muteGain = ctx.createGain();
      muteGain.gain.value = 0;
      this._muteGainNode = muteGain;

      const sendPcmChunk = (buffer, rms, peak) => {
        if (this._stopping || attemptId !== this._attemptId || this._ws !== ws) return;
        this._emitLevel(this._state.muted ? 0 : rms, this._state.muted ? 0 : peak);
        if (ws.readyState === WebSocket.OPEN && !this._state.muted) {
          ws.send(buffer);
          this._state.packetsSent += 1;
        }
      };

      let workletAttached = false;
      if (ctx.audioWorklet && typeof global.Blob === "function") {
        try {
          const blob = new Blob([WORKLET_CODE], { type: "application/javascript" });
          const url = URL.createObjectURL(blob);
          this._workletUrl = url;
          await ctx.audioWorklet.addModule(url);

          if (this._stopping || attemptId !== this._attemptId || this._ws !== ws) {
            this._cleanupResources();
            return;
          }
          const workletNode = new AudioWorkletNode(ctx, "resonance-pcm-processor", {
            numberOfInputs: 1,
            numberOfOutputs: 1,
            channelCount: CHANNELS,
            processorOptions: { inputRate: ctx.sampleRate },
          });
          this._workletNode = workletNode;
          workletNode.port.onmessage = (event) => {
            const d = event.data;
            if (d && d.buffer) {
              sendPcmChunk(d.buffer, d.rms || 0, d.peak || 0);
            }
          };
          srcNode.connect(workletNode);
          workletNode.connect(muteGain);
          muteGain.connect(ctx.destination);
          workletAttached = true;
        } catch (workletErr) {
          if (this._workletUrl) {
            try { URL.revokeObjectURL(this._workletUrl); } catch (e) {}
            this._workletUrl = null;
          }
        }
      }

      if (!workletAttached) {
        // Fallback for browsers without AudioWorklet (with resampling if ctx.sampleRate !== 48000)
        const proc = ctx.createScriptProcessor(2048, CHANNELS, CHANNELS);
        this._fallbackNode = proc;
        const inputRate = ctx.sampleRate || TARGET_SAMPLE_RATE;
        const ratio = inputRate / TARGET_SAMPLE_RATE;
        let resamplePos = 0;
        let prevL = 0;
        let prevR = 0;
        const accumL = new Float32Array(FRAME_SAMPLES);
        const accumR = new Float32Array(FRAME_SAMPLES);
        let writeIdx = 0;

        const pushResampled = (l, r) => {
          accumL[writeIdx] = l;
          accumR[writeIdx] = r;
          writeIdx++;
          if (writeIdx >= FRAME_SAMPLES) {
            const out = new Int16Array(FRAME_SAMPLES * 2);
            let sumSq = 0;
            let peak = 0;
            for (let j = 0; j < FRAME_SAMPLES; j++) {
              const cl = Math.max(-1, Math.min(1, accumL[j]));
              const cr = Math.max(-1, Math.min(1, accumR[j]));
              const al = cl < 0 ? -cl : cl;
              const ar = cr < 0 ? -cr : cr;
              if (al > peak) peak = al;
              if (ar > peak) peak = ar;
              sumSq += (cl * cl + cr * cr) * 0.5;
              out[j * 2] = cl < 0 ? (cl * 32768) | 0 : (cl * 32767) | 0;
              out[j * 2 + 1] = cr < 0 ? (cr * 32768) | 0 : (cr * 32767) | 0;
            }
            writeIdx = 0;
            sendPcmChunk(out.buffer, Math.sqrt(sumSq / FRAME_SAMPLES), peak);
          }
        };

        proc.onaudioprocess = (ev) => {
          const inL = ev.inputBuffer.getChannelData(0);
          const inR = ev.inputBuffer.numberOfChannels > 1 ? ev.inputBuffer.getChannelData(1) : inL;
          const len = inL.length;
          if (inputRate === TARGET_SAMPLE_RATE) {
            for (let i = 0; i < len; i++) {
              pushResampled(inL[i], inR[i]);
            }
          } else {
            while (resamplePos < len) {
              const idx0 = Math.floor(resamplePos);
              const frac = resamplePos - idx0;
              const l0 = idx0 >= 0 ? inL[idx0] : prevL;
              const r0 = idx0 >= 0 ? inR[idx0] : prevR;
              const l1 = idx0 + 1 < len ? inL[idx0 + 1] : inL[len - 1];
              const r1 = idx0 + 1 < len ? inR[idx0 + 1] : inR[len - 1];
              pushResampled(l0 + (l1 - l0) * frac, r0 + (r1 - r0) * frac);
              resamplePos += ratio;
            }
            resamplePos -= len;
            prevL = inL[len - 1];
            prevR = inR[len - 1];
          }
        };
        srcNode.connect(proc);
        proc.connect(muteGain);
        muteGain.connect(ctx.destination);
      }

      this._state.status = "live";
      this._state.active = true;
      this._state.muted = false;
      this._state.error = null;
      this._emitState();
    }

    setMuted(muted) {
      const next = Boolean(muted);
      this._state.muted = next;
      if (this._ws && this._ws.readyState === WebSocket.OPEN) {
        try {
          this._ws.send(JSON.stringify({ type: "mute", muted: next }));
        } catch (e) {}
      }
      if (next) {
        this._emitLevel(0, 0);
      }
      this._emitState();
      return next;
    }

    setVolume(volume) {
      const parsed = Number(volume);
      const clamped = Math.max(0, Math.min(1.5, Number.isFinite(parsed) ? parsed : 1.0));
      this._state.volume = clamped;
      if (this._ws && this._ws.readyState === WebSocket.OPEN) {
        try {
          this._ws.send(JSON.stringify({ type: "volume", volume: clamped }));
        } catch (e) {}
      }
      this._emitState();
      return clamped;
    }

    _cleanupResources() {
      if (this._workletNode) {
        try {
          this._workletNode.port.onmessage = null;
          this._workletNode.disconnect();
        } catch (e) {}
        this._workletNode = null;
      }
      if (this._fallbackNode) {
        try {
          this._fallbackNode.onaudioprocess = null;
          this._fallbackNode.disconnect();
        } catch (e) {}
        this._fallbackNode = null;
      }
      if (this._sourceNode) {
        try {
          this._sourceNode.disconnect();
        } catch (e) {}
        this._sourceNode = null;
      }
      if (this._muteGainNode) {
        try {
          this._muteGainNode.disconnect();
        } catch (e) {}
        this._muteGainNode = null;
      }
      if (this._audioCtx) {
        try {
          this._audioCtx.close();
        } catch (e) {}
        this._audioCtx = null;
      }
      if (this._workletUrl) {
        try {
          URL.revokeObjectURL(this._workletUrl);
        } catch (e) {}
        this._workletUrl = null;
      }
      if (this._stream) {
        try {
          this._stream.getTracks().forEach((t) => t.stop());
        } catch (e) {}
        this._stream = null;
      }
      if (this._ws) {
        const ws = this._ws;
        this._ws = null;
        try {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "stop" }));
          }
          ws.onclose = null;
          ws.onmessage = null;
          ws.close(1000);
        } catch (e) {}
      }
    }

    async stop(reason = "user_stop") {
      if (this._stopping) return;
      this._stopping = true;
      this._attemptId += 1;
      const keepError =
        reason === "server_rejected" || reason === "replaced" || reason === "vc_disconnected";
      const prevError = this._state.error;

      this._cleanupResources();

      this._state.active = false;
      this._state.muted = false;
      this._state.rms = 0;
      this._state.peak = 0;
      this._state.db = -60;
      this._state.bufferedMs = 0;
      this._state.status = keepError && prevError ? "error" : "idle";
      this._state.error = keepError ? prevError : null;
      this._stopping = false;
      this._emitState();
    }
  }

  global.BrowserAudioRedirector = BrowserAudioRedirector;
  global.buildBrowserAudioWsUrl = buildWsUrl;
})(window);

