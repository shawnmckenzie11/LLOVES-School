"""Instant text feedback for Minds-On and CONS quick-hitters.

Teacher-authored soft keys from
``catalogue/challenges/module-briefs/quick-hitters/MCF3M-M1-C{1,2,3}-feedback-keys.md``.
Resolved server-side on submit. Student GET never includes the map, keys, or
cement. Team Challenge stem has no keys. Local teacher DB only.
"""

from __future__ import annotations

from typing import Any

CHOICE_LETTERS = "ABCDEFGH"
TEACHER_ONLY_FIELDS = (
    "key",
    "correct_answer",
    "cement",
    "soft_key",
    "teacher_key",
    "by_choice",
    "on_submit",
    "on_weak",
    "feedback",
    "feedback_id",
    "chips",
    "curriculum_chips",
    "expectation_codes",
    # MCK-172: a rank item's answer order (race R1). Teacher-only.
    "rank_key",
    # MCK-169: reviewed rank items carry a teacher note (which moves commute).
    "teacher_note",
    # MCK-177 Ops LOW-1: the Take turns import preset marks an Answer order
    # rank, so it would reveal that an order exists. Students learn Take
    # turns from the published group card (``rank_mode``) instead.
    "import_group_preset",
    "group_rank_mode",
    # MCK-526: bank image MC keys that were still on the student payload.
    "correct",
    "correct_ids",
    "correct_index",
    # MCK-551: the votable mark is teacher-only. It is not a student vote.
    "votable",
    # MCK-556: vote bonuses and the map back to source answers are teacher-only.
    "vote_bonus",
    "win_bonus",
    "vote_source",
    "vote_option_sources",
    "participation_grade",
)

# Display fields a student choice or option dict may keep. Anything else
# on those rows (especially ``correct`` / ``is_correct``) is teacher-only.
STUDENT_CHOICE_FIELDS = (
    "id",
    "text",
    "label",
    "choice",
    "html",
    "image_url",
    "image",
    "src",
    "alt",
    "image_alt",
    "value",
    "figure",
)


def _public_student_choice(raw: Any) -> Any:
    """Keep only student-display fields on a choice or option dict.

    Args:
        raw: One entry from ``choices`` or ``options``.
    """
    if not isinstance(raw, dict):
        return raw
    return {key: raw[key] for key in STUDENT_CHOICE_FIELDS if key in raw}


def _public_student_choice_lists(row: dict[str, Any]) -> dict[str, Any]:
    """Allowlist ``choices`` and ``options`` entries on one payload row.

    Args:
        row: Prompt or nested item dict already copied.
    """
    for list_key in ("choices", "options"):
        raw = row.get(list_key)
        if isinstance(raw, list):
            row[list_key] = [_public_student_choice(item) for item in raw]
    return row


# Student-facing one-beat leads. Never “Wrong.” Never teacher-stage talk.
LEAD_MATCH = "Good work."
LEAD_MISS = "Not quite. Check your choice against the graph or table."
LEAD_WEAK = "Write what you can say for sure from what you see."
CLOSE_LABEL = "Close"

# Waiting-room item ids (current main + PR #42 rename).
_MINDS_ON_ITEM_IDS = frozenset({"minds_on", "minds-on", "meet-math"})
_MINDS_ON_PACK_IDS = frozenset({"minds_on", "waiting-room"})

