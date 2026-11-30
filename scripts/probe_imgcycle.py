#!/usr/bin/env python3
"""MCK-569: image-deck publish/close prefetch probe for the 30-seat budget."""

from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
LMS = REPO / "lms"
sys.path.insert(0, str(LMS))
sys.path.insert(0, str(REPO))

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _import_load_class():
    import importlib.util

    path = REPO / "scripts" / "load_class.py"
    spec = importlib.util.spec_from_file_location("load_class_probe", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def attach_image_deck_questions(
    school: Any,
    fx: dict[str, Any],
    *,
    count: int = 4,
) -> list[dict[str, Any]]:
    """Seed ``count`` MC rows that carry distinct content-addressed images."""
    class_id = int(fx["class_id"])
    sid = int(fx["session_id"])
    staff = fx["staff_client"]
    root = Path(school.data_dir) / "live-question-images" / str(class_id)
    root.mkdir(parents=True, exist_ok=True)
    prepared: list[dict[str, Any]] = []
    teacher = school.live_session_teacher_state_payload(sid) or {}
    stage = str(teacher.get("stage") or "round")
    for index in range(int(count)):
        digest = hashlib.sha256(_PNG + bytes([index])).hexdigest()
        name = f"{digest}.png"
        (root / name).write_bytes(_PNG)
        image_url = f"/api/classes/{class_id}/live-question-images/{name}"
        rv = staff.post(
            f"/api/staff/class/{class_id}/live-lessons/M1/C2/add-question",
            json={
                "page_number": 5 + index,
                "stage": stage,
                "type": "mc",
                "text": f"Image deck probe {index}",
                "options": ["A", "B", "C", "D"],
                "correct_index": 0,
                "image_url": image_url,
            },
        )
        if int(rv.status_code) != 200:
            raise RuntimeError(f"add-question status {rv.status_code}")
        payload = rv.get_json() or {}
        placement = payload.get("placement") or {}
        item = placement.get("item") or {}
        token = str(
            item.get("id") or item.get("item_id") or placement.get("placement_key") or ""
        ).strip()
        rows = school.list_live_session_items(sid)
        row = next(
            (
                r
                for r in rows
                if str(r.get("item_id") or "") == token
                or str(r.get("placement_key") or "") == token
            ),
            rows[-1],
        )
        live_item = school.get_live_session_item(sid, int(row["id"]))
        labels = school._mc_option_labels(live_item)
        prepared.append(
            {
                "live_item_id": int(row["id"]),
                "choice": labels[0] if labels else "A",
                "kind": "mc",
            }
        )
    fx.setdefault("image_deck_items", []).extend(prepared)
    return prepared


def image_deck_budget_probe(school: Any, fx: dict[str, Any]) -> dict[str, Any]:
    """Publish and close one imaged MC; prefetch must stay stable.

    Returns:
        Stats plus ``errors`` (empty when the probe passes).
    """
    from live_prefetch import prefetch_channel_token

    load_class = _import_load_class()
    items = attach_image_deck_questions(school, fx, count=4)
    target = items[0]
    errors: list[str] = []
    load_class._budget_reset_phone_http(fx)
    load_class._budget_warmup(fx)
    before = prefetch_channel_token(
        school,
        int(fx["session_id"]),
        int(fx["class_id"]),
    )
    prefetch_before = load_class._budget_per_seat_http(fx)["per_seat_prefetch_requests"]
    if int(prefetch_before) < 1:
        errors.append("warmup did not prefetch image deck")
    if load_class._budget_publish(fx, target) != 200:
        errors.append("image deck publish failed")
    for student in fx["students"]:
        load_class._budget_student_poll(student)
    after_pub = prefetch_channel_token(
        school,
        int(fx["session_id"]),
        int(fx["class_id"]),
    )
    prefetch_mid = load_class._budget_per_seat_http(fx)["per_seat_prefetch_requests"]
    if after_pub != before:
        errors.append(
            f"prefetch_ch moved on publish {before} -> {after_pub}"
        )
    if float(prefetch_mid) > float(prefetch_before):
        errors.append(
            f"prefetch GETs rose on publish {prefetch_before} -> {prefetch_mid} per seat"
        )
    load_class._budget_close(fx, target)
    for student in fx["students"]:
        load_class._budget_student_poll(student)
    after_close = prefetch_channel_token(
        school,
        int(fx["session_id"]),
        int(fx["class_id"]),
    )
    traffic = load_class._budget_per_seat_http(fx)
    if after_close != after_pub:
        errors.append(
            f"prefetch_ch moved on close {after_pub} -> {after_close}"
        )
    if float(traffic["per_seat_prefetch_requests"]) > float(prefetch_mid):
        errors.append(
            "prefetch GETs rose on close "
            f"{prefetch_mid} -> {traffic['per_seat_prefetch_requests']} per seat"
        )
    return {
        "errors": errors,
        "prefetch_ch_before": before,
        "prefetch_ch_after_publish": after_pub,
        "prefetch_ch_after_close": after_close,
        "per_seat_prefetch_requests": traffic["per_seat_prefetch_requests"],
        "per_seat_requests": traffic["per_seat_requests"],
        "per_seat_bytes": traffic["per_seat_bytes"],
    }