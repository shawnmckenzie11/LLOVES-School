/**
 * MCK-611 / MCK-532: team boards omit the picture tool in the toolbar DOM.
 */
import { installDom } from "../fixtures/fake_dom.mjs";
import { buildQuestionBoardToolbarForTests } from "./question_board_ui.js";

installDom();

function fail(message) {
  console.error(message);
  process.exit(1);
}

const solo = buildQuestionBoardToolbarForTests({ includePicture: true });
if (!solo.querySelector('[data-tool="picture"]')) {
  fail("solo toolbar should include a picture button");
}

const team = buildQuestionBoardToolbarForTests({ includePicture: false });
if (team.querySelector('[data-tool="picture"]')) {
  fail("team toolbar must not include a picture button");
}
if (!team.querySelector('[data-tool="equation"]')) {
  fail("team toolbar should still include equation");
}

console.log("ok");