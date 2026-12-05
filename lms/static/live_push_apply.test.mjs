/**
 * MCK-627 phone rules: which postcards paint, when a stamp part swaps,
 * the 180 s valve, per-kind counts, and that the phone never scores.
 * Run: node lms/static/live_push_apply.test.mjs
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  POSTCARD_INVENTORY,
  PUSH_VALVE_MS,
  createPushCounts,
  createStampChain,
  groupStateDecision,
  parseStampParts,
  postcardHandling,
  revealWaitsForServerScore,
} from "./live_push_apply.js";

const here = dirname(fileURLToPath(import.meta.url));
const portal = readFileSync(join(here, "student-portal.js"), "utf8");
const pushSrc = readFileSync(join(here, "live_push_apply.js"), "utf8");

let failed = 0;
function test(name, fn) {
  try {
    fn();
  } catch (err) {
    failed += 1;
    console.error(`FAIL ${name}: ${err && err.message ? err.message : err}`);
  }
}
function ok(cond, message) {
  if (!cond) throw new Error(message);
}
function eq(a, b, message) {
  const x = JSON.stringify(a);
  const y = JSON.stringify(b);
  if (x !== y) throw new Error(`${message}: ${x} !== ${y}`);
}

const C0 = "a".repeat(16);
const C1 = "b".repeat(16);
const G0 = "c".repeat(16);
const G1 = "d".repeat(16);
const G2 = "e".repeat(16);
const S0 = "f".repeat(16);
const parts0 = `${C0}.${G0}.${S0}`;

/** A chain that just took a full /state with the stream open. */
function freshChain(now = 1000) {
  const chain = createStampChain();
  chain.noteState(parts0, true, now, true);
  return chain;
}

test("test_unchanged_reply_without_parts_keeps_the_chain", () => {
  const chain = freshChain();
  chain.noteState(undefined, true, 2000, false);
  eq(chain.swap("g", { prev: G0, next: G1 }), "swapped", "unchanged kept the parts");
  chain.noteState(undefined, true, 3000, true);
  eq(chain.swap("g", { prev: G1, next: G2 }), "off", "a full build without parts drops them");
});

test("test_fallback_counter_per_kind", () => {
  const counts = createPushCounts();
  counts.applied("group_state");
  counts.applied("group_state");
  counts.fallback("group_state", "chain_gap");
  counts.fallback("prompt", postcardHandling("prompt"));
  counts.fallback("mystery", postcardHandling("mystery"));
  const snap = counts.snapshot();
  eq(snap.group_state, { applied: 2, fallback: { chain_gap: 1 } }, "group_state counts");
  eq(snap.prompt.fallback, { "refetch:card_then_full_question": 1 }, "prompt reason");
  eq(snap.mystery.fallback, { "refetch:unknown_kind": 1 }, "unknown kind reason");
  ok(portal.includes("window.__llovesPushCounts"), "counts not exposed for the harness");
});

test("inventory_reasons", () => {
  for (const [kind, handling] of Object.entries(POSTCARD_INVENTORY)) {
    ok(/^(apply|none|deny|refetch:[a-z_]+)$/.test(handling), `${kind}: ${handling}`);
  }
  eq(postcardHandling("group_state"), "apply", "group_state applies");
  eq(postcardHandling(""), "refetch:unknown_kind", "empty kind");
});

test("test_valve_poll_omits_stamp_after_180s_of_postcards_only", () => {
  ok(PUSH_VALVE_MS === 180000, "valve must be 180 s");
  const chain = freshChain(0);
  ok(chain.trySwap("g", { prev: G0, next: G1 }), "swap");
  const before = chain.pollFields("STAMP", PUSH_VALVE_MS - 1);
  eq(before, { valve: false, stamp: "STAMP", parts: `${C0}.${G1}.${S0}` }, "before the valve");
  const at = chain.pollFields("STAMP", PUSH_VALVE_MS);
  eq(at, { valve: true }, "at the valve the stamp is left off");
  // Without a swap the valve never fires: a plain stamp already rebuilds
  // whenever anything moved.
  const plain = freshChain(0);
  eq(plain.pollFields("STAMP", PUSH_VALVE_MS * 3).valve, false, "no swap, no valve");
});

