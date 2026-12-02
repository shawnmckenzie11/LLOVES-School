/**
 * Node checks for live-poll soft chrome and MCK-596 backoff math.
 */
import {
  POLL_BACKOFF_BASE_MS,
  POLL_BACKOFF_MAX_MS,
  POLL_FAST_RESPONSE_MS,
  POLL_SLOW_RESPONSE_MS,
  RECONNECT_PENDING_MS,
  RETRY_AFTER_MAX_MS,
  STUDENT_RECONNECT_PILL_COPY,
  STUDENT_STALENESS_PILL_MS,
  TEACHER_DELAY_NOTE_MS,
  TEACHER_DELAY_NOTE_COPY,
  applyPollRtt,
  artifactMountAction,
  isLiveStateBusy,
  jitterPollDelay,
  mediaMountKey,
  mergePollBackoffMs,
  nextPollBackoffMs,
  parseRetryAfterMs,
  reconnectCopy,
  reconnectMode,
  scheduledPollDelayMs,
  shouldApplyLiveSnapshot,
  markLiveDataStale,
  staleIndicatorHidePlan,
  staleIndicatorShouldShow,
  studentStalePillCopy,
  studentStaleReconnectMode,
  teacherDelayNoteCopy,
} from "./live_poll_feel.js";

const shed = {
  ok: true,
  error: "state unavailable",
  status: "waiting",
  retry: true,
  fault: "Live class is busy. Retry.",
};

if (!isLiveStateBusy(shed)) {
  console.error("boot shed JSON must be busy, not a navigation");
  process.exit(1);
}
if (shouldApplyLiveSnapshot(shed, 4)) {
  console.error("shed JSON must not replace the last frame");
  process.exit(1);
}
if (isLiveStateBusy({ phase: "ended", fault: "Live class state is gone." })) {
  console.error("ended Meet is not a busy retry");
  process.exit(1);
}

let delay = 0;
const seen = [];
for (let i = 0; i < 6; i += 1) {
  delay = nextPollBackoffMs(delay);
  seen.push(delay);
  if (delay <= 0) {
    console.error("backoff returned 0");
    process.exit(1);
  }
}
if (seen[0] !== POLL_BACKOFF_BASE_MS || seen[seen.length - 1] !== POLL_BACKOFF_MAX_MS) {
  console.error("backoff did not grow to the cap", seen);
  process.exit(1);
}

const studentFloor = nextPollBackoffMs(0, POLL_BACKOFF_BASE_MS);
if (studentFloor !== POLL_BACKOFF_BASE_MS) {
  console.error("backoff floor must be 2s not the 20s healthy poll", studentFloor);
  process.exit(1);
}
const secondBusy = nextPollBackoffMs(studentFloor, POLL_BACKOFF_BASE_MS);
if (secondBusy < studentFloor || secondBusy > POLL_BACKOFF_MAX_MS) {
  console.error("second busy step must grow, not shrink below 16s cap", secondBusy);
  process.exit(1);
}

if (mergePollBackoffMs(0, { retryAfterMs: 10_000 }) < 10_000) {
  console.error("Retry-After floor must be at least 10s");
  process.exit(1);
}
if (mergePollBackoffMs(0, { retryAfterMs: 99_000 }) > RETRY_AFTER_MAX_MS) {
  console.error("Retry-After must clamp to 16s cap");
  process.exit(1);
}
const jittered = jitterPollDelay(10_000, 0.5);
if (jittered < 8000 || jittered > 12_000) {
  console.error("jitter must stay within ±20%", jittered);
  process.exit(1);
}
if (scheduledPollDelayMs(10_000, 4000, 0.5) !== jittered) {
  console.error("scheduledPollDelayMs must jitter when backing off");
  process.exit(1);
}
if (scheduledPollDelayMs(0, 4000, 0.5) !== 4000) {
  console.error("healthy schedule uses the healthy interval");
  process.exit(1);
}

if (parseRetryAfterMs("10") !== 10_000) {
  console.error("delta-seconds Retry-After");
  process.exit(1);
}
const future = new Date(Date.now() + 5000).toUTCString();
if (parseRetryAfterMs(future) < 4000 || parseRetryAfterMs(future) > 6000) {
  console.error("HTTP-date Retry-After");
  process.exit(1);
}

let health = applyPollRtt(0, 0, POLL_SLOW_RESPONSE_MS + 1);
if (!health.slowStep || health.backoffMs < POLL_BACKOFF_BASE_MS) {
  console.error("slow 200 must step backoff once");
  process.exit(1);
}
health = applyPollRtt(health.backoffMs, health.fastStreak, POLL_FAST_RESPONSE_MS - 1);
health = applyPollRtt(health.backoffMs, health.fastStreak, POLL_FAST_RESPONSE_MS - 1);
if (!health.resetBackoff || health.backoffMs !== 0) {
  console.error("two fast polls reset backoff");
  process.exit(1);
}

if (POLL_SLOW_RESPONSE_MS >= RECONNECT_PENDING_MS) {
  console.error("slow threshold should sit below pending chrome delay");
  process.exit(1);
}
if (STUDENT_STALENESS_PILL_MS !== 8000) {
  console.error("student pill threshold must be 8s");
  process.exit(1);
}
if (TEACHER_DELAY_NOTE_MS !== 5000) {
  console.error("teacher delay note must be 5s");
  process.exit(1);
}
if (!STUDENT_RECONNECT_PILL_COPY.includes("Reconnecting")) {
  console.error("student pill copy constant");
  process.exit(1);
}
if (TEACHER_DELAY_NOTE_COPY !== "Live data delayed") {
  console.error("teacher delay copy");
  process.exit(1);
}

