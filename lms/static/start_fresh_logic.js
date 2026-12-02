/**
 * MCK-133 / MCK-579: pure helpers for staff monthly announce (no DOM).
 */

/** Wonder v1 copy plus MCK-579 announce strings. */
export const FRESH_COPY = {
  title: "Announce winners and start a new month?",
  body: "Winners appear on the public board until your next announce. Attendance and participation records stay in each course.",
  toastAll: "Winners announced for all your classes.",
  toastOne: "Winners announced for {class}.",
  error: "Couldn't announce winners. Try again.",
  skipped: "{courses} skipped: shared with another teacher's class.",
  skippedMany: "{courses} skipped: shared with other teachers' classes.",
  tied: "Tied",
  skippedWinners: "Skipped {n} earlier winners in this course",
  announcedPanel: "On the public board until you announce next month.",
};

export const START_FRESH_URL = "/api/staff/celebrations/start-fresh";
export const ANNOUNCE_PREVIEW_URL = "/api/staff/celebrations/announce-preview";

/** sessionStorage keys for post-reload announce toasts (values are flags or a course title). */
export const FRESH_TOAST_KEYS = {
  all: "mck579-announce-all",
  one: "mck579-announce-one",
};

/**
 * "MCR3U", "MCR3U and SBI3U", "MCF3M, MCR3U and SBI3U".
 * @param {string[]} names
 * @returns {string}
 */
export function joinCourses(names) {
  const list = (Array.isArray(names) ? names : []).map((n) => String(n || "").trim()).filter(Boolean);
  if (list.length <= 1) return list.join("");
  return `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
}

/**
 * Success line after announce.
 * @param {{value: string, name?: string, started?: string[], skipped?: string[]}} opts
 * @returns {string}
 */
export function successText({ value, name = "", started = [], skipped = [] }) {
  const skippedNames = (skipped || []).map((n) => String(n || "").trim()).filter(Boolean);
  const startedNames = (started || []).map((n) => String(n || "").trim()).filter(Boolean);
  let text;
  if (value !== "all") {
    text = FRESH_COPY.toastOne.replace("{class}", name);
  } else if (skippedNames.length && startedNames.length) {
    text = FRESH_COPY.toastOne.replace("{class}", joinCourses(startedNames));
  } else {
    text = FRESH_COPY.toastAll;
  }
  if (skippedNames.length) {
    const tpl = skippedNames.length > 1 ? FRESH_COPY.skippedMany : FRESH_COPY.skipped;
    text = `${text} ${tpl.replace("{courses}", joinCourses(skippedNames))}`;
  }
  return text;
}

/** An error from the announce request; ``reason`` is safe to show. */
export class FreshError extends Error {
  /**
   * @param {string} reason server reason ("" when none or not showable)
   * @param {number} status HTTP status (0 when unknown)
   */
  constructor(reason, status) {
    super(reason || FRESH_COPY.error);
    this.name = "FreshError";
    this.reason = reason;
    this.status = status;
  }
}

/**
 * True for text that is markup or too long to be a one-line reason.
 * @param {string} text
 */
function notShowable(text) {
  const t = String(text || "").trim();
  return !t || t.startsWith("<") || /<\/?[a-z!][^>]*>/i.test(t) || t.length > 240 || /[\r\n]/.test(t);
}

/**
 * Read and clear one-shot announce toast copy from sessionStorage.
 * @param {{ getItem: (k: string) => string | null, removeItem: (k: string) => void }} storage
 * @returns {string}
 */
export function consumeStartFreshToast(storage) {
  if (!storage || typeof storage.getItem !== "function") return "";
  try {
    if (storage.getItem(FRESH_TOAST_KEYS.all)) {
      storage.removeItem(FRESH_TOAST_KEYS.all);
      return FRESH_COPY.toastAll;
    }
    if (storage.getItem(FRESH_TOAST_KEYS.one)) {
      const course = storage.getItem(FRESH_TOAST_KEYS.one) || "";
      storage.removeItem(FRESH_TOAST_KEYS.one);
      return FRESH_COPY.toastOne.replace("{class}", course);
    }
  } catch {
    return "";
  }
  return "";
}

/**
 * POST announce. Resolves with the JSON body on success.
 * @param {typeof fetch} fetchImpl
 * @param {object} payload
 * @returns {Promise<object>}
 */
export async function postStartFresh(fetchImpl, payload) {
  const res = await fetchImpl(START_FRESH_URL, {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  let text = "";
  try {
    text = await res.text();
  } catch {
    text = "";
  }
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (res.ok && data && typeof data === "object" && data.ok !== false) return data;
  const raw = data && typeof data === "object" && typeof data.error === "string" ? data.error : "";
  throw new FreshError(notShowable(raw) ? "" : raw.trim(), Number(res.status) || 0);
}

/**
 * GET dry-run preview for the confirm dialog.
 * @param {typeof fetch} fetchImpl
 * @param {object} payload
 * @returns {Promise<object>}
 */
export async function fetchAnnouncePreview(fetchImpl, payload) {
  const scope = String(payload.scope || "all");
  const params = new URLSearchParams({ scope });
  if (scope === "class" && payload.class_id != null) {
    params.set("class_id", String(payload.class_id));
  }
  const res = await fetchImpl(`${ANNOUNCE_PREVIEW_URL}?${params.toString()}`, {
    method: "GET",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  let text = "";
  try {
    text = await res.text();
  } catch {
    text = "";
  }
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (res.ok && data && typeof data === "object" && data.ok !== false) return data;
  const raw = data && typeof data === "object" && typeof data.error === "string" ? data.error : "";
  throw new FreshError(notShowable(raw) ? "" : raw.trim(), Number(res.status) || 0);
}

/**
 * Structured parts for one confirm-dialog preview row (DOM or plain text).
 * @param {object} row
 * @returns {{ type: string, text?: string, prefix?: string, names?: string[], tied?: boolean, suffix?: string }}
 */
export function previewLineParts(row) {
  const course = String(row.course || "").trim();
  const windowLabel = String(row.window_label || "").trim();
  const winners = Array.isArray(row.winners) ? row.winners : [];
  const names = winners.map((w) => String((w && w.name) || "").trim()).filter(Boolean);
  let prefix = course;
  if (windowLabel) prefix += ` · ${windowLabel}`;
  if (row.blocked) {
    return { type: "blocked", text: `${prefix} — ${String(row.blocked).trim()}` };
  }
  const skipped = Number(row.skipped_prior) || 0;
  const suffix = skipped > 0 ? ` · ${FRESH_COPY.skippedWinners.replace("{n}", String(skipped))}` : "";
  if (!names.length && row.empty) {
    return { type: "empty", text: `${prefix} · No winner will be announced`, suffix };
  }
  return { type: "winners", prefix, names, tied: Boolean(row.tied), suffix };
}

/**
 * Build one confirm-dialog list item from a preview row.
 * @param {object} row
 * @returns {string}
 */
export function previewLineText(row) {
  const parts = previewLineParts(row);
  if (parts.type === "blocked") return parts.text || "";
  if (parts.type === "empty") return `${parts.text || ""}${parts.suffix || ""}`;
  let line = parts.prefix || "";
  if (parts.names && parts.names.length) {
    line += ` — ${parts.names.join(", ")}`;
    if (parts.tied) line += ` (${FRESH_COPY.tied})`;
  }
  return `${line}${parts.suffix || ""}`;
}

/**
 * @param {unknown} err
 * @returns {string}
 */
export function errorText(err) {
  if (err instanceof FreshError && err.reason) return err.reason;
  return FRESH_COPY.error;
}
