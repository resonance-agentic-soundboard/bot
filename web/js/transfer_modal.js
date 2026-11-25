import { BOT_STATE, getApiBase, showToast } from "./state.js";

export function initBotConfigTransfer({ reloadAll }) {
  const modal = document.getElementById("botTransferModal");
  const backdrop = document.getElementById("botTransferBackdrop");
  const closeBtn = document.getElementById("botTransferClose");
  const cancelBtn = document.getElementById("botTransferCancel");
  const confirmBtn = document.getElementById("botTransferConfirm");
  const checkRow = document.getElementById("botTransferCheckRow");
  const checkInput = document.getElementById("botTransferCheckInput");
  const checkTitle = document.getElementById("botTransferCheckTitle");
  const checkSub = document.getElementById("botTransferCheckSub");
  const summaryBox = document.getElementById("botTransferSummary");
  const warningsBox = document.getElementById("botTransferWarnings");
  const titleEl = document.getElementById("botTransferTitle");
  const descEl = document.getElementById("botTransferDesc");

  let activeConfig = null;
  let activeHandler = null;
  let busy = false;

  function todayStamp() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function downloadJson(filename, data) {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function getState() {
    return { checked: Boolean(checkInput?.checked) };
  }

  function refreshBoxes() {
    if (!activeConfig) return;
    const state = getState();
    const lines = typeof activeConfig.getSummary === "function"
      ? activeConfig.getSummary(state)
      : (activeConfig.summaryLines || []);
    summaryBox.innerHTML = "";
    (Array.isArray(lines) ? lines : []).forEach((line) => {
      const div = document.createElement("div");
      div.textContent = String(line);
      summaryBox.appendChild(div);
    });
    summaryBox.style.display = summaryBox.childElementCount > 0 ? "flex" : "none";

    const warns = activeConfig.warnings || [];
    warningsBox.innerHTML = "";
    warns.forEach((w) => {
      const div = document.createElement("div");
      div.textContent = `Warning: ${String(w)}`;
      warningsBox.appendChild(div);
    });
    warningsBox.style.display = warningsBox.childElementCount > 0 ? "flex" : "none";
  }

  function closeModal() {
    if (busy || !modal) return;
    modal.style.display = "none";
    activeConfig = null;
    activeHandler = null;
  }

  function openModal(opts) {
    if (!modal) return;
    activeConfig = opts || {};
    activeHandler = opts?.onConfirm || null;
    titleEl.textContent = opts?.title || "Export / Import";
    descEl.textContent = opts?.description || "";
    confirmBtn.textContent = opts?.confirmText || "Confirm";

    if (opts?.checkbox) {
      checkRow.style.display = "flex";
      checkInput.checked = Boolean(opts.checkbox.defaultChecked);
      checkTitle.textContent = opts.checkbox.label || "";
      checkSub.textContent = opts.checkbox.sub || "";
    } else {
      checkRow.style.display = "none";
      checkInput.checked = false;
    }

    refreshBoxes();
    modal.style.display = "flex";
  }

  backdrop?.addEventListener("click", closeModal);
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  checkInput?.addEventListener("change", refreshBoxes);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal && modal.style.display !== "none" && !busy) {
      closeModal();
    }
  });

  confirmBtn?.addEventListener("click", async () => {
    if (busy || !activeHandler) return;
    busy = true;
    const orig = confirmBtn.textContent;
    confirmBtn.disabled = true;
    cancelBtn.disabled = true;
    closeBtn.disabled = true;
    confirmBtn.textContent = "Working...";
    try {
      const ok = await activeHandler(getState());
      if (ok !== false) {
        busy = false;
        closeModal();
      }
    } finally {
      busy = false;
      confirmBtn.disabled = false;
      cancelBtn.disabled = false;
      closeBtn.disabled = false;
      confirmBtn.textContent = orig;
    }
  });

  document.getElementById("exportBotConfigBtn")?.addEventListener("click", () => {
    const cfg = BOT_STATE.lastLoadedBotConfig;
    const whCount = (cfg?.discord_webhook_url_set ? 1 : 0) + (cfg?.reminder_webhook_url_set ? 1 : 0);

    openModal({
      title: "Export Bot Gateway Config",
      description: "Exports audio gain defaults, server/invite targeting, text-chat channel allowlist & settings, reminder mention behavior, and VC participant role auto-sync settings as a portable JSON file.",
      confirmText: "Download JSON",
      checkbox: {
        defaultChecked: false,
        label: "Include Discord Webhook URLs (unredacted)",
        sub: whCount > 0
          ? `Unchecked by default so ${whCount} configured webhook URL(s) stay redacted when sharing.`
          : "No Discord webhook URLs are currently configured.",
      },
      getSummary: (state) => [
        "Format: resonance.bot.config (v1)",
        "Scope: Audio gains, Guild/Invite targeting, text-chat channels, reminder flags, VC role auto-sync",
        state.checked
          ? `Webhooks: ${whCount} webhook URL(s) included in plain text`
          : `Webhooks: Redacted (${whCount} URL(s) omitted)`,
      ],
      onConfirm: async (state) => {
        try {
          const res = await fetch(`${getApiBase()}/api/config/export?include_secrets=${state.checked ? "true" : "false"}`);
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast(err.detail || `Export failed (HTTP ${res.status})`, 4000);
            return false;
          }
          const bundle = await res.json();
          const suffix = state.checked ? "with-webhooks" : "redacted";
          downloadJson(`resonance-bot-config-${suffix}-${todayStamp()}.json`, bundle);
          showToast(state.checked ? "Exported Bot config with webhooks" : "Exported Bot config (webhooks redacted)");
          return true;
        } catch (err) {
          showToast(`Bot unreachable: ${err.message}`, 4000);
          return false;
        }
      },
    });
  });

  document.getElementById("importBotConfigBtn")?.addEventListener("click", () => {
    const input = document.getElementById("importBotConfigFileInput");
    if (!input) return;
    input.value = "";
    input.click();
  });

  document.getElementById("importBotConfigFileInput")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    let payload;
    try {
      payload = JSON.parse(await file.text());
    } catch (err) {
      showToast("Invalid JSON file", 4000);
      return;
    }

    if (!payload || payload.format !== "resonance.bot.config" || typeof payload.config !== "object" || Array.isArray(payload.config)) {
      showToast("File is not a valid Resonance Bot Config export (expected resonance.bot.config)", 4000);
      return;
    }

    const fieldCount = Object.keys(payload.config).length;
    const hasSecrets = Boolean(payload.secrets_included && payload.webhooks && typeof payload.webhooks === "object");
    const whKeys = hasSecrets
      ? ["discord_webhook_url", "reminder_webhook_url"].filter((k) => String(payload.webhooks[k] || "").trim())
      : [];

    openModal({
      title: "Import Bot Gateway Config",
      description: `Apply settings from "${file.name}" to this Discord Bot Gateway.`,
      confirmText: "Apply Config",
      summaryLines: [
        `Exported: ${payload.exported_at || "Unknown timestamp"}`,
        `Config fields: ${fieldCount} setting(s)`,
        hasSecrets
          ? `Webhooks included: ${whKeys.length} URL(s) will replace matching configured webhooks`
          : "Webhooks redacted: existing Discord webhook URLs will remain untouched",
      ],
      warnings: hasSecrets
        ? ["Included Discord webhook URLs will overwrite matching saved webhook URLs."]
        : [],
      onConfirm: async () => {
        try {
          const res = await fetch(`${getApiBase()}/api/config/import`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              format: payload.format,
              schema_version: payload.schema_version || 1,
              secrets_included: hasSecrets,
              config: payload.config,
              webhooks: hasSecrets ? payload.webhooks : null,
            }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToast(data.detail || `Import failed (HTTP ${res.status})`, 4000);
            return false;
          }
          if (typeof reloadAll === "function") {
            await reloadAll();
          }
          const whNote = data.webhooks_imported > 0 ? ` + ${data.webhooks_imported} webhook(s)` : "";
          showToast(`Imported ${data.updated_fields?.length || 0} Bot config field(s)${whNote}`, 3500);
          return true;
        } catch (err) {
          showToast(`Bot unreachable: ${err.message}`, 4000);
          return false;
        }
      },
    });
  });
}
