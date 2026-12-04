/**
 * MCK-155 PR C node checks: option B MC steps and the take-turns card.
 */
import { readFileSync } from "node:fs";
import {
  GROUP_FLOW_COPY,
  MC_MATCH_HELP,
  RANK_CHECK_HELP,
  RANK_ORDER_CHANGED_NOTE,
  choiceLetter,
  liveRankCardHtml,
  mcAgreeStepHtml,
  mcFlowStep,
  mcLockedHtml,
  mcMatchHtml,
  mcMemberPicksHtml,
  mcPickStepHtml,
  rankTurnCue,
  rankTurnsHtml,
  stillChoosingLine,
  groupSubmitCardIsStale,
  mergeGroupSubmitState,
  turnsCardIsStale,
} from "./group_flows.js";
import { groupInstructionHtml } from "./group_instructions.js";
import { groupSetupHtml, groupSetupOptionsHtml, groupSubmitVariant } from "./group_setup.js";

let failures = 0;
function check(cond, msg) {
  if (!cond) {
    failures += 1;
    console.error(`FAIL: ${msg}`);
  }
}

// Wonder v2 copy, exact.
check(GROUP_FLOW_COPY.pickButton === "Send my pick", "pick button");
check(GROUP_FLOW_COPY.stillChoosing === "Still choosing: {names}", "still choosing");
check(GROUP_FLOW_COPY.locked === "Your group's answer is locked.", "locked");
check(GROUP_FLOW_COPY.blocked === "You've placed one. Waiting for {names}.", "blocked");
check(GROUP_FLOW_COPY.done === "Your group's order is in.", "done");

// MC steps.
const flow = { flow: "pick_then_agree" };
check(mcFlowStep({}) === "", "not option B");
check(mcFlowStep({ ...flow, pick_step: true, my_pick: "" }) === "pick", "pick");
check(mcFlowStep({ ...flow, pick_step: true, my_pick: "B" }) === "wait", "wait");
check(mcFlowStep({ ...flow, pick_step: false }) === "agree", "agree");
check(mcFlowStep({ ...flow, pick_step: false, submitted: true }) === "locked", "locked");
check(stillChoosingLine(["Ben", "Cy"]) === "Still choosing: Ben, Cy", "names");
check(stillChoosingLine(["Cy Twin", "Cy Other", "🦊 Fox"]) === "Still choosing: Cy Twin, Cy Other, 🦊 Fox", "server-shortened names show as sent");
check(stillChoosingLine(["Cy", "Cy"]) === "Still choosing: Cy", "exact repeats once");

const pick = mcPickStepHtml({ ...flow, pick_step: true }, { choices: ["2", "1"], itemId: 4 });
check(pick.includes("Send my pick") && pick.includes("data-group-pick-send disabled"), "pick button disabled until a choice");
check(!pick.includes("data-group-why"), "no why in step 1");
const wait = mcPickStepHtml(
  { ...flow, pick_step: true, my_pick: "2", waiting_count: 1, waiting_names: ["Cy"] },
  { choices: ["2", "1"], itemId: 4 }
);
check(wait.includes("Your pick: 2"), "my pick");
check(wait.includes("Waiting for 1 more teammate.") && wait.includes("Still choosing: Cy"), "wait lines");
check(wait.includes('aria-live="polite"'), "wait is live");

const picks = mcMemberPicksHtml([
  { name: "Ava", value: "2", mine: false },
  { name: "Cy", value: "1", mine: true },
]);
check(picks.includes("Ava") && picks.includes("You") && !picks.includes(">Cy<"), "mine reads You");
check(!picks.includes("✓") && !picks.includes("Correct"), "no marks for students");
const agree = mcAgreeStepHtml(
  { ...flow, pick_step: false, member_picks: [{ name: "Ava", value: "2" }] },
  { choices: ["2", "1"], choice: "", itemId: 4 }
);
check(!agree.includes("data-group-why"), "no why in agree step");
check(agree.includes("Send group answer") && agree.includes("data-live-submit=\"group\" disabled"), "send disabled without choice");
const ready = mcAgreeStepHtml({ ...flow }, { choices: ["2"], choice: "2", itemId: 4 });
check(ready.includes("data-live-submit=\"group\"") && !ready.includes("disabled"), "send enabled with choice");
const locked = mcLockedHtml({ last_submitter: "Cy", submitted_choice: "2", submitted_why: "Ava's idea" });
check(!locked.includes("Ava&#39;s idea"), "locked omits stored why");
check(locked.includes("Cy sent your group&#39;s answer.") && locked.includes("Your group&#39;s answer is locked."), "locked lines");
check(!locked.includes("<button"), "no change button");
const lockedSam2 = mcLockedHtml({ last_submitter: "Sam 2", submitted_choice: "2" });
check(lockedSam2.includes("Sam 2 sent your group&#39;s answer."), "sent by keeps the number (MCK-183)");

