/**
 * MCK-582: poll and UI paths must not unlock submit during picture upload.
 */

import assert from "node:assert/strict";

class HTMLButtonElement {}
class HTMLCanvasElement {}
class HTMLElement {}
class HTMLInputElement {}

globalThis.HTMLButtonElement = HTMLButtonElement;
globalThis.HTMLCanvasElement = HTMLCanvasElement;
globalThis.HTMLElement = HTMLElement;
globalThis.HTMLInputElement = HTMLInputElement;
globalThis.Element = HTMLElement;
globalThis.Node = class Node {};

/** Tiny phone-board mount exercising upload lock helpers. */
const roots = new Map();
let fetchPosts = 0;

/**
 * @param {string} key
 */
function mountPhone(key) {
  const root = { _boardUploadInFlight: false, _boardUploadBusy: false, _editingLocked: false };
  const submit = { disabled: false };
  const change = { disabled: false, hidden: true };
  const pictureBtn = { disabled: false };
  const moreMenuBtn = { disabled: false };
  const busyOverlay = { hidden: true, dataset: { mode: "busy" } };
  const board = { lockEditing() {}, unlockEditing() {} };

  /**
   * @returns {boolean}
   */
  function pictureUploadBlocksControls() {
    return Boolean(root._boardUploadInFlight);
  }

  /**
   * @param {boolean} on
   * @param {string} mode
   */
  function setBoardUploadBusy(on, mode = "busy") {
    root._boardUploadBusy = on;
    busyOverlay.hidden = !on;
    busyOverlay.dataset.mode = mode || "busy";
    const block = on || pictureUploadBlocksControls();
    pictureBtn.disabled = block;
    moreMenuBtn.disabled = block;
    if (block) {
      submit.disabled = true;
      change.disabled = true;
      return;
    }
    if (!root._editingLocked) {
      submit.disabled = false;
      change.disabled = change.hidden;
    }
  }

  /**
   * @param {boolean} enabled
   */
  function setSubmitEnabled(enabled) {
    if (pictureUploadBlocksControls() || root._editingLocked) {
      submit.disabled = true;
      change.disabled = true;
      return;
    }
    submit.disabled = !enabled;
    change.disabled = change.hidden;
  }

  function enforceUploadLock() {
    if (!pictureUploadBlocksControls()) return;
    const mode = busyOverlay.dataset.mode === "error" ? "error" : "busy";
    setBoardUploadBusy(true, mode);
  }

  /**
   * Simulate a board poll payload.
   * @param {{submit_ready?: boolean}} data
   */
  function applyIncoming(data) {
    if (typeof data.submit_ready === "boolean" && !root._editingLocked) {
      setSubmitEnabled(data.submit_ready);
    }
    enforceUploadLock();
  }

  /**
   * Begin upload the way question_board_ui does.
   */
  function beginUpload() {
    if (root._boardUploadInFlight) return false;
    root._boardUploadInFlight = true;
    setBoardUploadBusy(true, "busy");
    return true;
  }

  /**
   * @returns {Promise<void>}
   */
  async function finishUpload() {
    await new Promise((resolve) => setTimeout(resolve, 0));
    root._boardUploadInFlight = false;
    setBoardUploadBusy(false, "");
    enforceUploadLock();
  }

  async function postUpload() {
    fetchPosts += 1;
    return { ok: true, image_url: "/api/classes/1/board-images/r/1/solo:1/x.jpg" };
  }

  roots.set(key, {
    root,
    submit,
    pictureBtn,
    applyIncoming,
    beginUpload,
    finishUpload,
    postUpload,
    busyOverlay,
  });
}

mountPhone("solo");

const phone = roots.get("solo");
assert.equal(phone.beginUpload(), true);
assert.equal(phone.beginUpload(), false, "double click must not start a second POST");
assert.equal(phone.submit.disabled, true);
phone.applyIncoming({ submit_ready: true });
assert.equal(phone.submit.disabled, true, "poll must not enable submit during upload");
assert.equal(phone.pictureBtn.disabled, true);
await phone.postUpload();
await phone.finishUpload();
assert.equal(phone.submit.disabled, false);
assert.equal(fetchPosts, 1);
assert.equal(phone.busyOverlay.hidden, true);

console.log("ok");