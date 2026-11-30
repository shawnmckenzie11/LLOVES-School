/** MCK-573: strict safeBoardImageUrl for confined student uploads. */
import { safeBoardImageUrl } from "./board_background.js";

function fail(message) {
  console.error(message);
  process.exit(1);
}

const good =
  "/api/classes/12/board-images/run~key/solo~9/" +
  "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789.jpg";
if (safeBoardImageUrl(good) !== good) fail("valid board-images url was dropped");

for (const bad of [
  "/api/classes/12/board-images/run/key/file.jpg",
  "/api/classes/12/board-images/run/solo~9/not-a-hash.jpg",
  "/api/evil/board-images/1/a/b/hash.jpg",
  "/staff/anything.png",
  "//cdn.example/x.jpg",
  "javascript:alert(1)",
]) {
  if (safeBoardImageUrl(bad) !== "") fail(`unsafe url was kept: ${bad}`);
}

for (const off of [
  "/static/bank-graphs/grid.svg",
  "https://evil.example/api/classes/3/board-images/rk/solo~1/abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789.jpg",
]) {
  if (safeBoardImageUrl(off) !== "") fail(`off-site url was kept: ${off}`);
}

console.log("ok");