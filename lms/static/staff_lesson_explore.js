/**
 * Explore grid for one Lesson Slides run (MCK-548).
 *
 * Every student by every question, with a checkbox column, a pinned
 * Participation column, and a teacher-only Score column. "Below full
 * participation" hides students already on full. The bulk bar gives the
 * selected students full participation (one change row per missed question
 * whose weight is above 0). A cell popover edits Participated and Correct
 * (Poll, Ranking and Show Your Work have no Correct). Show Your Work cells,
 * and the SYW column header, open the shared step-through panel, where the
 * same Participated switch lives. A Back to Explore button returns
 * to the grid and keeps the current scroll and filter.
 *
 * Changes never edit a student's answer. The edited dot shows "Changed by
 * you" with Undo change, which deletes the change row.
 */

import {
  BUCKET_LABEL,
  cellEditor,
  changeDot,
  findCell,
  openReviewPanel,
  writeCell,
} from "./lesson_review_panel.js";

const TYPE_CHIP = { mc: "MC", numeric: "NUM", poll: "POLL", ranking: "RANK", syw: "SYW", other: "OTHER" };

/**
 * @param {string} classId
 * @param {string} runKey
 */
export async function loadExplore(classId, runKey) {
  const response = await fetch(
    `/api/classes/${encodeURIComponent(classId)}/lesson-slides/explore?run_key=${encodeURIComponent(runKey)}`,
    { credentials: "same-origin", headers: { Accept: "application/json" } },
  );
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.ok === false) throw new Error(String(payload.error || "Couldn't load."));
  return payload;
}

/** @param {any} s */
const isFull = (s) => Number(s.participation?.n || 0) >= Number(s.participation?.of || 0);

/**
 * Open Explore for one dashboard row.
 * @param {string} classId
 * @param {{run_key?: unknown, label?: unknown}} row
 */
