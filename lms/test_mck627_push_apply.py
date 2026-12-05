"""MCK-627: phones apply the change from the push instead of reloading.

Server half. A team tap writes one ``group_state`` postcard with roster
ids only; each teammate's stream projects it into that teammate's card
after re-checking the membership row. Class-wide view postcards carry the
class stamp part they replace. ``/state`` and the tap reply carry the same
parts, and a phone that swapped them in polls ``unchanged``.

Synthetic roster labels only (Ava, Ben, ...). Nothing here prints names,
emails, or join codes.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import time
import unittest
from pathlib import Path
from typing import Any

import live_push_state
from live_news_wire import (
    NEWS_TYPES,
    STUDENT_KINDS,
    _FIELDS,
    NewsAudience,
    event_visible,
    iter_sse,
    log_for,
    news_frame,
)
from test_rank_challenge_mck171 import NAMES
from test_rank_turns_mck184 import TurnsHarness

LMS_DIR = Path(__file__).resolve().parent
TEAM0 = NAMES[0::2]  # Ava, Cy, Eli
TEAM1 = NAMES[1::2]  # Ben, Dee, Fay
_SECRET_KEYS = re.compile(
    r'"(correct|correct_index|correct_answer|rank_key|key|race|results|score|scores|points|why_text|email|pin)"'
)


def _frame_body(frame: str | None) -> dict[str, Any] | None:
    if frame is None:
        return None
    line = next(row for row in frame.splitlines() if row.startswith("data: "))
    return json.loads(line[len("data: "):])


class PushHarness(TurnsHarness):
    """Two teams of three on a Take-turns rank or a pick-then-agree MC."""

    def setUp(self) -> None:
        super().setUp()
        live_push_state.reset_push_caches()

    def _tape(self) -> list[dict[str, Any]]:
        return log_for(self.school.data_dir).since(self.session_id, 0)

    def _last(self, kind: str) -> dict[str, Any]:
        rows = [row for row in self._tape() if row["type"] == kind]
        self.assertTrue(rows, f"no {kind} postcard")
        return rows[-1]

    def _card_for(self, event: dict[str, Any], name: str) -> dict[str, Any] | None:
        audience = NewsAudience("student", student_id=self.ids[name])
        body = _frame_body(news_frame(event, audience, self.school, self.session_id, event["id"]))
        return body["card"] if body else None

    def _state_card(self, item: dict[str, Any], name: str) -> dict[str, Any]:
        live = self.school.get_live_session_item(self.session_id, int(item["id"]), sync="skip")
        return self.school.student_group_submit_state(live, self.ids[name]) or {}

    def _mc_pick(self) -> dict[str, Any]:
        return self._publish(
            self._add(
                {"type": "mc", "text": "Slope?", "options": ["2", "1", "-2", "0"], "correct_index": 0}
            )
        )

    def _segments(self, name: str | None) -> Any:
        sid = self.ids[name] if name else None
        return self.school.live_student_poll_stamp_segments(self.session_id, self.class_id, sid)

    def _turn(self, name: str, item: dict[str, Any], token: str) -> dict[str, Any]:
        time.sleep(1.05)  # stamp fields carry one-second times
        rv = self._post(name, item, "rank-turn", {"option_id": token})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        return rv.get_json()


class GroupStateVisibilityTests(unittest.TestCase):
    """E1: ``group_state`` has its own fail-closed rule."""

    EVENT = {"type": "group_state", "item_id": 5, "team_id": 7, "view": {}}

    def test_group_state_reaches_only_that_team(self) -> None:
        rows = {(5, 7, 1)}
        check = lambda item, team, student: (item, team, student) in rows  # noqa: E731
        self.assertTrue(event_visible(self.EVENT, NewsAudience("student", student_id=1), check))
        # A student on team 8 of the same item, or on team 7 of another item.
        rows.add((5, 8, 2))
        rows.add((6, 7, 3))
        self.assertFalse(event_visible(self.EVENT, NewsAudience("student", student_id=2), check))
        self.assertFalse(event_visible(self.EVENT, NewsAudience("student", student_id=3), check))
        # The stream's own team set is not trusted for this kind.
        claimed = NewsAudience("student", student_id=4, team_ids=frozenset({7}))
        self.assertFalse(event_visible(self.EVENT, claimed, check))

    def test_unknown_or_pending_member_does_not_get_group_state(self) -> None:
        unknown = NewsAudience("student", student_id=9)
        self.assertFalse(event_visible(self.EVENT, unknown, lambda *_: False))
        # No checker at all (a unit stream, a lookup outage): closed.
        self.assertFalse(event_visible(self.EVENT, unknown, None))
        self.assertFalse(event_visible(self.EVENT, NewsAudience("staff"), lambda *_: True))
        self.assertFalse(event_visible(self.EVENT, NewsAudience("student"), lambda *_: True))

        def boom(*_: Any) -> bool:
            raise sqlite3.OperationalError("locked")

        self.assertFalse(event_visible(self.EVENT, unknown, boom))
        # That phone still hears the id-only tap and refetches once.
        landed = {"type": "response_landed", "scope": "group", "team_id": 7, "item_id": 5, "covered": 1}
        self.assertTrue(event_visible(landed, unknown, lambda *_: False))
        # A confirmed member skips the covered tap (it has the card).
        self.assertFalse(event_visible(landed, NewsAudience("student", student_id=1), lambda *_: True))

    def test_unknown_kind_is_denied(self) -> None:
        for kind in ("group_state_v2", "roster", "flag_work", ""):
            self.assertFalse(
                event_visible({"type": kind}, NewsAudience("student", student_id=1), lambda *_: True),
                kind,
            )
        self.assertLessEqual(STUDENT_KINDS, NEWS_TYPES)


class GroupStatePushTests(PushHarness):
    """E2-E5, E8 and the one team-slice builder (C5)."""

    def test_group_state_builder_parity_with_overlay_builder(self) -> None:
        item = self._turns_item()
        moves = [("Ava", "o1"), ("Cy", "o2"), ("Eli", "o3")]
        for name, token in moves:
            self._turn(name, item, token)
            event = self._last("group_state")
            for mate in TEAM0:
                self.assertEqual(self._card_for(event, mate), self._state_card(item, mate), f"{name} -> {mate}")
        time.sleep(1.05)
        rv = self._post("Eli", item, "rank-turn", {"undo": True})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        event = self._last("group_state")
        for mate in TEAM0:
            self.assertEqual(self._card_for(event, mate), self._state_card(item, mate), f"undo -> {mate}")
        # Pick-then-agree MC.
        self._close(item)
        mc = self._mc_pick()
        for name, pick in (("Ben", "2"), ("Dee", "1"), ("Fay", "2")):
            time.sleep(1.05)
            rv = self._post(name, mc, "group-pick", {"choice": pick})
            self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
            event = self._last("group_state")
            for mate in TEAM1:
                self.assertEqual(self._card_for(event, mate), self._state_card(mc, mate), f"pick {name} -> {mate}")

    def test_group_state_rechecks_membership_at_delivery(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        event = self._last("group_state")
        self.assertIsNotNone(self._card_for(event, "Cy"))
        # Move Cy to the other team mid-stream. The audience snapshot and a
        # warm cache must not keep the old team's card flowing.
        with self.school._lock:
            self.school.conn.execute(
                "UPDATE live_group_members SET team_id = ? WHERE live_item_id = ? AND student_id = ?",
                (int(event["team_id"]) + 1000, int(item["id"]), self.ids["Cy"]),
            )
            self.school.conn.commit()
        time.sleep(live_push_state.MEMBER_TTL_S + 0.1)
        self.assertIsNone(self._card_for(event, "Cy"))
        self.assertLessEqual(live_push_state.MEMBER_TTL_S, 2.0)
        # The Last-Event-ID replay path uses the same frame rule.
        audience = NewsAudience("student", student_id=self.ids["Cy"], team_ids=frozenset({int(event["team_id"])}))
        frames = list(
            iter_sse(
                log_for(self.school.data_dir),
                self.session_id,
                audience=audience,
                after_id=int(event["id"]) - 1,
                hello_seq=0,
                hold_s=0,
                school=self.school,
            )
        )
        self.assertFalse(any("event: group_state" in frame for frame in frames))

    def test_group_state_and_class_items_omit_answer_keys(self) -> None:
        self.assertEqual(
            _FIELDS["group_state"],
            frozenset({"type", "item_id", "team_id", "state_seq", "view", "stamp_group"}),
        )
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        row = self._last("group_state")
        stored = json.dumps(row)
        self.assertIsNone(_SECRET_KEYS.search(stored), stored)
        for name in NAMES:
            self.assertNotIn(name, stored)
        # The frame a teammate gets has first names, never another key.
        card = self._card_for(row, "Cy")
        self.assertIsNone(_SECRET_KEYS.search(json.dumps(card)))
        # A Team challenge item never travels this way.
        self._close(item)
        self.race = True
        raced = self._turns_item()
        before = len([r for r in self._tape() if r["type"] == "group_state"])
        self._turn("Ava", raced, "o1")
        self.assertEqual(before, len([r for r in self._tape() if r["type"] == "group_state"]))
        # A view with why text, a used check, or an extra key is refused.
        view = dict(row["view"])
        self.assertIsNotNone(live_push_state.clean_group_view(view))
        self.assertIsNone(live_push_state.clean_group_view({**view, "why": "because"}))
        self.assertIsNone(live_push_state.clean_group_view({**view, "correct": "o1"}))
        self.assertIsNone(
            live_push_state.clean_group_view({**view, "check": {"available": False, "used": True, "right": 2}})
        )

    def test_group_state_builder_does_not_write(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")

        def counts() -> dict[str, int]:
            with self.school._lock:
                tables = [
                    r["name"]
                    for r in self.school.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                    ).fetchall()
                ]
                return {
                    t: int(self.school.conn.execute(f'SELECT COUNT(*) AS n FROM "{t}"').fetchone()["n"])
                    for t in tables
                }

        live = self.school.get_live_session_item(self.session_id, int(item["id"]), sync="skip")
        team = int(self._last("group_state")["team_id"])
        before = counts()
        changes = self.school.conn.total_changes
        self.school.group_team_view(
            live, team, viewers=self.school.live_group_member_ids(int(item["id"]), team)
        )
        self.assertEqual(changes, self.school.conn.total_changes)
        self.assertEqual(before, counts())

    def test_group_state_tokens_are_aliases(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        self._turn("Cy", item, "o2")
        view = self._last("group_state")["view"]
        live = self.school.get_live_session_item(self.session_id, int(item["id"]), sync="skip")
        aliases = self.school.student_rank_aliases(live)
        self.assertIsNotNone(aliases)
        shown = {aliases.out(real) for real in self._real_ids(item)}
        tokens = list(view["order"]) + [spot["option_id"] for spot in view["turns"]["spots"]]
        self.assertTrue(tokens)
        for token in tokens:
            self.assertIn(token, shown)
        self.assertFalse(set(tokens) & set(self._real_ids(item)))

    def test_picks_only_pick_then_agree(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        self.assertNotIn("picks", self._last("group_state")["view"])
        self._close(item)
        mc = self._mc_pick()
        time.sleep(1.05)
        self._post("Ben", mc, "group-pick", {"choice": "2"})
        view = self._last("group_state")["view"]
        self.assertEqual(view["flow"], "pick_then_agree")
        self.assertEqual(view["picks"], [[self.ids["Ben"], "2"]])

    def test_stamp_group_matches_each_teammate(self) -> None:
        item = self._turns_item()
        before = {name: self._segments(name) for name in NAMES}
        reply = self._turn("Ava", item, "o1")
        event = self._last("group_state")
        pair = event["stamp_group"]
        self.assertEqual(reply["stamp_group"], pair)
        self.assertEqual(reply["group_rev"], event["id"])
        for mate in TEAM0:
            after = self._segments(mate)
            self.assertEqual(before[mate].group_part, pair["prev"], mate)
            self.assertEqual(after.group_part, pair["next"], mate)
            # Only the group part moved; the class part is untouched.
            self.assertEqual(before[mate].class_part, after.class_part, mate)
        for other in TEAM1:
            self.assertEqual(before[other], self._segments(other), other)

    def test_swapped_parts_poll_unchanged_and_stale_parts_rebuild(self) -> None:
        item = self._turns_item()
        time.sleep(1.05)
        state = self._poll("Cy")
        parts = state["stamp_parts"]
        self._turn("Ava", item, "o1")
        pair = self._last("group_state")["stamp_group"]
        c, g, s = parts.split(".")
        self.assertEqual(g, pair["prev"])
        swapped = f"{c}.{pair['next']}.{s}"
        query = {"seq": state["state_seq"], "stamp": state["stamp"], "parts": swapped}
        rv = self.students["Cy"].get("/api/student/state", query_string=query).get_json()
        self.assertTrue(rv.get("unchanged"), rv)
        self.assertNotIn("stamp_parts", rv)  # the phone keeps the parts it sent
        # The parts it held before the push no longer match.
        query["parts"] = parts
        rv = self.students["Cy"].get("/api/student/state", query_string=query).get_json()
        self.assertFalse(rv.get("unchanged"))
        # A swapped class part the server never had is a rebuild too.
        query["parts"] = f"{'0' * 16}.{pair['next']}.{s}"
        rv = self.students["Cy"].get("/api/student/state", query_string=query).get_json()
        self.assertFalse(rv.get("unchanged"))

    def test_class_wide_group_and_self_parts_never_reach_a_phone(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        wide = self._segments(None)
        for name in NAMES:
            state = self._poll(name)
            c, g, s = state["stamp_parts"].split(".")
            self.assertEqual(c, wide.class_part)
            if name in TEAM0 or name in TEAM1:
                self.assertNotEqual(g, wide.group_part, name)
        for row in self._tape():
            text = json.dumps(row)
            self.assertNotIn(wide.group_part, text)
            self.assertNotIn(wide.self_part, text)

    def test_it_force_end_purges_group_state(self) -> None:
        """The session ender (IT force-end, restarts) is not the End Class route."""
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        self.assertTrue([r for r in self._tape() if r["type"] == "group_state"])
        self.school.end_live_class_session(self.session_id)
        self.assertFalse([r for r in self._tape() if r["type"] == "group_state"])

    def test_end_and_roster_delete_purge_group_state(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        self.assertTrue([r for r in self._tape() if r["type"] == "group_state"])
        self.school.purge_group_state_news(self.class_id)
        self.assertFalse([r for r in self._tape() if r["type"] == "group_state"])
        # Roster delete route.
        self._turn("Cy", item, "o2")
        self.assertTrue([r for r in self._tape() if r["type"] == "group_state"])
        rv = self.client.post(
            f"/api/classes/{self.class_id}/students/delete",
            json={"student_id": self.ids["Fay"]},
        )
        self.assertLess(rv.status_code, 400, rv.get_data(as_text=True)[:300])
        self.assertFalse([r for r in self._tape() if r["type"] == "group_state"])
        # End Class.
        self._turn("Eli", item, "o3")
        self.assertTrue([r for r in self._tape() if r["type"] == "group_state"])
        rv = self.client.post(f"/staff/class/{self.class_id}/end-live")
        self.assertLess(rv.status_code, 400)
        self.assertFalse([r for r in self._tape() if r["type"] == "group_state"])

    def test_state_carries_the_news_tip_read_before_the_build(self) -> None:
        item = self._turns_item()
        self._turn("Ava", item, "o1")
        tip = log_for(self.school.data_dir).tip(self.session_id)
        state = self._poll("Cy")
        self.assertEqual(state["news_tip"], tip)
        again = self.students["Cy"].get(
            "/api/student/state",
            query_string={"seq": state["state_seq"], "stamp": state["stamp"], "parts": state["stamp_parts"]},
        ).get_json()
        self.assertTrue(again.get("unchanged"))
        self.assertNotIn("news_tip", again)  # steady polls stay small

    def test_tap_reply_lets_the_tapper_skip_its_resync(self) -> None:
        item = self._turns_item()
        reply = self._turn("Ava", item, "o1")
        self.assertIn("group_rev", reply)
        self.assertIn("stamp_group", reply)
        # Rank-check keeps its score off the tape: no group_state, no chain.
        time.sleep(1.05)
        rv = self._post("Ava", item, "rank-check", {})
        self.assertNotIn("group_rev", rv.get_json() or {})


class ClassChainTests(PushHarness):
    """``results_view`` carries the class part it replaces; show/hide does not."""

    def _individual_mc(self) -> dict[str, Any]:
        row = self._add({"type": "mc", "text": "Pick one", "options": ["A", "B", "C", "D"], "correct_index": 0})
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "individual"},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        return rv.get_json()["item"]

    def test_minimize_carries_the_class_part_every_phone_gets(self) -> None:
        mc = self._individual_mc()
        time.sleep(1.05)
        before = {name: self._segments(name) for name in NAMES}
        rv = self._settings(mc, {"students_minimized": True})
        self.assertEqual(rv.status_code, 200)
        pair = self._last("results_view").get("stamp_class")
        self.assertIsNotNone(pair)
        for name in NAMES:
            self.assertEqual(before[name].class_part, pair["prev"])
            self.assertEqual(self._segments(name).class_part, pair["next"])

    def test_close_reveal_and_group_close_carry_no_chain(self) -> None:
        # Close and Show answer can bring results the phone does not hold,
        # so phones rebuild on their next poll instead.
        mc = self._individual_mc()
        time.sleep(1.05)
        self._settings(mc, {"show_answer": True})
        self.assertNotIn("stamp_class", self._last("results_view"))
        self._settings(mc, {"students_minimized": False, "results_order": "ranked"})
        self.assertNotIn("stamp_class", self._last("results_view"))
        time.sleep(1.05)
        self._close(mc)
        self.assertNotIn("stamp_class", self._last("results_view"))
        item = self._turns_item()
        self._close(item)
        self.assertNotIn("stamp_class", self._last("results_view"))

    def test_hide_never_leaves_a_stale_frame(self) -> None:
        mc = self._individual_mc()
        time.sleep(1.05)
        state = self._poll("Ava")
        qid = str(self.school.get_live_session_item(self.session_id, int(mc["id"]), sync="skip")["item_id"])
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/questions/{qid}/visibility", json={"mode": "none"}
        )
        self.assertEqual(rv.status_code, 200)
        # The push travels without a chain; a phone that missed it, or one
        # that applied it, rebuilds on its next poll and lands on /state.
        hide = self._last("surface_show")
        self.assertNotIn("stamp_class", hide)
        for query in (
            {"seq": state["state_seq"], "stamp": state["stamp"]},
            {"seq": state["state_seq"], "stamp": state["stamp"], "parts": state["stamp_parts"]},
        ):
            again = self.students["Ava"].get("/api/student/state", query_string=query).get_json()
            self.assertFalse(again.get("unchanged"), query)
        time.sleep(1.05)
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"student_view": {"questions": "student"}},
        )
        fresh = self._poll("Ava")
        query = {"seq": fresh["state_seq"], "stamp": fresh["stamp"], "parts": fresh["stamp_parts"]}
        self.assertTrue(self.students["Ava"].get("/api/student/state", query_string=query).get_json().get("unchanged"))
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"student_view": {"questions": "none"}},
        )
        again = self.students["Ava"].get("/api/student/state", query_string=query).get_json()
        self.assertFalse(again.get("unchanged"))


class RingGapTests(unittest.TestCase):
    """Q4: ``hello.resync`` only when the tab's id is older than the ring."""

    def test_hello_resync_when_last_event_id_is_behind_the_ring(self) -> None:
        import tempfile

        from live_news_wire import RING_PER_SESSION, LiveNewsLog

        with tempfile.TemporaryDirectory() as tmp:
            log = LiveNewsLog(Path(tmp) / "news.sqlite")
            first = log.append(1, [{"type": "state_seq", "state_seq": 1}])[0]["id"]
            log.append(2, [{"type": "state_seq", "state_seq": 1}])  # other session
            for seq in range(RING_PER_SESSION + 20):
                log.append(1, [{"type": "state_seq", "state_seq": seq + 2}])
            newest = log.since(1, 0, limit=50)

            def hello(after: int) -> dict[str, Any]:
                frame = next(
                    iter_sse(
                        log, 1, audience=NewsAudience("student", student_id=1),
                        after_id=after, hello_seq=0, hold_s=0,
                    )
                )
                return _frame_body(frame)

            self.assertEqual(hello(first).get("resync"), 1)
            self.assertEqual(hello(first).get("resume"), 1)
            kept = newest[0]["id"]
            self.assertNotIn("resync", hello(kept))
            self.assertEqual(hello(kept).get("resume"), 1)
            fresh = hello(0)
            self.assertNotIn("resync", fresh)
            self.assertNotIn("resume", fresh)
            # A fresh stream says how far the ring was pruned, so a phone
            # whose /state tip is below it knows it missed postcards.
            self.assertEqual(fresh.get("floor"), log.ring_floor(1))
            self.assertGreater(fresh["floor"], 0)
            self.assertGreaterEqual(log.tip(1), kept)
            # The other session never pruned: no resync there.
            other = next(
                iter_sse(log, 2, audience=NewsAudience("student", student_id=1), after_id=1, hello_seq=0, hold_s=0)
            )
            self.assertNotIn("resync", _frame_body(other))
            log.close()


class InventoryTests(unittest.TestCase):
    """C4: every postcard kind is classified on the phone."""

    def _inventory(self) -> dict[str, str]:
        out = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                "import('./static/live_push_apply.js').then(m => console.log(JSON.stringify(m.POSTCARD_INVENTORY)))",
            ],
            cwd=str(LMS_DIR),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return json.loads(out.stdout)

    def test_every_postcard_kind_is_classified(self) -> None:
        inventory = self._inventory()
        self.assertEqual(set(inventory), set(NEWS_TYPES))
        for kind, handling in inventory.items():
            self.assertRegex(handling, r"^(apply|none|deny|refetch:[a-z_]+)$", kind)
        # Kinds that reach a student are never "deny"; denied ones never do.
        for kind in NEWS_TYPES:
            self.assertEqual(inventory[kind] == "deny", kind not in STUDENT_KINDS, kind)

    def test_push_apply_node_harness(self) -> None:
        proc = subprocess.run(
            ["node", str(LMS_DIR / "static" / "live_push_apply.test.mjs")],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