# Soft-key juice. One short line per choice / share submit.
M1C1_FEEDBACK: dict[str, dict[str, Any]] = {
    "minds_on": {
        "soft_key": "A",
        "by_choice": {
            "A": "Same step, same change — that’s a constant rate.",
            "B": "A curve changes steepness as you go. Constant rate stays even.",
            "C": (
                "Second differences are a quadratic tell. "
                "Linear rate is first differences."
            ),
            "D": (
                "Constant rate means every equal step changes y "
                "by the same amount."
            ),
        },
    },
    "C1-CONS-1": {
        "soft_key": "B",
        "by_choice": {
            "A": "The graph opens upward, so a is positive.",
            "B": "The graph opens upward, so a is greater than 0.",
            "C": "If a were 0, this would not be a parabola.",
            "D": "You can see the opening on the graph — a must be positive.",
        },
    },
    "C1-CONS-2": {
        "soft_key": "C",
        "by_choice": {
            "A": "The intercept is the origin, so c is 0 — not positive.",
            "B": "The intercept is the origin, so c is 0 — not negative.",
            "C": "The y-intercept is at the origin, so c = 0.",
            "D": "The graph crosses the y-axis at the origin, so c is 0.",
        },
    },
    "C1-CONS-3": {
        "soft_key": "C",
        "by_choice": {
            "A": "The graph has no sideways lean, so b is 0, not positive.",
            "B": "The graph has no sideways lean, so b is 0, not negative.",
            "C": "The vertex is at the origin and the graph is symmetric about the y-axis, so b = 0.",
            "D": "Y-axis symmetry on this graph means b = 0.",
        },
    },
    "C1-CONS-4": {
        "on_submit": "Name one feature you marked and the claim it supports.",
    },
    "C1-CONS-5": {
        "on_submit": "What is still unknown from this graph alone?",
    },
}

M1C2_FEEDBACK: dict[str, dict[str, Any]] = {
    "C2-minds_on": {
        "soft_key": "A",
        "by_choice": {
            "A": "Good work. The U opens up — so a > 0.",
            "B": "Not that one — look which way the arms open.",
            "C": "This graph is still a parabola, not a different curve.",
            "D": "Hint: which way do the arms open?",
        },
    },
    "C2-CONS-1": {
        "soft_key": "B",
        "by_choice": {
            "A": "One special case isn’t a law. Must the vertex sit on (2,5)?",
            "B": (
                "Good work. The point links the parameters — "
                "it does not lock h by itself."
            ),
            "C": "Hint: can you hit (2,5) with a vertex somewhere else?",
        },
    },
    "C2-CONS-2": {
        "on_submit": (
            "The point links a, h, and k — it does not lock one parameter."
        ),
    },
    "C2-CONS-3": {
        "on_submit": (
            "Another writing through (2,5) shows the family — "
            "not a single graph."
        ),
    },
}

M1C3_FEEDBACK: dict[str, dict[str, Any]] = {
    "C3-minds_on": {
        "soft_key": "B",
        "by_choice": {
            "A": (
                "Not that one — one point does not lock a, h, and k "
                "all at once."
            ),
            "B": "Good work. The point links the parameters — some stay free.",
            "C": (
                "Domain and range aren’t always all real numbers. "
                "Context can cut them."
            ),
            "D": "Hint: does one marked point lock every parameter?",
        },
    },
    "C3-CONS-1": {
        "soft_key": "B",
        "by_choice": {
            "A": (
                "Not above ground there — the path is already underground "
                "at x = 8."
            ),
            "B": "Good work. At the wall the model is not above ground.",
            "C": "Hint: check a table at x = 8. Is y still at least 0?",
        },
    },
    "C3-CONS-2": {
        "on_submit": "Heights on this path run from the ground up to the peak.",
    },
    "C3-CONS-3": {
        "on_submit": (
            "Shade the x-values that stay above ground — "
            "then explain using the graph."
        ),
    },
}

FEEDBACK_TABLE: dict[str, dict[str, Any]] = {
    **M1C1_FEEDBACK,
    **M1C2_FEEDBACK,
    **M1C3_FEEDBACK,
}

_MINDS_ON_FEEDBACK_BY_SLOT = {
    "C1": "minds_on",
    "C2": "C2-minds_on",
    "C3": "C3-minds_on",
}


def share_response_text(response: Any) -> str:
    """Return stripped share/draw text from a student response object.

    Args:
        response: Student answer JSON (``text`` or ``value``).
    """
    if not isinstance(response, dict):
        return ""
    raw = response.get("text")
    if raw is None:
        raw = response.get("value")
    return str(raw if raw is not None else "").strip()


