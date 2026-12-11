/**
 * Shared step-through review panel (MCK-548 Explore, MCK-549 Submissions).
 *
 * Left: students. Middle: the answer (the board for Show Your Work, the
 * chosen option, number or text otherwise). Right: Participated and
 * Correct switches (no Correct for Poll), then Feedback and Send feedback
 * on Show Your Work boards only.
 *
 * Switches write the same per-cell change row as the Explore grid.
 * Undo change deletes that row. Board feedback posts to the existing
 * Lesson Slides board route (save_lesson_board_feedback). Nothing here
 * stores feedback for MC, Numeric or Poll.
 *
 * Arrow Left/Right: previous/next student on this question.
 * Arrow Up/Down: previous/next question for this student.
 */

export const BUCKET_LABEL = {
  mc: "Multiple choice",
  numeric: "Numeric",
  poll: "Poll",
  ranking: "Ranking",
  syw: "Show Your Work",
  other: "Other",
};

/**
 * @param {string} classId
 * @param {string} path
 * @param {string} method
 * @param {any} [body]
 */
async function sendJson(classId, path, method, body) {
  const response = await fetch(`/api/classes/${encodeURIComponent(classId)}/lesson-slides/${path}`, {
    method,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.ok === false) {
    throw new Error(String(payload.error || "That didn't save."));
  }
  return payload;
}

/**
 * Find one student's cell for one question in an Explore payload.
 * @param {any} data
 * @param {number} studentId
 * @param {string} questionKey
 */
export function findCell(data, studentId, questionKey) {
  const student = (data.students || []).find((s) => Number(s.student_id) === Number(studentId));
  if (!student) return null;
  return (student.cells || []).find((c) => c.question_key === questionKey) || null;
}

/**
 * Recount a student's pinned Participation and Score after a change.
 * @param {any} data
 * @param {any} student
 */
function recount(data, student) {
  let partN = 0;
  let partOf = 0;
  let scoreN = 0;
  let scoreOf = 0;
  let missed = 0;
  (data.questions || []).forEach((q, index) => {
    const cell = student.cells[index];
    if (!cell) return;
    const weight = Number(q.weight || 0);
    if (weight > 0) {
      partOf += weight;
      if (cell.participated) partN += weight;
      else missed += 1;
    }
    if (cell.points !== null && cell.points !== undefined) {
      scoreOf += Number(q.max_points || 1);
      scoreN += Number(cell.points);
    }
  });
  student.participation = { n: partN, of: partOf };
  student.score = { n: scoreN, of: scoreOf };
  student.missed = missed;
}

/**
 * Write one cell change, or undo it, and fold the reply into ``data``.
 *
 * @param {{classId: string, data: any}} ctx
 * @param {number} studentId
 * @param {string} questionKey
 * @param {{participated?: boolean, points?: number|null} | null} next Null undoes.
 */
export async function writeCell(ctx, studentId, questionKey, next) {
  const body = {
    run_key: ctx.data.run_key,
    question_key: questionKey,
    student_id: studentId,
  };
  const payload = next
    ? await sendJson(ctx.classId, "explore/cell", "POST", {
        ...body,
        participated: next.participated,
        points: next.points === undefined ? null : next.points,
      })
    : await sendJson(ctx.classId, "explore/cell", "DELETE", body);
  const cell = findCell(ctx.data, studentId, questionKey);
  if (cell) {
    cell.participated = Boolean(payload.participated);
    cell.correct = payload.correct;
    cell.points = payload.points;
    cell.changed = Boolean(payload.changed);
  }
  const student = (ctx.data.students || []).find((s) => Number(s.student_id) === Number(studentId));
  if (student) {
    recount(ctx.data, student);
    // The server's official total wins: a board with live partial credit
    // is not simply weight x Participated.
    if (payload.participation) student.participation = payload.participation;
  }
  return payload;
}

/**
 * One labelled switch.
 * @param {string} label
 * @param {boolean} on
 * @param {(on: boolean) => void} onToggle
 */
export function switchControl(label, on, onToggle) {
  const wrap = document.createElement("label");
  wrap.className = "ls-switch";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.setAttribute("role", "switch");
  input.checked = Boolean(on);
  input.addEventListener("change", () => onToggle(input.checked));
  const text = document.createElement("span");
  text.textContent = label;
  wrap.append(input, text);
  return wrap;
}

/**
 * The edited dot. Hover or focus shows "Changed by you" and Undo change.
 *
 * @param {() => void} onUndo
 */
export function changeDot(onUndo) {
  const wrap = document.createElement("span");
  wrap.className = "ls-change-wrap";
  const dot = document.createElement("button");
  dot.type = "button";
  dot.className = "ls-change-dot";
  dot.title = "Changed by you";
  dot.setAttribute("aria-label", "Changed by you");
  const tip = document.createElement("span");
  tip.className = "ls-change-tip";
  tip.setAttribute("role", "tooltip");
  const label = document.createElement("span");
  label.textContent = "Changed by you";
  const undo = document.createElement("button");
  undo.type = "button";
  undo.className = "link-button ls-undo";
  undo.textContent = "Undo change";
  undo.addEventListener("click", (event) => {
    event.stopPropagation();
    onUndo();
  });
  tip.append(label, undo);
  dot.addEventListener("click", (event) => event.stopPropagation());
  wrap.append(dot, tip);
  return wrap;
}

/**
 * Participated and Correct switches, Save, and Undo change for one cell.
 * Shared by the grid popover and the panel's right column. Switches edit a
 * draft; Save writes the single change row for the cell.
 *
 * @param {{classId: string, data: any, onChange?: () => void}} ctx
 * @param {any} question
 * @param {number} studentId
 * @param {{onSaved?: () => void, onOpen?: () => void}} [hooks]
 */
export function cellEditor(ctx, question, studentId, hooks = {}) {
  const box = document.createElement("div");
  box.className = "ls-cell-editor";
  const cell = findCell(ctx.data, studentId, question.question_key);
  if (!cell) return box;
  if (!question.editable) {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = "This question type can't be changed here.";
    box.appendChild(note);
    return box;
  }
  const draft = {
    participated: Boolean(cell.participated),
    points: question.has_correct ? cell.points : null,
  };
  const status = document.createElement("p");
  status.className = "ls-editor-status";
  status.hidden = true;
  const run = async (next) => {
    try {
      await writeCell(ctx, studentId, question.question_key, next);
      ctx.onChange?.();
      hooks.onSaved?.();
    } catch (err) {
      status.hidden = false;
      status.textContent = String(err?.message || "That didn't save.");
    }
  };
  const weight = Number(question.weight || 0);
  const switchLabel = question.bucket === "syw" && weight > 0 ? `Participated · ${weight} pts` : "Participated";
  box.appendChild(
    switchControl(switchLabel, draft.participated, (on) => {
      draft.participated = on;
    }),
  );
  if (cell.live_earned != null && cell.live_possible != null) {
    const live = document.createElement("p");
    live.className = "hint ls-live-credit";
    live.textContent = `${cell.live_earned} of ${cell.live_possible} live`;
    box.appendChild(live);
  }
  if (question.has_correct) {
    const top = Number(question.max_points || 1);
    const label = document.createElement("label");
    label.className = "ls-points";
    const input = document.createElement("input");
    input.type = "number";
    input.className = "ls-points-input";
    input.min = "0";
    input.max = String(top);
    input.step = "1";
    input.value = draft.points == null ? "" : String(draft.points);
    input.addEventListener("change", () => {
      const n = Math.round(Number(input.value));
      draft.points = input.value === "" || Number.isNaN(n) ? null : Math.min(top, Math.max(0, n));
      input.value = draft.points == null ? "" : String(draft.points);
    });
    const text = document.createElement("span");
    text.textContent = `Correct points (0–${top})`;
    label.append(text, input);
    box.appendChild(label);
  } else {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = `${BUCKET_LABEL[question.bucket] || "This"} questions hide the Correct switch.`;
    box.appendChild(note);
  }
  if (cell.changed) {
    const row = document.createElement("p");
    row.className = "ls-changed-row";
    const label = document.createElement("span");
    label.textContent = "Changed by you";
    const undo = document.createElement("button");
    undo.type = "button";
    undo.className = "link-button ls-undo";
    undo.textContent = "Undo change";
    undo.addEventListener("click", () => run(null));
    row.append(label, undo);
    box.appendChild(row);
  }
  const actions = document.createElement("div");
  actions.className = "ls-editor-actions";
  const save = document.createElement("button");
  save.type = "button";
  save.className = "ls-save";
  save.textContent = "Save";
  save.addEventListener("click", () => run({ ...draft }));
  actions.appendChild(save);
  if (hooks.onOpen) {
    const open = document.createElement("button");
    open.type = "button";
    open.className = "link-button ls-open";
    open.textContent = "Open";
    open.addEventListener("click", hooks.onOpen);
    actions.appendChild(open);
  }
  box.append(actions, status);
  return box;
}

/** @type {{close: () => void} | null} */
let openPanel = null;

/**
 * Open the panel on one student and question.
 *
 * @param {{
 *   classId: string,
 *   data: any,
 *   studentId: number,
 *   questionKey: string,
 *   onlyBuckets?: string[],
 *   title?: string,
 *   backLabel?: string,
 *   onChange?: () => void,
 *   onBack?: () => void,
 * }} options
 */
export function openReviewPanel(options) {
  const ctx = options;
  const questions = (ctx.data.questions || []).filter(
    (q) => !options.onlyBuckets || options.onlyBuckets.includes(q.bucket),
  );
  const students = ctx.data.students || [];
  if (!questions.length || !students.length) return;
  let qIndex = Math.max(0, questions.findIndex((q) => q.question_key === options.questionKey));
  let sIndex = Math.max(
    0,
    students.findIndex((s) => Number(s.student_id) === Number(options.studentId)),
  );

  let dialog = document.getElementById("ls-review-dialog");
  if (!(dialog instanceof HTMLDialogElement)) {
    dialog = document.createElement("dialog");
    dialog.id = "ls-review-dialog";
    dialog.className = "ls-review-dialog";
    dialog.setAttribute("aria-label", "Review answers");
    document.body.appendChild(dialog);
  }
  dialog.replaceChildren();
  const head = document.createElement("div");
  head.className = "ls-review-head";
  const title = document.createElement("h2");
  title.textContent = options.title || "Review";
  const nav = document.createElement("div");
  nav.className = "ls-review-nav";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "secondary";
  close.textContent = "Close";
  close.addEventListener("click", () => dialog.close());
  if (options.backLabel) {
    const back = document.createElement("button");
    back.type = "button";
    back.className = "secondary ls-review-back";
    back.textContent = String(options.backLabel);
    back.addEventListener("click", () => {
      dialog.close();
      options.onBack?.();
    });
    head.append(back, title, nav, close);
  } else {
    head.append(title, nav, close);
  }
  const chips = document.createElement("div");
  chips.className = "ls-review-chips";
  chips.setAttribute("role", "tablist");
  const hint = document.createElement("p");
  hint.className = "ls-review-hint";
  hint.textContent = "← → student · ↑ ↓ question";
  const body = document.createElement("div");
  body.className = "ls-review-body";
  const left = document.createElement("nav");
  left.className = "ls-review-students";
  left.setAttribute("aria-label", "Students");
  const middle = document.createElement("section");
  middle.className = "ls-review-answer";
  const right = document.createElement("aside");
  right.className = "ls-review-controls";
  body.append(left, middle, right);
  dialog.append(head, chips, hint, body);

  const navButton = (label, hint, fn) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "secondary";
    b.textContent = label;
    b.title = hint;
    b.addEventListener("click", fn);
    nav.appendChild(b);
  };
  const step = (ds, dq) => {
    sIndex = (sIndex + ds + students.length) % students.length;
    qIndex = (qIndex + dq + questions.length) % questions.length;
    paint();
  };
  navButton("‹ Student", "Previous student (Left arrow)", () => step(-1, 0));
  navButton("Student ›", "Next student (Right arrow)", () => step(1, 0));
  navButton("‹ Question", "Previous question (Up arrow)", () => step(0, -1));
  navButton("Question ›", "Next question (Down arrow)", () => step(0, 1));

  let paintToken = 0;
  function paint() {
    const token = ++paintToken;
    const q = questions[qIndex];
    const student = students[sIndex];
    const cell = findCell(ctx.data, student.student_id, q.question_key) || {};
    chips.replaceChildren();
    questions.forEach((item, index) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "ls-chip";
      chip.setAttribute("role", "tab");
      chip.setAttribute("aria-selected", index === qIndex ? "true" : "false");
      chip.textContent = `Q${item.number} ${BUCKET_LABEL[item.bucket] || ""}`.trim();
      chip.addEventListener("click", () => {
        qIndex = index;
        paint();
      });
      chips.appendChild(chip);
    });
    left.replaceChildren();
    students.forEach((s, index) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ls-review-student";
      const c = findCell(ctx.data, s.student_id, q.question_key) || {};
      if (index === sIndex) b.setAttribute("aria-current", "true");
      const name = document.createElement("span");
      name.textContent = String(s.name || `Student ${index + 1}`);
      const mark = document.createElement("span");
      mark.className = c.participated ? "ls-mark ls-mark-yes" : "ls-mark ls-mark-no";
      mark.textContent = c.participated ? "✓" : "–";
      mark.setAttribute("aria-label", c.participated ? "Participated" : "No answer");
      b.append(name, mark);
      const part = document.createElement("span");
      part.className = "ls-review-part";
      part.textContent = `${s.participation?.n ?? 0}/${s.participation?.of ?? 0}`;
      b.appendChild(part);
      if (c.changed) {
        const dot = document.createElement("span");
        dot.className = "ls-change-dot ls-change-dot-static";
        dot.title = "Changed by you";
        b.appendChild(dot);
      }
      b.addEventListener("click", () => {
        sIndex = index;
        paint();
      });
      left.appendChild(b);
    });

    middle.replaceChildren();
    const qHead = document.createElement("h3");
    qHead.textContent = `Q${q.number} · ${BUCKET_LABEL[q.bucket] || "Question"}`;
    const stem = document.createElement("p");
    stem.className = "ls-review-stem";
    stem.textContent = String(q.stem || "");
    const who = document.createElement("p");
    who.className = "ls-review-who";
    who.textContent = String(student.name || "");
    middle.append(qHead, stem, who);
    if (q.bucket === "syw" && cell.board_key) {
      const canvas = document.createElement("canvas");
      canvas.className = "ls-review-board";
      canvas.width = 800;
      canvas.height = 450;
      middle.appendChild(canvas);
      void paintBoard(ctx.classId, cell.board_key, canvas, q.board_background, (board) => {
        if (token !== paintToken) return;
        paintFeedback(board);
      });
    } else {
      const answer = document.createElement("p");
      answer.className = "ls-review-value";
      answer.textContent = cell.answer ? String(cell.answer) : "No answer";
      if (!cell.answer) answer.classList.add("ls-zero");
      middle.appendChild(answer);
    }

    const thisHead = document.createElement("h3");
    thisHead.textContent = "This answer";
    right.replaceChildren(thisHead, cellEditor(ctx, q, student.student_id, { onSaved: paint }));
    if (q.bucket !== "syw" || !cell.board_key) return;
    const slot = document.createElement("div");
    slot.className = "ls-feedback";
    right.appendChild(slot);
    /** @type {HTMLTextAreaElement | null} */
    let feedbackField = null;
    /**
     * @returns {HTMLTextAreaElement | null}
     */
    function feedbackTextarea() {
      if (feedbackField) return feedbackField;
      if (typeof slot.querySelector === "function") {
        const node = slot.querySelector("textarea");
        return node instanceof HTMLTextAreaElement ? node : null;
      }
      if (typeof slot.all === "function") {
        const node = slot.all((el) => el.tagName === "TEXTAREA")[0];
        return node instanceof HTMLTextAreaElement ? node : null;
      }
      return null;
    }
    function paintFeedback(board) {
      const serverText = String(board?.feedback || "");
      const active = document.activeElement;
      const existing = feedbackTextarea();
      const focusInSlot =
        active &&
        existing &&
        (active === existing ||
          (typeof slot.contains === "function" &&
            slot.contains(active) &&
            active.tagName === "TEXTAREA"));
      if (focusInSlot) {
        return;
      }
      if (
        existing instanceof HTMLTextAreaElement &&
        existing.value !== serverText &&
        existing.value.trim()
      ) {
        return;
      }
      slot.replaceChildren();
      const label = document.createElement("label");
      label.textContent = "Feedback";
      const field = document.createElement("textarea");
      field.rows = 4;
      field.maxLength = 1000;
      field.value = serverText;
      feedbackField = field;
      label.appendChild(field);
      const send = document.createElement("button");
      send.type = "button";
      send.className = "ls-save";
      send.textContent = "Send feedback";
      const note = document.createElement("p");
      note.className = "ls-editor-status";
      note.hidden = true;
      send.addEventListener("click", async () => {
        send.disabled = true;
        try {
          await sendJson(
            ctx.classId,
            `boards/${cell.board_key.split("/").map(encodeURIComponent).join("/")}`,
            "POST",
            { text: field.value },
          );
          note.hidden = false;
          note.classList.add("ls-editor-ok");
          note.textContent = "Sent";
        } catch (err) {
          note.hidden = false;
          note.classList.remove("ls-editor-ok");
          note.textContent = String(err?.message || "That didn't save.");
        } finally {
          send.disabled = false;
        }
      });
      slot.append(label, send, note);
    }
  }

  const onKey = (event) => {
    const target = event.target;
    if (target instanceof HTMLTextAreaElement || target instanceof HTMLInputElement) {
      if (!(target instanceof HTMLInputElement && target.type === "checkbox")) return;
    }
    const moves = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    step(move[0], move[1]);
  };
  openPanel?.close();
  dialog.addEventListener("keydown", onKey);
  const cleanup = () => {
    dialog.removeEventListener("keydown", onKey);
    dialog.removeEventListener("close", cleanup);
    openPanel = null;
    ctx.onChange?.();
  };
  dialog.addEventListener("close", cleanup);
  openPanel = { close: () => dialog.close() };
  paint();
  if (!dialog.open && typeof dialog.showModal === "function") dialog.showModal();
}

