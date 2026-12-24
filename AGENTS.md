# Agent guide — LLOVES School

This repository is the **LLOVES** LMS (Admin / Staff / Student) for ELC online delivery. Module packs are Admin-uploaded IMSCC libraries on Fly — **not** committed to git.

## Always load first

1. [`frameworks/school.md`](frameworks/school.md) — ELC identity & online model
2. [`frameworks/class-structure.md`](frameworks/class-structure.md) — 2×75 live + Friday office hours + async; 20-week semester shape
3. [`frameworks/semester.json`](frameworks/semester.json) — current semester phase & dates
4. [`frameworks/canvas-lms.md`](frameworks/canvas-lms.md) — LMS / pack constraints
5. [`lms/SCHOOL.md`](lms/SCHOOL.md) — LLOVES product notes

## Repo map

```
frameworks/     Shared ELC school / class / semester constants
lms/            Flask LMS (Admin / Staff / Student) + curriculum seeds/PDFs
content-builder/ Isolated math lesson factory (static HTML; not the LMS)
tools/math-game-show/   Live Math Game Show (db/schedule/teams; no overlay)
scripts/        syllabus_calendar + canvas unpack/inventory + reingest
agents/         School-facing agent prompts (semester, syllabus calendar)
.cursor/rules/  Always-on school rules
.cursor/skills/ semester-context, syllabus-calendar, local-verify, release-gate
```

## Non-negotiables

- Online ELC delivery (Canvas-shaped async + Zoom sync); not in-person defaults
- Ontario curriculum adherence; use `lms/seeds/` and Ministry PDFs under `lms/sources/ontario-curriculum/` — never invent expectation wording
- Semester-aware pacing from `frameworks/semester.json` (20-week shape, 2 intro days, review week, school-day due dates)
- **No `.imscc` in git** — Admin uploads create `content_libraries` on the Fly volume `/data`
- Do not commit banks, contest dumps, or `.local-data/curriculum/`
- Include docstrings on any new functions/methods
- No change may break MCK-283 fan-out protection. Any PR touching live-class state must keep test_fanout_guard and the 30-seat load budget green; never skip or weaken them.
- Do not commit unless Shawn asks
- Do not `flyctl deploy` unless Shawn explicitly asks

## Google Drive vs this repo

Live **Curriculum** authoring is the other Cursor workspace (ALC-Curriculum / the rclone or git clone). In **LLOVES-School**, the Cursor Google Drive plugin is forbidden. Lesson Slides at class time reads LMS sqlite + `.local-data/curriculum/`, then copies/fills decks with LMS **GoogleSlidesClient** REST (`lms/GOOGLE.md`, Connect Google Slides). Folder IDs in `lms/live_class_constants.py` are documentation only for `ALC / Curriculum / {CODE}`. If a task needs to write that tree, stop and say: open that workspace. Rule: [`.cursor/rules/no-drive-plugin.mdc`](.cursor/rules/no-drive-plugin.mdc).

## Local first / approved Fly deploy

- **Code lane:** feature branch → verify at `http://127.0.0.1:8787` + unit tests → PR → CI → merge **`main`**. A merge runs tests, then the Fly deploy waits in GitHub Actions for Shawn's approval on the `production` environment ([`.github/workflows/deploy.yml`](.github/workflows/deploy.yml)). Feature branches run tests only ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).
- **Ops lane:** live Fly `/data` only; no git unless Shawn asks for a code change.
- Always-on rule: [`.cursor/rules/local-first-workflow.mdc`](.cursor/rules/local-first-workflow.mdc). Skills: [`.cursor/skills/local-verify`](.cursor/skills/local-verify/SKILL.md), [`.cursor/skills/release-gate`](.cursor/skills/release-gate/SKILL.md).
- Do **not** laptop-`flyctl deploy` for routine release; do not commit unless Shawn asks.

## Cursor Cloud specific instructions

Slash-cloud / Cloud Agents boot a **fresh sqlite**, not the laptop DB and not Fly `/data`.

