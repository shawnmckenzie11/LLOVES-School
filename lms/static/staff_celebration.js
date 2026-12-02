import { api, hideError, showError } from "/static/common.js";
import {
  FRESH_COPY,
  FRESH_TOAST_KEYS,
  consumeStartFreshToast,
  errorText,
  fetchAnnouncePreview,
  postStartFresh,
  previewLineParts,
  previewLineText,
  successText,
} from "/static/start_fresh_logic.js";

/**
 * Wire the staff-home Shoutout picker (featured Codename + optional blurb).
 */
function bindCelebrateForm() {
  const form = document.getElementById("celebrate-form");
  if (!form) return;
  const select = document.getElementById("celebrate-student");
  const blurb = document.getElementById("celebrate-blurb");
  const clearBtn = document.getElementById("celebrate-clear");

  /**
   * POST the featured award, then reload so the preview line updates.
   * @param {object} payload
   */
  function save(payload) {
    hideError("#error");
    api("/api/staff/celebration-award", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then(() => {
        window.location.reload();
      })
      .catch((err) => {
        showError("#error", err.message || "Could not update Shoutout.");
      });
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const raw = (select && select.value) || "";
    const parts = raw.split(":");
    if (parts.length !== 2) {
      showError("#error", "Pick a name.");
      return;
    }
    save({
      class_id: Number(parts[0]),
      student_id: Number(parts[1]),
      blurb: blurb ? blurb.value : "",
    });
  });

  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      save({ clear: true });
    });
  }
}

/**
 * LOW-7: bring a message into view (at 390 px it can sit far above).
 * @param {Element | null} el
 */
function revealMessage(el) {
  if (!el || typeof el.scrollIntoView !== "function") return;
  el.scrollIntoView({ block: "center", behavior: "smooth" });
}

/**
 * Build one preview `<li>` (Tied renders as a chip).
 * @param {object} row
 * @returns {HTMLLIElement}
 */
function buildPreviewListItem(row) {
  const item = document.createElement("li");
  item.dataset.classId = String(row.class_id || "");
  const parts = previewLineParts(row);
  if (row.blocked) item.dataset.blocked = "1";
  if (parts.type === "blocked" || parts.type === "empty") {
    item.textContent = `${parts.text || ""}${parts.suffix || ""}`;
    return item;
  }
  const lead = document.createTextNode(parts.prefix || "");
  item.appendChild(lead);
  if (parts.names && parts.names.length) {
    item.appendChild(document.createTextNode(` — ${parts.names.join(", ")}`));
    if (parts.tied) {
      item.appendChild(document.createTextNode(" "));
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = FRESH_COPY.tied;
      item.appendChild(chip);
    }
  }
  if (parts.suffix) item.appendChild(document.createTextNode(parts.suffix));
  return item;
}

/**
 * Open the confirm dialog and resolve when it closes.
 * @param {HTMLDialogElement} dialog
 * @returns {Promise<boolean>}
 */
function waitForFreshDialog(dialog) {
  return new Promise((resolve) => {
    dialog.returnValue = "";
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
    dialog.showModal();
    const cancel = document.getElementById("award-fresh-cancel");
    if (cancel) cancel.focus();
  });
}

/**
 * Ask in the page's dialog; resolves true on confirm.
 * @param {string} value "all" or a class id
 * @returns {Promise<boolean>}
 */
async function confirmStartFresh(value) {
  const dialog = document.getElementById("award-fresh-dialog");
  const summary = document.getElementById("award-fresh-summary");
  const confirmBtn = document.getElementById("award-fresh-confirm");
  const payload =
    value === "all" ? { scope: "all" } : { scope: "class", class_id: Number(value) };
  const hasDialog = dialog instanceof HTMLDialogElement && typeof dialog.showModal === "function";

  let preview;
  try {
    preview = await fetchAnnouncePreview(window.fetch.bind(window), payload);
  } catch (err) {
    if (!hasDialog) return false;
    if (summary) {
      summary.replaceChildren();
      const item = document.createElement("li");
      item.textContent = errorText(err);
      summary.appendChild(item);
    }
    if (confirmBtn) confirmBtn.disabled = true;
    return waitForFreshDialog(dialog);
  }

  const rows = Array.isArray(preview.previews) ? preview.previews : [];
  const shown =
    value === "all" ? rows : rows.filter((row) => String(row.class_id) === String(value));
  let blocked = false;
  if (summary) {
    summary.replaceChildren();
    for (const row of shown) {
      if (row.blocked) blocked = true;
      summary.appendChild(buildPreviewListItem(row));
    }
  }
  if (confirmBtn) confirmBtn.disabled = blocked;

  if (!hasDialog) {
    if (blocked) return false;
    const lines = shown.map((row) => previewLineText(row)).join("\n");
    return window.confirm(`${FRESH_COPY.title}\n\n${lines}\n\n${FRESH_COPY.body}`);
  }
  return waitForFreshDialog(dialog);
}

/** Show the success toast from session flags, once. */
function showStartFreshToast() {
  const toast = document.getElementById("award-fresh-toast");
  if (!toast) return;
  const text = consumeStartFreshToast(window.sessionStorage);
  if (!text) return;
  toast.textContent = text;
  toast.hidden = false;
  revealMessage(toast);
}

/**
 * MCK-579: monthly announce for one or all classes.
 */
function bindStartFresh() {
  const button = document.getElementById("award-fresh-go");
  const scope = document.getElementById("award-fresh-scope");
  if (!button || !scope) return;
  showStartFreshToast();
  if (button.dataset.unavailable) return;
  /**
   * @param {boolean} [keepScroll]
   */
  const release = (keepScroll = false) => {
    busy = false;
    button.disabled = false;
    if (typeof button.focus === "function") button.focus({ preventScroll: keepScroll });
  };
  let busy = false;
  button.addEventListener("click", async () => {
    if (busy) return;
    busy = true;
    button.disabled = true;
    const value = scope.value || "all";
    const option = scope.options[scope.selectedIndex];
    const name = (option && option.dataset.className) || "";
    let ok = false;
    try {
      ok = await confirmStartFresh(value);
    } catch {
      ok = false;
    }
    if (!ok) {
      release();
      return;
    }
    const payload = value === "all" ? { scope: "all" } : { scope: "class", class_id: Number(value) };
    hideError("#error");
    try {
      const result = await postStartFresh(window.fetch.bind(window), payload);
      const skipped = (result && Array.isArray(result.skipped) ? result.skipped : [])
        .map((row) => String((row && row.course) || "").trim())
        .filter(Boolean);
      const nameOf = new Map(
        Array.from(scope.options).map((opt) => [String(opt.value), opt.dataset.className || ""]),
      );
      const started = (result && Array.isArray(result.periods) ? result.periods : [])
        .map((row) => nameOf.get(String(row && row.class_id)) || "")
        .filter(Boolean);
      const toast = successText({ value, name, started, skipped });
      try {
        if (value !== "all" && name) {
          window.sessionStorage.setItem(FRESH_TOAST_KEYS.one, name);
        } else {
          window.sessionStorage.setItem(FRESH_TOAST_KEYS.all, "1");
        }
      } catch {
        // Reload without toast.
      }
      const toastEl = document.getElementById("award-fresh-toast");
      if (toastEl) {
        toastEl.textContent = toast;
        toastEl.hidden = false;
      }
      window.setTimeout(() => window.location.reload(), 400);
    } catch (err) {
      showError("#error", errorText(err));
      revealMessage(document.getElementById("error"));
      release(true);
    }
  });
}

bindCelebrateForm();
bindStartFresh();