def payload_feedback_entry(payload: Any, item_id: str) -> dict[str, Any]:
    """Merge the C1–C3 table row with any local payload feedback object.

    Teacher-authored ``by_choice`` / ``on_submit`` / ``on_weak`` / ``soft_key``
    on the live prompt win over the catalogue table. Empty local keys keep
    the table. Does not invent new pedagogy lines.

    Args:
        payload: Live-prompt JSON.
        item_id: Canonical table key from ``canonical_feedback_item_id``.
    """
    entry = dict(FEEDBACK_TABLE.get(item_id) or {})
    if not isinstance(payload, dict):
        return entry
    local = payload.get("feedback")
    bag = local if isinstance(local, dict) else payload
    soft = str(bag.get("soft_key") or "").strip()
    if soft:
        entry["soft_key"] = soft
    by_choice = bag.get("by_choice")
    if isinstance(by_choice, dict) and by_choice:
        entry["by_choice"] = {
            str(letter).strip().upper(): str(line).strip()
            for letter, line in by_choice.items()
            if str(letter).strip() and str(line).strip()
        }
    on_submit = str(bag.get("on_submit") or "").strip()
    if on_submit:
        entry["on_submit"] = on_submit
    on_weak = str(bag.get("on_weak") or "").strip()
    if on_weak:
        entry["on_weak"] = on_weak
    return entry


def canonical_feedback_item_id(payload: Any) -> str:
    """Return the feedback table key, or empty when this prompt has none.

    Args:
        payload: Live-prompt JSON (item_id / pack / ride / live_slot).
    """
    if not isinstance(payload, dict):
        return ""
    explicit = str(payload.get("feedback_id") or "").strip()
    if explicit in FEEDBACK_TABLE:
        return explicit
    item_id = str(payload.get("item_id") or "").strip()
    lowered = item_id.lower()
    ride = str(payload.get("ride") or "").strip().lower()
    pack = str(payload.get("pack") or "").strip().lower()
    slot = str(payload.get("live_slot") or "").strip().upper()
    if lowered in _MINDS_ON_ITEM_IDS or ride == "minds_on" or pack in _MINDS_ON_PACK_IDS:
        return _MINDS_ON_FEEDBACK_BY_SLOT.get(slot, "minds_on")
    if item_id in FEEDBACK_TABLE:
        return item_id
    return ""


def choice_letter(response: Any, choices: Any) -> str | None:
    """Map a student MC response to A–H.

    Accepts a letter, ``B)`` prefix, or the choice text. A text match past
    H returns None so a long choice list or free-text vote cannot raise.

    Args:
        response: Student answer object (``choice`` or ``value``).
        choices: Prompt choice list, in A–H order.
    """
    raw: Any = None
    if isinstance(response, dict):
        raw = response.get("choice")
        if raw is None:
            raw = response.get("value")
        if raw is None:
            raw = response.get("text")
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    upper = text.upper()
    if len(upper) == 1 and upper in CHOICE_LETTERS:
        index = CHOICE_LETTERS.index(upper)
        if not choices or index < len(list(choices)):
            return upper
        return None
    if len(upper) >= 2 and upper[0] in CHOICE_LETTERS and upper[1] in ".)":
        return upper[0]
    if isinstance(choices, (str, bytes)) or choices is None:
        rows: list[Any] = []
    else:
        try:
            rows = list(choices)
        except TypeError:
            return None
    for index, choice in enumerate(rows):
        if index >= len(CHOICE_LETTERS):
            return None
        label = str(choice).strip()
        if label == text or label.casefold() == text.casefold():
            return CHOICE_LETTERS[index]
    return None