test("test_valve_builds_are_counted", () => {
  const chain = freshChain(0);
  chain.trySwap("g", { prev: G0, next: G1 });
  chain.pollFields("STAMP", PUSH_VALVE_MS);
  eq(chain.snapshot().valveBuilds, 1, "one build");
  // The full /state lands; the count stays, the valve resets.
  chain.noteState(`${C0}.${G1}.${S0}`, true, PUSH_VALVE_MS + 10, true);
  eq(chain.snapshot().valveDue, false, "valve reset");
  chain.trySwap("g", { prev: G1, next: G2 });
  eq(chain.pollFields("STAMP", PUSH_VALVE_MS + 20).valve, false, "fresh window");
  chain.pollFields("STAMP", PUSH_VALVE_MS * 2 + 10);
  eq(chain.snapshot().valveBuilds, 2, "second build counted");
  ok(/valveBuilds/.test(portal) || /__llovesStampChain/.test(portal), "valve count not exposed");
});

test("test_stamp_swap_cleared_on_reconnect", () => {
  const chain = freshChain();
  ok(chain.trySwap("g", { prev: G0, next: G1 }), "swap");
  chain.breakContinuity();
  eq(chain.pollFields("STAMP", 2000).parts, undefined, "swapped parts dropped");
  ok(!chain.trySwap("g", { prev: G1, next: G2 }), "no swap until a full /state");
  // An unchanged poll does not restore continuity; only a rebuild does.
  chain.noteState(parts0, true, 3000, false);
  ok(!chain.trySwap("g", { prev: G0, next: G1 }), "unchanged poll is not a fresh base");
  chain.noteState(parts0, true, 4000, true);
  ok(chain.trySwap("g", { prev: G0, next: G1 }), "full /state restores");
  // The portal breaks continuity on resync, busy, and a stream without resume.
  const hello = portal.split("onHello(event)")[1].split("onBusy")[0];
  ok(hello.includes("breakContinuity()"), "hello must break continuity");
  ok(/resume\)\s*!==\s*1\)\s*stampChain\.freshStream\(event\?\.floor\)/.test(hello), "fresh stream checks the ring floor");
  const busy = portal.split("onBusy()")[1].split("}")[0];
  ok(busy.includes("breakContinuity()"), "busy must break continuity");
});

test("swap_rules", () => {
  const chain = freshChain();
  ok(!chain.trySwap("s", { prev: S0, next: G1 }), "self part never swaps");
  ok(!chain.trySwap("g", { prev: G2, next: G1 }), "wrong prev");
  ok(!chain.trySwap("g", { prev: "xyz", next: G1 }), "bad token");
  chain.markRefetch();
  ok(!chain.trySwap("g", { prev: G0, next: G1 }), "refetch pending");
  const closed = createStampChain();
  closed.noteState(parts0, false, 1000, true);
  ok(!closed.trySwap("c", { prev: C0, next: C1 }), "no stream, no swap");
  eq(parseStampParts("a.b"), null, "bad parts");
});

test("test_fresh_stream_keeps_continuity_only_above_the_ring_floor", () => {
  const chain = createStampChain();
  chain.noteState(parts0, false, 1000, true, 40);
  ok(!chain.snapshot().continuous, "no stream at the /state");
  ok(chain.freshStream(0), "nothing pruned: the replay covers the gap");
  ok(chain.trySwap("g", { prev: G0, next: G1 }), "swaps after a fresh stream");
  const late = createStampChain();
  late.noteState(parts0, false, 1000, true, 40);
  ok(!late.freshStream(41), "the ring lost ids after this /state");
  ok(!late.trySwap("g", { prev: G0, next: G1 }), "no swap");
  eq(late.swap("g", { prev: G0, next: G1 }), "off", "off, not a gap: the next poll rebuilds");
});

