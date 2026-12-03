/**
 * Engagement chip epoch guard shared by the student portal and unit tests.
 */

/** Max time to wait on one in-flight ``/state`` before aborting. */
export const STUDENT_STATE_FETCH_MS = 10000;

/**
 * Stateful ``(epoch, rev)`` guard for tier-1 engagement paints.
 */
export function createEngagementEpochGuard() {
  /** @type {string} */
  let lastEngagementEpoch = "";
  /** @type {number} */
  let lastEngagementRev = -1;

  /**
   * True when the server epoch is newer than the last painted chip.
   * @param {{engagement_epoch?: string, engagement_rev?: number, me?: {engagement_epoch?: string, engagement_rev?: number}}} data
   * @returns {boolean}
   */
  function engagementEpochAdvances(data) {
    const epoch = String(
      data?.me?.engagement_epoch || data?.engagement_epoch || ""
    ).trim();
    if (!epoch) return true;
    if (!lastEngagementEpoch) return true;
    return epoch !== lastEngagementEpoch;
  }

  /**
   * Remember the engagement guard the server last painted.
   * @param {{engagement_epoch?: string, engagement_rev?: number, me?: {engagement_epoch?: string, engagement_rev?: number}}} data
   */
  function noteEngagementEpoch(data) {
    const epoch = String(
      data?.me?.engagement_epoch || data?.engagement_epoch || ""
    ).trim();
    if (epoch) lastEngagementEpoch = epoch;
    const rev = Number(data?.me?.engagement_rev ?? data?.engagement_rev);
    if (Number.isFinite(rev)) lastEngagementRev = rev;
  }

  /**
   * @returns {{epoch: string, rev: number}}
   */
  function snapshot() {
    return { epoch: lastEngagementEpoch, rev: lastEngagementRev };
  }

  /**
   * Clear remembered epoch (unit tests).
   */
  function reset() {
    lastEngagementEpoch = "";
    lastEngagementRev = -1;
  }

  return {
    engagementEpochAdvances,
    noteEngagementEpoch,
    snapshot,
    reset,
  };
}