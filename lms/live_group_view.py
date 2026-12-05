"""MCK-627: one team's shared group card, without a viewer.

``SchoolDB.group_team_view`` builds the team card once, with roster ids
where today's card shows a name or a "mine" flag. :func:`project_group_view`
turns that into the card one teammate sees. ``/state``, the tap reply and
the ``group_state`` push all go through the same projection, so the push
cannot paint a card that ``/state`` would not.

The view is ids-only. Names are looked up when a card is projected for a
student. Nothing here reads or writes the database.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

# (codename, first name, first word) for one roster id.
Names = Callable[[int], tuple[str, str, str]]

# Keys a view may carry. ``group_state`` rejects anything else.
VIEW_KEYS = frozenset(
    {
        "team_id",
        "team_name",
        "members",
        "choice",
        "why",
        "submitted_choice",
        "submitted_why",
        "phase",
        "submitted",
        "last_submitter",
        "can_submit",
        "flow",
        "pick_step",
        "locked",
        "picks",
        "match",
        "waiting",
        "order",
        "submitted_order",
        "rank_mode",
        "turns",
        "check",
        "full_order",
    }
)


def view_student_ids(view: dict[str, Any]) -> set[int]:
    """Every roster id a view names, so the caller can load their names.

    Args:
        view: Output of ``SchoolDB.group_team_view``.
    """
    ids: set[int] = set(int(sid) for sid in view.get("members") or [])
    if view.get("last_submitter") is not None:
        ids.add(int(view["last_submitter"]))
    ids.update(int(sid) for sid, _value in view.get("picks") or [])
    ids.update(int(sid) for sid in view.get("waiting") or [])
    turns = view.get("turns")
    if isinstance(turns, dict):
        ids.update(int(spot["by"]) for spot in turns.get("spots") or [])
        ids.update(int(sid) for sid in turns.get("next") or [])
        ids.update(int(sid) for sid in turns.get("recent") or [])
    return ids


def _names(ids: Iterable[int], names: Names, index: int) -> list[str]:
    return [name for name in (names(int(sid))[index] for sid in ids) if name]


def project_group_view(
    view: dict[str, Any], viewer_id: int, names: Names
) -> dict[str, Any]:
    """The card ``viewer_id`` sees, from the team's view.

    Args:
        view: Output of ``SchoolDB.group_team_view``.
        viewer_id: Roster id of the teammate reading the card.
        names: Roster id -> (codename, first name, first word).

    Returns:
        The same dict ``student_group_submit_state`` returned before MCK-627
        (race and closed-result blocks are added by the caller).
    """
    viewer = int(viewer_id)
    last = view.get("last_submitter")
    card: dict[str, Any] = {
        "team_id": int(view["team_id"]),
        "team_name": str(view.get("team_name") or ""),
        "members": _names(view.get("members") or [], names, 0),
        "choice": view.get("choice"),
        "why": view.get("why"),
        "submitted_choice": view.get("submitted_choice"),
        "submitted_why": view.get("submitted_why"),
        "phase": view.get("phase"),
        "submitted": bool(view.get("submitted")),
        "last_submitter": names(int(last))[2] if last is not None else "",
        "can_submit": bool(view.get("can_submit")),
    }
    if view.get("flow") == "pick_then_agree":
        picks = view.get("picks") or []
        card["flow"] = "pick_then_agree"
        card["pick_step"] = bool(view.get("pick_step"))
        card["my_pick"] = next(
            (str(value) for sid, value in picks if int(sid) == viewer), ""
        )
        card["locked"] = bool(view.get("locked"))
        card["member_picks"] = [
            {"name": names(int(sid))[1], "value": str(value), "mine": int(sid) == viewer}
            for sid, value in picks
        ]
        card["match"] = dict(view.get("match") or {})
        if "waiting" in view:
            waiting = [int(sid) for sid in view.get("waiting") or []]
            card["waiting_count"] = len(waiting)
            card["waiting_names"] = _names(
                (sid for sid in waiting if sid != viewer), names, 1
            )
    if "rank_mode" in view:
        card["order"] = list(view.get("order") or [])
        card["submitted_order"] = list(view.get("submitted_order") or [])
        card["rank_mode"] = view["rank_mode"]
        turns = view.get("turns")
        if isinstance(turns, dict):
            card["turns"] = _project_turns(turns, viewer, names)
        card["check"] = dict(view.get("check") or {})
        if view.get("full_order"):
            card["full_order"] = view["full_order"]
    return card


def _project_turns(
    turns: dict[str, Any], viewer: int, names: Names
) -> dict[str, Any]:
    """Take-turns block for one teammate (``_rank_turns_public`` with a viewer)."""
    spots = turns.get("spots") or []
    nxt = [int(sid) for sid in turns.get("next") or []]
    recent = [int(sid) for sid in turns.get("recent") or []]
    last = turns.get("last")
    mine_last = bool(last and last[1] == "place" and int(last[0]) == viewer)
    kinds = {int(sid): str(kind) for sid, kind in turns.get("last_kind") or []}
    return {
        "mode": "turns",
        "spots": [
            {
                "option_id": spot.get("option_id"),
                "label": spot.get("label"),
                "by_name": names(int(spot["by"]))[1],
                "mine": int(spot["by"]) == viewer,
            }
            for spot in spots
        ],
        "total": int(turns.get("total") or 0),
        "done": bool(turns.get("done")),
        "rev": int(turns.get("rev") or 0),
        "next_names": _names(nxt, names, 1),
        "skipped_names": _names((sid for sid in recent if sid != viewer), names, 1),
        "can_place": viewer in {int(sid) for sid in turns.get("can_place") or []},
        "waiting_names": _names((sid for sid in nxt if sid != viewer), names, 1),
        "can_undo": bool(mine_last and turns.get("undo_ok")),
        "placed_spot": len(spots) if mine_last else 0,
        "skipped_me": viewer in recent,
        "placed_last": kinds.get(viewer) == "place",
    }
