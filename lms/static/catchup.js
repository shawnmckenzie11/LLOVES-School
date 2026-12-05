/**
 * MCK-198 catch-up page: paint each question with the live class card.
 *
 * Questions come from ``#catchup-data`` (student-safe payloads, same as the
 * live card). Submitting posts the hidden ``#catchup-answer`` form, so the
 * server keeps owning which questions this student may still answer.
 */
import { formatQuestionHtml, renderLiveQuestionMath } from "/static/common.js";
import {
  escapeText,
  lifecycleAnswerKind,
  liveAnswerControlsHtml,
  liveQuestionHeadHtml,
  mountQuestionLightbox,
  syncQuestionLightbox,
} from "/static/live_question_card.js";
import { bindWhiteboard } from "/static/live_whiteboard.js";
import { canvasToPngDataUrl, catchupDrawControlsHtml } from "/static/team_draw.js";
import { syncQuestionImagePaint } from "/static/live_question_image_gate.js";
import { featureOn } from "/static/teacher_features.js";
import { mountCatchupQuestionBoards } from "./question_board_ui.js";

/**
 * True when this catch-up's teacher may show a draw board.
 * Team draw and group draw are the catch-up drawing features.
 * @returns {boolean}
 */
function catchupDrawOn() {
  return featureOn("team_draw") || featureOn("group_draw");
}

/**
 * Option rows for a rank catch-up. Ids are the ones the server sent.
 * @param {any} content
 * @returns {{id: string, label: string}[]}
 */
function rankOptions(content) {
  const body = content && typeof content === "object" ? content : {};
  const raw = Array.isArray(body.rank_options)
    ? body.rank_options
    : Array.isArray(body.options)
      ? body.options
      : Array.isArray(body.choices)
        ? body.choices
        : [];
  return raw
    .map((row, index) => {
      if (row && typeof row === "object") {
        const label = String(row.label || row.text || "").trim();
        const id = String(row.id || label || index);
        return { id, label };
      }
      const label = String(row || "").trim();
      return { id: label, label };
    })
    .filter((row) => row.label);
}

/**
 * Rank (group or individual): tap options into an order and send it.
 * Any complete order counts. The page does not show an answer order.
 * @param {any} content
 * @returns {string}
 */
function rankCatchupHtml(content) {
  const options = rankOptions(content);
  const buttons = options
    .map(
      (row) =>
        `<button type="button" class="prompt-choice" data-catchup-rank="${escapeText(row.id)}" data-catchup-rank-label="${escapeText(row.label)}">${escapeText(
          row.label
        )}</button>`
    )
    .join("");
  return `<div class="student-live-answer-controls" data-catchup-rank-n="${options.length}">
    <ol class="catchup-rank-order" data-catchup-rank-order></ol>
    <div class="catchup-rank-options">${buttons}</div>
    <button type="button" class="catchup-rank-reset" data-catchup-rank-reset>Start over</button>
    <button type="button" class="prompt-submit" data-live-submit="catchup-rank" disabled>Submit Answer</button>
  </div>`;
}

/**
 * Teacher note under a catch-up question card.
 * @param {string} text
 * @returns {string}
 */
function boardFeedbackBlock(text) {
  const note = String(text || "").trim();
  if (!note) return "";
  return `<div class="prompt-feedback qboard-feedback" role="note">
    <p class="prompt-feedback-lead">Feedback</p>
    <p class="prompt-feedback-why">${escapeText(note)}</p>
  </div>`;
}

/**
 * MCK-618: Formative status line on a catch-up card.
 * @param {any} view ``{state, earned?, possible?}`` from the server, approved only.
 * @returns {string}
 */
export function formativeStatusHtml(view) {
  if (!view || typeof view !== "object") return "";
  if (view.state === "unanswered") {
    return `<p class="formative-status"><span class="formative-wait-tag">Not answered yet</span></p>`;
  }
  const possible = Math.max(0, Number(view.possible) || 0);
  if (view.state === "waiting") {
    return `<p class="formative-status"><span class="formative-wait-tag">Waiting for feedback</span><span class="formative-score-chip">–/${possible}</span></p>`;
  }
  if (view.state === "approved") {
    return `<p class="formative-status"><span class="formative-score-chip is-approved">${Math.max(0, Number(view.earned) || 0)}/${possible}</span></p>`;
  }
  return "";
}

/**
 * One catch-up question as a live question card.
 * Artifact needs the live session, so it takes a typed answer.
 * A rank, group or individual, is ordered here and sent as a complete list.
 * An individual draw uses the drawing board. Submit sends the PNG.
 * @param {any} question ``{question_key, content, prompt_kind, answered}``
 * @param {string} tag "Answered after class" copy.
 * @returns {string}
 */
