"""MCK-232: per-class group participation switch and per-run stamps.

Teachers set whether group questions count toward official participation
on Lesson Slides. At live class Start the resolved value is frozen on the
run so reports, catch-up, and Explore stay stable when the switch changes
later.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

STAMP_VERSION = 1
SETTINGS_JSON_KEY = "group_counts"

CLASS_SETTINGS_DDL = """
CREATE TABLE IF NOT EXISTS class_participation_settings (
    class_id INTEGER PRIMARY KEY,
    group_counts INTEGER NOT NULL DEFAULT 1,
    updated_by INTEGER,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS participation_run_settings (
    class_id INTEGER NOT NULL,
    run_key TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (class_id, run_key)
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create MCK-232 tables. Safe on every boot."""
    conn.executescript(CLASS_SETTINGS_DDL)


def _loads(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def encode_run_stamp(*, group_counts: bool) -> str:
    """Versioned JSON written at Start for one ``run_key``.

    Args:
        group_counts: Whether group work counts in official participation.
    """
    payload = {"v": STAMP_VERSION, SETTINGS_JSON_KEY: bool(group_counts)}
    return json.dumps(payload, separators=(",", ":"))


def parse_run_stamp(settings_json: Any) -> dict[str, Any] | None:
    """Decode a stored run stamp. Unknown versions return ``None`` (legacy)."""
    payload = _loads(settings_json)
    if int(payload.get("v") or 0) != STAMP_VERSION:
        return None
    if SETTINGS_JSON_KEY not in payload:
        return None
    return payload


def run_include_group(settings_json: Any) -> bool | None:
    """``True``/``False`` from a run stamp, or ``None`` when absent (legacy)."""
    stamp = parse_run_stamp(settings_json)
    if stamp is None:
        return None
    return bool(stamp.get(SETTINGS_JSON_KEY))


def resolved_class_group_counts(conn: sqlite3.Connection, class_id: int) -> bool:
    """Current class switch. Missing row means ON (default for new runs)."""
    row = conn.execute(
        "SELECT group_counts FROM class_participation_settings WHERE class_id = ?",
        (int(class_id),),
    ).fetchone()
    if row is None:
        return True
    return bool(int(row["group_counts"] or 0))


def official_include_group_for_run(settings_json: Any) -> bool:
    """Whether official participation includes group for one ended run.

    A missing stamp keeps pre-MCK-232 math: the chip counted group credit.
    Only an explicit ``group_counts: false`` stamp turns group off.
    """
    stamped = run_include_group(settings_json)
    if stamped is None:
        return True
    return bool(stamped)