import { api, hideError, showError } from "/static/common.js";
import {
  FRESH_COPY,
  errorText,
  fetchAnnouncePreview,
  postStartFresh,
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

const FRESH_TOAST_FLAGS = {
  all: "mck579-announce-all",
  one: "mck579-announce-one",
};

/**
 * Ask in the page's dialog; resolves true on confirm.
 * @param {string} value "all" or a class id
 * @returns {Promise<boolean>}
 */
async function confirmStartFresh(value) {
  const dialog = document.getElementById("award-fresh-dialog");
  const summary = document.getElementById("award-fresh-summary");
  const confirmBtn = document.getElementById("award-fresh-confirm");
  if (!(dialog instanceof HTMLDialogElement) || typeof dialog.showModal !== "function") {
    return Promise.resolve(
      window.confirm(`${FRESH_COPY.title}\n\n${FRESH_COPY.body}`),
    );
  }
  let blocked = false;
  if (summary) {
    const payload =
      value === "all" ? { scope: "all" } : { scope: "class", class_id: Number(value) };
    try {
      const preview = await fetchAnnouncePreview(window.fetch.bind(window), payload);
      const rows = Array.isArray(preview.previews) ? preview.previews : [];
      const shown =
        value === "all"
          ? rows.filter((row) => !row.blocked || row.winners?.length)
          : rows.filter((row) => String(row.class_id) === String(value));
      summary.replaceChildren();
      for (const row of shown) {
        const item = document.createElement("li");
        item.dataset.classId = String(row.class_id || "");
        if (row.blocked) {
          item.dataset.blocked = "1";
          blocked = true;
        }
        item.textContent = previewLineText(row);
        summary.appendChild(item);
      }
    } catch {
      // Server-rendered lines stay when preview fails.
    }
  }
  if (confirmBtn) confirmBtn.disabled = blocked;
  return new Promise((resolve) => {
    dialog.returnValue = "";
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
    dialog.showModal();
    const cancel = document.getElementById("award-fresh-cancel");
    if (cancel) cancel.focus();
  });
}

/** Show the success toast from non-name session flags, once. */
function showStartFreshToast() {
  const toast = document.getElementById("award-fresh-toast");
  if (!toast) return;
  let text = "";
  try {
    if (window.sessionStorage.getItem(FRESH_TOAST_FLAGS.all)) {
      text = FRESH_COPY.toastAll;
      window.sessionStorage.removeItem(FRESH_TOAST_FLAGS.all);
    } else if (window.sessionStorage.getItem(FRESH_TOAST_FLAGS.one)) {
      text = FRESH_COPY.toastOne.replace("{class}", FRESH_TOAST_FLAGS.one);
      window.sessionStorage.removeItem(FRESH_TOAST_FLAGS.one);
    }
  } catch {
    text = "";
  }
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
          window.sessionStorage.setItem(FRESH_TOAST_FLAGS.one, name);
        } else {
          window.sessionStorage.setItem(FRESH_TOAST_FLAGS.all, "1");
        }
      } catch {
        // Reload without toast.
      }
      const panel = document.getElementById("award-announced-panel");
      if (panel) {
        panel.textContent = FRESH_COPY.announcedPanel;
        panel.hidden = false;
      } else {
        const toastEl = document.getElementById("award-fresh-toast");
        if (toastEl) {
          toastEl.textContent = toast;
          toastEl.hidden = false;
        }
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