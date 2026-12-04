/**
 * Engagement chip epoch guard shared by the student portal and unit tests.
 */

/** Max time to wait on one in-flight ``/state`` before aborting. */
export const STUDENT_STATE_FETCH_MS = 10000;

/**
 * Session or run identity for the engagement paint guard.
 * @param {{live_session_id?: unknown, live_run_key?: unknown, me?: {live_session_id?: unknown, live_run_key?: unknown}}} data
 * @returns {string}
 */
export function engagementSessionKey(data) {
  const sid = data?.live_session_id ?? data?.me?.live_session_id;
  const run = data?.live_run_key ?? data?.me?.live_run_key;
  const sidPart = sid == null ? "" : String(sid).trim();
  const runPart = run == null ? "" : String(run).trim();
  if (!sidPart && !runPart) return "";
  return `${sidPart}\0${runPart}`;
}

/**
 * Incoming ``engagement_rev``, falling back to the epoch's ``rev|`` prefix.
 * @param {{engagement_epoch?: string, engagement_rev?: number, me?: {engagement_epoch?: string, engagement_rev?: number}}} data
 * @returns {number}
 */
export function engagementRevFromPayload(data) {
  const raw = Number(data?.me?.engagement_rev ?? data?.engagement_rev);
  if (Number.isFinite(raw)) return raw;
  const epoch = String(
    data?.me?.engagement_epoch || data?.engagement_epoch || ""
  ).trim();
  const prefix = epoch.split("|", 1)[0];
  const parsed = Number(prefix);
  return Number.isFinite(parsed) ? parsed : NaN;
}

/**
 * Stateful ``(epoch, rev)`` guard for tier-1 engagement paints.
 */
export function createEngagementEpochGuard() {
  /** @type {string} */
  let lastEngagementEpoch = "";
  /** @type {number} */
  let lastEngagementRev = -1;
  /** @type {string} */
  let lastEngagementSessionKey = "";

  /**
   * True when the chip should paint this payload.
   * A lower rev on the same session/run is ignored. A new session or
   * run resets the comparison. Same rev with a different tier1 paints.
   * @param {{engagement_epoch?: string, engagement_rev?: number, live_session_id?: unknown, live_run_key?: unknown, me?: {engagement_epoch?: string, engagement_rev?: number, live_session_id?: unknown, live_run_key?: unknown}}} data
   * @returns {boolean}
   */
  function engagementEpochAdvances(data) {
    const key = engagementSessionKey(data);
    if (key && lastEngagementSessionKey && key !== lastEngagementSessionKey) {
      return true;
    }
    const epoch = String(
      data?.me?.engagement_epoch || data?.engagement_epoch || ""
    ).trim();
    if (!epoch) return true;
    if (!lastEngagementEpoch) return true;
    const rev = engagementRevFromPayload(data);
    if (Number.isFinite(rev) && lastEngagementRev >= 0 && rev < lastEngagementRev) {
      return false;
    }
    return epoch !== lastEngagementEpoch;
  }

  /**
   * Remember the engagement guard the server last painted.
   * @param {{engagement_epoch?: string, engagement_rev?: number, live_session_id?: unknown, live_run_key?: unknown, me?: {engagement_epoch?: string, engagement_rev?: number, live_session_id?: unknown, live_run_key?: unknown}}} data
   */
  function noteEngagementEpoch(data) {
    const epoch = String(
      data?.me?.engagement_epoch || data?.engagement_epoch || ""
    ).trim();
    if (epoch) lastEngagementEpoch = epoch;
    const rev = engagementRevFromPayload(data);
    if (Number.isFinite(rev)) lastEngagementRev = rev;
    const key = engagementSessionKey(data);
    if (key) lastEngagementSessionKey = key;
  }

  /**
   * Adopt a poll's engagement_rev for the next request, never lowering
   * the last painted rev on the same session.
   * @param {{engagement_rev?: number, live_session_id?: unknown, live_run_key?: unknown, me?: {live_session_id?: unknown, live_run_key?: unknown}}} data
   */
  function adoptPolledRev(data) {
    const key = engagementSessionKey(data);
    if (key && lastEngagementSessionKey && key !== lastEngagementSessionKey) {
      return;
    }
    const rev = Number(data?.engagement_rev);
    if (!Number.isFinite(rev)) return;
    if (lastEngagementRev < 0 || rev >= lastEngagementRev) {
      lastEngagementRev = rev;
    }
  }

  /**
   * @returns {{epoch: string, rev: number, sessionKey: string}}
   */
  function snapshot() {
    return {
      epoch: lastEngagementEpoch,
      rev: lastEngagementRev,
      sessionKey: lastEngagementSessionKey,
    };
  }

  /**
   * Clear remembered epoch (unit tests).
   */
  function reset() {
    lastEngagementEpoch = "";
    lastEngagementRev = -1;
    lastEngagementSessionKey = "";
  }

  return {
    engagementEpochAdvances,
    noteEngagementEpoch,
    adoptPolledRev,
    snapshot,
    reset,
  };
}
