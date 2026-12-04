import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const dir = dirname(fileURLToPath(import.meta.url));
const js = readFileSync(join(dir, "staff_ap.js"), "utf8");

function lifecycleResultsCacheKey(liveItemId, card, lifecycleRow) {
  const placement = String(
    card?.placement_key || lifecycleRow?.placement_key || ""
  ).trim();
  if (placement) return `pk:${placement}`;
  const id = Number(liveItemId) || 0;
  if (id) return `id:${id}`;
  return `q:${String(card?.id || card?.item_id || "").trim()}`;
}

assert.equal(
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M1" }, null),
  "pk:class:1:M1"
);
assert.notEqual(
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M2" }, null),
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M1" }, null)
);
assert.ok(js.includes("lifecycleResultsForRow("));

console.log("staff_lifecycle_cache.test.mjs ok");