// Take turns.
const options = [
  { id: "o1", label: "Two points" },
  { id: "o2", label: "A graph" },
  { id: "o3", label: "An equation" },
];
const myTurn = rankTurnsHtml({ turns: { spots: [], total: 3, can_place: true } }, { options, itemId: 9 });
check(myTurn.includes("Your turn. Place one item."), "my turn cue");
check((myTurn.match(/data-rank-turn="/g) || []).length === 3 && !myTurn.includes("aria-disabled"), "3 enabled options");
check(myTurn.includes("rank-turn-spot is-next"), "next spot outlined");
const placed = {
  turns: {
    spots: [{ option_id: "o2", label: "A graph", by_name: "Ava", mine: true }],
    total: 3,
    can_place: false,
    can_undo: true,
    placed_spot: 1,
    waiting_names: ["Cy"],
  },
};
const placedHtml = rankTurnsHtml(placed, { options, itemId: 9 });
check(placedHtml.includes("Placed in spot 1.") && placedHtml.includes("data-rank-turn-undo"), "placed + undo");
check((placedHtml.match(/data-rank-turn="/g) || []).length === 2, "placed option leaves the list");
check(placedHtml.includes('aria-disabled="true"'), "options disabled after my pick");
check(placedHtml.includes("Spot 1, A graph, placed by You"), "spot a11y label");
check(
  rankTurnCue({ ...placed.turns, can_undo: false, placed_spot: 0, placed_last: true }) === "You've placed one. Waiting for Cy.",
  "blocked cue",
);
// Gate LOW-2: a skipped student who placed nothing just waits, and reads
// "Your turn was skipped." instead of their own name.
check(
  rankTurnCue({ can_place: false, waiting_names: ["Ava"], placed_last: false, skipped_me: true }) === "Waiting for Ava.",
  "skipped student never reads You've placed one",
);
const skippedMe = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: false, waiting_names: ["Ava"], skipped_me: true, skipped_names: ["Gus"], placed_last: false } },
  { options, itemId: 9 },
);
check(skippedMe.includes("Your turn was skipped."), "skipped-you line");
check(skippedMe.includes("Gus&#39;s turn was skipped."), "teammate skipped line");
check(!skippedMe.includes("placed one"), "no placed-one cue for a skipped student");
check(rankTurnCue({ done: true }) === "Your group's order is in.", "done cue");
const skipped = rankTurnsHtml({ turns: { spots: [], total: 3, can_place: true, skipped_names: ["Cy"] } }, { options, itemId: 9 });
check(skipped.includes("Cy&#39;s turn was skipped."), "skipped line");
const done = rankTurnsHtml({ turns: { spots: [], total: 3, done: true } }, { options, itemId: 9 });
check(!done.includes("data-rank-turn="), "no options when done");
const note = rankTurnsHtml({ turns: { total: 3, can_place: true } }, { options, itemId: 9, note: "Ava just placed that one. Pick another." });
check(note.includes('role="status"') && note.includes("Ava just placed that one."), "conflict note");

// Teacher group rank is Take turns (no Rank together control).
check(groupSubmitVariant({ type: "mc" }) === "mc", "mc variant");
check(groupSubmitVariant({ type: "rank" }, { item: { group_rank_mode: "turns" } }) === "rank_turns", "turns variant");
check(groupSubmitVariant({ type: "rank" }, { item: { group_rank_mode: "together" } }) === "rank_turns", "saved together still take turns");
check(groupSubmitVariant({ type: "rank" }) === "rank_turns", "rank defaults to take turns");
const base = { key: "q:5", style: "submit", status: "inactive", mode: "group", teamsReady: true };
const rankOpts = groupSetupOptionsHtml({ ...base, variant: "rank_turns" });
check(rankOpts.includes("Each person places one item, then passes."), "turns helper line");
check(!rankOpts.includes("Rank together") && !rankOpts.includes("data-group-rank-mode"), "no rank together control");
check(!groupSetupOptionsHtml({ ...base, variant: "mc" }).includes("data-group-rank-mode"), "no control for MC");
check(groupSetupOptionsHtml({ ...base, variant: "mc" }).includes("Everyone picks, then each group agrees on one."), "mc style line");
check(groupSetupHtml({ ...base, status: "active", variant: "rank_turns" }).includes("● Group · take turns"), "turns chip");
check(groupSetupHtml({ ...base, status: "active", variant: "rank_together" }).includes("● Group · take turns"), "stale together variant is take turns");
check(groupSetupHtml({ ...base, status: "active", variant: "mc" }).includes("● Group · pick, then agree"), "mc chip");
check(groupSetupHtml({ ...base, status: "active" }).includes("● Group · one answer each"), "old chip unchanged");

// MCK-184: a slow POST reply (older rev) never repaints over a newer turn.
check(turnsCardIsStale({ turns: { rev: 3 } }, { turns: { rev: 2 } }), "older rev is stale");
check(!turnsCardIsStale({ turns: { rev: 3 } }, { turns: { rev: 3 } }), "same rev applies");
check(!turnsCardIsStale({ turns: { rev: 3 } }, { turns: { rev: 4 } }), "newer rev applies");
check(!turnsCardIsStale({}, { turns: { rev: 1 } }) && !turnsCardIsStale({ turns: { rev: 2 } }, { order: [] }), "non-turns cards apply");

// MCK-615: stale /state must not reopen a submitted group MC card.
check(
  groupSubmitCardIsStale({ submitted: true, locked: true }, { submitted: false, pick_step: true }),
  "pre-submit /state after local submit is stale",
);
check(
  !groupSubmitCardIsStale({ submitted: false }, { submitted: true, locked: true }),
  "newer submit applies",
);
check(
  mergeGroupSubmitState({ submitted: true, locked: true }, { submitted: false }).submitted === true,
  "merge keeps local submit",
);
// MCK-184: Undo only for the teammate whose pick is the last spot.
const undoOpts = { options: [{ id: "a", label: "A" }, { id: "b", label: "B" }, { id: "c", label: "C" }], itemId: 7 };
const lastMine = rankTurnsHtml({ turns: { mode: "turns", total: 3, rev: 2, can_undo: true, spots: [{ option_id: "a", label: "A", by_name: "Eva", mine: false }, { option_id: "b", label: "B", by_name: "Iggy", mine: true }] } }, undoOpts);
check(lastMine.includes("data-rank-turn-undo"), "last placer sees Undo");
check(
  lastMine.includes("rank-check-row") &&
    lastMine.indexOf("rank-check-row") < lastMine.indexOf("data-rank-turn-undo") &&
    lastMine.indexOf("data-rank-turn-undo") < lastMine.indexOf("rank-turn-spots"),
  "undo sits beside check, above the spots",
);
check(lastMine.includes('data-rank-spot="a"') && lastMine.includes('data-rank-spot="b"'), "filled spots carry their option id");
const notMine = rankTurnsHtml({ turns: { mode: "turns", total: 3, rev: 2, can_undo: false, can_place: true, spots: [{ option_id: "a", label: "A", by_name: "Iggy", mine: false }, { option_id: "b", label: "B", by_name: "Eva", mine: true }].slice(0, 1) } }, undoOpts);
check(!notMine.includes("data-rank-turn-undo"), "teammate sees no Undo");
const staleUndo = rankTurnsHtml({ turns: { mode: "turns", total: 3, rev: 3, can_undo: true, spots: [{ option_id: "a", label: "A", by_name: "Iggy", mine: true }, { option_id: "b", label: "B", by_name: "Eva", mine: false }] } }, undoOpts);
check(!staleUndo.includes("data-rank-turn-undo"), "no Undo when the last spot is a teammate's (stale can_undo)");
const doneUndo = rankTurnsHtml({ turns: { mode: "turns", total: 1, rev: 1, done: true, can_undo: false, spots: [{ option_id: "a", label: "A", by_name: "Iggy", mine: true }] } }, undoOpts);
check(!doneUndo.includes("data-rank-turn-undo"), "no Undo once the order is in");
const raceDoneUndo = rankTurnsHtml({ turns: { mode: "turns", total: 1, rev: 1, done: true, can_undo: true, spots: [{ option_id: "a", label: "A", by_name: "Iggy", mine: true }] } }, undoOpts);
check(raceDoneUndo.includes("data-rank-turn-undo"), "MCK-216 undo before lock-in");
check(!myTurn.includes("data-rank-check"), "no check button unless the server offers it");
const withCheck = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: true }, check: { available: true, used: false } },
  { options, itemId: 9 },
);
check(withCheck.includes("data-rank-check>Check</button>") && withCheck.includes("data-rank-check"), "check button");
check(!withCheck.includes("Check our ranking"), "check button has no our-ranking label");
check(withCheck.includes("is-on-check"), "small help sits on the check button");
const checkAt = withCheck.indexOf("data-rank-check");
const helpAt = withCheck.indexOf("is-on-check");
const checkClose = withCheck.indexOf("</button>", checkAt);
check(checkAt >= 0 && checkClose > checkAt && helpAt > checkClose, "help is beside the check button, not inside it");
const extraGrade = ["A", "+"].join("");
check(!withCheck.includes(extraGrade), "no extra grade wording on the check button");
const checked = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: true }, check: { available: false, used: true, message: "2 of 4 in the right spot." } },
  { options, itemId: 9 },
);
check(checked.includes("2 of 4 in the right spot.") && !checked.includes("data-rank-check"), "count only, one check");
check(!checked.includes("rank_key") && !checked.includes(extraGrade), "check result names no answer order");
check(checked.includes('<p class="rank-check-chip"'), "used check is a chip");

