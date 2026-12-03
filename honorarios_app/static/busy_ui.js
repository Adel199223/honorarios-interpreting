/**
 * Shared busy-button and top-level active progress helpers for Honorários.
 * Kept DOM-light and safe to import directly from Node tests without a browser DOM.
 */

export function setBusy(button, busy, busyText = "Working...") {
  if (!button) return;
  if (!button.dataset.idleText) {
    button.dataset.idleText = button.textContent || "";
  }
  button.disabled = Boolean(busy);
  button.setAttribute("aria-busy", busy ? "true" : "false");
  button.textContent = busy ? busyText : button.dataset.idleText;
}

export async function runWithBusy(button, busyText, action) {
  setBusy(button, true, busyText);
  try {
    return await action();
  } finally {
    setBusy(button, false);
  }
}

export function createActiveProgressController({
  rootEl,
  labelEl,
  detailEl,
  pillEl,
} = {}) {
  let depth = 0;
  let currentLabel = "";
  let currentDetail = "";

  function sync() {
    const active = depth > 0;
    if (rootEl) {
      rootEl.classList.toggle("hidden", !active);
      rootEl.setAttribute("aria-busy", active ? "true" : "false");
    }
    if (labelEl) {
      labelEl.textContent = active ? currentLabel || "Working..." : "";
    }
    if (detailEl) {
      detailEl.textContent = active ? currentDetail || "" : "";
    }
    if (pillEl) {
      pillEl.textContent = active ? "running" : "idle";
      pillEl.className = `status-chip ${active ? "warn" : "neutral"}`;
    }
  }

  function start(label, detail = "") {
    depth += 1;
    currentLabel = String(label || "Working...");
    currentDetail = String(detail || "");
    sync();
  }

  function update(label, detail = "") {
    if (label !== undefined && label !== null && String(label).trim()) {
      currentLabel = String(label);
    }
    if (detail !== undefined && detail !== null) {
      currentDetail = String(detail);
    }
    sync();
  }

  function stop() {
    depth = Math.max(0, depth - 1);
    if (depth === 0) {
      currentLabel = "";
      currentDetail = "";
    }
    sync();
  }

  async function run(label, detail, action) {
    start(label, detail);
    try {
      return await action();
    } finally {
      stop();
    }
  }

  return {
    start,
    update,
    stop,
    run,
    isActive: () => depth > 0,
  };
}
