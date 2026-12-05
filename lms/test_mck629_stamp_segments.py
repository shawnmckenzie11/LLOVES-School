"""MCK-629: the student poll stamp split into class / group / self parts.

The split is a refactor. The stamp phones send must stay byte for byte
what the single f-string produced, through every kind of write, and the
parts must move only for the phones a write can reach.
"""

from __future__ import annotations

import hashlib
import time
import unittest
from typing import Any

from school_db import (
    _POLL_STAMP_CLASS_FIELDS,
    _POLL_STAMP_FIELDS,
    _POLL_STAMP_GROUP_FIELDS,
    _POLL_STAMP_SELF_FIELDS,
)
from test_rank_challenge_mck171 import NAMES
from test_rank_turns_mck184 import TurnsHarness


def _old_card_revision(lines: Any) -> str:
    """``_rendered_card_revision`` before the split."""
    parts = [lines.responses, lines.prompts]
    parts.extend(line for _key, line in lines.feedback)
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()[:20]


def _old_stamp(f: dict[str, Any]) -> str:
    """The pre-split f-string, field for field."""
    return (
        f"{f['seq']}:{f['prompt_max']}:{f['prompt_active']}:{f['active_n']}:{f['item_n']}:{f['save_n']}:"
        f"{f['item_max']}:{f['response_max']}:{f['group_vote_max']}:{f['event_max']}:"
        f"{f['prompt_rev']}:{f['item_rev']}:{f['group_vote_rev']}:{f['status']}:{f['celebrate']}:"
        f"{f['group_response_rev']}:{f['race_step_rev']}:"
        f"{f['timer']}:"
        f"{f['google_slides']}:"
        f"{_old_card_revision(f['card'])}:"
        f"{f['mvp']}:"
        f"{f['media']}:"
        f"{f['placement']}:"
        f"{f['slides_json']}:{f['student_view']}:{f['presence']}"
    )


class StampFieldLayoutTests(unittest.TestCase):
    """Every field sits in exactly one part; the layout never moves."""

    def test_parts_cover_every_field_once(self) -> None:
        named = [
            *_POLL_STAMP_CLASS_FIELDS,
            *_POLL_STAMP_GROUP_FIELDS,
            *_POLL_STAMP_SELF_FIELDS,
            "card",
        ]
        self.assertEqual(sorted(named), sorted(_POLL_STAMP_FIELDS))
        self.assertEqual(len(named), len(set(named)))
        self.assertEqual(len(_POLL_STAMP_FIELDS), 26)
        # MCK-627: show/hide is class-wide, so a hide rebuilds every phone.
        self.assertIn("student_view", _POLL_STAMP_CLASS_FIELDS)

    def test_end_and_celebrate_are_class_wide(self) -> None:
        for name in ("seq", "status", "celebrate"):
            self.assertIn(name, _POLL_STAMP_CLASS_FIELDS)


class StampSegmentParityTests(TurnsHarness):
    """Close, reveal, hide, group tap and answer keep the stamp identical."""

    def _check_parity(self, label: str) -> dict[str | None, Any]:
        """Old formula == new stamp == segments.combined for every phone."""
        seen: dict[str | None, Any] = {}
        for name in [None, *NAMES]:
            student = None if name is None else self.ids[name]
            fields = self.school._student_poll_stamp_fields(
                self.session_id, self.class_id, student
            )
            stamp = self.school.live_student_poll_stamp(
                self.session_id, self.class_id, student
            )
            segments = self.school.live_student_poll_stamp_segments(
                self.session_id, self.class_id, student
            )
            self.assertEqual(stamp, _old_stamp(fields), f"{label}: {name}")
            self.assertEqual(segments.combined, stamp, f"{label}: {name}")
            self.assertEqual(
                self.school._rendered_card_revision(self.session_id, student),
                _old_card_revision(fields["card"]),
            )
            seen[name] = segments
        return seen

    def _mc_individual(self) -> dict[str, Any]:
        row = self._add(
            {
                "type": "mc",
                "text": "Which representation?",
                "options": ["Graph", "Table", "Equation", "Points"],
                "correct_index": 0,
            }
        )
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/items/{row['id']}/publish",
            json={"publish_mode": "individual"},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        return rv.get_json()["item"]

    def test_combined_stamp_unchanged_through_every_write(self) -> None:
        placer, teammate, outsider = NAMES[0], NAMES[2], NAMES[1]
        self._check_parity("start")

        # Group tap (Take turns).
        item = self._turns_item()
        before = self._check_parity("turns published")
        time.sleep(1.1)
        rv = self._post(placer, item, "rank-turn", {"option_id": "o1"})
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        after = self._check_parity("group tap")
        self.assertNotEqual(before[teammate].group_part, after[teammate].group_part)
        self.assertEqual(before[teammate].self_part, after[teammate].self_part)
        self.assertEqual(before[teammate].class_part, after[teammate].class_part)
        self.assertEqual(before[outsider], after[outsider])
        self._close(item)
        self._check_parity("close")

        # Individual answer.
        mc = self._mc_individual()
        before = self._check_parity("mc published")
        time.sleep(1.1)
        rv = self.students[placer].post(
            "/api/student/live-prompt/response",
            json={"prompt_id": int(mc["prompt_id"]), "response": {"choice": "Graph"}},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        after = self._check_parity("answer")
        self.assertNotEqual(before[placer].self_part, after[placer].self_part)
        self.assertEqual(before[teammate].self_part, after[teammate].self_part)

        # Reveal, then hide.
        time.sleep(1.1)
        rv = self.client.patch(
            f"/api/live-sessions/{self.session_id}/items/{mc['id']}/settings",
            json={"show_answer": True},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        revealed = self._check_parity("reveal")
        self.assertNotEqual(after[outsider].class_part, revealed[outsider].class_part)
        rv = self.client.post(
            f"/api/live-sessions/{self.session_id}/teacher-state",
            json={"student_view": {"questions": "none"}},
        )
        self.assertEqual(rv.status_code, 200, rv.get_data(as_text=True)[:300])
        hidden = self._check_parity("hide")
        # Show/hide travels on the ``surface_show`` postcard, so the stamp
        # may stay put. Whatever it does, the parts agree with the whole.
        for name in [None, *NAMES]:
            moved = revealed[name].combined != hidden[name].combined
            self.assertEqual(moved, revealed[name][:3] != hidden[name][:3], name)
        self._close(mc)
        self._check_parity("close mc")

    def test_end_class_moves_the_class_part(self) -> None:
        before = self._check_parity("before end")
        ended = self.client.post(f"/staff/class/{self.class_id}/end-live")
        self.assertIn(ended.status_code, (200, 302))
        after = self._check_parity("after end")
        for name in [None, *NAMES]:
            self.assertNotEqual(before[name].class_part, after[name].class_part, name)


if __name__ == "__main__":
    unittest.main()