def resolve_live_prompt_feedback(
    payload: Any, response: Any
) -> dict[str, Any] | None:
    """Return compact feedback for a keyed MC or authored quick-hitter.

    Authored ``by_choice`` / ``on_submit`` / ``on_weak`` copy wins. Any other
    MC payload with a correct-answer key receives a minimal generic result so
    keyed questions never fall through to poll-result behavior.

    Args:
        payload: Live-prompt payload (may include teacher-only fields).
        response: Student answer JSON.
    """
    body = payload if isinstance(payload, dict) else {}
    item_id = canonical_feedback_item_id(body)
    entry = payload_feedback_entry(body, item_id) if item_id else {}
    by_choice = entry.get("by_choice") or {}
    on_submit = str(entry.get("on_submit") or "").strip()
    on_weak = str(entry.get("on_weak") or "").strip()
    letter = choice_letter(
        response, body.get("choices") or []
    )
    if by_choice and letter:
        text = str(by_choice.get(letter) or "").strip()
        if text:
            soft = str(entry.get("soft_key") or "").strip().upper()
            match = bool(soft) and letter == soft
            return {
                "text": text,
                "source": "by_choice",
                "lead": LEAD_MATCH if match else LEAD_MISS,
                "match": match,
            }
    share = share_response_text(response)
    weak = not share
    if weak and on_weak:
        return {
            "text": on_weak,
            "source": "on_weak",
            "lead": LEAD_WEAK,
            "match": False,
        }
    if on_submit:
        return {
            "text": on_submit,
            "source": "on_submit",
            "lead": LEAD_WEAK if weak else LEAD_MATCH,
            "match": not weak,
        }
    choices = [str(choice).strip() for choice in body.get("choices") or []]
    raw_key = (
        body.get("key")
        or body.get("correct_answer")
        or ((body.get("correct_ids") or [""])[0])
    )
    key_letter = choice_letter({"choice": raw_key}, choices)
    if key_letter and letter:
        match = letter == key_letter
        answer_index = CHOICE_LETTERS.index(key_letter)
        answer = choices[answer_index] if answer_index < len(choices) else key_letter
        return {
            "text": (
                "That answer matches the key."
                if match
                else f"The keyed answer is {key_letter}: {answer}."
            ),
            "source": "answer_key",
            "lead": LEAD_MATCH if match else LEAD_MISS,
            "match": match,
        }
    return None


def public_feedback_fragment(
    payload: Any, response: Any
) -> dict[str, Any] | None:
    """Student-safe feedback object for submit / my_response JSON.

    Includes Wonder ``lead`` plus the why ``text``. Never leaks soft keys.

    Args:
        payload: Live-prompt payload.
        response: Student answer JSON.
    """
    try:
        from artifact import artifact_feedback_fragment
    except ImportError:
        from lms.artifact import artifact_feedback_fragment
    artifact = artifact_feedback_fragment(payload, response)
    if artifact:
        return artifact
    resolved = resolve_live_prompt_feedback(payload, response)
    if not resolved:
        return None
    return {
        "text": resolved["text"],
        "source": resolved["source"],
        "lead": resolved["lead"],
        "match": bool(resolved.get("match")),
    }


def strip_teacher_prompt_fields(payload: Any) -> dict[str, Any]:
    """Copy a prompt payload without keys, cement, or feedback maps.

    Strips the same teacher-only fields from nested ``items`` rows, and
    allowlists fields on ``choices`` and ``options`` dicts so per-choice
    correctness never reaches a student payload.

    Args:
        payload: Prompt JSON object.
    """
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    for key in TEACHER_ONLY_FIELDS:
        out.pop(key, None)
    _public_student_choice_lists(out)
    nested = out.get("item")
    if isinstance(nested, dict):
        row = dict(nested)
        for key in TEACHER_ONLY_FIELDS:
            row.pop(key, None)
        _public_student_choice_lists(row)
        out["item"] = row
    items = out.get("items")
    if isinstance(items, list):
        stripped: list[Any] = []
        for item in items:
            if isinstance(item, dict):
                row = dict(item)
                for key in TEACHER_ONLY_FIELDS:
                    row.pop(key, None)
                _public_student_choice_lists(row)
                stripped.append(row)
            else:
                stripped.append(item)
        out["items"] = stripped
    return out