/**
 * Fetch one stored board and paint it.
 * @param {string} classId
 * @param {string} boardKey
 * @param {HTMLCanvasElement} canvas
 * @param {string} backgroundUrl
 * @param {(board: any) => void} done
 */
async function paintBoard(classId, boardKey, canvas, backgroundUrl, done) {
  const path = `/api/classes/${encodeURIComponent(classId)}/lesson-slides/boards/${boardKey
    .split("/")
    .map(encodeURIComponent)
    .join("/")}`;
  let board = null;
  try {
    const response = await fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" } });
    board = await response.json().catch(() => null);
  } catch (_err) {
    board = null;
  }
  const { paintBoardView } = await import("./formative_live_board.js");
  const view = board?.canvas_view || {};
  let image = null;
  let studentBitmap = null;
  const bg = await import("./board_background.js");
  if (backgroundUrl) {
    image = await bg.loadBoardBackgroundImage(backgroundUrl).catch(() => null);
  }
  const spec = view && typeof view.board_image === "object" ? view.board_image : null;
  const studentUrl = bg.safeStudentBoardImageUrl(spec?.url);
  if (studentUrl) {
    studentBitmap = await bg.loadBoardBackgroundImage(studentUrl).catch(() => null);
  }
  paintBoardView(canvas, view, image, studentBitmap);
  done(board || {});
}