export function catchupCardHtml(question, tag) {
  const content = question && typeof question.content === "object" ? question.content : {};
  const promptKind = String(question?.prompt_kind || "");
  const liveKind = lifecycleAnswerKind({ content, prompt: { kind: promptKind } });
  const kind = liveKind === "artifact" ? "text" : liveKind;
  const boardMode = String(content.answer_with || (question?.board_answer ? "board" : ""));
  const board = boardMode === "board" || boardMode === "both" || Boolean(question?.board_answer);
  const boardImage =
    content?.image_as_board_background !== false && content?.image_url
      ? String(content.image_url)
      : "";
  const groupKey = question?.group_item && !question?.item_id ? String(question?.question_key || "") : "";
  const body = board
    ? `<div class="qboard-slot" data-qboard-catchup="${escapeText(String(question?.item_id || ""))}" data-qboard-group-key="${escapeText(groupKey)}" data-qboard-mode="${escapeText(boardMode)}" data-qboard-readonly="${question?.read_only ? "1" : "0"}" data-qboard-image="${escapeText(boardImage)}"></div>`
    : question?.answered
    ? `<p class="student-live-own-answer">${escapeText(tag)}</p>`
    : question?.group_rank || liveKind === "rank"
      ? rankCatchupHtml(content)
      : liveKind === "team_draw"
        ? catchupDrawOn()
          ? catchupDrawControlsHtml()
          : ""
        : liveAnswerControlsHtml(kind, content, "individual", "—", "Submit Answer");
  const category = question?.group_item || question?.group_rank ? "group" : String(question?.category || "individual");
  return `<article class="student-live-card is-${question?.answered ? "closed" : "active"}" data-question-key="${escapeText(
    question?.question_key || ""
  )}" data-catchup-category="${escapeText(category)}"${question?.group_rank ? ' data-group-rank="1"' : ""}${question?.group_item ? ' data-group-item="1"' : ""}>
        ${liveQuestionHeadHtml(content, promptKind, formatQuestionHtml)}
        ${
          question?.formative
            ? `${formativeStatusHtml(question.formative)}${boardFeedbackBlock(question?.board_feedback)}${body}`
            : `${body}${boardFeedbackBlock(question?.board_feedback)}`
        }
      </article>`;
}

/**
 * The answer a card holds right now, or "" when nothing is chosen/typed.
 * A draw card stays empty until the board has a stroke.
 * @param {Element} card
 * @returns {string}
 */
function cardAnswer(card) {
  const draw = card.querySelector("canvas.catchup-draw-canvas");
  if (draw instanceof HTMLCanvasElement) {
    if (draw.dataset.hasStroke !== "1") return "";
    return canvasToPngDataUrl(draw);
  }
  const rank = card.querySelector("[data-catchup-rank-order]");
  if (rank) {
    const ids = [...rank.querySelectorAll("[data-catchup-rank-id]")].map((node) =>
      node.getAttribute("data-catchup-rank-id") || ""
    );
    const need = Number(card.querySelector("[data-catchup-rank-n]")?.getAttribute("data-catchup-rank-n")) || 0;
    if (!ids.length || ids.length !== need) return "";
    return JSON.stringify(ids);
  }
  const picked = card.querySelector("[data-live-choice].is-selected");
  if (picked) return picked.getAttribute("data-live-choice") || "";
  const numeric = card.querySelector("[data-live-value]");
  if (numeric instanceof HTMLInputElement) return numeric.value.trim();
  const text = card.querySelector("[data-live-text]");
  if (text instanceof HTMLTextAreaElement) return text.value.trim();
  return "";
}

/**
 * Readable plain text for an option label: drops $ delimiters, turns
 * \frac{a}{b} into a/b, removes other LaTeX commands and braces, strips
 * invisible characters, and collapses whitespace.
 * @param {string} source
 * @returns {string}
 */