const header = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: true, done: false }, check: { available: true, used: false }, submitted: false },
  { options, itemId: 9, header: true },
);
check(header.includes("Take turns moving the cards. Talk it through, then lock in your ranking together."), "one ranking instruction");
check(header.includes("data-rank-check>Check</button>") && header.includes("group-help"), "check row and help");
check(header.includes("rank-check-row") && header.indexOf("rank-check-row") < header.indexOf("rank-turn-spots"), "check row is above the spots");
check(header.includes("Send our ranking") && header.includes("Final once sent"), "pinned send");
check(header.includes("data-live-submit=\"group\" disabled"), "send waits for a full order");
check(
  header.includes(RANK_CHECK_HELP.replaceAll("'", "&#39;")),
  "ranking help is the final popover copy",
);
check(
  RANK_CHECK_HELP ===
    "Your group gets one check, and anyone can use it at any time. It shows how many cards are in the right spot. Send your ranking whenever you're ready, but you can't change it once it's sent. Get every card right without the check to earn two bonus participation points.",
  "ranking help sentence",
);
const readyRank = rankTurnsHtml(
  {
    turns: { spots: [], total: 3, done: true },
    check: { available: false, used: true, message: "Checked: 1 of 3 in the right spot" },
    submitted: false,
  },
  { options, itemId: 9, header: true },
);
check(readyRank.includes("Checked: 1 of 3 in the right spot"), "chip copy");
check(readyRank.includes("rank-check-chip") && !readyRank.includes("data-rank-check"), "chip is not pressable");
check(!readyRank.includes("disabled\">Send our ranking") && readyRank.includes("Send our ranking"), "send is on when the order is full");
check(readyRank.includes("Every card is placed. Send when your team agrees."), "turn cue before send");
const sent = rankTurnsHtml(
  { turns: { spots: [], total: 3, done: true }, submitted: true, check: { available: false, used: false } },
  { options, itemId: 9, header: true },
);
check(!sent.includes("Send our ranking") && sent.includes("Final once sent"), "final once sent");
const lockedNote = rankTurnsHtml(
  {
    turns: { spots: [{ option_id: "a", label: "A", by_name: "Eva", mine: true }], total: 1, done: true },
    race: { locked: true },
    submitted: false,
  },
  { options, itemId: 9, note: RANK_ORDER_CHANGED_NOTE },
);
const escapedOrderNote = RANK_ORDER_CHANGED_NOTE.replaceAll("'", "&#39;");
check(!lockedNote.includes(escapedOrderNote) && !lockedNote.includes("The order changed"), "locked card drops the order-changed line");
const openNote = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: true }, race: { locked: false }, submitted: false },
  { options, itemId: 9, note: RANK_ORDER_CHANGED_NOTE },
);
check(openNote.includes(escapedOrderNote), "an open card can still show the order-changed line");

