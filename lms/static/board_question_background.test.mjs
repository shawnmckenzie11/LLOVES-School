/** Question-art backgrounds stay on; student board images stay confined. */
import { readFileSync } from "node:fs";
import { safeBoardImageUrl, safeStudentBoardImageUrl } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const questionStatic = "/static/bank-graphs/grid.svg";
const questionHttps = "https://alc.example/question.png";
if (safeBoardImageUrl(questionStatic) !== questionStatic) {
  fail("question /static background was blanked");
}
if (safeBoardImageUrl(questionHttps) !== questionHttps) {
  fail("question https background was blanked");
}

const student =
  "/api/classes/12/board-images/run~key/solo~9/" +
  "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789.jpg";
if (safeStudentBoardImageUrl(student) !== student) {
  fail("confined student upload was dropped");
}
if (safeStudentBoardImageUrl(questionHttps) !== "") {
  fail("student board image accepted an https url");
}
if (safeStudentBoardImageUrl(questionStatic) !== "") {
  fail("student board image accepted a static path");
}

const show = readFileSync(new URL("./poll_board_show.js", import.meta.url), "utf8");
if (!show.includes("safeBoardImageUrl(board && board.image_url)")) {
  fail("projector question art no longer uses safeBoardImageUrl");
}
const whiteboard = readFileSync(new URL("./live_whiteboard.js", import.meta.url), "utf8");
if (!whiteboard.includes("safeStudentBoardImageUrl(raw?.url)")) {
  fail("student board image layer no longer uses the strict check");
}

console.log("ok");