function rankSpokenLabel(source) {
  let text = String(source || "").replace(/[\u200B-\u200F\u2060\uFEFF]/g, "");
  let prev = "";
  while (prev !== text) {
    prev = text;
    text = text.replace(/\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, "$1/$2");
  }
  return text
    .replace(/\$/g, "")
    .replace(/\\[a-zA-Z]+\s*/g, "")
    .replace(/\\./g, "")
    .replace(/[{}]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Tap a rank option into the next spot. A placed option leaves the pool;
 * tapping its row (or its x) puts it back. The pool hides once full.
 * Reset clears the order. Submit stays off until every option has a spot.
 * @param {Element} card
 * @param {Element | null} button Option tapped, or null to reset.
 */
function toggleCatchupRank(card, button) {
  const list = card.querySelector("[data-catchup-rank-order]");
  if (!list) return;
  if (!button) {
    list.replaceChildren();
    card.querySelectorAll("[data-catchup-rank]").forEach((btn) => {
      btn.hidden = false;
    });
  } else {
    const id = button.getAttribute("data-catchup-rank") || "";
    const existing = list.querySelector(`[data-catchup-rank-id="${CSS.escape(id)}"]`);
    if (existing) {
      existing.remove();
      button.hidden = false;
    } else {
      const row = document.createElement("li");
      row.setAttribute("data-catchup-rank-id", id);
      const badge = document.createElement("span");
      badge.className = "catchup-rank-badge";
      const label = document.createElement("span");
      label.className = "catchup-rank-label";
      // Clone the rendered option (KaTeX included) so the row matches the pool.
      label.append(...[...button.childNodes].map((node) => node.cloneNode(true)));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "catchup-rank-remove";
      // Built from the option's source text, never KaTeX's MathML. setAttribute escapes it.
      const item = rankSpokenLabel(button.getAttribute("data-catchup-rank-label") || "");
      remove.setAttribute("aria-label", item ? `Remove ${item} from your order` : "Remove from your order");
      remove.textContent = "×";
      row.append(badge, label, remove);
      list.appendChild(row);
      button.hidden = true;
    }
  }
  list.querySelectorAll(".catchup-rank-badge").forEach((badge, index) => {
    badge.textContent = String(index + 1);
  });
  const need = Number(card.querySelector("[data-catchup-rank-n]")?.getAttribute("data-catchup-rank-n")) || 0;
  const ready = list.querySelectorAll("[data-catchup-rank-id]").length === need && need > 0;
  const pool = card.querySelector(".catchup-rank-options");
  if (pool instanceof HTMLElement) pool.hidden = ready;
  const submit = card.querySelector("[data-live-submit]");
  if (submit instanceof HTMLButtonElement) submit.disabled = !ready;
}

/** Paint the cards, typeset math, and wire choice + submit buttons. */
function mountCatchup() {
  const root = document.getElementById("catchup-questions");
  const dataEl = document.getElementById("catchup-data");
  const form = document.getElementById("catchup-answer");
  if (!root || !dataEl || !(form instanceof HTMLFormElement)) return;
  let data = {};
  try {
    data = JSON.parse(dataEl.textContent || "{}");
  } catch {
    data = {};
  }
  const questions = Array.isArray(data.questions) ? data.questions : [];
  const tabCounts = data.tabs && typeof data.tabs === "object" ? data.tabs : {};
  const tabs = [
    ["individual", "Individual"],
    ["group", "Group"],
    ["formative", "Formative"],
  ];
  const tabBar = `<div class="catchup-tabs" role="tablist" aria-label="Catch-up categories">${tabs
    .map(([id, label], index) => {
      const count = String(tabCounts[id] || "0/0");
      return `<button type="button" class="catchup-tab${index === 0 ? " is-on" : ""}" role="tab" aria-selected="${
        index === 0 ? "true" : "false"
      }" data-catchup-tab="${id}">${label} <span class="catchup-tab-count">${count}</span></button>`;
    })
    .join("")}</div>`;
  root.innerHTML = tabBar + questions.map((q) => catchupCardHtml(q, String(data.tag || ""))).join("");
  syncQuestionImagePaint(root);
  const showCategory = (id) => {
    root.querySelectorAll("[data-catchup-tab]").forEach((btn) => {
      const on = btn.getAttribute("data-catchup-tab") === id;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    root.querySelectorAll("[data-catchup-category]").forEach((card) => {
      card.hidden = card.getAttribute("data-catchup-category") !== id;
    });
  };
  showCategory("individual");
  root.addEventListener("click", (event) => {
    const tab = event.target instanceof Element ? event.target.closest("[data-catchup-tab]") : null;
    if (!tab) return;
    showCategory(tab.getAttribute("data-catchup-tab") || "individual");
  });
  mountQuestionLightbox(document);
  syncQuestionLightbox(root);
  const parts = window.location.pathname.split("/").filter(Boolean);
  const token = parts.length ? parts[parts.length - 1] : "";
  mountCatchupQuestionBoards(token);
  if (catchupDrawOn()) root.querySelectorAll("canvas.catchup-draw-canvas").forEach((canvas) => {
    if (!(canvas instanceof HTMLCanvasElement)) return;
    const submit = canvas.closest(".student-live-card")?.querySelector("[data-live-submit]");
    bindWhiteboard(canvas, {
      onInkChange(hasStroke) {
        canvas.dataset.hasStroke = hasStroke ? "1" : "";
        if (submit instanceof HTMLButtonElement) submit.disabled = !hasStroke;
      },
    });
  });
  void renderLiveQuestionMath(root);
  root.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const card = target?.closest(".student-live-card");
    if (!card) return;
    const placed = target.closest("[data-catchup-rank-id]");
    const rankPick = placed
      ? card.querySelector(
          `[data-catchup-rank="${CSS.escape(placed.getAttribute("data-catchup-rank-id") || "")}"]`
        )
      : target.closest("[data-catchup-rank]");
    if (rankPick || target.closest("[data-catchup-rank-reset]")) {
      toggleCatchupRank(card, rankPick);
      return;
    }
    const choice = target.closest("[data-live-choice]");
    if (choice) {
      card.querySelectorAll("[data-live-choice]").forEach((btn) => {
        btn.classList.toggle("is-selected", btn === choice);
      });
      return;
    }
    const submit = target.closest("[data-live-submit]");
    if (!submit) return;
    if (submit instanceof HTMLButtonElement && submit.disabled) return;
    const answer = cardAnswer(card);
    if (!answer) return;
    const keyField = form.elements.namedItem("question_key");
    const answerField = form.elements.namedItem("answer");
    if (!(keyField instanceof HTMLInputElement) || !(answerField instanceof HTMLInputElement)) return;
    keyField.value = card.getAttribute("data-question-key") || "";
    answerField.value = answer;
    if (submit instanceof HTMLButtonElement) submit.disabled = true;
    void postCatchupAnswer(form, data, card, submit);
  });
}

/**
 * Paint header, tab, and engagement numbers from a re-read submit reply.
 * Values come from the server. This never adds to the on-screen number.
 * @param {any} payload
 */
function paintCatchupProgress(payload) {
  const body = payload && typeof payload === "object" ? payload : {};
  const line = document.getElementById("catchup-progress-line");
  if (line && Object.prototype.hasOwnProperty.call(body, "line")) {
    const text = body.line == null ? "" : String(body.line);
    line.textContent = text;
    line.hidden = !text;
  }
  const tabs = body.tabs && typeof body.tabs === "object" ? body.tabs : {};
  document.querySelectorAll("[data-catchup-tab]").forEach((btn) => {
    const id = btn.getAttribute("data-catchup-tab") || "";
    const count = btn.querySelector(".catchup-tab-count");
    if (count && Object.prototype.hasOwnProperty.call(tabs, id)) {
      count.textContent = String(tabs[id]);
    }
  });
  const individual = document.getElementById("sd-individual-engagement");
  if (individual && body.engagement != null) individual.textContent = String(body.engagement);
  const group = document.getElementById("sd-group-engagement");
  if (group && body.group_engagement != null) group.textContent = String(body.group_engagement);
}

/**
 * Mark a just-answered card closed without reloading the page.
 * @param {Element} card
 * @param {string} tag
 */
function markCatchupCardAnswered(card, tag) {
  card.classList.remove("is-active");
  card.classList.add("is-closed");
  const controls = card.querySelector(".student-live-answer-controls, .qboard-slot");
  if (!controls) return;
  const note = document.createElement("p");
  note.className = "student-live-own-answer";
  note.textContent = tag;
  controls.replaceWith(note);
}

/**
 * POST the answer, paint the re-read counts, and go home when the set is done.
 * @param {HTMLFormElement} form
 * @param {any} data
 * @param {Element} card
 * @param {Element} submit
 */
async function postCatchupAnswer(form, data, card, submit) {
  let payload = null;
  try {
    const response = await fetch(form.action || window.location.href, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
    });
    const type = response.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      payload = await response.json();
    }
    if (!response.ok) {
      if (submit instanceof HTMLButtonElement) submit.disabled = false;
      if (!payload) form.submit();
      return;
    }
  } catch {
    if (submit instanceof HTMLButtonElement) submit.disabled = false;
    form.submit();
    return;
  }
  if (!payload || typeof payload !== "object") {
    form.submit();
    return;
  }
  paintCatchupProgress(payload);
  markCatchupCardAnswered(card, String(data.tag || ""));
  if (payload.complete && payload.home_url) {
    window.location.assign(String(payload.home_url));
  }
}

/**
 * Board Submit paints the same re-read counts. Values come from the
 * server payload on the event. This never adds to the on-screen number.
 */
window.addEventListener("lloves-question-board-submitted", (event) => {
  const payload = event.detail && event.detail.payload;
  if (!payload || typeof payload !== "object") return;
  paintCatchupProgress(payload);
  if (payload.complete && payload.home_url) {
    window.location.assign(String(payload.home_url));
  }
});

mountCatchup();
