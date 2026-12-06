/**
 * MCK-635: points the teacher picks on a question card before Publish.
 *
 * A compact 1–5 control sits after Individual/Group on the pre-publish
 * strip. Formative shows its own points read-only, a Group pick shows
 * "Team points", and a published card shows the points it went out with.
 * The server stamps the pick as ``points_set_at_publish``.
 */

export const PUBLISH_POINTS_KEY = "points_set_at_publish";
export const PUBLISH_POINTS_MIN = 1;
export const PUBLISH_POINTS_MAX = 5;

/** Card types that take the picker (labels from ``liveQuestionTypeLabel``). */
const PICKER_TYPES = new Set(["MC", "Numeric", "Rank", "Poll", "Show Your Work"]);

export const PUBLISH_POINTS_COPY = {
  legend: "Points",
  team: "Team points",
  practice: "Practice",
};

/**
 * "1 pt" / "3 pts".
 * @param {number} n
 * @returns {string}
 */
export function pointsLabel(n) {
  return `${n} ${n === 1 ? "pt" : "pts"}`;
}

/**
 * @param {unknown} value
 * @returns {string}
 */
function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * Whole points 1–5 stamped at Publish, else null.
 * @param {any} item Question JSON.
 * @returns {number|null}
 */
export function publishedPoints(item) {
  const raw = item?.[PUBLISH_POINTS_KEY];
  return Number.isInteger(raw) && raw >= PUBLISH_POINTS_MIN && raw <= PUBLISH_POINTS_MAX ? raw : null;
}

/**
 * Starting pick: the question's ``live_points`` held to 1–5, else 1.
 * @param {any} item Question JSON.
 * @returns {number}
 */
export function publishPointsPrefill(item) {
  const value = Math.round(Number(item?.live_points));
  if (!Number.isFinite(value) || value < PUBLISH_POINTS_MIN) return PUBLISH_POINTS_MIN;
  return Math.min(PUBLISH_POINTS_MAX, value);
}

/**
 * True when this card takes the picker on an individual publish.
 * @param {string} typeLabel
 * @param {any} item Question JSON.
 * @returns {boolean}
 */
export function publishPointsApply(typeLabel, item) {
  if (!PICKER_TYPES.has(typeLabel)) return false;
  const type = String(item?.type || "").toLowerCase();
  if (type === "team_draw" || type === "whiteboard" || type === "draw") return false;
  if (item?.participation_grade === false) return false;
  return !(item?.vote_source && typeof item.vote_source === "object");
}

/**
 * The Points control, a read-only label, or "".
 *
 * @param {{
 *   liveItemId: number,
 *   status: string,
 *   typeLabel: string,
 *   group: boolean,
 *   item: any,
 *   pick?: number|null,
 * }} opts
 * @returns {string}
 */
export function publishPointsHtml(opts) {
  const id = Number(opts?.liveItemId) || 0;
  if (!id) return "";
  const item = opts.item || {};
  const status = String(opts.status || "inactive").toLowerCase();
  const C = PUBLISH_POINTS_COPY;
  const chip = (text) =>
    `<span class="live-group-setup-chip is-closed live-publish-points-chip" data-publish-points-chip="${id}">${esc(text)}</span>`;
  if (opts.typeLabel === "Formative") {
    return chip(pointsLabel(publishPointsPrefill(item)));
  }
  if (!publishPointsApply(opts.typeLabel, item)) return "";
  if (status !== "inactive") {
    const picked = publishedPoints(item);
    if (picked != null) return chip(pointsLabel(picked));
    if (opts.typeLabel === "Show Your Work" && !opts.group && Number(item.live_points) === 0) {
      return chip(C.practice);
    }
    return "";
  }
  if (opts.group) {
    return `<span class="live-publish-points-muted" data-publish-points-team="${id}">${esc(C.team)}</span>`;
  }
  const practice = opts.typeLabel === "Show Your Work" && Number(item.live_points) === 0;
  const pick = Number(opts.pick);
  const current =
    Number.isInteger(pick) && pick >= PUBLISH_POINTS_MIN && pick <= PUBLISH_POINTS_MAX
      ? pick
      : practice
        ? null
        : publishPointsPrefill(item);
  const name = `publish-points-${id}`;
  const choices = [];
  for (let n = PUBLISH_POINTS_MIN; n <= PUBLISH_POINTS_MAX; n += 1) {
    const on = current != null && n === current;
    choices.push(
      `<label class="live-group-setup-choice${on ? " is-on" : ""}"><input type="radio" name="${name}" value="${n}" data-publish-points="${id}"${
        on ? " checked" : ""
      }><span>${n}</span></label>`
    );
  }
  const practiceChip =
    practice && current == null
      ? `<span class="live-publish-points-muted" data-publish-points-practice="${id}">${esc(C.practice)}</span>`
      : "";
  return `<fieldset class="live-group-setup live-publish-points" data-publish-points-key="${id}"><legend>${esc(
    C.legend
  )}</legend>${practiceChip}<span class="live-group-setup-seg">${choices.join("")}</span></fieldset>`;
}

/**
 * Phone header chip: "3 pts" while open, "earned/possible pts" once the
 * question is closed. Only individual publishes carry the points marker.
 * A board (Show Your Work) keeps "N pts" because the teacher may still
 * adjust its credit.
 *
 * @param {{content: any, closed: boolean, answered: boolean, board: boolean}} opts
 * @returns {string}
 */
export function phonePointsChipHtml(opts) {
  const picked = publishedPoints(opts?.content);
  if (picked == null) return "";
  const text =
    opts.closed && !opts.board ? `${opts.answered ? picked : 0}/${picked} pts` : pointsLabel(picked);
  return `<span class="student-live-pts" data-points="${picked}">${esc(text)}</span>`;
}