check(choiceLetter(["Graph", "Table"], "Table") === "B", "letter from choice index");
const matchOpen = mcMatchHtml(
  {
    my_pick: "Graph",
    match: { matched: 1, total: 2, ready: false },
    member_picks: [
      { name: "Ava", value: "Graph", mine: false },
      { name: "Cy", value: "", mine: true },
    ],
  },
  { choices: ["Graph", "Table"], itemId: 4 },
);
check(matchOpen.includes("Everyone in your group picks the same answer to send it."), "mc instruction");
check(
  MC_MATCH_HELP === "Everyone in your group picks the same answer to send it.",
  "mc instruction sentence stays",
);
check(!matchOpen.includes("data-group-help") && !matchOpen.includes("group-help-pop"), "no mc help popover");
check(!matchOpen.includes("data-group-why") && !matchOpen.includes("Why this answer?"), "no why box");
check(!matchOpen.includes("team-picks") && !matchOpen.includes("Team picks"), "no visible team picks");
check(!matchOpen.includes(">A<") && !matchOpen.includes("team-pick-name"), "no pick letters on the card");
check(matchOpen.includes("Everyone needs the same pick (1 of 2 match)"), "match gate copy");
check(matchOpen.includes("Send group answer") && matchOpen.includes("disabled"), "send disabled until match");
const matchReady = mcMatchHtml(
  {
    my_pick: "Graph",
    match: { matched: 2, total: 2, ready: true },
    member_picks: [
      { name: "Ava", value: "Graph", mine: true },
      { name: "Cy", value: "Graph", mine: false },
    ],
  },
  { choices: ["Graph", "Table"], itemId: 4 },
);
check(matchReady.includes('data-group-send-reason hidden') && !matchReady.includes("disabled"), "send on when everyone matches");

