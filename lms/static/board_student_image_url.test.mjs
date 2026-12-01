/** MCK-573: question art stays broad; student uploads stay confined. */
import { safeBoardImageUrl, safeStudentBoardImageUrl } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const good =
  "/api/classes/12/board-images/run~key/solo~9/" +
  "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789.jpg";
if (safeStudentBoardImageUrl(good) !== good) fail("valid board-images url was dropped");
if (safeBoardImageUrl(good) !== good) fail("question helper dropped a site path");

for (const bad of [
  "/api/classes/12/board-images/run/key/file.jpg",
  "/api/classes/12/board-images/run/solo~9/not-a-hash.jpg",
  "/api/evil/board-images/1/a/b/hash.jpg",
  "/staff/anything.png",
  "//cdn.example/x.jpg",
  "javascript:alert(1)",
  "https://evil.example/pic.jpg",
]) {
  if (safeStudentBoardImageUrl(bad) !== "") fail(`unsafe student url was kept: ${bad}`);
}

if (safeBoardImageUrl("/static/bank-graphs/grid.svg") !== "/static/bank-graphs/grid.svg") {
  fail("static question art was dropped");
}
if (safeBoardImageUrl("https://alc.example/img.png") !== "https://alc.example/img.png") {
  fail("https question art was dropped");
}
if (safeBoardImageUrl("javascript:alert(1)") !== "") fail("javascript url was kept");

console.log("ok");
