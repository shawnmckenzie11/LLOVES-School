"""Course-tab writes into the same LMS bank Run Live Class Add New uses.

Reads stay on ``search_bank_scope_mcs`` / module ``mc-search`` so warmup
filtering is not forked. This module only inserts a staff-authored question
into the LMS sqlite bank. It does not write the content-builder catalogue
and does not replace module bank links.
"""

from __future__ import annotations

from typing import Any

try:
    from bank_edit import create_staff_bank_question
    from votable import accepts_votable, parse_votable, set_votable_column
except ImportError:
    from lms.bank_edit import create_staff_bank_question
    from lms.votable import accepts_votable, parse_votable, set_votable_column

LIVE_BANK_TYPES = frozenset({"mc", "numeric", "poll", "rank", "team_draw"})


def create_live_bank_question(
    school: Any,
    *,
    library_id: int,
    bank_scope: str,
    body: dict[str, Any],
    class_id: int | None = None,
) -> dict[str, Any]:
    """Insert one staff question into the live bank for a module or Course Wide.

    Uses the staff-authored bank and ``INSERT OR IGNORE`` module links — the
    same tables Add New writes when Save to bank is checked. Course Wide links
    modules 1–8 without touching the Course Wide warmup bank. An omitted
    ``bank_kind`` stays untagged (Core Math). ``custom`` stores as
    ``standard``. Warmup stays a filter.

    Args:
        school: School database.
        library_id: ``content_libraries.id``.
        bank_scope: ``M1``–``M8`` or ``course``.
        body: Stem, options, and type (``mc``, ``numeric``, ``poll``, or ``rank``).
            A rank may carry ``rank_key`` (MCK-172): the answer order as option
            ids or zero-based indices, a permutation of the options.
        class_id: Class id for image URL resolution.

    Returns:
        Serialized staff question, plus ``bank_id`` and ``bank_scope``.
    """
    kind = str(body.get("type") or body.get("question_type") or "mc").strip().lower()
    if kind not in LIVE_BANK_TYPES:
        raise ValueError("type must be mc, numeric, poll, rank, or team_draw")
    rank_options: list[dict[str, str]] = []
    rank_key: list[str] | None = None
    if kind == "rank":
        try:
            from live_rank import build_rank_options, minted_rank_key, parse_rank_key
        except ImportError:
            from lms.live_rank import build_rank_options, minted_rank_key, parse_rank_key

        # MCK-176: new items get opaque ids, never o1… in typed order.
        rank_options = build_rank_options(
            body.get("rank_options") or body.get("options") or [], mint=True
        )
        rank_key = parse_rank_key(
            minted_rank_key(body.get("rank_key", body.get("rankKey")), rank_options),
            rank_options,
        )
    if kind == "numeric":
        key = str(body.get("correct_answer") or body.get("correctAnswer") or "").strip()
        if not key:
            raise ValueError("correct answer required")
        try:
            float(key)
        except (TypeError, ValueError) as exc:
            raise ValueError("correct answer must be a number") from exc
    scope = str(bank_scope or "M1").strip() or "M1"
    bank_id = int(school._ensure_staff_authored_bank(int(library_id)))
    for number in school._bank_scope_module_numbers(scope, 1):
        school._ensure_module_bank_link(int(library_id), int(number), bank_id)
    item_type = {
        "mc": "multiple_choice_question",
        "numeric": "numerical_question",
        "poll": "essay_question",
        "rank": "essay_question",
        "team_draw": "essay_question",
    }[kind]
    write = dict(body)
    write["item_type"] = item_type
    if kind == "rank":
        write["options"] = [row["label"] for row in rank_options]
    write.pop("kind", None)
    write.pop("bank_kind", None)
    write.pop("tags", None)
    write.pop("rank_key", None)
    write.pop("rankKey", None)
    question = create_staff_bank_question(
        school,
        library_id=int(library_id),
        bank_id=bank_id,
        body=write,
        class_id=class_id,
    )
    payload = question.get("payload") if isinstance(question.get("payload"), dict) else {}
    payload = dict(payload)
    payload["type"] = kind
    payload.pop("kind", None)
    if kind == "numeric":
        key = str(body.get("correct_answer") or body.get("correctAnswer") or "").strip()
        if not key:
            raise ValueError("correct answer required")
        payload["correct_answer"] = key
        payload["key"] = key
    if kind == "poll":
        payload["options"] = []
        payload["choices"] = []
        try:
            from formative_item import apply_to_payload, wants_formative
        except ImportError:
            from lms.formative_item import apply_to_payload, wants_formative
        if wants_formative(body):
            payload["answer_with"] = str(body.get("answer_with") or "board")
            body["live_points"] = apply_to_payload(
                payload, body.get("live_points", body.get("livePoints"))
            )
            body["live_response_mode"] = "individual"
    if kind == "team_draw":
        payload["type"] = "team_draw"
        payload["publish_modes"] = ["group_submit"]
        payload["response_mode"] = "team_draw"
        payload.pop("key", None)
        payload.pop("correct_answer", None)
    if kind == "rank":
        labels = [row["label"] for row in rank_options]
        payload["type"] = "rank"
        payload["kind"] = "rank"
        payload["options"] = labels
        payload["choices"] = labels
        payload["rank_options"] = rank_options
        if rank_key:
            payload["rank_key"] = rank_key
        payload.pop("key", None)
        payload.pop("correct_answer", None)
    try:
        from bank_kinds import apply_stored_bank_kind
    except ImportError:
        from lms.bank_kinds import apply_stored_bank_kind

    apply_stored_bank_kind(payload, body.get("bank_kind") or body.get("bankKind"))
    equation = str(body.get("equation") or body.get("equation_latex") or "").strip().strip("$").strip()
    if equation:
        payload["equation"] = equation
        payload["equation_latex"] = equation
    image = str(body.get("image_url") or body.get("imageUrl") or "").strip()
    if image:
        payload["image_url"] = image
    if kind == "numeric":
        if body.get("tolerance") not in (None, ""):
            try:
                payload["tolerance"] = float(body.get("tolerance"))
            except (TypeError, ValueError) as exc:
                raise ValueError("tolerance must be a number") from exc
        kind_token = str(body.get("tolerance_kind") or body.get("toleranceKind") or "absolute").strip().lower()
        if kind_token in {"absolute", "percent"}:
            payload["tolerance_kind"] = kind_token
    votable_flag = parse_votable(body)
    if votable_flag is not None:
        answer_with = body.get("answer_with", body.get("answerWith", payload.get("answer_with")))
        if not accepts_votable(kind, str(answer_with or "")):
            raise ValueError("Only Poll and Show Your Work can be votable.")
        payload["votable"] = bool(votable_flag)
    school.update_library_question_payload(
        int(library_id),
        int(question["id"]),
        title=str(question.get("title") or "Staff question"),
        payload=payload,
    )
    if votable_flag is not None:
        set_votable_column(
            school, int(library_id), int(question["id"]), bool(votable_flag)
        )
    try:
        from live_defaults import normalize_scope_token, parse_live_defaults
    except ImportError:
        from lms.live_defaults import normalize_scope_token, parse_live_defaults

    try:
        pinned = normalize_scope_token(scope)
    except ValueError:
        pinned = ""
    if pinned:
        school.set_question_bank_scope(int(library_id), int(question["id"]), pinned)
    defaults = parse_live_defaults(body)
    if defaults:
        school.set_question_live_defaults(int(library_id), int(question["id"]), defaults)
        question.update(defaults)
    question["payload"] = payload
    question["bank_id"] = bank_id
    question["bank_scope"] = pinned or scope
    return question