const oldPass = "Take turns. Each person places one item, then passes.";
const oldCue = "Talk it through. Lock in when your whole team agrees.";
const raceCard = liveRankCardHtml(
  {
    rank_mode: "turns",
    turns: { spots: [], total: 3, can_place: true, done: false, rev: 2 },
    check: { available: true, used: false },
    submitted: false,
    race: { mode: "turns" },
  },
  { options, itemId: 9, race: true, lockRow: '<div class="race-phone-actions">lock</div>' },
);
check(raceCard.includes(GROUP_FLOW_COPY.rankInstruction), "race card instruction");
check((raceCard.match(/group-flow-instruction/g) || []).length === 1, "race card one instruction");
check(raceCard.includes("data-rank-check>Check</button>") && raceCard.includes("data-group-help"), "race card help next to check");
check(raceCard.includes("is-on-check"), "race card uses the small help");
check(raceCard.includes(RANK_CHECK_HELP.replaceAll("'", "&#39;")), "race card help copy");
check(!raceCard.includes(oldPass) && !raceCard.includes(oldCue), "race card drops the old lines");
check(!raceCard.includes('data-live-submit="group"'), "race card does not pin send");
check(raceCard.includes("race-phone-actions"), "race card keeps lock in");
check(!raceCard.includes("race-phone-cue"), "race card has no old cue box");
const plainCard = liveRankCardHtml(
  {
    rank_mode: "turns",
    turns: { spots: [], total: 3, can_place: true, done: false },
    check: { available: true, used: false },
    submitted: false,
  },
  { options, itemId: 9, race: false, strip: "North" },
);
check(plainCard.includes('data-live-submit="group"') && plainCard.includes("Send our ranking"), "plain card pins send");
check(plainCard.includes("student-group-strip"), "plain card can name the team");
const bare = rankTurnsHtml(
  { turns: { spots: [], total: 3, can_place: true }, check: { available: true, used: false } },
  { options, itemId: 9 },
);
check(bare.includes(GROUP_FLOW_COPY.rankInstruction) && bare.includes("data-group-help"), "help without the send header");
check(!bare.includes('data-live-submit="group"'), "no send pin unless the card asks");
const rankStack = groupInstructionHtml(
  { response_mode: "group_submit", status: "active", group_submit: { race: { mode: "turns" } } },
  { type: "rank" },
);
check(rankStack === "", "stack does not prepend a second ranking line");
const css = readFileSync(new URL("./student-portal.css", import.meta.url), "utf8");
const helpRule = css.slice(css.indexOf(".group-help.is-on-check"), css.indexOf(".group-help.is-on-check") + 320);
check(helpRule.includes("width: 18px") && helpRule.includes("position: absolute"), "help icon is the small overlay on Check");
check(css.includes(".rank-check-row .rank-turn-undo"), "undo shares the check row");
const portal = readFileSync(new URL("./student-portal.js", import.meta.url), "utf8");
const turnsAt = portal.indexOf('if (race.mode === "turns" && status !== "closed")');
const turnsBranch = portal.slice(turnsAt, portal.indexOf("if (locked || status === \"closed\")", turnsAt));
check(turnsBranch.includes("liveRankCardHtml"), "student race path renders the live card");
check(!turnsBranch.includes("phoneCueHtml") && !turnsBranch.includes("rankTurnsHtml("), "student race path skips the old cue");
check(!portal.includes(oldPass) && !portal.includes(oldCue), "student portal has neither old line");

if (failures) {
  console.error(`${failures} failure(s)`);
  process.exit(1);
}
console.log("ok");