test("test_replayed_postcard_is_skipped", () => {
  const chain = createStampChain();
  chain.noteState(parts0, true, 1000, true, 40);
  ok(chain.isCovered(40) && chain.isCovered(12), "at or below the /state tip");
  ok(!chain.isCovered(41), "newer than the /state");
  ok(!chain.isCovered(0), "no id");
  chain.noteApplied(41);
  ok(chain.isCovered(41), "stream order moves the floor");
  const on = portal.split("onNews(event)")[1].split("if (event && event.type === \"google_slide\")")[0];
  ok(on.includes("isCovered(event?.news_id)") && on.includes("if (replayed) return;"), "onNews skips replays");
  const wire = readFileSync(join(here, "live_news_wire.js"), "utf8");
  ok(/event\.news_id = newsId/.test(wire), "the wire attaches the SSE id");
});

test("swap_gap_vs_off", () => {
  const chain = freshChain();
  eq(chain.swap("g", { prev: G2, next: G1 }), "gap", "missed postcard");
  chain.markRefetch();
  eq(chain.swap("g", { prev: G0, next: G1 }), "off", "refetch already pending");
  for (const fn of ["applyGroupStatePush", "swapClassPartOrRefetch"]) {
    const body = portal.split(`function ${fn}(`)[1].split("\nfunction ")[0];
    ok(/=== "gap"|!== "gap"/.test(body), `${fn} refetches only on a gap`);
  }
});

test("test_older_group_rev_is_ignored", () => {
  const row = { id: 5, status: "active" };
  const card = { flow: "turns" };
  eq(groupStateDecision({ card, group_rev: 9 }, { row, closed: false, lastRev: 9, inflight: false }), "ignore:older", "same rev");
  eq(groupStateDecision({ card, group_rev: 8 }, { row, closed: false, lastRev: 9, inflight: false }), "ignore:older", "older rev");
  eq(groupStateDecision({ card, group_rev: 10 }, { row, closed: false, lastRev: 9, inflight: false }), "apply", "newer");
  eq(groupStateDecision({ card, group_rev: 10 }, { row, closed: true, lastRev: 0, inflight: false }), "ignore:closed", "closed");
  eq(groupStateDecision({ card, group_rev: 10 }, { row: { status: "closed" }, closed: false, lastRev: 0, inflight: false }), "ignore:closed", "row closed");
});

