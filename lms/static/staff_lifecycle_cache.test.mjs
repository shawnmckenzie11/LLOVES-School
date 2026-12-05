import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const dir = dirname(fileURLToPath(import.meta.url));
const js = readFileSync(join(dir, "staff_ap.js"), "utf8");

/**
 * Pull one top-level function's real source out of staff_ap.js and compile it.
 * @param {string} name Function name.
 * @returns {Function}
 */
function shippedFunction(name) {
  const start = js.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} is missing from staff_ap.js`);
  const open = js.indexOf("{", js.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < js.length; i += 1) {
    if (js[i] === "{") depth += 1;
    if (js[i] === "}" && (depth -= 1) === 0) {
      return new Function(`${js.slice(start, i + 1)}; return ${name};`)();
    }
  }
  throw new Error(`${name} has no closing brace`);
}

const lifecycleResultsCacheKey = shippedFunction("lifecycleResultsCacheKey");

assert.equal(
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M1" }, null),
  "pk:class:1:M1"
);
assert.notEqual(
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M2" }, null),
  lifecycleResultsCacheKey(99, { placement_key: "class:1:M1" }, null)
);
assert.equal(lifecycleResultsCacheKey(99, null, { placement_key: "class:1:M3" }), "pk:class:1:M3");
assert.equal(lifecycleResultsCacheKey(99, {}, null), "id:99");
assert.ok(js.includes("lifecycleResultsForRow("));

console.log("staff_lifecycle_cache.test.mjs ok");
