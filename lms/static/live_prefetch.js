/**
 * MCK-569: prefetch upcoming question images after /state (HTTP cache only).
 */

/** Last prefetch signature applied on this tab. */
let lastPrefetchKey = "";

/**
 * Collect same-origin image URLs from one student-safe question body.
 * @param {any} content
 * @returns {string[]}
 */
export function imageUrlsFromQuestionContent(content) {
  const urls = [];
  const seen = new Set();
  const add = (raw) => {
    const url = String(raw || "").trim();
    if (!url || !url.startsWith("/") || seen.has(url)) return;
    seen.add(url);
    urls.push(url);
  };
  const body = content && typeof content === "object" ? content : {};
  const listed = Array.isArray(body.image_urls) ? body.image_urls : [];
  for (const row of listed) {
    if (row && typeof row === "object") add(row.url || row.src);
    else add(row);
  }
  add(body.image_url);
  const optImages = Array.isArray(body.options_image_urls) ? body.options_image_urls : [];
  for (const row of optImages) add(row);
  return urls;
}

/**
 * Build a stable key for one prefetch_cards array.
 * @param {any[]} cards
 * @returns {string}
 */
function prefetchSignature(cards) {
  const rows = Array.isArray(cards) ? cards : [];
  return rows
    .map((row) => {
      const content = row?.content || {};
      return `${String(row?.item_id || "")}:${imageUrlsFromQuestionContent(content).join(",")}`;
    })
    .join("|");
}

/**
 * Warm the HTTP cache for prefetch cards. Credentials stay same-origin.
 * @param {any} payload Latest student /state payload.
 */
export function applyLivePrefetch(payload) {
  try {
    const cards = Array.isArray(payload?.prefetch_cards) ? payload.prefetch_cards : [];
    const key = prefetchSignature(cards);
    if (!cards.length || key === lastPrefetchKey) return;
    lastPrefetchKey = key;
    const urls = cards.flatMap((row) => imageUrlsFromQuestionContent(row?.content));
    const unique = [...new Set(urls)];
    for (const url of unique) {
      fetch(url, { credentials: "same-origin", mode: "same-origin", cache: "force-cache" }).catch(
        () => {}
      );
    }
  } catch (_err) {
    /* prefetch never blocks the portal */
  }
}

/**
 * Drop client-side live image cache via Clear-Site-Data or Cache Storage.
 */
export async function clearLiveQuestionHttpCache() {
  lastPrefetchKey = "";
  try {
    if (typeof caches !== "undefined" && typeof caches.keys === "function") {
      const keys = await caches.keys();
      await Promise.all(keys.map((key) => caches.delete(key)));
    }
  } catch (_err) {
    /* headers still clear on sign-out */
  }
}

/**
 * Hook sign-out and class-ended redirects that carry Clear-Site-Data.
 */
export function registerLiveCacheClearOnUnload() {
  if (typeof window === "undefined") return;
  window.addEventListener("pagehide", () => {
    const marker = document.documentElement?.dataset?.liveClearCache;
    if (marker === "1") void clearLiveQuestionHttpCache();
  });
}

/**
 * Fetch prefetch cards from the dedicated channel (not /state).
 * @returns {Promise<void>}
 */
export async function fetchLivePrefetchCards() {
  try {
    const res = await fetch("/api/student/prefetch-cards", {
      credentials: "same-origin",
      mode: "same-origin",
    });
    if (!res.ok) return;
    const data = await res.json();
    applyLivePrefetch(data);
  } catch (_err) {
    /* prefetch never blocks the portal */
  }
}