if (reconnectMode(1_000, 1_100, "inflight") !== "ok") {
  console.error("pending chrome must wait ~2000ms");
  process.exit(1);
}
if (studentStaleReconnectMode(1_000, 8_900) !== "ok") {
  console.error("student pill must wait 8s");
  process.exit(1);
}
if (studentStaleReconnectMode(1_000, 9_100) !== "pending") {
  console.error("student pill at 8s staleness");
  process.exit(1);
}
if (reconnectCopy(reconnectMode(1_000, 3_100, "inflight")) !== "Reconnecting…") {
  console.error("pending copy");
  process.exit(1);
}
if (reconnectCopy(reconnectMode(1_000, 1_050, "busy")) !== "Live class is busy") {
  console.error("busy copy");
  process.exit(1);
}
if (reconnectCopy(reconnectMode(1_000, 5_200, "busy")) !== "Still reconnecting — Retry") {
  console.error("stuck copy");
  process.exit(1);
}
if (shouldApplyLiveSnapshot({ state_seq: 3, teacher_state: { state_seq: 3 } }, 5)) {
  console.error("older state_seq must keep the last frame");
  process.exit(1);
}
if (!shouldApplyLiveSnapshot({ state_seq: 5, ok: true }, 5)) {
  console.error("same state_seq may refresh light fields");
  process.exit(1);
}
if (shouldApplyLiveSnapshot({ teacher_state: { state_seq: 4 } }, 6)) {
  console.error("stale page frame must not apply");
  process.exit(1);
}

const slice = {
  url: "/static/live-media/m1c2-transforms.html",
  ref: "/static/live-media/m1c2-transforms.html",
  media_version: "/static/live-media/m1c2-transforms.html",
  params: { a: 1 },
};
const absolute = {
  url: "https://alc.mckenzian.com/static/live-media/m1c2-transforms.html?role=teacher",
  params: { a: 4 },
};
const mounted = mediaMountKey(slice, "teacher");
if (mediaMountKey(absolute, "teacher") !== mounted) {
  console.error("absolute src and param peel must keep the Artifact mount", mounted);
  process.exit(1);
}
if (artifactMountAction(mounted, mediaMountKey(absolute, "teacher")) !== "keep") {
  console.error("poll must not remount a stable Artifact");
  process.exit(1);
}
if (artifactMountAction(mounted, "") !== "keep") {
  console.error("a poll that omits media must not tear the iframe");
  process.exit(1);
}
if (artifactMountAction(mounted, "", true) !== "clear") {
  console.error("teacher clear may unmount");
  process.exit(1);
}
const bumped = mediaMountKey({ ...slice, media_version: "2" }, "teacher");
if (bumped === mounted || artifactMountAction(mounted, bumped) !== "mount") {
  console.error("media_version bump is a remount");
  process.exit(1);
}
const other = mediaMountKey(
  { url: "/static/live-media/m1c1-c1-real-slice.html" },
  "teacher"
);
if (artifactMountAction(mounted, other) !== "mount") {
  console.error("ref change is a remount");
  process.exit(1);
}


// MCK-596: medium-slow fresh polls must not imply staleness from RTT alone.
{
  let backoff = 0;
  let streak = 0;
  let stale = 0;
  for (let i = 0; i < 12; i += 1) {
    const health = applyPollRtt(backoff, streak, 1100);
    backoff = health.backoffMs;
    streak = health.fastStreak;
  }
  if (staleIndicatorShouldShow(stale, 120_000, STUDENT_STALENESS_PILL_MS)) {
    console.error("medium-slow fresh polls must not show pill");
    process.exit(1);
  }
}

// Busy >8s shows pill threshold.
{
  const stale = markLiveDataStale(0, 1_000);
  if (staleIndicatorShouldShow(stale, 7_000, STUDENT_STALENESS_PILL_MS)) {
    console.error("pill before 8s");
    process.exit(1);
  }
  if (!staleIndicatorShouldShow(stale, 9_000, STUDENT_STALENESS_PILL_MS)) {
    console.error("pill after 8s busy");
    process.exit(1);
  }
}

// First fresh frame hides after 2s minimum once pill was shown.
{
  const pillAt = 9_000;
  const plan = staleIndicatorHidePlan(pillAt, 9_500);
  if (plan.hideNow || plan.deferMs !== 1_500) {
    console.error("stale hide plan", plan);
    process.exit(1);
  }
  const done = staleIndicatorHidePlan(pillAt, 11_500);
  if (!done.hideNow) {
    console.error("stale should hide after min visible");
    process.exit(1);
  }
}

if (studentStalePillCopy({}) !== "Reconnecting…") {
  console.error("base pill copy");
  process.exit(1);
}
if (!studentStalePillCopy({ submittedConfirmed: true }).includes("Saved answers")) {
  console.error("saved pill copy");
  process.exit(1);
}
if (!studentStalePillCopy({ queuedUnsent: true }).includes("when you're back")) {
  console.error("queued pill copy");
  process.exit(1);
}
if (!teacherDelayNoteCopy(1_000, 13_000).includes("· 12s")) {
  console.error("teacher delay age");
  process.exit(1);
}


console.log("ok");