export async function openExplore(classId, row) {
  const runKey = String(row.run_key || "");
  if (!runKey) return;
  const data = await loadExplore(classId, runKey);
  const label = String(row.label || "");
  const ctx = { classId, data, onChange: () => paint() };
  const selected = new Set();
  let belowOnly = false;
  let search = "";

  let dialog = document.getElementById("ls-explore-dialog");
  if (!(dialog instanceof HTMLDialogElement)) {
    dialog = document.createElement("dialog");
    dialog.id = "ls-explore-dialog";
    dialog.className = "ls-explore-dialog";
    document.body.appendChild(dialog);
  }
  dialog.setAttribute("aria-label", `Explore ${label}`);
  dialog.replaceChildren();

  const head = document.createElement("div");
  head.className = "ls-explore-head";
  const title = document.createElement("h2");
  title.textContent = `Explore · ${label}`;
  const close = document.createElement("button");
  close.type = "button";
  close.className = "secondary";
  close.textContent = "Close";
  close.addEventListener("click", () => dialog.close());
  head.append(title, close);

  const toolbar = document.createElement("div");
  toolbar.className = "ls-explore-toolbar";
  const stats = document.createElement("div");
  stats.className = "ls-explore-stats";
  const filter = document.createElement("button");
  filter.type = "button";
  filter.className = "ls-filter-chip";
  filter.textContent = "Below full participation";
  filter.setAttribute("aria-pressed", "false");
  filter.addEventListener("click", () => {
    belowOnly = !belowOnly;
    filter.setAttribute("aria-pressed", belowOnly ? "true" : "false");
    paint();
  });
  const find = document.createElement("input");
  find.type = "search";
  find.placeholder = "Find a student";
  find.setAttribute("aria-label", "Find a student");
  find.addEventListener("input", () => {
    search = find.value.trim().toLowerCase();
    paint();
  });
  toolbar.append(stats, filter, find);

  const bulk = document.createElement("div");
  bulk.className = "ls-bulk-bar";
  const count = document.createElement("strong");
  const give = document.createElement("button");
  give.type = "button";
  give.className = "ls-give-full";
  give.textContent = "Give full participation";
  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "secondary";
  clear.textContent = "Clear selection";
  clear.addEventListener("click", () => {
    selected.clear();
    paint();
  });
  const bulkStatus = document.createElement("span");
  bulkStatus.className = "ls-editor-status";
  bulk.append(count, give, clear, bulkStatus);

  const scroller = document.createElement("div");
  scroller.className = "ls-explore-scroll";
  const table = document.createElement("table");
  table.className = "ls-explore-table";
  scroller.appendChild(table);

  const legend = document.createElement("p");
  legend.className = "ls-explore-legend hint";
  legend.textContent =
    "Dashed chips are catch-up answers. A dot means a teacher changed that cell. Teacher view only. Score never goes to the student report.";

  const confirm = document.createElement("dialog");
  confirm.className = "end-live-dialog ls-confirm-dialog";
  const confirmText = document.createElement("p");
  const confirmForm = document.createElement("form");
  confirmForm.method = "dialog";
  const yes = document.createElement("button");
  yes.value = "give";
  yes.textContent = "Give full participation";
  const no = document.createElement("button");
  no.value = "cancel";
  no.className = "secondary";
  no.textContent = "Cancel";
  confirmForm.append(yes, no);
  confirm.append(confirmText, confirmForm);

  const popover = document.createElement("div");
  popover.className = "ls-cell-popover";
  popover.hidden = true;
  popover.setAttribute("role", "dialog");

  dialog.append(head, toolbar, bulk, scroller, legend, confirm, popover);

  give.addEventListener("click", () => {
    const n = selected.size;
    if (!n) return;
    confirmText.textContent = `Give ${n} ${n === 1 ? "student" : "students"} full participation for this class?`;
    confirm.returnValue = "";
    confirm.showModal();
  });
  confirm.addEventListener("close", async () => {
    if (confirm.returnValue !== "give") return;
    give.disabled = true;
    try {
      const response = await fetch(
        `/api/classes/${encodeURIComponent(classId)}/lesson-slides/explore/full-participation`,
        {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ run_key: runKey, student_ids: [...selected] }),
        },
      );
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || payload.ok === false) throw new Error(String(payload.error || "That didn't save."));
      ctx.data = await loadExplore(classId, runKey);
      selected.clear();
      bulkStatus.textContent = "";
      paint();
    } catch (err) {
      bulkStatus.textContent = String(err?.message || "That didn't save.");
    } finally {
      give.disabled = false;
    }
  });

  const closePopover = () => {
    popover.hidden = true;
    popover.replaceChildren();
  };
  dialog.addEventListener("click", (event) => {
    if (popover.hidden) return;
    const target = event.target;
    if (target instanceof Node && (popover.contains(target) || target.closest?.(".ls-cell"))) return;
    closePopover();
  });

  /**
   * @param {any} q
   * @param {any} student
   * @param {HTMLElement} anchor
   */
  function openPopover(q, student, anchor) {
    const cell = findCell(ctx.data, student.student_id, q.question_key);
    if (!cell) return;
    popover.replaceChildren();
    const h = document.createElement("h3");
    h.textContent = `${student.name || "Student"} · Q${q.number}`;
    const stem = document.createElement("p");
    stem.className = "ls-pop-stem";
    const chip = document.createElement("span");
    chip.className = "ls-type-chip";
    chip.textContent = TYPE_CHIP[q.bucket] || "";
    stem.append(chip, document.createTextNode(` ${q.stem || ""}`));
    const answerLabel = document.createElement("p");
    answerLabel.className = "ls-pop-label";
    answerLabel.textContent = "Answer";
    const answer = document.createElement("p");
    answer.className = "ls-pop-answer";
    answer.textContent = cell.answer || "No answer";
    if (!cell.answer) answer.classList.add("ls-zero");
    popover.append(
      h,
      stem,
      answerLabel,
      answer,
      cellEditor(ctx, q, student.student_id, {
        onSaved: closePopover,
        onOpen: () => {
          closePopover();
          openPanel(q, student);
        },
      }),
    );
    popover.hidden = false;
    const box = anchor.getBoundingClientRect();
    const host = dialog.getBoundingClientRect();
    const left = Math.min(box.left - host.left, host.width - 240);
    popover.style.left = `${Math.max(8, left)}px`;
    popover.style.top = `${box.bottom - host.top + 6}px`;
  }

  function openPanel(q, student) {
    const pos = { top: scroller.scrollTop, left: scroller.scrollLeft };
    const shown = visibleStudents();
    const start =
      shown.find((s) => Number(s.student_id) === Number(student.student_id)) || shown[0];
    if (!start) return;
    openReviewPanel({
      classId,
      data: { ...ctx.data, students: shown },
      studentId: start.student_id,
      questionKey: q.question_key,
      title: `Review · ${label}`,
      backLabel: "Back to Explore",
      onChange: () => {
        paint();
        scroller.scrollTop = pos.top;
        scroller.scrollLeft = pos.left;
      },
    });
  }

  function boardIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("ls-syw-icon");
    const board = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    board.setAttribute("x", "1.5");
    board.setAttribute("y", "2.5");
    board.setAttribute("width", "13");
    board.setAttribute("height", "11");
    board.setAttribute("rx", "1.5");
    const mark = document.createElementNS("http://www.w3.org/2000/svg", "path");
    mark.setAttribute("d", "M4 11 L7 6 L10 9 L13 5");
    svg.append(board, mark);
    return svg;
  }

  function visibleStudents() {
    return (ctx.data.students || []).filter((s) => {
      if (belowOnly && isFull(s)) return false;
      if (search && !String(s.name || "").toLowerCase().includes(search)) return false;
      return true;
    });
  }

  function paint() {
    const students = ctx.data.students || [];
    const questions = ctx.data.questions || [];
    const below = students.filter((s) => !isFull(s)).length;
    stats.replaceChildren(
      ...[
        [students.length, "in this class"],
        [below, "below full"],
      ].map(([n, text]) => {
        const span = document.createElement("span");
        span.className = "ls-stat-chip";
        const b = document.createElement("strong");
        b.textContent = String(n);
        span.append(b, document.createTextNode(` ${text}`));
        return span;
      }),
    );
    for (const id of [...selected]) {
      if (!students.some((s) => s.student_id === id)) selected.delete(id);
    }
    bulk.hidden = selected.size === 0;
    count.textContent = `${selected.size} selected`;

    const shown = visibleStudents();
    table.replaceChildren();
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    const allTh = document.createElement("th");
    allTh.className = "ls-pin ls-pin-check";
    const all = document.createElement("input");
    all.type = "checkbox";
    all.setAttribute("aria-label", "Select all shown students");
    const shownSelected = shown.filter((s) => selected.has(s.student_id)).length;
    all.checked = shown.length > 0 && shownSelected === shown.length;
    all.indeterminate = shownSelected > 0 && shownSelected < shown.length;
    all.addEventListener("change", () => {
      for (const s of shown) {
        if (all.checked) selected.add(s.student_id);
        else selected.delete(s.student_id);
      }
      paint();
    });
    allTh.appendChild(all);
    const nameTh = document.createElement("th");
    nameTh.className = "ls-pin ls-pin-name";
    nameTh.textContent = "Student";
    const partTh = document.createElement("th");
    partTh.className = "ls-pin ls-pin-part";
    const partLong = document.createElement("span");
    partLong.className = "ls-long";
    partLong.textContent = "Participation";
    const partShort = document.createElement("span");
    partShort.className = "ls-short";
    partShort.textContent = "Part.";
    partShort.setAttribute("aria-hidden", "true");
    partTh.append(partLong, partShort);
    hr.append(allTh, nameTh, partTh);
    for (const q of questions) {
      const th = document.createElement("th");
      th.className = "ls-q-head";
      const top = document.createElement("span");
      top.className = "ls-q-num";
      top.textContent = `Q${q.number} `;
      const chip = document.createElement("span");
      chip.className = "ls-type-chip";
      chip.textContent = TYPE_CHIP[q.bucket] || "";
      chip.title = BUCKET_LABEL[q.bucket] || "";
      const stem = document.createElement("span");
      stem.className = "ls-q-stem";
      stem.textContent = String(q.stem || "");
      if (q.bucket === "syw") {
        th.classList.add("ls-q-head-syw");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ls-q-head-btn";
        btn.title = "Review each student's board";
        btn.setAttribute("aria-label", "Review each student's board");
        btn.append(boardIcon(), top, chip, stem);
        btn.addEventListener("click", () => {
          const shown = visibleStudents();
          if (!shown.length) return;
          openPanel(q, shown[0]);
        });
        th.appendChild(btn);
      } else {
        th.append(top, chip, stem);
      }
      hr.appendChild(th);
    }
    const scoreTh = document.createElement("th");
    scoreTh.className = "ls-pin-right";
    scoreTh.textContent = "Score";
    hr.appendChild(scoreTh);
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    if (!shown.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = questions.length + 4;
      td.textContent = belowOnly ? "Everyone shown has full participation." : "No students in this class.";
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
    for (const student of shown) {
      const tr = document.createElement("tr");
      if (selected.has(student.student_id)) tr.classList.add("ls-selected");
      const checkTd = document.createElement("td");
      checkTd.className = "ls-pin ls-pin-check";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = selected.has(student.student_id);
      box.setAttribute("aria-label", `Select ${student.name || "student"}`);
      box.addEventListener("change", () => {
        if (box.checked) selected.add(student.student_id);
        else selected.delete(student.student_id);
        paint();
      });
      checkTd.appendChild(box);
      const nameTd = document.createElement("td");
      nameTd.className = "ls-pin ls-pin-name";
      nameTd.textContent = String(student.name || "");
      if (student.cells.some((c) => c.source === "catchup")) {
        const cu = document.createElement("span");
        cu.className = "ls-caught-up";
        cu.textContent = "Caught up";
        nameTd.appendChild(cu);
      }
      const partTd = document.createElement("td");
      partTd.className = `ls-pin ls-pin-part ${isFull(student) ? "ls-full" : "ls-below"}`;
      partTd.textContent = `${student.participation.n}/${student.participation.of}`;
      tr.append(checkTd, nameTd, partTd);
      questions.forEach((q, index) => {
        const cell = student.cells[index];
        const td = document.createElement("td");
        td.className = "ls-cell-td";
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "ls-cell";
        const answered = Boolean(cell.auto_participated) || Boolean(cell.pending);
        let text = "No answer";
        if (q.formative || cell.possible != null) {
          if (cell.pending) text = `Pending 0/${Number(cell.possible) || q.weight || 0}`;
          else if (answered) text = `${Number(cell.earned) || 0}/${Number(cell.possible) || q.weight || 0}`;
        } else if (answered) {
          if (q.bucket === "syw") text = "Board";
          else text = cell.answer || "Answered";
        }
        if (cell.pending) chip.classList.add("ls-cell-pending");
        if (!answered) chip.classList.add("ls-cell-none");
        if (cell.source === "catchup") {
          chip.classList.add("ls-cell-catchup");
          text = `Catch-up ${text}`;
        }
        if (q.bucket === "syw" && answered) chip.classList.add("ls-cell-board");
        if (cell.correct === true) chip.classList.add("ls-cell-right");
        if (cell.correct === false && cell.points === 0 && answered) chip.classList.add("ls-cell-wrong");
        chip.textContent = text.length > 15 ? `${text.slice(0, 14)}…` : text;
        chip.title = text;
        chip.addEventListener("click", (event) => {
          event.stopPropagation();
          if (q.editable && q.bucket !== "syw") openPopover(q, student, chip);
          else openPanel(q, student);
        });
        const holder = document.createElement("span");
        holder.className = "ls-cell-holder";
        holder.appendChild(chip);
        td.appendChild(holder);
        if (cell.changed) {
          chip.classList.add("ls-cell-changed");
          holder.appendChild(
            changeDot(async () => {
              try {
                await writeCell(ctx, student.student_id, q.question_key, null);
              } catch (_err) {
                /* the cell keeps its dot */
              }
              paint();
            }),
          );
        }
        tr.appendChild(td);
      });
      const scoreTd = document.createElement("td");
      scoreTd.className = "ls-pin-right ls-score";
      scoreTd.textContent = student.score.of ? `${student.score.n}/${student.score.of}` : "–";
      tr.appendChild(scoreTd);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
  }

  paint();
  if (!dialog.open && typeof dialog.showModal === "function") dialog.showModal();
}

