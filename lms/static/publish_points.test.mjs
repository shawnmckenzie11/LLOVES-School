// MCK-635: node static/publish_points.test.mjs
import assert from "node:assert/strict";
import {
  phonePointsChipHtml,
  publishPointsHtml,
  publishPointsPrefill,
  publishedPoints,
} from "./publish_points.js";

const base = { liveItemId: 7, status: "inactive", typeLabel: "MC", group: false };

// Pre-publish: 1–5 radios, prefilled from live_points (clamped), checked once.
const strip = publishPointsHtml({ ...base, item: { type: "mc", live_points: 3 } });
assert.equal((strip.match(/data-publish-points="7"/g) || []).length, 5);
assert.match(strip, /value="3" data-publish-points="7" checked/);
assert.equal((strip.match(/ checked/g) || []).length, 1);
assert.doesNotMatch(strip, /value="0"/);
assert.match(strip, /<legend>Points<\/legend>/);
assert.equal(publishPointsPrefill({ live_points: 0 }), 1);
assert.equal(publishPointsPrefill({ live_points: 9 }), 5);
assert.equal(publishPointsPrefill({}), 1);

// A 0-point Show Your Work board stays Practice until the teacher picks 1–5.
const practice = publishPointsHtml({
  ...base,
  typeLabel: "Show Your Work",
  item: { type: "poll", answer_with: "board", live_points: 0 },
});
assert.match(practice, />Practice</);
assert.doesNotMatch(practice, / checked/);
assert.equal((practice.match(/data-publish-points="7"/g) || []).length, 5);
assert.match(
  publishPointsHtml({
    ...base,
    typeLabel: "Show Your Work",
    item: { type: "poll", answer_with: "board", live_points: 0 },
    pick: 4,
  }),
  /value="4" data-publish-points="7" checked/
);

// The teacher's pick wins over the prefill.
assert.match(
  publishPointsHtml({ ...base, item: { live_points: 1 }, pick: 4 }),
  /value="4" data-publish-points="7" checked/
);

// Every individual type takes it; Formative is read-only; group is Team points.
for (const typeLabel of ["MC", "Numeric", "Rank", "Poll", "Show Your Work"]) {
  assert.match(publishPointsHtml({ ...base, typeLabel, item: {} }), /data-publish-points="7"/, typeLabel);
}
const formative = publishPointsHtml({ ...base, typeLabel: "Formative", item: { live_points: 4 } });
assert.doesNotMatch(formative, /<input/);
assert.match(formative, />4 pts</);
assert.match(publishPointsHtml({ ...base, group: true, item: {} }), />Team points</);
assert.equal(publishPointsHtml({ ...base, typeLabel: "", item: {} }), "");
assert.equal(publishPointsHtml({ ...base, item: { type: "mc", vote_source: { prompt_id: 1 } } }), "");
assert.equal(publishPointsHtml({ ...base, typeLabel: "Show Your Work", item: { type: "team_draw" } }), "");

// After publish: read-only N pts, "Practice" for an old 0-point board.
const live = publishPointsHtml({ ...base, status: "active", item: { points_set_at_publish: 1 } });
assert.doesNotMatch(live, /<input/);
assert.match(live, />1 pt</);
assert.match(
  publishPointsHtml({ ...base, status: "closed", typeLabel: "Show Your Work", item: { live_points: 0 } }),
  />Practice</
);
assert.equal(publishPointsHtml({ ...base, status: "closed", item: { live_points: 2 } }), "");

// Marker parsing.
assert.equal(publishedPoints({ points_set_at_publish: true }), null);
assert.equal(publishedPoints({ points_set_at_publish: 6 }), null);
assert.equal(publishedPoints({ points: 3 }), null);

// Phone chip: N pts open, earned/possible once closed, boards stay N pts.
const content = { points_set_at_publish: 3 };
assert.match(phonePointsChipHtml({ content, closed: false, answered: true, board: false }), />3 pts</);
assert.match(phonePointsChipHtml({ content, closed: true, answered: true, board: false }), />3\/3 pts</);
assert.match(phonePointsChipHtml({ content, closed: true, answered: false, board: false }), />0\/3 pts</);
assert.match(phonePointsChipHtml({ content, closed: true, answered: true, board: true }), />3 pts</);
assert.equal(phonePointsChipHtml({ content: {}, closed: false, answered: false, board: false }), "");

console.log("publish_points ok");