- **Ports:** Cursor Desktop Agents Window → **plug** (top right) → **8787** / LMS dev server → globe. That `http://127.0.0.1:8787/` is the tunnel. Flask binds **`0.0.0.0:8787`** when `LOCAL_DEV_LOGIN=1` (or `HOST=0.0.0.0`) so the plug can connect. Laptop Chrome that is not using the plug will refuse.
- **Logins:** `LOCAL_DEV_LOGIN=1` offline picker. Padlock = Admin, Teacher card = staff. Seeded one-click accounts: `solutions@mckenzian.com` (IT), `shawnmckenzie11.sm@gmail.com` (staff), `local-staff@example.com` (staff). Clicking skips 2SV. Do not type a random Google email — that is a login, not register, and 403s.
- **Demo class:** seed creates 2026–2027 S1 + one Shawn-owned MCF3M class (roster **Maple**) so Run Live Class exists without an `.imscc`. It also ends one M1 C1 + C2 run, so Attendance & Participation → **Module participation & catch-up links** shows the M1 % column and two catch-up links (Maple's course PIN: `1234`).
- **Boot:** `.cursor/environment.json` `start` runs `lms/local_dev_seed.py`; the LMS terminal repeats the seed inside `create_app`. Idempotent. `install` is snapshot-baked and is not enough by itself.

## Production

- App: `lloves-lms` (Fly.io, region `yyz`)
- Public URL: https://alc.mckenzian.com
- Volume: `lloves_data` → `/data` (sqlite + libraries)
- Deploy: a merge to `main` runs tests, then the Fly deploy waits in GitHub Actions for Shawn's approval on the `production` environment. Laptop `flyctl deploy --remote-only` only if Shawn explicitly asks.

## Agent entry points

| Agent | Path | Use when |
|-------|------|----------|
| Semester context | [`agents/semester-context.md`](agents/semester-context.md) | Pacing, calendars, “what week” |
| Syllabus calendar | [`agents/syllabus-calendar.md`](agents/syllabus-calendar.md) | School-day syllabus dates (prefer `--edit`) |
| Local verify | [`.cursor/skills/local-verify/SKILL.md`](.cursor/skills/local-verify/SKILL.md) | UI/API/staff/IT done-when on localhost |
| Release gate | [`.cursor/skills/release-gate/SKILL.md`](.cursor/skills/release-gate/SKILL.md) | PR → CI → merge main → approve `production` → Deploy → `/health` |
| Live lesson author | [`.cursor/agents/live-lesson-author.md`](.cursor/agents/live-lesson-author.md) | One playlist + namespaced `live_items.json` keys (MCF3M / MCR3U) |
| Live class engineer | [`.cursor/agents/live-class-engineer.md`](.cursor/agents/live-class-engineer.md) | Run Live Class runtime (publish, scoring, numeric box, Meet poll results, media/whiteboard) |

## Math content builder (isolated)

Factory lives in [`content-builder/`](content-builder/README.md). **Course Production Director** is the parent/coordinator. Do not mix with `lms/` or the LMS sqlite. Contracts: `content-builder/catalogue/contracts/`. Copywriter owns wording; director owns coherence; engineer implements specs.

| Specialist | Path | Output |
|-------|------|----------|
| Course Production Director | [`.cursor/agents/course-director.md`](.cursor/agents/course-director.md) | Parent/coordinator: workflow, coherence gate, production record |
| Coherence Architect | [`.cursor/agents/coherence-architect.md`](.cursor/agents/coherence-architect.md) | `coherence-contract.json` (MD gate throughline) |
| Lesson director | [`.cursor/agents/lesson-director.md`](.cursor/agents/lesson-director.md) | `lesson-brief.json` |
| Bank curator | [`.cursor/agents/bank-curator.md`](.cursor/agents/bank-curator.md) | `catalogue/banks/` + evaluations |
| Practice designer | [`.cursor/agents/practice-designer.md`](.cursor/agents/practice-designer.md) | `practice-sequence.json` |
| Hook curator | [`.cursor/agents/hook-curator.md`](.cursor/agents/hook-curator.md) | `hook-proposals.json` |
| Visual experience designer | [`.cursor/agents/visual-experience-designer.md`](.cursor/agents/visual-experience-designer.md) | design tokens + student/review CSS |
| Interaction designer | [`.cursor/agents/interaction-designer.md`](.cursor/agents/interaction-designer.md) | `interaction-spec.json` |
| Formative feedback designer | [`.cursor/agents/formative-feedback-designer.md`](.cursor/agents/formative-feedback-designer.md) | `feedback-spec.json` |
| Student copywriter | [`.cursor/agents/student-copywriter.md`](.cursor/agents/student-copywriter.md) | `student-content.json` |
| Lesson engineer | [`.cursor/agents/lesson-engineer.md`](.cursor/agents/lesson-engineer.md) | static HTML + components (worktree if shared) |
| Lesson verifier | [`.cursor/agents/lesson-verifier.md`](.cursor/agents/lesson-verifier.md) | independent pass/fail report |

Overlapping code: isolated Git worktrees ([`.cursor/worktrees.json`](.cursor/worktrees.json), [`content-builder/scripts/isolated-worktree.sh`](content-builder/scripts/isolated-worktree.sh)). Parent copies `content-builder/` paths only. Policies: `.cursor/rules/content-builder-*.mdc`. MCF3M onboarding: `content-builder/packages/MCF3M-builder-input/` → `content-builder/catalogue/onboarding/`.
