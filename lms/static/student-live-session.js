/**
 * Student live-session presence: heartbeat while the tab is open.
 *
 * Runs only on ``/student/home``. Tab close/refresh no longer leaves — a
 * ~20s heartbeat (plus staff overlay sweep) sets ``left_at`` after missed
 * beats. Explicit Leave still posts ``/api/student/leave``.
 */
(function () {
  if (!document.body || !document.body.classList.contains("student-home")) {
    return;
  }

  // The state poll refreshes presence too, and a student counts as gone
  // after 90 s (LIVE_HEARTBEAT_STALE_SECONDS). A beat goes out every 20 s,
  // unless a /state landed in the last 10 s, so one lost beat still leaves
  // the student inside the 90 s window (MCK-620).
  var HEARTBEAT_MS = 20000;
  var SKIP_BEAT_AFTER_STATE_MS = 10000;
  var heartbeatInFlight = false;

  /**
   * Resolve visit token via shared helper when loaded after student-visit-token.js.
   * @returns {string}
   */
  function visitToken() {
    if (typeof window.getStudentVisitToken === "function") {
      return window.getStudentVisitToken();
    }
    return "";
  }

  /**
   * Tell the live page the link dropped or recovered.
   * The portal keeps the last painted frame and toggles Reconnecting… / Retry.
   * @param {boolean} ok
   */
  function noteLink(ok) {
    window.__llovesLiveLinkOk = ok;
    document.dispatchEvent(
      new CustomEvent("lloves-live-link", { detail: { ok: ok } })
    );
  }

  /**
   * POST a presence heartbeat for this tab's attendee.
   * A failed beat does not navigate. The home page stays on the last frame.
   */
  function sendHeartbeat() {
    var url = "/api/student/heartbeat";
    var token = visitToken();
    var body = JSON.stringify({ visit_token: token });
    try {
      if (navigator.sendBeacon && token && document.visibilityState === "hidden") {
        navigator.sendBeacon(url, new Blob([body], { type: "application/json" }));
        return;
      }
    } catch (_err) {
      /* fall through */
    }
    // A slow beat must not stack another one. Hidden tabs already returned
    // through sendBeacon above.
    if (heartbeatInFlight) return;
    heartbeatInFlight = true;
    try {
      var headers = { "Content-Type": "application/json" };
      if (token) {
        headers["X-Student-Visit-Token"] = token;
      }
      fetch(url, {
        method: "POST",
        keepalive: true,
        credentials: "same-origin",
        headers: headers,
        body: body,
      })
        .then(function (res) {
          noteLink(res.ok);
        })
        .catch(function () {
          noteLink(false);
        })
        .finally(function () {
          heartbeatInFlight = false;
        });
    } catch (_err2) {
      heartbeatInFlight = false;
      noteLink(false);
    }
  }

  /**
   * Timer beat: skipped when a /state landed inside the window, since the
   * state route refreshes presence too. Retry, pageshow and visibility
   * events call ``sendHeartbeat`` directly and always beat.
   */
  function sendTimerBeat() {
    if (Date.now() - Number(window.__llovesLastStateOkAt || 0) < SKIP_BEAT_AFTER_STATE_MS) {
      return;
    }
    sendHeartbeat();
  }

  document.addEventListener("lloves-live-retry", sendHeartbeat);
  sendHeartbeat();
  window.setInterval(sendTimerBeat, HEARTBEAT_MS);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      sendHeartbeat();
    }
  });
  window.addEventListener("pageshow", sendHeartbeat);
})();