test("test_pending_tap_until_rev", () => {
  const row = { id: 5, status: "active" };
  eq(
    groupStateDecision({ card: {}, group_rev: 4 }, { row, closed: false, lastRev: 0, inflight: true }),
    "buffer",
    "a teammate push during my tap waits",
  );
  const post = portal.split("async function postGroupFlow")[1].split("\nasync function ")[0];
  ok(post.includes("groupTapsInFlight"), "tap marks in flight");
  ok(/finally\s*{[\s\S]*groupBuffered/.test(post), "buffered push applies after the reply");
});

test("test_oversize_or_unknown_kind_refetches_once", () => {
  eq(groupStateDecision({ group_rev: 3 }, { row: {}, closed: false, lastRev: 0, inflight: false }), "refetch:bad_card", "no card");
  eq(groupStateDecision({ card: {}, group_rev: 0 }, { row: {}, closed: false, lastRev: 0, inflight: false }), "refetch:bad_card", "no rev");
  eq(postcardHandling("brand_new_kind"), "refetch:unknown_kind", "unknown kind");
  const onNews = portal.split("onNews(event)")[1].split("onHello")[0];
  const tail = onNews.slice(onNews.lastIndexOf("pushCounts.fallback(spread"));
  ok(tail.includes("markRefetch()") && tail.includes("void tick()"), "unknown kind falls back to one /state");
});

test("test_state_seq_jump_refetches_once", () => {
  const timer = portal.split("function scheduleNewsState()")[1].split("\n}\n")[0];
  ok(/if \(studentNewsTimer\) return;/.test(timer), "a waiting refetch absorbs later postcards");
});

test("test_resync_is_idempotent", () => {
  const chain = freshChain();
  chain.trySwap("c", { prev: C0, next: C1 });
  chain.breakContinuity();
  chain.breakContinuity();
  chain.markRefetch();
  chain.markRefetch();
  const snap = chain.snapshot();
  eq([snap.parts, snap.continuous, snap.swapped, snap.refetchPending], [null, false, false, true], "two resyncs, one state");
  const hello = portal.split("onHello(event)")[1].split("onBusy")[0];
  ok(hello.includes("scheduleNewsState()"), "resync uses the jittered debounced fetch");
  ok(!hello.includes("void tick()"), "resync never fires an instant fetch");
});

test("test_resync_queues_submit", () => {
  // A resync only schedules a read; it never clears the outbox or the
  // card a student is typing in.
  const hello = portal.split("onHello(event)")[1].split("onBusy")[0];
  ok(!/outbox|clearPending|innerHTML/.test(hello), "resync must not drop queued answers");
  const label = portal.split("function armStudentResyncLabel()")[1].split("\n}\n")[0];
  ok(label.includes("2000"), "Updating… waits ~2 s");
});

test("test_missed_push_then_later_snapshot_converges", () => {
  // Phone missed G0->G1, then sees G1->G2: no swap, one refetch, and the
  // snapshot from /state is taken whole.
  const chain = freshChain();
  ok(!chain.trySwap("g", { prev: G1, next: G2 }), "gap is not swapped");
  chain.markRefetch();
  chain.noteState(`${C0}.${G2}.${S0}`, true, 5000, true);
  eq(chain.snapshot().parts, { c: C0, g: G2, s: S0 }, "snapshot wins");
  ok(chain.trySwap("g", { prev: G2, next: G1 }), "chain resumes from the snapshot");
});

test("test_client_never_computes_correctness", () => {
  ok(revealWaitsForServerScore({ my_response: { choice: 1 } }, { reveal: 1 }), "own answer waits");
  ok(revealWaitsForServerScore({ group_submit: {} }, { reveal: 1 }), "team answer waits");
  ok(!revealWaitsForServerScore({}, { reveal: 1 }), "no answer paints the reveal");
  ok(!revealWaitsForServerScore({ my_response: {}, show_answer: true }, { reveal: 1 }), "already revealed");
  ok(!revealWaitsForServerScore({ my_response: {} }, { reveal: 0 }), "not a reveal");
  const reads = /\.(correct\w*|is_right|right|score\w*|points)\b|\[["'](correct|score|points)/;
  const code = pushSrc.replace(/\/\*\*[\s\S]*?\*\/|\/\/.*$/gm, "");
  ok(!reads.test(code), "push rules read no score");
  const push = portal.split("function applyResultsViewPush(event)")[1].split("\nfunction ")[0];
  ok(!reads.test(push.replace(/\/\/.*$/gm, "")), "reveal push must not score");
  const group = portal.split("function applyGroupStatePush(event)")[1].split("\nfunction ")[0];
  ok(!reads.test(group.replace(/\/\/.*$/gm, "")), "group push must not score");
});

test("test_postcard_apply_does_not_set_llovesLastStateOkAt", () => {
  for (const fn of ["applyGroupStatePush", "paintGroupCard", "applyResultsViewPush", "applySurfaceShow"]) {
    const body = portal.split(`function ${fn}(`)[1].split("\nfunction ")[0];
    ok(!body.includes("__llovesLastStateOkAt"), `${fn} must not mark /state fresh`);
  }
});

if (failed) {
  console.error(`${failed} failed`);
  process.exit(1);
}
console.log("live_push_apply ok");
