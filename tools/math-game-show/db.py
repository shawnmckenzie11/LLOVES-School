#!/usr/bin/env python3
"""SQLite schema and queries for the Math Game Show local app."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

from csv_import import parse_canvas_grades_csv
from student_uid_migration import migrate_students_off_canvas_id, new_row_uid
from schedule import (
    TIME_OPTIONS,
    format_header_label,
    format_time_label,
    next_meeting_datetime,
    parse_time_label,
    store_days,
    unique_header_label,
)

from teams import (
    assign_balanced,
    assign_manual,
    assign_random,
    color_for_team,
    default_team_name,
    pick_late_team,
    validate_team_count,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY,
    year TEXT NOT NULL,
    semester TEXT NOT NULL,
    course_code TEXT NOT NULL,
    days TEXT NOT NULL,
    time TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    last_display TEXT NOT NULL,
    first_name TEXT NOT NULL,
    row_uid TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    starts_at TEXT NOT NULL,
    header_label TEXT NOT NULL,
    status TEXT NOT NULL,
    log_path TEXT,
    source TEXT NOT NULL DEFAULT 'game'
);

CREATE TABLE IF NOT EXISTS session_scores (
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    present INTEGER NOT NULL DEFAULT 0,
    late INTEGER NOT NULL DEFAULT 0,
    points REAL NOT NULL DEFAULT 0,
    points_r1 REAL NOT NULL DEFAULT 0,
    points_r2 REAL NOT NULL DEFAULT 0,
    points_r3 REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, student_id)
);

-- Live participation credit already added into session_scores, per class
-- run (MCK-72). End adds only the difference, so manual points stay and a
-- repeat credit for the same run does not add twice.
CREATE TABLE IF NOT EXISTS live_participation_credits (
    run_key TEXT NOT NULL,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    points REAL NOT NULL DEFAULT 0,
    points_r1 REAL NOT NULL DEFAULT 0,
    points_r2 REAL NOT NULL DEFAULT 0,
    points_r3 REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (run_key, student_id)
);

-- One End per live class run writes the column (MCK-72 follow-up). Two
-- Ends racing in different workers both passed the "active" check; the
-- INSERT OR IGNORE here lets only one of them persist.
CREATE TABLE IF NOT EXISTS live_end_claims (
    run_key TEXT PRIMARY KEY,
    claimed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    event_seq INTEGER NOT NULL DEFAULT 0,
    last_event_json TEXT,
    owns_session INTEGER NOT NULL DEFAULT 0,
    current_round INTEGER NOT NULL DEFAULT 1,
    round_started_at TEXT,
    round_duration_sec INTEGER,
    timer_held INTEGER NOT NULL DEFAULT 0,
    rounds_json TEXT,
    overlay_phase TEXT
);

CREATE TABLE IF NOT EXISTS point_events (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    ts TEXT NOT NULL,
    from_kind TEXT NOT NULL,
    from_id INTEGER,
    to_kind TEXT NOT NULL,
    to_id INTEGER NOT NULL,
    amount INTEGER NOT NULL,
    team_rule TEXT,
    round INTEGER NOT NULL DEFAULT 1,
    UNIQUE(session_id, seq)
);

CREATE TABLE IF NOT EXISTS game_teams (
    id INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    color TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS game_memberships (
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    PRIMARY KEY (game_id, student_id)
);

CREATE TABLE IF NOT EXISTS team_buckets (
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
    points REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, team_id)
);

CREATE TABLE IF NOT EXISTS team_name_proposals (
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (game_id, student_id)
);

CREATE TABLE IF NOT EXISTS team_name_votes (
    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    name_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (game_id, student_id)
);

CREATE TABLE IF NOT EXISTS subtotals (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    through_session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    through_starts_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subtotal_scores (
    subtotal_id INTEGER NOT NULL REFERENCES subtotals(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    points REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (subtotal_id, student_id)
);

CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_id);
CREATE INDEX IF NOT EXISTS idx_sessions_class ON sessions(class_id);
CREATE INDEX IF NOT EXISTS idx_games_class ON games(class_id);
CREATE INDEX IF NOT EXISTS idx_events_session ON point_events(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_subtotals_class ON subtotals(class_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_game
    ON games(class_id) WHERE status != 'ended';

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS student_moods (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    meeting_date TEXT NOT NULL,
    mood TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(class_id, student_id, meeting_date)
);
"""

TEAM_NAME_OPTION_MAX = 32
#: A live End claim this old whose class game is still open belongs to a
#: worker that died before its write committed; another End may retake it.
LIVE_END_CLAIM_STALE_SECONDS = 300
#: Claims are pruned after this many days (one row per class run).
LIVE_END_CLAIM_KEEP_DAYS = 30

SCOREBOARD_GAME_KEY = "scoreboard_game_id"
CURRENT_CLASS_KEY = "current_class_id"
TEAM_LOCK_KEY_PREFIX = "live_team_lock:"
STAT_WINDOW_KEY_PREFIX = "stat_window:"
SHOW_RANK_KEY_PREFIX = "show_rank:"
STUDENT_MOODS = (
    "good",
    "ok",
    "low",
    "tired",
    "energetic",
    "focused",
    "anxious",
    "confused",
    "excited",
)
STUDENT_CHARACTERS = ("fox", "panda", "unicorn", "octopus", "dragon", "owl")
# MCK-116: Celebrations reward avatars (SVG in lms/static/avatars/earned/<key>.svg).
# Only a student who has earned one may pick it; the LMS route checks ownership.
EARNED_CHARACTERS = (
    "fox_scarf",
    "owl_glasses",
    "penguin_beanie",
    "frog_crown",
    "panda_leaf_crown",
    "unicorn_ribbon",
    "octopus_star",
    "dragon_lantern",
    "cat_bow_tie",
    "bear_medal",
    "rabbit_headphones",
    "hedgehog_acorn",
    "koala_pencil",
    "lion_cub_laurel",
    "turtle_star_shell",
    "axolotl_seashell",
    "raccoon_backpack",
    "whale_star_spout",
    "phoenix_chick_spark",
    "narwhal_star_horn",
)
STAT_WINDOWS = ("last_class", "last_week", "year")
DEFAULT_STAT_WINDOW = "last_class"
STAT_WINDOW_LABELS = {
    "last_class": "last class",
    "last_week": "last week",
    "year": "this year",
}


def ontario_today() -> date:
    """Return today's calendar date in ``America/Toronto``."""
    return datetime.now(ZoneInfo("America/Toronto")).date()


def normalize_team_name_option(raw: str) -> str:
    """Collapse whitespace and cap length for a student-submitted team name."""
    name = " ".join(str(raw or "").split())
    if len(name) > TEAM_NAME_OPTION_MAX:
        name = name[:TEAM_NAME_OPTION_MAX].rstrip()
    return name


def team_name_option_key(name: str) -> str:
    """Case-insensitive key used to tally votes for one proposed name."""
    return normalize_team_name_option(name).casefold()


TEAM_RULES = ("each_member", "split_members", "team_only")

ROUND_TITLES = {
    1: "Open Question Round",
    2: "Team Challenge Question",
    3: "Formative Round",
}

ROUND_KIND_META = {
    "open": {"title": "Open Question Round", "bucket": 1, "default_min": 20},
    "challenge": {"title": "Team Challenge", "bucket": 2, "default_min": 10},
    "formative": {"title": "Formative", "bucket": 3, "default_min": 10},
    "break": {"title": "Break", "bucket": None, "default_min": 5},
}

DEFAULT_ROUNDS_CONFIG = [
    {"kind": "open", "duration_sec": 20 * 60},
    {"kind": "challenge", "duration_sec": 10 * 60},
    {"kind": "formative", "duration_sec": 10 * 60},
]

# Soft cap so a stuck client cannot grow rounds_json without bound.
MAX_ROUNDS_PLAN = 30

# Public scoreboard ticker: Leaders + Most Improved per teaching slice.
LEADER_SLICES = (
    ("points_r1", "Open Question Leaders", "Open Question Most Improved"),
    ("points_r2", "Team Challenge Leaders", "Team Challenge Most Improved"),
    ("points_r3", "Formative Leaders", "Formative Most Improved"),
)

ROUND_DURATIONS_SEC = {
    1: 20 * 60,
    2: 10 * 60,
    3: 10 * 60,
}


def normalize_rounds_config(raw: Any) -> list[dict[str, Any]]:
    """Validate and normalize a teacher rounds plan.

    Allows any count from 1 through ``MAX_ROUNDS_PLAN``, duplicate kinds, and
    an optional ``title`` override (``break`` defaults to ``Break`` when empty).
    Gradebook buckets stay keyed by kind (``open``→1, ``challenge``→2,
    ``formative``→3); ``break`` has no bucket.

    Args:
        raw: List of ``{kind, duration_sec|minutes, title?}`` or None for defaults.

    Returns:
        Normalized list with ``kind``, ``title``, ``bucket`` (or ``None``),
        and ``duration_sec``.

    Raises:
        ValueError: When count, kinds, titles, or durations are invalid.
    """
    if raw is None:
        items = list(DEFAULT_ROUNDS_CONFIG)
    else:
        if not isinstance(raw, list):
            raise ValueError("rounds must be a list")
        items = list(raw)
    if not 1 <= len(items) <= MAX_ROUNDS_PLAN:
        raise ValueError(f"Choose between 1 and {MAX_ROUNDS_PLAN} rounds")
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each round must be an object")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ROUND_KIND_META:
            raise ValueError(
                "Round type must be Open Question, Team Challenge, Formative, or Break"
            )
        meta = ROUND_KIND_META[kind]
        if item.get("duration_sec") is not None:
            duration = int(item.get("duration_sec") or 0)
        elif item.get("minutes") is not None:
            duration = int(float(item.get("minutes")) * 60)
        else:
            duration = int(meta["default_min"] * 60)
        if duration < 60 or duration > 3 * 60 * 60:
            raise ValueError("Round length must be between 1 and 180 minutes")
        title_raw = item.get("title")
        title = str(title_raw).strip() if title_raw is not None else ""
        if not title:
            title = str(meta["title"])
        bucket = meta["bucket"]
        out.append(
            {
                "kind": kind,
                "title": title,
                "bucket": int(bucket) if bucket is not None else None,
                "duration_sec": duration,
            }
        )
    return out


def rounds_from_game_row(game: dict[str, Any] | sqlite3.Row) -> list[dict[str, Any]]:
    """Parse ``rounds_json`` from a games row, falling back to defaults.

    Args:
        game: Games row mapping.
    """
    raw = None
    try:
        raw = game["rounds_json"]
    except (KeyError, IndexError, TypeError):
        raw = None
    if raw:
        try:
            parsed = json.loads(str(raw))
            return normalize_rounds_config(parsed)
        except (ValueError, TypeError, json.JSONDecodeError):
            pass
    return normalize_rounds_config(None)


def split_amount(amount: float, n_members: int) -> list[float]:
    """Give each member the same share, rounded to one decimal place.

    The team board still shows the full awarded amount; any rounding
    leftover is stored on the team-only bucket (see ``award_points``).

    Args:
        amount: Points to split (must be positive).
        n_members: Present team size.

    Returns:
        Per-member credits, each ``round(amount / n, 1)``.
    """
    if n_members < 1:
        raise ValueError("Cannot split team points across an empty team")
    share = round(float(amount) / float(n_members), 1)
    return [share] * int(n_members)


def as_points(value: Any) -> float:
    """Round a credit to one decimal place.

    Args:
        value: Raw numeric (int, float, or SQLite number).

    Returns:
        Value rounded to one tenth.
    """
    return round(float(value or 0), 1)


def points_label(value: Any) -> str:
    """Format a credit the way the scoreboard ticker prints it.

    Args:
        value: Raw numeric (int, float, or SQLite number).
    """
    n = as_points(value)
    return str(int(n)) if n == int(n) else f"{n:.1f}"


def normalize_stat_window(value: Any) -> str:
    """Return a known stats-period key, or raise.

    Args:
        value: Teacher-selected window (``last_class``, ``last_week``, ``year``).
    """
    raw = str(value or "").strip()
    if raw not in STAT_WINDOWS:
        raise ValueError("window must be last_class, last_week, or year")
    return raw


def stat_window_label(window: str) -> str:
    """Student-facing period phrase for the ticker kicker.

    Args:
        window: A value in ``STAT_WINDOWS``.
    """
    return STAT_WINDOW_LABELS.get(window, STAT_WINDOW_LABELS[DEFAULT_STAT_WINDOW])


def leader_periods(
    scored_ids: list[int], window: str
) -> tuple[list[int], list[int] | None]:
    """Current and prior session-id lists for Leaders / Most Improved.

    Last week is the last two scored columns. Most Improved needs the
    previous two (four scored columns). One scored column falls back to
    last-class Leaders with no prior. This year uses every scored column
    and has no prior period.

    Args:
        scored_ids: Session ids with at least one credited present score,
            oldest first.
        window: ``last_class``, ``last_week``, or ``year``.
    """
    if not scored_ids:
        return [], None
    chosen = window if window in STAT_WINDOWS else DEFAULT_STAT_WINDOW
    if chosen == "year":
        return list(scored_ids), None
    if chosen == "last_week":
        if len(scored_ids) < 2:
            return [scored_ids[-1]], None
        current = scored_ids[-2:]
        prior = scored_ids[-4:-2] if len(scored_ids) >= 4 else None
        return current, prior
    current = [scored_ids[-1]]
    prior = [scored_ids[-2]] if len(scored_ids) > 1 else None
    return current, prior


def member_round_points(score: dict[str, Any] | None) -> dict[str, float]:
    """Individual credited points for a teacher-game member.

    ``session_points`` is the running lesson total (R1+R2+R3). Round
    buckets stay 0 for team-only ESPN awards, which never hit a student.

    Args:
        score: A ``session_scores`` slice, or ``None`` if the student
            has no row yet.
    """
    row = score or {}
    return {
        "session_points": as_points(row.get("points")),
        "points_r1": as_points(row.get("points_r1")),
        "points_r2": as_points(row.get("points_r2")),
        "points_r3": as_points(row.get("points_r3")),
    }


def round_title(round_n: int) -> str:
    """Return the teacher-facing title for rounds 1–3.

    Args:
        round_n: Round index.

    Returns:
        Display name such as ``Open Question Round``.
    """
    return ROUND_TITLES.get(int(round_n), ROUND_TITLES[1])


def round_remaining_sec(
    started_at: str | None,
    duration_sec: int | None,
    *,
    now: datetime | None = None,
) -> int:
    """Seconds left on a round clock, never below 0.

    A full second must elapse before the count drops, so a just-started
    20:00 round still reads 1200. When ``started_at`` is missing but
    ``duration_sec`` is set, the timer is treated as paused and the full
    stored duration is returned (frozen remaining).

    Args:
        started_at: ISO timestamp when the round began, or None.
        duration_sec: Planned length in seconds.
        now: Optional clock (tests inject this).

    Returns:
        Remaining whole seconds, clamped at 0.
    """
    if not duration_sec:
        return 0
    if not started_at:
        return max(0, int(duration_sec))
    try:
        started = datetime.fromisoformat(str(started_at))
    except ValueError:
        return 0
    clock = now or datetime.now()
    elapsed = (clock - started).total_seconds()
    return max(0, int(duration_sec) - int(max(0, elapsed)))


def round_ends_at(started_at: str | None, duration_sec: int | None) -> str | None:
    """ISO end time for the round clock, or None if it has not started.

    Args:
        started_at: ISO timestamp when the round began.
        duration_sec: Planned length in seconds.
    """
    if not started_at or not duration_sec:
        return None
    try:
        started = datetime.fromisoformat(str(started_at))
    except ValueError:
        return None
    return (started + timedelta(seconds=int(duration_sec))).isoformat()


def round_ends_at_ms(started_at: str | None, duration_sec: int | None) -> int | None:
    """UTC epoch milliseconds when the round clock hits 0:00.

    Clients count down from this deadline so polls do not reset the display.

    Args:
        started_at: ISO timestamp when the round began.
        duration_sec: Planned length in seconds.
    """
    if not started_at or not duration_sec:
        return None
    try:
        started = datetime.fromisoformat(str(started_at))
    except ValueError:
        return None
    end = started + timedelta(seconds=int(duration_sec))
    return int(end.timestamp() * 1000)

# Future TODO (Teacher Game Dashboard): allow students to award points to one
# another. Scoring is teacher-only until then; keep the log `from` field.


ROSTER_NAME_MAX = 80


def clean_roster_name(raw: str, *, label: str, allow_empty: bool = False) -> str:
    """Trim one roster name field and enforce the empty and length rules.

    Args:
        raw: Teacher-entered text.
        label: Field name used in the error (``first name``, ``last name``,
            or ``name``).
        allow_empty: When True, a blank value is kept as ``""``.

    Returns:
        The stripped name.

    Raises:
        ValueError: The value is blank when a name is required, longer than
            80 characters, or contains a comma.
    """
    name = str(raw or "").strip()
    if len(name) > ROSTER_NAME_MAX:
        raise ValueError(f"{label} must be 80 characters or fewer.")
    if not name and not allow_empty:
        article = "an" if label[:1].lower() in "aeiou" else "a"
        raise ValueError(f"Enter {article} {label}.")
    if "," in name:
        raise ValueError("Names cannot contain commas.")
    return name


def normalize_codename(raw: str) -> str:
    """Validate a LLOVES roster Codename.

    Args:
        raw: Teacher-entered display name.

    Returns:
        Stripped Codename.

    Raises:
        ValueError: If empty, too short/long, or contains a comma.
    """
    name = (raw or "").strip()
    if not name:
        raise ValueError("Name is required")
    if "," in name:
        raise ValueError("Names cannot contain commas")
    if len(name) < 2 or len(name) > 32:
        raise ValueError("Names must be 2–32 characters")
    return name


_STUDENT_RESPONSE_HIDDEN = frozenset(
    {
        "row_uid",
        "canvas_id",
        "pin_hash",
        "default_pin_ciphertext",
    }
)


def hide_protected_student_fields(students: list[dict[str, Any]]) -> None:
    """Remove internal uid and pin secrets from roster dicts before a response.

    ``row_uid`` is a protected pseudonym. Pin hash and ciphertext are
    credentials. In-process readers keep using ``get_student``.

    Args:
        students: Roster dicts that will be serialized to a client.
    """
    for row in students:
        for key in _STUDENT_RESPONSE_HIDDEN:
            row.pop(key, None)


def roster_from_codenames(codenames: list[str]) -> list[dict[str, str]]:
    """Build student insert rows from teacher-typed Codenames.

    Args:
        codenames: One Codename per student (order preserved).

    Returns:
        Rows with ``first_name``, ``last_display``, and ``codename``.

    Raises:
        ValueError: If the list is empty or a Codename is invalid/duplicated.
    """
    seen: set[str] = set()
    roster: list[dict[str, str]] = []
    for raw in codenames:
        name = normalize_codename(raw)
        key = name.lower()
        if key in seen:
            raise ValueError(f"Duplicate name: {name}")
        seen.add(key)
        roster.append(
            {
                "last_display": "",
                "first_name": name,
                "codename": name,
            }
        )
    if not roster:
        raise ValueError("Add at least one name")
    return roster


_CODENAME_CSV_HEADERS = frozenset(
    {
        "name",
        "names",
        "codename",
        "codenames",
        "student",
        "students",
        "first name",
        "firstname",
        "display name",
        "displayname",
    }
)


def parse_codename_column_csv(text: str) -> list[str]:
    """Extract Codenames from the first column of a simple roster CSV.

    Skips blank rows and a header row when the first cell is a known label
    (``Name``, ``Codename``, ``Student``, …). Extra columns are ignored.
    Does not parse Canvas gradebook exports — use ``parse_canvas_grades_csv``.

    Args:
        text: Raw CSV contents (UTF-8).

    Returns:
        Non-empty list of first-column values (not yet normalized).

    Raises:
        ValueError: When no student names remain after skipping empties/header.
    """
    reader = csv.reader(io.StringIO(text or ""))
    names: list[str] = []
    for index, row in enumerate(reader):
        if not row:
            continue
        cell = (row[0] or "").strip()
        if not cell:
            continue
        if index == 0 and cell.lower() in _CODENAME_CSV_HEADERS:
            continue
        names.append(cell)
    if not names:
        raise ValueError("Roster CSV has no student names in the first column.")
    return names


class GameShowDB:
    """Thread-safe SQLite access for classes, sessions, and live games."""

    def __init__(
        self,
        db_path: Path,
        data_dir: Path,
        lock: threading.RLock | None = None,
    ) -> None:
        """Open (or create) the app database.

        Args:
            db_path: Path to ``app.sqlite``.
            data_dir: Root for uploads and JSONL logs.
            lock: Process lock shared with the school connection when both
                open the same LLOVES file. Standalone Game Show keeps its own.
        """
        self.db_path = db_path
        self.data_dir = data_dir
        self.logs_dir = data_dir / "logs"
        self.uploads_dir = data_dir / "uploads"
        self._lock = lock if lock is not None else threading.RLock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        factory: type[sqlite3.Connection] = sqlite3.Connection
        _gameshow_sqlite_factory = None
        try:
            from sentry_db_trace import gameshow_sqlite_connection_factory as _gameshow_sqlite_factory
        except ImportError:
            try:
                from lms.sentry_db_trace import (
                    gameshow_sqlite_connection_factory as _gameshow_sqlite_factory,
                )
            except ImportError:
                _gameshow_sqlite_factory = None
        if _gameshow_sqlite_factory is not None:
            factory = _gameshow_sqlite_factory()

        self.conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            timeout=30,
            isolation_level=None,
            factory=factory,
        )
        self._configure_sqlite(self.conn)
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()
        # Old End claims are pruned at startup too, not only on a new End.
        self._prune_live_end_claims()
        # Short stampede cache: class id → (monotonic time, membership index).
        self._team_index_cache: dict[int, tuple[float, dict[str, Any]]] = {}

    def _configure_sqlite(self, conn: sqlite3.Connection) -> None:
        """Autocommit + WAL so this connection cannot pin the shared file.

        LLOVES opens a second connection (school tables) on the same path.
        A legacy implicit transaction here makes student ``/state`` and
        heartbeat raise ``database is locked``.

        Args:
            conn: Connection just opened on ``db_path``.
        """
        conn.isolation_level = None
        if hasattr(conn, "autocommit"):
            conn.autocommit = True
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL").fetchone()
        conn.execute("PRAGMA synchronous = NORMAL")

    def _migrate(self) -> None:
        """Add columns introduced after the first schema.

        Existing local DBs keep their data; ``owns_session`` defaults to 0.
        Legacy ``session_scores.points`` become Round 1 totals.
        LLOVES adds ``offering_id`` / ``teacher_user_id`` on classes and
        ``codename`` on students. The legacy external student column, when
        still present, is replaced by ``row_uid`` at the end of this method.
        """
        game_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(games)").fetchall()
        }
        if "owns_session" not in game_cols:
            self.conn.execute(
                "ALTER TABLE games ADD COLUMN owns_session INTEGER NOT NULL DEFAULT 0"
            )
        self._ensure_real_points("session_scores")
        self._ensure_real_points("team_buckets")
        sess_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "source" not in sess_cols:
            self.conn.execute(
                "ALTER TABLE sessions ADD COLUMN source TEXT NOT NULL DEFAULT 'game'"
            )
        self._migrate_rounds()
        self._migrate_lloves_roster()
        self._migrate_class_live_access_code()
        self._migrate_student_pin_hash()
        self._migrate_student_default_pin_ciphertext()
        self._migrate_student_pin_set_by()
        self._migrate_test_student_flag()
        self._migrate_student_id_seq()
        self._migrate_class_require_catchup_pin_change()
        self._migrate_class_current_module()
        self._migrate_student_portal()
        self._migrate_session_scores_late()
        self._migrate_team_name_poll()
        self.migrate_student_row_uids()

    def migrate_student_row_uids(self, *, secret: str | bytes | None = None) -> dict[str, Any]:
        """Replace a legacy external student column with ``row_uid``, if needed.

        Safe to call again after the app secret is bound. A second call keeps
        the uids and fingerprints from the first successful run.

        Args:
            secret: Celebration secret. Empty uses the environment, then the
                dev default, matching ``create_app``.

        Returns:
            Migration status counts. No student names or row values.
        """
        return migrate_students_off_canvas_id(
            self.conn,
            uploads_dir=self.uploads_dir,
            secret=secret,
        )

    def _migrate_rounds(self) -> None:
        """Add round/timer columns and copy legacy points into Round 1.

        Live games that predate the timer get Round 1 started at ``created_at``.
        """
        game_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(games)").fetchall()
        }
        if "current_round" not in game_cols:
            self.conn.execute(
                "ALTER TABLE games ADD COLUMN current_round INTEGER NOT NULL DEFAULT 1"
            )
        if "round_started_at" not in game_cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN round_started_at TEXT")
        if "round_duration_sec" not in game_cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN round_duration_sec INTEGER")
        if "timer_held" not in game_cols:
            self.conn.execute(
                "ALTER TABLE games ADD COLUMN timer_held INTEGER NOT NULL DEFAULT 0"
            )
        if "rounds_json" not in game_cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN rounds_json TEXT")
        if "overlay_phase" not in game_cols:
            self.conn.execute("ALTER TABLE games ADD COLUMN overlay_phase TEXT")
        self.conn.execute(
            """
            UPDATE games
            SET round_started_at = created_at,
                round_duration_sec = ?
            WHERE status = 'live' AND round_started_at IS NULL
            """,
            (ROUND_DURATIONS_SEC[1],),
        )
        score_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(session_scores)").fetchall()
        }
        added_r1 = False
        if "points_r1" not in score_cols:
            self.conn.execute(
                "ALTER TABLE session_scores ADD COLUMN points_r1 REAL NOT NULL DEFAULT 0"
            )
            added_r1 = True
        if "points_r2" not in score_cols:
            self.conn.execute(
                "ALTER TABLE session_scores ADD COLUMN points_r2 REAL NOT NULL DEFAULT 0"
            )
        if "points_r3" not in score_cols:
            self.conn.execute(
                "ALTER TABLE session_scores ADD COLUMN points_r3 REAL NOT NULL DEFAULT 0"
            )
        if added_r1:
            self.conn.execute("UPDATE session_scores SET points_r1 = points")
        event_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(point_events)").fetchall()
        }
        if "round" not in event_cols:
            self.conn.execute(
                'ALTER TABLE point_events ADD COLUMN "round" INTEGER NOT NULL DEFAULT 1'
            )

    def _migrate_lloves_roster(self) -> None:
        """Add offering/teacher links and a Codename roster column.

        The standalone Math Game Show can still import a gradebook CSV.
        LLOVES stores the teacher-chosen Codename and leaves last/first blank.
        Neither path stores an external student identifier.
        """
        class_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(classes)").fetchall()
        }
        if "offering_id" not in class_cols:
            self.conn.execute("ALTER TABLE classes ADD COLUMN offering_id INTEGER")
        if "teacher_user_id" not in class_cols:
            self.conn.execute("ALTER TABLE classes ADD COLUMN teacher_user_id INTEGER")
        student_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(students)").fetchall()
        }
        if "codename" not in student_cols:
            self.conn.execute("ALTER TABLE students ADD COLUMN codename TEXT")
        self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_students_class_codename
            ON students(class_id, codename)
            WHERE codename IS NOT NULL AND TRIM(codename) != ''
            """
        )

    def _migrate_student_portal(self) -> None:
        """Add character_key and the daily student_moods table."""
        student_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(students)").fetchall()
        }
        if "character_key" not in student_cols:
            self.conn.execute("ALTER TABLE students ADD COLUMN character_key TEXT")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS student_moods (
                id INTEGER PRIMARY KEY,
                class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
                meeting_date TEXT NOT NULL,
                mood TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(class_id, student_id, meeting_date)
            );
            CREATE INDEX IF NOT EXISTS idx_student_moods_class_date
            ON student_moods(class_id, meeting_date);
            """
        )

    def _migrate_student_pin_hash(self) -> None:
        """MCK-198: hashed 4-digit catch-up PIN per student (additive)."""
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(students)").fetchall()}
        if "pin_hash" not in cols:
            self.conn.execute("ALTER TABLE students ADD COLUMN pin_hash TEXT")

    def _migrate_student_default_pin_ciphertext(self) -> None:
        """MCK-204: Fernet ciphertext so teachers can read one-time default PINs."""
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(students)").fetchall()}
        if "default_pin_ciphertext" not in cols:
            self.conn.execute("ALTER TABLE students ADD COLUMN default_pin_ciphertext TEXT")

    def _migrate_student_pin_set_by(self) -> None:
        """MCK-207: who last set the catch-up PIN (default, student, teacher)."""
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(students)").fetchall()}
        if "pin_set_by" not in cols:
            self.conn.execute("ALTER TABLE students ADD COLUMN pin_set_by TEXT")

    def _migrate_test_student_flag(self) -> None:
        """MCK-229: roster Test Student excluded from class metrics."""
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(students)").fetchall()}
        if "is_test_student" not in cols:
            self.conn.execute(
                "ALTER TABLE students ADD COLUMN is_test_student INTEGER NOT NULL DEFAULT 0"
            )
        # MCK-231 gate MED2: at most one Test Student per class, enforced by
        # the database so two workers cannot both insert one.
        try:
            self.conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_students_one_test_student
                ON students(class_id) WHERE is_test_student = 1
                """
            )
        except sqlite3.IntegrityError:
            # Existing duplicates: keep booting; the lock still guards new ones.
            logger.warning("duplicate Test Students exist; unique index not created")

    def _migrate_student_id_seq(self) -> None:
        """Allocate monotonic ``students.id`` values (never reuse deleted ids)."""
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS student_id_seq (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                next_id INTEGER NOT NULL
            )
            """
        )
        row = self.conn.execute(
            "SELECT next_id FROM student_id_seq WHERE id = 1"
        ).fetchone()
        if row is None:
            n = int(
                self.conn.execute(
                    "SELECT COALESCE(MAX(id), 0) + 1 FROM students"
                ).fetchone()[0]
            )
            # OR IGNORE: two workers migrating at once keep the first seed.
            self.conn.execute(
                "INSERT OR IGNORE INTO student_id_seq (id, next_id) VALUES (1, ?)", (n,)
            )

    def _migrate_class_current_module(self) -> None:
        """Store the section's open module after Begin new module (MCK-339).

        Nullable. NULL means the teacher has not used the button, and the
        open module is still derived from saved classes. The value is one
        section only.
        """
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(classes)").fetchall()}
        if "current_live_module" not in cols:
            self.conn.execute("ALTER TABLE classes ADD COLUMN current_live_module TEXT")

    def _migrate_class_require_catchup_pin_change(self) -> None:
        """MCK-207: force students off teacher default PINs before catch-up."""
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(classes)").fetchall()}
        if "require_catchup_pin_change" not in cols:
            self.conn.execute(
                "ALTER TABLE classes ADD COLUMN require_catchup_pin_change INTEGER NOT NULL DEFAULT 0"
            )

    def _migrate_class_live_access_code(self) -> None:
        """Add a unique 8-character student join code per class section."""
        class_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(classes)").fetchall()
        }
        if "live_access_code" not in class_cols:
            self.conn.execute("ALTER TABLE classes ADD COLUMN live_access_code TEXT")
        self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_classes_live_access_code
            ON classes(live_access_code)
            WHERE live_access_code IS NOT NULL AND TRIM(live_access_code) != ''
            """
        )

    def _migrate_session_scores_late(self) -> None:
        """Add ``late`` flag for mid-scoring joiners (attendance grid ``L``)."""
        score_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(session_scores)").fetchall()
        }
        if "late" not in score_cols:
            self.conn.execute(
                "ALTER TABLE session_scores ADD COLUMN late INTEGER NOT NULL DEFAULT 0"
            )

    def _migrate_team_name_poll(self) -> None:
        """Add per-game team-name proposals/votes and the teacher approve flag."""
        game_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(games)").fetchall()
        }
        if "team_names_approved" not in game_cols:
            self.conn.execute(
                "ALTER TABLE games ADD COLUMN team_names_approved INTEGER NOT NULL DEFAULT 0"
            )
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS team_name_proposals (
                game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (game_id, student_id)
            );
            CREATE TABLE IF NOT EXISTS team_name_votes (
                game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                name_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (game_id, student_id)
            );
            """
        )

    def _ensure_real_points(self, table: str) -> None:
        """Rebuild a scores table if ``points`` still has INTEGER affinity.

        SQLite INTEGER columns coerce 3.3 to 3, which breaks 1-decimal splits.

        Args:
            table: ``session_scores`` or ``team_buckets``.
        """
        cols = list(self.conn.execute(f"PRAGMA table_info({table})").fetchall())
        if not cols:
            return
        points = next((row for row in cols if row["name"] == "points"), None)
        if points is None or str(points["type"]).upper() == "REAL":
            return
        self.conn.execute("PRAGMA foreign_keys = OFF")
        if table == "session_scores":
            col_names = {row["name"] for row in cols}
            if "points_r1" in col_names:
                self.conn.executescript(
                    """
                    CREATE TABLE session_scores_v2 (
                        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                        present INTEGER NOT NULL DEFAULT 0,
                        points REAL NOT NULL DEFAULT 0,
                        points_r1 REAL NOT NULL DEFAULT 0,
                        points_r2 REAL NOT NULL DEFAULT 0,
                        points_r3 REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (session_id, student_id)
                    );
                    INSERT INTO session_scores_v2
                        SELECT session_id, student_id, present, points,
                               points_r1, points_r2, points_r3
                        FROM session_scores;
                    DROP TABLE session_scores;
                    ALTER TABLE session_scores_v2 RENAME TO session_scores;
                    """
                )
            else:
                self.conn.executescript(
                    """
                    CREATE TABLE session_scores_v2 (
                        session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                        present INTEGER NOT NULL DEFAULT 0,
                        points REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (session_id, student_id)
                    );
                    INSERT INTO session_scores_v2
                        SELECT session_id, student_id, present, points FROM session_scores;
                    DROP TABLE session_scores;
                    ALTER TABLE session_scores_v2 RENAME TO session_scores;
                    """
                )
        else:
            self.conn.executescript(
                """
                CREATE TABLE team_buckets_v2 (
                    game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                    team_id INTEGER NOT NULL REFERENCES game_teams(id) ON DELETE CASCADE,
                    points REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (game_id, team_id)
                );
                INSERT INTO team_buckets_v2 SELECT game_id, team_id, points FROM team_buckets;
                DROP TABLE team_buckets;
                ALTER TABLE team_buckets_v2 RENAME TO team_buckets;
                """
            )
        self.conn.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        """Close the SQLite connection."""
        with self._lock:
            self.conn.close()

    def _now(self) -> str:
        """Return an ISO-8601 local timestamp."""
        return datetime.now().replace(microsecond=0).isoformat()

    def _now_precise(self) -> str:
        """``_now()`` plus this instant's microseconds (MCK-192 game_key).

        Built on ``_now()`` so a patched clock still decides the second.
        """
        base = self._now()
        if "." in base[19:]:
            return base
        return f"{base[:19]}.{datetime.now().microsecond:06d}{base[19:]}"

    def _allocate_student_id(self) -> int:
        """Return the next ``students.id`` (monotonic; never reuse a deleted id).

        MCK-231/MCK-229 gate MED1: one ``UPDATE ... RETURNING`` statement, so
        the read and the bump are a single atomic write even across the four
        gunicorn worker processes. The old SELECT-then-UPDATE let two workers
        read the same ``next_id`` and one insert failed with IntegrityError.
        SQLite before 3.35 has no RETURNING; there the pair runs inside
        ``BEGIN IMMEDIATE`` (when no transaction is already open).
        """
        for _ in range(2):
            if sqlite3.sqlite_version_info >= (3, 35, 0):
                row = self.conn.execute(
                    "UPDATE student_id_seq SET next_id = next_id + 1 "
                    "WHERE id = 1 RETURNING next_id - 1"
                ).fetchone()
            else:  # pragma: no cover - prod and CI run SQLite >= 3.35
                own = not self.conn.in_transaction
                if own:
                    self.conn.execute("BEGIN IMMEDIATE")
                try:
                    row = self.conn.execute(
                        "SELECT next_id FROM student_id_seq WHERE id = 1"
                    ).fetchone()
                    if row is not None:
                        self.conn.execute(
                            "UPDATE student_id_seq SET next_id = next_id + 1 WHERE id = 1"
                        )
                    if own:
                        self.conn.execute("COMMIT")
                except BaseException:
                    if own:
                        self.conn.execute("ROLLBACK")
                    raise
            if row is not None:
                return int(row[0])
            self._migrate_student_id_seq()
        raise RuntimeError("student_id_seq is not initialised")

    def _insert_student_row(
        self,
        class_id: int,
        *,
        last_display: str,
        first_name: str,
        codename: str | None = None,
        is_test_student: bool = False,
    ) -> int:
        """Insert one students row and a new random ``row_uid``.

        The uid is not derived from the name. A database whose legacy
        external column has not been dropped yet still requires that
        column; it is filled with a separate random value, never an
        external identifier.

        Args:
            class_id: Parent class.
            last_display: Family name, or empty on the LLOVES path.
            first_name: Given name, or the Codename on the LLOVES path.
            codename: LLOVES roster name, or None for gradebook CSV imports.
            is_test_student: When True, exclude from attendance and participation.

        Returns:
            New student primary key.
        """
        cols = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(students)").fetchall()}
        student_id = self._allocate_student_id()
        fields = ["id", "class_id", "last_display", "first_name"]
        values: list[Any] = [student_id, class_id, last_display, first_name]
        if "codename" in cols:
            fields.append("codename")
            values.append(codename)
        if "is_test_student" in cols:
            fields.append("is_test_student")
            values.append(1 if is_test_student else 0)
        if "row_uid" in cols:
            fields.append("row_uid")
            values.append(new_row_uid())
        if "canvas_id" in cols:
            fields.append("canvas_id")
            values.append(new_row_uid())
        marks = ", ".join("?" for _ in fields)
        names = ", ".join(fields)
        self.conn.execute(
            f"INSERT INTO students ({names}) VALUES ({marks})",
            values,
        )
        return student_id

    def create_class(
        self,
        *,
        year: str,
        semester: str,
        course_code: str,
        days_preset: str,
        time_label: str,
        csv_text: str | None = None,
        codenames: list[str] | None = None,
        offering_id: int | None = None,
        teacher_user_id: int | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        """Insert a class, roster, and the first template session column.

        Pass either ``csv_text`` (standalone Math Game Show) or ``codenames``
        (LLOVES Populate Class). Do not pass both.

        Args:
            year: Display year such as ``2026/27``.
            semester: ``Semester 1`` or ``Semester 2``.
            course_code: e.g. ``MCF3M``.
            days_preset: ``M/W/F`` or ``T/Th/F``.
            time_label: One of the wizard times.
            csv_text: Canvas gradebook CSV contents (legacy path).
            codenames: Teacher-typed roster (LLOVES path).
            offering_id: School ``course_offerings.id`` when created from LLOVES.
            teacher_user_id: School ``users.id`` of the class teacher.
            today: Optional reference date for the first meeting.

        Returns:
            Class dict including ``id`` and imported student count.
        """
        if not year.strip() or not semester.strip() or not course_code.strip():
            raise ValueError("Year, semester, and course code are required")
        if time_label not in TIME_OPTIONS:
            raise ValueError(f"Time must be one of: {', '.join(TIME_OPTIONS)}")
        if codenames is not None and csv_text:
            raise ValueError("Provide a Canvas CSV or a name roster, not both")
        if codenames is not None:
            roster = roster_from_codenames(codenames)
        elif csv_text:
            roster = parse_canvas_grades_csv(csv_text)
        else:
            raise ValueError("Provide a Canvas CSV or a name roster")
        days = store_days(days_preset)
        meeting = next_meeting_datetime(days, time_label, today=today)
        header = format_header_label(meeting, time_label)
        created = self._now()
        with self._lock:
            cur = self.conn.execute(
                """
                INSERT INTO classes (
                    year, semester, course_code, days, time, created_at,
                    offering_id, teacher_user_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    year.strip(),
                    semester.strip(),
                    course_code.strip(),
                    days,
                    time_label,
                    created,
                    offering_id,
                    teacher_user_id,
                ),
            )
            class_id = int(cur.lastrowid)
            for student in roster:
                self._insert_student_row(
                    class_id,
                    last_display=str(student["last_display"]),
                    first_name=str(student["first_name"]),
                    codename=student.get("codename"),
                )
            self.conn.execute(
                """
                INSERT INTO sessions (class_id, starts_at, header_label, status, log_path)
                VALUES (?, ?, ?, 'template', NULL)
                """,
                (class_id, meeting.isoformat(), header),
            )
            session_id = int(self.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            student_ids = [
                int(row["id"])
                for row in self.conn.execute(
                    "SELECT id FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0", (class_id,)
                )
            ]
            for sid in student_ids:
                self.conn.execute(
                    """
                    INSERT INTO session_scores (session_id, student_id, present, points)
                    VALUES (?, ?, 0, 0)
                    """,
                    (session_id, sid),
                )
            self._set_current_class(class_id)
            self.conn.commit()
        return self.get_class(class_id)

    def list_classes(self, year: str, semester: str) -> list[dict[str, Any]]:
        """Return classes whose year/semester match the picker filter.

        Args:
            year: Display year such as ``2026/27``.
            semester: ``Semester 1`` or ``Semester 2``.
        """
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM classes
                WHERE year = ? AND semester = ?
                ORDER BY created_at DESC, id DESC
                """,
                (year, semester),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_classes_for_teacher(
        self,
        teacher_user_id: int,
        *,
        offering_id: int | None = None,
        year: str | None = None,
        semester: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return classes owned by a LLOVES staff user.

        Args:
            teacher_user_id: School ``users.id``.
            offering_id: Optional ``course_offerings.id`` filter.
            year: Optional display year such as ``2026/27``.
            semester: Optional ``Semester 1`` / ``Semester 2``.

        Returns:
            Class dicts newest first.
        """
        clauses = ["teacher_user_id = ?"]
        args: list[Any] = [teacher_user_id]
        if offering_id is not None:
            clauses.append("offering_id = ?")
            args.append(offering_id)
        if year:
            clauses.append("year = ?")
            args.append(year)
        if semester:
            clauses.append("semester = ?")
            args.append(semester)
        sql = (
            "SELECT * FROM classes WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, id DESC"
        )
        with self._lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def live_games_for_offering(self, offering_id: int) -> list[dict[str, Any]]:
        """Return non-ended games for every class on a course offering.

        Args:
            offering_id: School ``course_offerings.id``.

        Returns:
            Game rows plus class days/time.
        """
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT g.*, c.days AS class_days, c.time AS class_time,
                       c.course_code AS course_code
                FROM games g
                JOIN classes c ON c.id = g.class_id
                WHERE c.offering_id = ? AND g.status != 'ended'
                ORDER BY g.id DESC
                """,
                (offering_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_class(self, class_id: int) -> dict[str, Any]:
        """Return one class or raise KeyError.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM classes WHERE id = ?", (class_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"class {class_id}")
        payload = dict(row)
        payload["student_count"] = self._student_count(class_id)
        return payload

    def get_student(self, class_id: int, student_id: int) -> dict[str, Any]:
        """Return one roster row with today's mood attached.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM students WHERE id = ? AND class_id = ?",
                (int(student_id), int(class_id)),
            ).fetchone()
        if row is None:
            raise KeyError(f"student {student_id}")
        payload = dict(row)
        payload["mood"] = self.get_mood(class_id, student_id)
        return payload

    def rename_student_name(
        self,
        class_id: int,
        student_id: int,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        """Change the names shown for one roster student.

        Writes ``first_name``, ``last_display``, and ``codename`` only.
        The stable ``row_uid``, attendance marks, and points stay put.
        ``None`` keeps the stored field. A LLOVES row whose first name and
        Codename are the same single label stays in sync when only the
        display name is sent.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            first_name: New given name, or None to keep the stored one.
            last_name: New family name (``last_display``). None keeps it.
                ``""`` clears it.
            display_name: New roster Codename. None derives one from the
                first and last name.

        Returns:
            The updated ``students`` row.

        Raises:
            KeyError: The student is not on this class.
            ValueError: A name is blank, too long, or already on this roster.
        """
        if first_name is None and last_name is None and display_name is None:
            raise ValueError("Enter a name.")
        current = self.get_student(class_id, student_id)
        old_first = str(current.get("first_name") or "").strip()
        old_last = str(current.get("last_display") or "").strip()
        old_code = str(current.get("codename") or "").strip()
        if first_name is None:
            first = old_first
        else:
            first = clean_roster_name(first_name, label="first name")
        if last_name is None:
            last = old_last
        else:
            last = clean_roster_name(last_name, label="last name", allow_empty=True)
        if display_name is None:
            display = f"{first} {last}".strip() if last else (first or old_code)
            if not display:
                raise ValueError("Enter a name.")
        else:
            display = clean_roster_name(display_name, label="name")
        if (
            first_name is None
            and not last
            and old_code
            and old_first.casefold() == old_code.casefold()
        ):
            first = display
        if not first:
            first = display
        key = display.casefold()
        with self._lock:
            taken = self.conn.execute(
                """
                SELECT id FROM students
                WHERE class_id = ?
                  AND id != ?
                  AND lower(trim(COALESCE(codename, ''))) = ?
                """,
                (int(class_id), int(student_id), key),
            ).fetchone()
            if taken is not None:
                raise ValueError("That name is already on this roster.")
            try:
                self.conn.execute(
                    """
                    UPDATE students
                    SET first_name = ?, last_display = ?, codename = ?
                    WHERE id = ? AND class_id = ?
                    """,
                    (first, last, display, int(student_id), int(class_id)),
                )
                self.conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError("That name is already on this roster.") from exc
            row = self.conn.execute(
                "SELECT * FROM students WHERE id = ? AND class_id = ?",
                (int(student_id), int(class_id)),
            ).fetchone()
        if row is None:
            raise KeyError(f"student {student_id}")
        return dict(row)

    def set_character(self, class_id: int, student_id: int, character_key: str) -> dict[str, Any]:
        """Persist a join-screen character for one student.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            character_key: One of ``STUDENT_CHARACTERS`` or ``EARNED_CHARACTERS``.
                Callers must check that an earned key is owned (MCK-116).
        """
        key = (character_key or "").strip()
        if key not in STUDENT_CHARACTERS and key not in EARNED_CHARACTERS:
            raise ValueError("Choose an avatar.")
        self.get_student(class_id, student_id)
        with self._lock:
            self.conn.execute(
                """
                UPDATE students
                SET character_key = ?
                WHERE id = ? AND class_id = ?
                """,
                (key, int(student_id), int(class_id)),
            )
            self.conn.commit()
        return self.get_student(class_id, student_id)

    def clear_students_live_presence(
        self, class_id: int, student_ids: list[int]
    ) -> None:
        """Clear character picks and mood rows for students leaving a live session.

        Args:
            class_id: Classes primary key.
            student_ids: Students to reset for the next live visit.
        """
        ids = [int(sid) for sid in student_ids if sid is not None]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            self.conn.execute(
                f"""
                UPDATE students
                SET character_key = NULL
                WHERE class_id = ? AND id IN ({placeholders})
                """,
                (int(class_id), *ids),
            )
            self.conn.execute(
                f"""
                DELETE FROM student_moods
                WHERE class_id = ? AND meeting_date = ?
                  AND student_id IN ({placeholders})
                """,
                (int(class_id), ontario_today().isoformat(), *ids),
            )
            self.conn.commit()

    def clear_class_moods_and_characters(self, class_id: int) -> None:
        """Wipe all mood check-ins and character picks for one class.

        Used when Run Live Class starts so prior-session face icons do not
        linger next to roster names in Mark Attendance / overlay lists.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            self.conn.execute(
                "UPDATE students SET character_key = NULL WHERE class_id = ?",
                (int(class_id),),
            )
            self.conn.execute(
                # MCK-52 P0.5: only today's check-ins reset; earlier days
                # are the class mood history and stay.
                "DELETE FROM student_moods WHERE class_id = ? AND meeting_date = ?",
                (int(class_id), ontario_today().isoformat()),
            )
            self.conn.commit()

    def find_student_by_codename(
        self, class_id: int, name: str
    ) -> dict[str, Any] | None:
        """Return the roster row whose Codename matches ``name`` (case-insensitive).

        Args:
            class_id: Classes primary key.
            name: Student-entered roster name.
        """
        needle = (name or "").strip().lower()
        if not needle:
            return None
        with self._lock:
            row = self.conn.execute(
                """
                SELECT * FROM students
                WHERE class_id = ? AND lower(trim(codename)) = ?
                """,
                (int(class_id), needle),
            ).fetchone()
        return dict(row) if row else None

    def mark_student_present_on_open_session(
        self, class_id: int, student_id: int
    ) -> bool:
        """Best-effort: set present on the open game's meeting column.

        During Mark Attendance / setup, marks ordinary present (``P``).
        After scoring has started (``live``), delegates to
        :meth:`admit_late_joiner` so the student gets Late (``L``) plus a
        balanced team (fewest players, then lowest score) or the Class list.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.

        Returns:
            True when a present/late flag was written; False when skipped.
        """
        with self._lock:
            game = self.conn.execute(
                """
                SELECT id, session_id, status FROM games
                WHERE class_id = ? AND status != 'ended'
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
            if game is None:
                return False
            status = str(game["status"] or "")
            if status == "live":
                try:
                    self.admit_late_joiner(int(class_id), int(student_id))
                    return True
                except (ValueError, KeyError):
                    return False
            if status not in {"attendance", "teams", "names", "rounds"}:
                return False
            session_id = int(game["session_id"])
            self._ensure_session_scores(session_id, int(class_id))
            late = self._named_teams_exist_locked(int(game["id"]))
            self.conn.execute(
                """
                UPDATE session_scores
                SET present = 1, late = ?
                WHERE session_id = ? AND student_id = ?
                """,
                (1 if late else 0, session_id, int(student_id)),
            )
            if late:
                self._assign_joiner_if_teams_locked(
                    int(game["id"]), session_id, int(student_id)
                )
                self._snapshot_team_lock_unlocked(int(class_id))
            self.conn.commit()
        return True

    def _named_teams_exist_locked(self, game_id: int) -> bool:
        """True when this game already has named (non-Class) teams."""
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS n FROM game_teams
            WHERE game_id = ? AND name != 'Class'
            """,
            (int(game_id),),
        ).fetchone()
        return bool(row and int(row["n"] or 0) > 0)

    def _team_lock_key(self, class_id: int) -> str:
        """App-state key for one class's locked live-class teams.

        Args:
            class_id: Classes primary key.
        """
        return f"{TEAM_LOCK_KEY_PREFIX}{int(class_id)}"

    def _read_team_lock_unlocked(self, class_id: int) -> dict[str, Any] | None:
        """Return the saved team assignment. Caller holds the lock.

        Args:
            class_id: Classes primary key.

        Returns:
            ``{"teams": [{name, color, sort_order, student_ids}]}`` or None.
        """
        row = self.conn.execute(
            "SELECT value FROM app_state WHERE key = ?",
            (self._team_lock_key(class_id),),
        ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(str(row["value"] or ""))
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, dict):
            return None
        teams = parsed.get("teams")
        if not isinstance(teams, list) or not teams:
            return None
        return parsed

    def _snapshot_team_lock_unlocked(self, class_id: int) -> None:
        """Persist named-team membership for this class. Caller holds the lock.

        Empty setups are left alone so a later restore can still see the
        previous Meet. The caller commits.

        Args:
            class_id: Classes primary key.
        """
        try:
            game = self._game_row(int(class_id))
        except KeyError:
            return
        game_id = int(game["id"])
        team_rows = self.conn.execute(
            """
            SELECT id, name, color, sort_order FROM game_teams
            WHERE game_id = ? AND name != 'Class'
            ORDER BY sort_order, id
            """,
            (game_id,),
        ).fetchall()
        if not team_rows:
            return
        teams: list[dict[str, Any]] = []
        for team in team_rows:
            members = self.conn.execute(
                """
                SELECT student_id FROM game_memberships
                WHERE game_id = ? AND team_id = ?
                ORDER BY student_id
                """,
                (game_id, int(team["id"])),
            ).fetchall()
            teams.append(
                {
                    "name": str(team["name"] or ""),
                    "color": str(team["color"] or ""),
                    "sort_order": int(team["sort_order"] or 0),
                    "student_ids": [int(row["student_id"]) for row in members],
                }
            )
        self.conn.execute(
            """
            INSERT INTO app_state (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (self._team_lock_key(class_id), json.dumps({"teams": teams})),
        )

    def _clear_team_lock_unlocked(self, class_id: int) -> None:
        """Delete the saved team assignment. Caller holds the lock and commits.

        Args:
            class_id: Classes primary key.
        """
        self.conn.execute(
            "DELETE FROM app_state WHERE key = ?",
            (self._team_lock_key(class_id),),
        )

    def clear_team_lock(self, class_id: int) -> None:
        """Drop the saved live-class team assignment for one class.

        End Live Class and Quit call this so the next Meet can assign fresh
        teams. A crash that never reaches those paths keeps the lock.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            self._clear_team_lock_unlocked(int(class_id))
            self.conn.commit()

    def team_lock(self, class_id: int) -> dict[str, Any] | None:
        """Return the saved named-team assignment, if one exists.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            return self._read_team_lock_unlocked(int(class_id))

    def _apply_team_lock_unlocked(
        self, class_id: int, game: sqlite3.Row, spec: dict[str, Any]
    ) -> bool:
        """Replace empty team rows with the saved assignment. Caller holds the lock.

        Returns:
            True when at least one roster student was placed on a named team.

        Args:
            class_id: Classes primary key.
            game: Open games row.
            spec: Payload from ``_read_team_lock_unlocked``.
        """
        from board_assignment_restore import apply_team_lock_with_board_assignments

        game_id = int(game["id"])
        session_id = int(game["session_id"])
        wrote = apply_team_lock_with_board_assignments(
            self,
            int(class_id),
            game_id,
            session_id,
            spec,
            student_is_test_locked=self._student_is_test_locked,
        )
        if not wrote:
            return False
        if str(game["status"] or "") in {"attendance", "teams"}:
            self.conn.execute(
                "UPDATE games SET status = 'names' WHERE id = ?",
                (game_id,),
            )
        return True

    def restore_team_lock(
        self, class_id: int, *, create: bool = False
    ) -> dict[str, Any] | None:
        """Put the saved teams back when the open game has none.

        Existing named teams are left alone so a rename or late joiner is
        not replaced. ``create`` rebuilds an open game after a crash remint.
        Polls pass ``create=False`` and never start a new game by themselves.

        Args:
            class_id: Classes primary key.
            create: When True and no open game exists, start one and apply
                the lock onto it.

        Returns:
            Game state when a lock was applied, or ``None`` when there is
            nothing to restore.
        """
        with self._lock:
            spec = self._read_team_lock_unlocked(int(class_id))
            if spec is None:
                return None
            try:
                game = self._game_row(int(class_id))
            except KeyError:
                if not create:
                    return None
                self.begin_game(int(class_id))
                game = self._game_row(int(class_id))
            if self._named_teams_exist_locked(int(game["id"])):
                return None
            applied = self._apply_team_lock_unlocked(int(class_id), game, spec)
            if not applied:
                self.conn.rollback()
                return None
            self.conn.commit()
            self._forget_team_index(class_id=int(class_id))
        return self._return_game_state(int(class_id))

    def _late_join_teams_unlocked(
        self, game_id: int, *, named_only: bool
    ) -> list[dict[str, Any]]:
        """Team rows used to place a joiner. Caller holds the lock.

        ``sort_order`` is selected so the first team (order ``0``) is not
        treated as missing.

        Args:
            game_id: Open game id.
            named_only: When True, omit the individual-tracking Class team.
        """
        named_clause = "AND t.name != 'Class'" if named_only else ""
        return [
            dict(row)
            for row in self.conn.execute(
                f"""
                SELECT t.id, t.name, t.sort_order,
                       (SELECT COUNT(*) FROM game_memberships m
                        WHERE m.team_id = t.id) AS size,
                       COALESCE((
                           SELECT SUM(s.points)
                           FROM game_memberships m
                           JOIN session_scores s
                             ON s.student_id = m.student_id
                           WHERE m.team_id = t.id
                       ), 0) AS course_total
                FROM game_teams t
                WHERE t.game_id = ? {named_clause}
                ORDER BY t.sort_order, t.id
                """,
                (int(game_id),),
            )
        ]

    @staticmethod
    def _team_sort_order_value(team: dict[str, Any]) -> int:
        """Sort order on a late-join team row. ``None`` is 0; ``0`` stays 0.

        Args:
            team: Row from ``_late_join_teams_unlocked``.
        """
        raw = team.get("sort_order")
        if raw is None:
            return 0
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 0

    def _pinned_team_id_unlocked(
        self, class_id: int, student_id: int, teams: list[dict[str, Any]]
    ) -> int | None:
        """Team id whose sort order matches this student's saved board pin.

        Args:
            class_id: Classes primary key. ``0`` means no class was resolved.
            student_id: Roster id.
            teams: Candidate rows including ``sort_order``.
        """
        from board_pins import active_live_run_key, assignment_sort_orders

        if not class_id:
            return None
        run_key = active_live_run_key(self.conn, int(class_id))
        if not run_key:
            return None
        pinned = assignment_sort_orders(
            self.conn, class_id=int(class_id), run_key=run_key
        ).get(int(student_id))
        if pinned is None:
            return None
        for team in teams:
            if str(team.get("name") or "") == "Class":
                continue
            if self._team_sort_order_value(team) == int(pinned):
                return int(team["id"])
        return None

    def _record_joiner_board_pin_unlocked(
        self,
        class_id: int,
        student_id: int,
        teams: list[dict[str, Any]],
        team_id: int,
    ) -> None:
        """Write ``team:<sort_order>`` for a joiner. Caller holds the lock.

        Skips Test Student and the Class list. Sort order ``0`` is stored
        as ``team:0``. The caller commits.

        Args:
            class_id: Classes primary key.
            student_id: Roster id.
            teams: Rows from ``_late_join_teams_unlocked``.
            team_id: Team the joiner was placed on.
        """
        from board_pins import active_live_run_key, record_board_assignment

        if not class_id or self._student_is_test_locked(int(student_id)):
            return
        chosen = next(
            (team for team in teams if int(team["id"]) == int(team_id)),
            None,
        )
        if chosen is None or str(chosen.get("name") or "") == "Class":
            return
        run_key = active_live_run_key(self.conn, int(class_id))
        if not run_key:
            return
        record_board_assignment(
            self.conn,
            class_id=int(class_id),
            run_key=run_key,
            student_id=int(student_id),
            team_sort_order=self._team_sort_order_value(chosen),
        )

    def _assign_joiner_if_teams_locked(
        self, game_id: int, session_id: int, student_id: int
    ) -> None:
        """Put a mid-class joiner on the smallest / weakest-career team.

        When this live run already has a board pin, that sort order wins.
        Otherwise the joiner is pinned to the team they were just placed on.
        """
        if self._student_is_test_locked(int(student_id)):
            return
        already = self.conn.execute(
            """
            SELECT student_id FROM game_memberships
            WHERE game_id = ? AND student_id = ?
            """,
            (int(game_id), int(student_id)),
        ).fetchone()
        if already is not None:
            return
        teams = self._late_join_teams_unlocked(int(game_id), named_only=True)
        if not teams:
            return
        class_row = self.conn.execute(
            "SELECT class_id FROM games WHERE id = ?", (int(game_id),)
        ).fetchone()
        class_id = int(class_row["class_id"]) if class_row else 0
        pinned_team = self._pinned_team_id_unlocked(class_id, int(student_id), teams)
        team_id = pinned_team if pinned_team is not None else pick_late_team(teams)
        self.conn.execute(
            """
            INSERT INTO game_memberships (game_id, team_id, student_id)
            VALUES (?, ?, ?)
            """,
            (int(game_id), int(team_id), int(student_id)),
        )
        self._record_joiner_board_pin_unlocked(
            class_id, int(student_id), teams, int(team_id)
        )
        self._forget_team_index(game_id=int(game_id))

    def _forget_team_index(
        self, *, class_id: int | None = None, game_id: int | None = None
    ) -> None:
        """Drop the half-second membership cache after a team edit.

        Polls share one cached index. A late joiner inserted in that window
        must be visible to the next ``student_team_id_for_class`` read, or
        Group Voting treats them as teamless.

        Args:
            class_id: Classes primary key when the caller has it.
            game_id: Game id used to resolve the class when ``class_id`` is omitted.
        """
        resolved = class_id
        if resolved is None and game_id is not None:
            row = self.conn.execute(
                "SELECT class_id FROM games WHERE id = ?",
                (int(game_id),),
            ).fetchone()
            if row is None:
                return
            resolved = int(row["class_id"])
        if resolved is None:
            self._team_index_cache.clear()
            return
        self._team_index_cache.pop(int(resolved), None)

    def admit_late_joiner(
        self,
        class_id: int,
        student_id: int,
        *,
        rng: Any | None = None,
    ) -> dict[str, Any]:
        """Admit a rostered student who joins after live scoring started.

        Marks attendance Late (``present=1``, ``late=1``), assigns them to a
        balanced existing team (fewest players, then lowest summed course score),
        and pins that team sort order on the live whiteboard run. An existing
        pin for this run wins over the balance pick. Race-safe under the DB
        lock (idempotent if already a member).

        Args:
            class_id: Classes primary key.
            student_id: Students primary key on this roster.
            rng: Optional ``random.Random`` for deterministic tests.

        Returns:
            Updated game state.

        Raises:
            ValueError: When there is no live game or no teams to join.
            KeyError: When the student is not on the class roster.
        """
        import random as random_mod

        picker = rng if rng is not None else random_mod
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] != "live":
                raise ValueError("Late join requires a live scoring session")
            student = self.conn.execute(
                "SELECT id FROM students WHERE id = ? AND class_id = ?",
                (int(student_id), int(class_id)),
            ).fetchone()
            if student is None:
                raise KeyError(f"student {student_id}")
            if self._student_is_test_locked(int(student_id)):
                return self._return_game_state(class_id, game_id=int(game["id"]))
            game_id = int(game["id"])
            session_id = int(game["session_id"])
            already = self.conn.execute(
                """
                SELECT student_id FROM game_memberships
                WHERE game_id = ? AND student_id = ?
                """,
                (game_id, int(student_id)),
            ).fetchone()
            self._ensure_session_scores(session_id, int(class_id))
            score = self.conn.execute(
                """
                SELECT present, late FROM session_scores
                WHERE session_id = ? AND student_id = ?
                """,
                (session_id, int(student_id)),
            ).fetchone()
            if already is not None:
                # Already on a team (on-time or previously admitted) — no-op.
                return self._return_game_state(class_id, game_id=game_id)

            teams = self._late_join_teams_unlocked(game_id, named_only=False)
            if not teams:
                raise ValueError("No teams available for late join")
            pinned_team = self._pinned_team_id_unlocked(
                int(class_id), int(student_id), teams
            )
            if pinned_team is not None:
                team_id = pinned_team
            elif len(teams) == 1 and str(teams[0].get("name") or "") == "Class":
                team_id = int(teams[0]["id"])
            else:
                team_id = pick_late_team(teams)

            if score is None:
                self.conn.execute(
                    """
                    INSERT INTO session_scores (
                        session_id, student_id, present, late,
                        points, points_r1, points_r2, points_r3
                    )
                    VALUES (?, ?, 1, 1, 0, 0, 0, 0)
                    """,
                    (session_id, int(student_id)),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE session_scores
                    SET present = 1, late = 1,
                        points = 0, points_r1 = 0, points_r2 = 0, points_r3 = 0
                    WHERE session_id = ? AND student_id = ?
                    """,
                    (session_id, int(student_id)),
                )
            self.conn.execute(
                """
                INSERT INTO game_memberships (game_id, team_id, student_id)
                VALUES (?, ?, ?)
                """,
                (game_id, team_id, int(student_id)),
            )
            self._record_joiner_board_pin_unlocked(
                int(class_id), int(student_id), teams, int(team_id)
            )
            self._snapshot_team_lock_unlocked(int(class_id))
            self.conn.commit()
            self._forget_team_index(class_id=int(class_id))
        return self._return_game_state(class_id)

    def get_mood(
        self,
        class_id: int,
        student_id: int,
        meeting_date: str | None = None,
    ) -> str | None:
        """Return the stored mood for a student on one meeting date.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            meeting_date: YYYY-MM-DD; defaults to Ontario today.
        """
        day = meeting_date or ontario_today().isoformat()
        with self._lock:
            row = self.conn.execute(
                """
                SELECT mood FROM student_moods
                WHERE class_id = ? AND student_id = ? AND meeting_date = ?
                """,
                (int(class_id), int(student_id), day),
            ).fetchone()
        if row is None:
            return None
        return str(row["mood"])

    def set_mood(
        self,
        class_id: int,
        student_id: int,
        mood: str,
        meeting_date: str | None = None,
    ) -> dict[str, Any]:
        """Upsert today's (or a given day's) mood check-in.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            mood: One of ``STUDENT_MOODS``.
            meeting_date: YYYY-MM-DD; defaults to Ontario today.
        """
        key = (mood or "").strip()
        if key not in STUDENT_MOODS:
            raise ValueError("Choose how you are feeling.")
        self.get_student(class_id, student_id)
        day = meeting_date or ontario_today().isoformat()
        session_id = self._session_id_for_date(class_id, day)
        now = self._now()
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO student_moods (
                    class_id, student_id, session_id, meeting_date, mood, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(class_id, student_id, meeting_date) DO UPDATE SET
                    mood = excluded.mood,
                    session_id = excluded.session_id,
                    updated_at = excluded.updated_at
                """,
                (int(class_id), int(student_id), session_id, day, key, now),
            )
            self.conn.commit()
        return self.get_student(class_id, student_id)

    def mood_cells(self, class_id: int) -> dict[str, Any]:
        """Mood grid cells keyed like attendance (``student_id:YYYY-MM-DD``).

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT student_id, meeting_date, mood
                FROM student_moods
                WHERE class_id = ?
                """,
                (int(class_id),),
            ).fetchall()
        cells: dict[str, str] = {}
        totals: dict[str, int] = {}
        day_totals: dict[str, int] = {}
        for row in rows:
            sid = int(row["student_id"])
            iso = str(row["meeting_date"])
            mood = str(row["mood"])
            cells[f"{sid}:{iso}"] = mood
            totals[str(sid)] = totals.get(str(sid), 0) + 1
            day_totals[iso] = day_totals.get(iso, 0) + 1
        return {"cells": cells, "totals": totals, "day_totals": day_totals}

    def today_moods(self, class_id: int) -> dict[int, str]:
        """Map student id → mood for Ontario today.

        Args:
            class_id: Classes primary key.
        """
        day = ontario_today().isoformat()
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT student_id, mood FROM student_moods
                WHERE class_id = ? AND meeting_date = ?
                """,
                (int(class_id), day),
            ).fetchall()
        return {int(row["student_id"]): str(row["mood"]) for row in rows}

    def character_keys(self, class_id: int) -> dict[int, str]:
        """Map student id → join-screen character key.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT id, character_key FROM students
                WHERE class_id = ?
                  AND character_key IS NOT NULL
                  AND TRIM(character_key) != ''
                """,
                (int(class_id),),
            ).fetchall()
        return {int(row["id"]): str(row["character_key"]) for row in rows}

    def attach_today_moods(self, class_id: int, students: list[dict[str, Any]]) -> None:
        """Set ``mood`` on each roster dict from today's check-ins.

        Args:
            class_id: Classes primary key.
            students: Mutable roster rows.
        """
        moods = self.today_moods(class_id)
        for student in students:
            student["mood"] = moods.get(int(student["id"]))

    def get_show_rank(self, class_id: int) -> bool:
        """Whether students may see class rank (default false).

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (f"{SHOW_RANK_KEY_PREFIX}{int(class_id)}",),
            ).fetchone()
        if row is None:
            return False
        return str(row["value"] or "").strip().lower() in {"1", "true", "yes", "on"}

    def set_show_rank(self, class_id: int, enabled: bool) -> dict[str, Any]:
        """Persist the student rank-visibility flag for a class.

        Args:
            class_id: Classes primary key.
            enabled: True to show rank on the student board.
        """
        self.get_class(class_id)
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO app_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (f"{SHOW_RANK_KEY_PREFIX}{int(class_id)}", "1" if enabled else "0"),
            )
            self.conn.commit()
        return {"class_id": int(class_id), "show_rank": bool(enabled)}

    def _session_id_for_date(self, class_id: int, meeting_date: str) -> int | None:
        """Return a non-template session id on ``meeting_date``, if any.

        Args:
            class_id: Classes primary key.
            meeting_date: YYYY-MM-DD.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT id FROM sessions
                WHERE class_id = ?
                  AND substr(starts_at, 1, 10) = ?
                  AND status != 'template'
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(class_id), meeting_date),
            ).fetchone()
        return int(row["id"]) if row else None

    def _student_scoreboard(
        self,
        class_id: int,
        open_game: Any,
        include_ended: bool,
    ) -> dict[str, Any]:
        """Public scoreboard, falling back to an ended game after End Live.

        Args:
            class_id: Classes primary key.
            open_game: Latest game row, possibly ended.
            include_ended: When True, rebuild from that ended game.
        """
        board = self.scoreboard(class_id)
        if board.get("teams"):
            return board
        if not include_ended or open_game is None:
            return board
        try:
            return self._scoreboard_payload(
                self.game_state(class_id, game_id=int(open_game["id"])),
                live=False,
            )
        except Exception:  # noqa: BLE001 — idle board is fine
            return board

    def _public_my_team(
        self, state: dict[str, Any], student_id: int
    ) -> dict[str, Any] | None:
        """Return this student's named team as names and avatars only.

        Individual Class tracking (one team named Class) stays hidden. Member
        rows omit scores and moods.

        Args:
            state: ``game_state`` payload with ``teams`` and members.
            student_id: Roster student id.

        Returns:
            ``{name, members:[{id, codename, character}]}`` or ``None``.
        """
        named = [
            team
            for team in (state.get("teams") or [])
            if str(team.get("name") or "").strip()
            and str(team.get("name") or "").strip() != "Class"
        ]
        if not named:
            return None
        sid = int(student_id)
        for team in named:
            members = list(team.get("members") or [])
            if not any(int(row.get("id") or 0) == sid for row in members):
                continue
            people: list[dict[str, Any]] = []
            for row in members:
                label = str(row.get("codename") or row.get("first_name") or "").strip()
                if not label:
                    continue
                people.append(
                    {
                        "id": int(row.get("id") or 0),
                        "codename": label,
                        "character": row.get("character_key") or row.get("character"),
                    }
                )
            people.sort(key=lambda row: str(row["codename"]).lower())
            if not people:
                return None
            return {
                "name": str(team.get("name") or "Team").strip() or "Team",
                "members": people,
            }
        return None

    def student_live_payload(
        self,
        class_id: int,
        student_id: int,
        *,
        include_ended: bool = False,
    ) -> dict[str, Any]:
        """Build the student home/API payload for one rostered student.

        Rank is computed among present students by ``session_points`` and
        omitted from ``me`` when ``show_rank`` is false.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            include_ended: When True and no open game remains, read the
                latest ended game so End Live can keep points and teams.
        """
        student = self.get_student(class_id, student_id)
        show_rank = self.get_show_rank(class_id)
        status = "waiting"
        scoring = False
        points = 0.0
        team_name = None
        team_points = 0.0
        my_team = None
        rank = None
        rank_of = None
        with self._lock:
            open_game = self.conn.execute(
                """
                SELECT id, status FROM games
                WHERE class_id = ? AND status != 'ended'
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
            if open_game is None and include_ended:
                open_game = self.conn.execute(
                    """
                    SELECT id, status FROM games
                    WHERE class_id = ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (int(class_id),),
                ).fetchone()
        round_label = ""
        round_kind = ""
        if open_game is not None:
            game_status = str(open_game["status"] or "")
            if game_status == "live":
                status = "scoring"
                scoring = True
            elif game_status == "ended":
                # Celebration keeps the SID; do not mark the portal ended.
                status = "waiting"
                scoring = False
            else:
                status = "setup"
            state = self.game_state(class_id, game_id=int(open_game["id"]))
            sid = int(student_id)
            for row in state.get("students") or []:
                if int(row["id"]) != sid:
                    continue
                points = as_points(row.get("session_points"))
                break
            my_team = self._public_my_team(state, sid)
            for team in state.get("teams") or []:
                members = team.get("members") or []
                if any(int(m["id"]) == sid for m in members):
                    team_name = team.get("name")
                    team_points = as_points(team.get("score"))
                    break
            present = [
                row
                for row in (state.get("students") or [])
                if row.get("present")
            ]
            present.sort(
                key=lambda row: (
                    -float(row.get("session_points") or 0),
                    int(row["id"]),
                )
            )
            rank_of = len(present)
            for index, row in enumerate(present, start=1):
                if int(row["id"]) == sid:
                    rank = index
                    break
            if scoring:
                game_fields = state.get("game") or {}
                round_n = int(game_fields.get("round") or 0)
                title = str(game_fields.get("round_title") or "").strip()
                round_kind = str(game_fields.get("round_kind") or "").strip().lower()
                if round_n >= 1 and title:
                    round_label = f"Round {round_n} · {title}"
        me: dict[str, Any] = {
            "id": int(student["id"]),
            "codename": str(student.get("codename") or student.get("first_name") or ""),
            "character": student.get("character_key"),
            "mood": student.get("mood"),
            "points": points,
            "team_name": team_name,
            "team_points": team_points,
        }
        if show_rank:
            me["rank"] = rank
            me["rank_of"] = rank_of
        return {
            "ok": True,
            "status": status,
            "scoring": scoring,
            "show_rank": show_rank,
            "class_id": int(class_id),
            "round_label": round_label,
            "round_kind": round_kind,
            "me": me,
            "my_team": my_team,
            "scoreboard": self._student_scoreboard(class_id, open_game, include_ended),
        }

    def get_class_by_live_code(self, live_access_code: str) -> dict[str, Any] | None:
        """Return the class that owns this unique student join code.

        Args:
            live_access_code: Normalized 8-character code.

        Returns:
            Class dict, or ``None`` when no class has that code.
        """
        code = (live_access_code or "").strip().upper()
        if not code:
            return None
        with self._lock:
            row = self.conn.execute(
                """
                SELECT * FROM classes
                WHERE live_access_code = ?
                LIMIT 1
                """,
                (code,),
            ).fetchone()
        if row is None:
            return None
        payload = dict(row)
        payload["student_count"] = self._student_count(int(payload["id"]))
        return payload

    def set_class_live_access_code(self, class_id: int, code: str) -> dict[str, Any]:
        """Persist a unique student join code on one class.

        Args:
            class_id: Classes primary key.
            code: Uppercase 8-character live-access code.

        Returns:
            Updated class dict.

        Raises:
            KeyError: If the class does not exist.
        """
        self.get_class(class_id)
        with self._lock:
            self.conn.execute(
                "UPDATE classes SET live_access_code = ? WHERE id = ?",
                ((code or "").strip().upper(), int(class_id)),
            )
            self.conn.commit()
        return self.get_class(class_id)

    def live_game_for_class(self, class_id: int) -> dict[str, Any] | None:
        """Return the open live game for one class, if any.

        Args:
            class_id: Classes primary key.

        Returns:
            Game row joined with class schedule, or ``None``.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT g.id AS game_id, g.class_id, g.status, g.session_id,
                       cl.days, cl.time, cl.course_code, cl.offering_id
                FROM games g
                JOIN classes cl ON cl.id = g.class_id
                WHERE g.class_id = ? AND g.status = 'live'
                ORDER BY g.id DESC
                LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
        return dict(row) if row else None

    def _student_count(self, class_id: int) -> int:
        """Count roster rows for a class.

        Live polls share this connection across threads. The COUNT must
        hold ``self._lock`` for execute and fetch: an unlocked cursor is
        clobbered by the next query and ``fetchone()`` returns ``None``,
        which 500s ``GET /api/student/state`` while staff ``/state`` only
        drops a slice.

        Args:
            class_id: Classes primary key.

        Returns:
            Roster size. ``0`` when the cursor was lost anyway.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT COUNT(*) AS n FROM students
                WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0
                """,
                (int(class_id),),
            ).fetchone()
        if row is None:
            return 0
        return int(row["n"])

    def team_membership_index(self, class_id: int) -> dict[str, Any]:
        """Named-team membership for the open game, without a full ``game_state``.

        Live polls used to call ``game_state`` (roster, scores, career totals,
        moods) just to learn who shares a team. Artifact Group Q and teacher
        state do that on every read, so a class opening one Artifact rebuilt
        the game hundreds of times and pegged the single Fly worker.

        The result is cached for half a second so one poll wave shares a read.
        Membership edits show up on the next poll.

        Args:
            class_id: Classes primary key.

        Returns:
            ``has_named`` plus ``by_student`` (roster id → team id) and
            ``by_team`` (team id → roster ids). The Class bucket is omitted.
            Empty when no open game or no named team exists.
        """
        key = int(class_id)
        now = time.monotonic()
        built = self._load_team_membership_index(key)
        # Do not cache an empty index. Setup reads teacher state before
        # assign_teams; a cached miss would hide the new teams for 0.5s and
        # Group Q would think the student has no team.
        if built.get("has_named"):
            self._team_index_cache[key] = (now, built)
        else:
            self._team_index_cache.pop(key, None)
        return built

    def class_has_named_teams(self, class_id: int) -> bool:
        """True when the open game has a team other than Class.

        Args:
            class_id: Classes primary key.
        """
        try:
            return bool(self.team_membership_index(int(class_id)).get("has_named"))
        except (TypeError, ValueError, sqlite3.Error):
            return False

    def clear_named_teams(
        self, class_id: int, *, skip_team_ids: frozenset[int] | None = None
    ) -> None:
        """Remove named teams and their memberships from the open game.

        Non-Class teams are deleted unless their id is in ``skip_team_ids``.
        Buckets and memberships for removed teams are cleared. The Class team
        is never removed.

        Args:
            class_id: Classes primary key.
            skip_team_ids: Team primary keys to leave unchanged.

        Raises:
            KeyError: No open game for this class.
            ValueError: A skipped team id was not found among named teams.
        """
        skip = frozenset(int(value) for value in (skip_team_ids or ()))
        with self._lock:
            game = self._game_row(int(class_id))
            game_id = int(game["id"])
            rows = self.conn.execute(
                """
                SELECT id, name FROM game_teams
                WHERE game_id = ? AND name != 'Class'
                """,
                (game_id,),
            ).fetchall()
            existing = {int(row["id"]) for row in rows}
            missing = skip - existing
            if missing:
                raise ValueError(
                    "Cannot clear teams: protected team ids are missing."
                )
            remove_ids = [int(row["id"]) for row in rows if int(row["id"]) not in skip]
            if not remove_ids:
                self.conn.commit()
                return
            placeholders = ",".join("?" * len(remove_ids))
            self.conn.execute(
                f"""
                DELETE FROM game_memberships
                WHERE game_id = ? AND team_id IN ({placeholders})
                """,
                (game_id, *remove_ids),
            )
            self.conn.execute(
                f"""
                DELETE FROM team_buckets
                WHERE game_id = ? AND team_id IN ({placeholders})
                """,
                (game_id, *remove_ids),
            )
            self.conn.execute(
                f"DELETE FROM game_teams WHERE game_id = ? AND id IN ({placeholders})",
                (game_id, *remove_ids),
            )
            self._forget_team_index(class_id=int(class_id))
            self.conn.commit()

    def _load_team_membership_index(self, class_id: int) -> dict[str, Any]:
        """Read team rows and memberships under one lock.

        Args:
            class_id: Classes primary key.

        Returns:
            The index dict described by ``team_membership_index``.
        """
        empty: dict[str, Any] = {
            "has_named": False,
            "by_student": {},
            "by_team": {},
        }
        with self._lock:
            game = self.conn.execute(
                """
                SELECT id FROM games
                WHERE class_id = ? AND status != 'ended'
                """,
                (int(class_id),),
            ).fetchone()
            if game is None:
                return empty
            game_id = int(game["id"])
            teams = self.conn.execute(
                """
                SELECT id, name FROM game_teams
                WHERE game_id = ?
                """,
                (game_id,),
            ).fetchall()
            named = [
                int(row["id"])
                for row in teams
                if str(row["name"] or "") != "Class"
            ]
            if not named:
                return empty
            members = self.conn.execute(
                """
                SELECT student_id, team_id FROM game_memberships
                WHERE game_id = ?
                """,
                (game_id,),
            ).fetchall()
        named_set = set(named)
        by_student: dict[int, int] = {}
        by_team: dict[int, list[int]] = {tid: [] for tid in named}
        for row in members:
            try:
                sid = int(row["student_id"])
                tid = int(row["team_id"])
            except (TypeError, ValueError):
                continue
            if tid not in named_set:
                continue
            by_student[sid] = tid
            by_team[tid].append(sid)
        for tid in by_team:
            by_team[tid].sort()
        return {"has_named": True, "by_student": by_student, "by_team": by_team}

    def open_game_round_fields(self, class_id: int) -> dict[str, Any] | None:
        """Timer fields for the open game without building ``game_state``.

        Student polls attach a SessionTimer snapshot on every tick. That used
        to load the full roster just to read the clock.

        Args:
            class_id: Classes primary key.

        Returns:
            ``_round_fields`` dict, or ``None`` when no open game exists.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT status, overlay_phase, current_round, rounds_json,
                       round_started_at, round_duration_sec
                FROM games
                WHERE class_id = ? AND status != 'ended'
                """,
                (int(class_id),),
            ).fetchone()
        if row is None:
            return None
        return self._round_fields(dict(row))

    def career_totals(
        self, class_id: int, *, include_test_students: bool = False
    ) -> dict[int, float]:
        """Sum credited individual scores per student (all columns).

        Dashboard TOTAL is the sum of each session's credited score, which
        comes from individual events plus any team-rule credits. Pure
        team-only awards never enter this total. Frozen SUBTOTAL columns
        are snapshots and are not added again here.

        Args:
            class_id: Classes primary key.
            include_test_students: When True, include rows flagged
                ``is_test_student``. The default matches today's class stats.

        Returns:
            Map of student_id → summed points.
        """
        hidden = "" if include_test_students else " AND COALESCE(s.is_test_student, 0) = 0"
        with self._lock:
            rows = self.conn.execute(
                f"""
                SELECT s.id AS student_id, COALESCE(SUM(ss.points), 0) AS total
                FROM students s
                LEFT JOIN session_scores ss ON ss.student_id = s.id
                WHERE s.class_id = ?{hidden}
                GROUP BY s.id
                """,
                (class_id,),
            ).fetchall()
        return {int(row["student_id"]): as_points(row["total"]) for row in rows}

    def _student_is_test_locked(self, student_id: int) -> bool:
        """True when the student is the class Test Student (MCK-229)."""
        row = self.conn.execute(
            "SELECT COALESCE(is_test_student, 0) FROM students WHERE id = ?",
            (int(student_id),),
        ).fetchone()
        return bool(row and int(row[0]))

    def dashboard(
        self,
        class_id: int,
        sort: str = "last",
        *,
        include_test_students: bool = False,
    ) -> dict[str, Any]:
        """Spreadsheet payload: students, mixed columns, cells, totals.

        ``columns`` interleaves live-class sessions with frozen SUBTOTAL
        snapshots. ``live_subtotals`` sums only sessions after the latest
        freeze. ``totals`` still sums every live-class column.

        Args:
            class_id: Classes primary key.
            sort: ``first`` / ``last`` (Canvas names) or ``az`` / ``za`` (Codename).
            include_test_students: When True, keep rows flagged
                ``is_test_student``. Default False keeps class stats on
                real students only.
        """
        cls = self.get_class(class_id)
        self.set_current_class(class_id)
        with self._lock:
            students = []
            for row in self.conn.execute(
                "SELECT * FROM students WHERE class_id = ?", (class_id,)
            ):
                if (
                    not include_test_students
                    and "is_test_student" in row.keys()
                    and int(row["is_test_student"] or 0)
                ):
                    continue
                students.append(dict(row))
            sessions = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT * FROM sessions
                    WHERE class_id = ?
                    ORDER BY starts_at ASC, id ASC
                    """,
                    (class_id,),
                )
            ]
            score_rows = self.conn.execute(
                """
                SELECT ss.session_id, ss.student_id, ss.present, ss.points,
                       ss.points_r1, ss.points_r2, ss.points_r3
                FROM session_scores ss
                JOIN sessions se ON se.id = ss.session_id
                WHERE se.class_id = ?
                """,
                (class_id,),
            ).fetchall()
            subtotals = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT * FROM subtotals
                    WHERE class_id = ?
                    ORDER BY created_at ASC, id ASC
                    """,
                    (class_id,),
                )
            ]
            sub_score_rows = self.conn.execute(
                """
                SELECT ss.subtotal_id, ss.student_id, ss.points
                FROM subtotal_scores ss
                JOIN subtotals st ON st.id = ss.subtotal_id
                WHERE st.class_id = ?
                """,
                (class_id,),
            ).fetchall()
            open_game = self.conn.execute(
                """
                SELECT id, session_id, status FROM games
                WHERE class_id = ? AND status != 'ended'
                """,
                (class_id,),
            ).fetchone()
        cells: dict[str, dict[str, Any]] = {}
        totals: dict[int, float] = {int(s["id"]): 0.0 for s in students}
        per_session: dict[int, dict[int, float]] = {}
        for row in score_rows:
            sid = int(row["student_id"])
            sess_id = int(row["session_id"])
            pts = as_points(row["points"])
            totals[sid] = as_points(totals.get(sid, 0) + pts)
            per_session.setdefault(sess_id, {})[sid] = pts
            key = f"{sess_id}:{sid}"
            cells[key] = {
                "present": bool(row["present"]),
                "points": pts,
                "points_r1": as_points(row["points_r1"]),
                "points_r2": as_points(row["points_r2"]),
                "points_r3": as_points(row["points_r3"]),
            }
        for row in sub_score_rows:
            cells[f"sub:{row['subtotal_id']}:{row['student_id']}"] = {
                "present": False,
                "points": as_points(row["points"]),
            }
        live_ids = self._live_session_ids(sessions, subtotals)
        live_subtotals: dict[int, float] = {int(s["id"]): 0.0 for s in students}
        for sess_id in live_ids:
            for sid, pts in per_session.get(sess_id, {}).items():
                live_subtotals[sid] = as_points(live_subtotals.get(sid, 0) + pts)
        sort_key = (sort or "last").strip().lower()
        if sort_key in {"az", "codename"}:
            students.sort(
                key=lambda s: (
                    str(s.get("codename") or s.get("first_name") or "").lower(),
                    int(s["id"]),
                )
            )
            sort_out = "az"
        elif sort_key in {"za", "codename_desc"}:
            students.sort(
                key=lambda s: (
                    str(s.get("codename") or s.get("first_name") or "").lower(),
                    int(s["id"]),
                ),
                reverse=True,
            )
            sort_out = "za"
        elif sort_key == "first":
            students.sort(
                key=lambda s: (
                    str(s.get("codename") or s["first_name"]).lower(),
                    str(s["last_display"]).lower(),
                )
            )
            sort_out = "first"
        else:
            students.sort(
                key=lambda s: (
                    str(s.get("codename") or s["last_display"] or s["first_name"]).lower(),
                    str(s["first_name"]).lower(),
                )
            )
            sort_out = "last"
        self.attach_today_moods(class_id, students)
        hide_protected_student_fields(students)
        columns = self._sheet_columns(sessions, subtotals)
        return {
            "class": cls,
            "sort": sort_out,
            "students": students,
            "sessions": sessions,
            "columns": columns,
            "cells": cells,
            "live_subtotals": {str(k): v for k, v in live_subtotals.items()},
            "totals": {str(k): v for k, v in totals.items()},
            "open_game": dict(open_game) if open_game else None,
            "time_options": list(TIME_OPTIONS),
            "stat_window": self._get_stat_window(class_id),
        }

    def _live_session_ids(
        self,
        sessions: list[dict[str, Any]],
        subtotals: list[dict[str, Any]],
    ) -> set[int]:
        """Session ids that count toward the live SUBTOTAL column.

        After a freeze, only sessions created afterward (higher ids than
        ``through_session_id``) are live. Frozen snapshots stay unchanged.

        Args:
            sessions: Class sessions in display order.
            subtotals: Frozen snapshots oldest-first.
        """
        if not subtotals:
            return {int(s["id"]) for s in sessions}
        last = subtotals[-1]
        through_id = last.get("through_session_id")
        if through_id is not None:
            cutoff = int(through_id)
            return {int(s["id"]) for s in sessions if int(s["id"]) > cutoff}
        through_at = str(last["through_starts_at"])
        return {
            int(s["id"])
            for s in sessions
            if str(s["starts_at"]) > through_at
        }

    def _sheet_columns(
        self,
        sessions: list[dict[str, Any]],
        subtotals: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Place frozen SUBTOTAL columns, then any newer game columns to the right.

        A freeze includes every session that existed at snapshot time (ids up
        to ``through_session_id``). Later games — even with an earlier calendar
        date — stay to the right and count toward live SUBTOTAL and TOTAL,
        not the frozen snapshot.

        Args:
            sessions: Sessions in ``starts_at``, id order.
            subtotals: Frozen rows oldest-first.
        """
        remaining = list(sessions)
        columns: list[dict[str, Any]] = []
        cutoff = 0
        for sub in subtotals:
            through_id = sub.get("through_session_id")
            if through_id is not None:
                cutoff = max(cutoff, int(through_id))
            chunk = [s for s in remaining if int(s["id"]) <= cutoff]
            remaining = [s for s in remaining if int(s["id"]) > cutoff]
            for session in chunk:
                columns.append(self._session_column(session))
            columns.append(self._subtotal_column(sub))
        for session in remaining:
            columns.append(self._session_column(session))
        return columns

    def _session_column(self, session: dict[str, Any]) -> dict[str, Any]:
        """JSON column descriptor for a live-class session.

        Args:
            session: Sessions row.
        """
        return {
            "kind": "session",
            "id": int(session["id"]),
            "header_label": session["header_label"],
            "status": session["status"],
            "log_path": session.get("log_path"),
            "source": session.get("source") or "game",
        }

    def _subtotal_column(self, sub: dict[str, Any]) -> dict[str, Any]:
        """JSON column descriptor for a frozen SUBTOTAL.

        Args:
            sub: Subtotals row.
        """
        return {
            "kind": "subtotal",
            "id": int(sub["id"]),
            "header_label": sub["name"],
            "name": sub["name"],
        }

    def _ensure_session_scores(self, session_id: int, class_id: int) -> None:
        """Insert missing zero/absent cells for every student in a session.

        Args:
            session_id: Sessions primary key.
            class_id: Classes primary key.
        """
        self.conn.execute(
            """
            INSERT OR IGNORE INTO session_scores (session_id, student_id, present, points)
            SELECT ?, id, 0, 0 FROM students
            WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0
            """,
            (session_id, class_id),
        )

    def _ensure_subtotal_scores(self, subtotal_id: int, class_id: int) -> None:
        """Insert missing zero cells for every student on a freeze.

        Args:
            subtotal_id: Subtotals primary key.
            class_id: Classes primary key.
        """
        self.conn.execute(
            """
            INSERT OR IGNORE INTO subtotal_scores (subtotal_id, student_id, points)
            SELECT ?, id, 0 FROM students
            WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0
            """,
            (subtotal_id, class_id),
        )

    def add_student(
        self,
        class_id: int,
        first_name: str = "",
        last_display: str = "",
        sort: str = "last",
        codename: str | None = None,
    ) -> dict[str, Any]:
        """Append a roster row and zero cells on every existing column.

        Args:
            class_id: Classes primary key.
            first_name: Given name (Canvas/manual path).
            last_display: Family name as shown when sorting Last, First.
            sort: Dashboard name order to return.
            codename: LLOVES roster name. When set, last/first are not used.

        Returns:
            Updated dashboard payload.
        """
        if codename is not None and str(codename).strip():
            name = normalize_codename(codename)
            first = name
            last = ""
            stored_codename = name
        else:
            first = first_name.strip()
            last = last_display.strip()
            if not first or not last:
                raise ValueError("First name and last name are required")
            stored_codename = None
        self.get_class(class_id)
        try:
            with self._lock:
                student_id = self._insert_student_row(
                    class_id,
                    last_display=last,
                    first_name=first,
                    codename=stored_codename,
                )
                session_ids = [
                    int(r["id"])
                    for r in self.conn.execute(
                        "SELECT id FROM sessions WHERE class_id = ?", (class_id,)
                    )
                ]
                for session_id in session_ids:
                    self.conn.execute(
                        """
                        INSERT OR IGNORE INTO session_scores
                            (session_id, student_id, present, points)
                        VALUES (?, ?, 0, 0)
                        """,
                        (session_id, student_id),
                    )
                sub_ids = [
                    int(r["id"])
                    for r in self.conn.execute(
                        "SELECT id FROM subtotals WHERE class_id = ?", (class_id,)
                    )
                ]
                for sub_id in sub_ids:
                    self._ensure_subtotal_scores(sub_id, class_id)
                self.conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ValueError("That name is already on this roster") from exc
        return self.dashboard(class_id, sort)

    def replace_codename_roster(
        self, class_id: int, codenames: list[str], sort: str = "az"
    ) -> dict[str, Any]:
        """Sync this class roster to ``codenames`` without recreating the class.

        Students whose Codename remains keep their id and scores. New names
        are added; omitted names are deleted (blocked if they are on a live
        game team).

        Args:
            class_id: Classes primary key.
            codenames: Desired roster order (unique, 2–32 characters).
            sort: Dashboard sort to return.

        Returns:
            Updated dashboard payload.
        """
        wanted: list[str] = []
        seen: set[str] = set()
        for raw in codenames:
            name = normalize_codename(raw)
            key = name.lower()
            if key in seen:
                raise ValueError(f"Duplicate name: {name}")
            seen.add(key)
            wanted.append(name)
        if not wanted:
            raise ValueError("Add at least one name")
        self.get_class(class_id)
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT id, codename, first_name FROM students WHERE class_id = ?
                """,
                (class_id,),
            ).fetchall()
        current: dict[str, int] = {}
        for row in rows:
            label = str(row["codename"] or row["first_name"] or "").strip()
            if label:
                current[label.lower()] = int(row["id"])
        wanted_keys = {name.lower() for name in wanted}
        for key, student_id in list(current.items()):
            if key not in wanted_keys:
                if self._student_is_test_locked(student_id):
                    continue
                self.delete_student(class_id, student_id, sort=sort)
                current.pop(key, None)
        for name in wanted:
            if name.lower() not in current:
                self.add_student(class_id, codename=name, sort=sort)
        return self.dashboard(class_id, sort)

    def _has_table(self, name: str) -> bool:
        """Return True when ``name`` is a table in this SQLite file."""
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def delete_student(self, class_id: int, student_id: int, sort: str = "last") -> dict[str, Any]:
        """Remove a roster row unless they are on a live game team.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key.
            sort: Dashboard name order to return.

        Returns:
            Updated dashboard payload.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM students WHERE id = ? AND class_id = ?",
                (student_id, class_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"student {student_id}")
            live = self.conn.execute(
                """
                SELECT m.student_id
                FROM game_memberships m
                JOIN games g ON g.id = m.game_id
                WHERE g.class_id = ? AND g.status = 'live' AND m.student_id = ?
                """,
                (class_id, student_id),
            ).fetchone()
            if live:
                raise ValueError("Cannot remove a student who is on a live game team")
            if self._has_table("participation_record_answers"):
                self.conn.execute(
                    """
                    DELETE FROM participation_record_answers
                    WHERE class_id = ? AND student_id = ?
                    """,
                    (int(class_id), int(student_id)),
                )
            self.conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def add_session_column(
        self,
        class_id: int,
        meeting_date: date,
        time_label: str | None = None,
        sort: str = "last",
    ) -> dict[str, Any]:
        """Add an empty live-class column at a chosen date and time.

        Args:
            class_id: Classes primary key.
            meeting_date: Calendar day for the column.
            time_label: One of the wizard times; defaults to the class time.
            sort: Dashboard name order to return.

        Returns:
            Updated dashboard payload.
        """
        cls = self.get_class(class_id)
        label = (time_label or cls["time"]).strip()
        if label not in TIME_OPTIONS:
            raise ValueError(f"Time must be one of: {', '.join(TIME_OPTIONS)}")
        meeting = datetime.combine(meeting_date, parse_time_label(label))
        with self._lock:
            header = self._label_for_meeting(class_id, cls, meeting, time_label=label)
            self._insert_session(
                class_id, meeting, header, status="template", source="manual"
            )
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def delete_session_column(
        self,
        class_id: int,
        session_id: int,
        sort: str = "last",
    ) -> dict[str, Any]:
        """Delete a live-class column that is not used by an open game.

        Args:
            class_id: Classes primary key.
            session_id: Sessions primary key.
            sort: Dashboard name order to return.

        Returns:
            Updated dashboard payload.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM sessions WHERE id = ? AND class_id = ?",
                (session_id, class_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"session {session_id}")
            open_game = self.conn.execute(
                """
                SELECT * FROM games
                WHERE class_id = ? AND session_id = ? AND status != 'ended'
                """,
                (class_id, session_id),
            ).fetchone()
            if open_game:
                if open_game["status"] == "live":
                    raise ValueError("Cannot delete the column used by the open game")
                self._discard_setup_unlocked(open_game)
                leftover = self.conn.execute(
                    "SELECT id FROM sessions WHERE id = ?", (session_id,)
                ).fetchone()
                if leftover is None:
                    self.conn.commit()
                    return self.dashboard(class_id, sort)
            self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def freeze_subtotal(
        self,
        class_id: int,
        name: str | None = None,
        sort: str = "last",
        *,
        through_session_id: int | None = None,
        return_dashboard: bool = True,
        exclude_session_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        """Snapshot current TOTAL into a frozen column after the last class.

        The live SUBTOTAL column then only sums newer live-class columns.
        TOTAL SCORE still sums every live-class column since the course start.

        Args:
            class_id: Classes primary key.
            name: Optional header; defaults to SUBTOTAL, SUBTOTAL 2, …
            sort: Dashboard name order to return.
            through_session_id: When set, freeze through this session instead of
                the newest column (MCK-230 module finish).
            exclude_session_ids: Tracker columns left out of the frozen total
                (test live classes, MCK-269).
            return_dashboard: When false, skip the dashboard reload. The
                dashboard reload writes ``app_state.current_class_id``, so
                batch scripts pass false (MCK-251).

        Returns:
            Updated dashboard payload, or ``{}`` when ``return_dashboard``
            is false.
        """
        self.get_class(class_id)
        with self._lock:
            if through_session_id is not None:
                last = self.conn.execute(
                    """
                    SELECT * FROM sessions
                    WHERE class_id = ? AND id = ?
                    """,
                    (class_id, int(through_session_id)),
                ).fetchone()
            else:
                last = self.conn.execute(
                    """
                    SELECT * FROM sessions
                    WHERE class_id = ?
                    ORDER BY starts_at DESC, id DESC
                    LIMIT 1
                    """,
                    (class_id,),
                ).fetchone()
            if last is None:
                raise ValueError("Add a live-class column before logging a subtotal")
            label = self._unique_subtotal_name(class_id, name)
            self.conn.execute(
                """
                INSERT INTO subtotals (
                    class_id, name, through_session_id, through_starts_at, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    class_id,
                    label,
                    int(last["id"]),
                    str(last["starts_at"]),
                    self._now(),
                ),
            )
            sub_id = int(self.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            totals = {
                int(r["student_id"]): as_points(r["total"])
                for r in self.conn.execute(
                    """
                    SELECT s.id AS student_id, COALESCE(SUM(ss.points), 0) AS total
                    FROM students s
                    LEFT JOIN session_scores ss ON ss.student_id = s.id
                      AND (
                        ? = 0
                        OR ss.session_id NOT IN (
                          SELECT value FROM json_each(?)
                        )
                      )
                    WHERE s.class_id = ?
                    GROUP BY s.id
                    """,
                    (
                        1 if exclude_session_ids else 0,
                        json.dumps(sorted(int(x) for x in (exclude_session_ids or []))),
                        class_id,
                    ),
                )
            }
            for sid, pts in totals.items():
                self.conn.execute(
                    """
                    INSERT INTO subtotal_scores (subtotal_id, student_id, points)
                    VALUES (?, ?, ?)
                    """,
                    (sub_id, sid, pts),
                )
            self.conn.commit()
        if not return_dashboard:
            return {}
        return self.dashboard(class_id, sort)

    def rename_subtotal(
        self,
        class_id: int,
        subtotal_id: int,
        name: str,
        sort: str = "last",
    ) -> dict[str, Any]:
        """Rename a frozen SUBTOTAL column header.

        Args:
            class_id: Classes primary key.
            subtotal_id: Subtotals primary key.
            name: New header text.
            sort: Dashboard name order to return.

        Returns:
            Updated dashboard payload.
        """
        label = name.strip()
        if not label:
            raise ValueError("Subtotal name cannot be empty")
        with self._lock:
            cur = self.conn.execute(
                "UPDATE subtotals SET name = ? WHERE id = ? AND class_id = ?",
                (label, subtotal_id, class_id),
            )
            if cur.rowcount != 1:
                raise KeyError(f"subtotal {subtotal_id}")
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def delete_subtotal(
        self,
        class_id: int,
        subtotal_id: int,
        sort: str = "last",
    ) -> dict[str, Any]:
        """Remove a frozen SUBTOTAL column from the class sheet.

        Session scores stay put. Live SUBTOTAL then follows the latest
        remaining freeze, or every class column if none are left.

        Args:
            class_id: Classes primary key.
            subtotal_id: Subtotals primary key.
            sort: Dashboard name order to return.

        Returns:
            Updated dashboard payload.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM subtotals WHERE id = ? AND class_id = ?",
                (subtotal_id, class_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"subtotal {subtotal_id}")
            self.conn.execute("DELETE FROM subtotals WHERE id = ?", (subtotal_id,))
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def _unique_subtotal_name(self, class_id: int, name: str | None) -> str:
        """Pick a non-empty freeze label that is unique in this class.

        Args:
            class_id: Classes primary key.
            name: Teacher-supplied name, or None for SUBTOTAL.
        """
        raw = (name or "").strip() or "SUBTOTAL"
        existing = {
            str(r["name"])
            for r in self.conn.execute(
                "SELECT name FROM subtotals WHERE class_id = ?", (class_id,)
            )
        }
        if raw not in existing:
            return raw
        n = 2
        while f"{raw} {n}" in existing:
            n += 1
        return f"{raw} {n}"

    def _header_set(self, class_id: int, exclude_id: int | None = None) -> set[str]:
        """Headers already used by this class.

        Args:
            class_id: Classes primary key.
            exclude_id: Session id to ignore (when retargeting).
        """
        rows = self.conn.execute(
            "SELECT id, header_label FROM sessions WHERE class_id = ?",
            (class_id,),
        ).fetchall()
        return {
            str(row["header_label"])
            for row in rows
            if exclude_id is None or int(row["id"]) != exclude_id
        }

    def _meeting_datetime(
        self,
        cls: dict[str, Any],
        *,
        today: date | None,
        meeting_date: date | None,
    ) -> datetime:
        """Resolve the session start: override date, else next calendar slot.

        Does not skip forward just because a column already exists for that
        slot. Manual dates may fall on any weekday.

        Args:
            cls: Class row dict.
            today: Reference date for the default next meeting.
            meeting_date: Teacher-chosen calendar date, if any.
        """
        clock = parse_time_label(cls["time"])
        if meeting_date is not None:
            return datetime.combine(meeting_date, clock)
        return next_meeting_datetime(cls["days"], cls["time"], today=today)

    def _label_for_meeting(
        self,
        class_id: int,
        cls: dict[str, Any],
        meeting: datetime,
        exclude_id: int | None = None,
        time_label: str | None = None,
    ) -> str:
        """Build a unique header for ``meeting`` (``_2``, ``_3``, … if needed).

        Args:
            class_id: Classes primary key.
            cls: Class row dict.
            meeting: Session start.
            exclude_id: Session being retargeted, if any.
            time_label: Wizard time string; defaults to the class start time.
        """
        base = format_header_label(meeting, time_label or cls["time"])
        return unique_header_label(base, self._header_set(class_id, exclude_id))

    def _unused_template_session(self, class_id: int) -> dict[str, Any] | None:
        """Template column that has never been scored — safe to retarget.

        Args:
            class_id: Classes primary key.
        """
        row = self.conn.execute(
            """
            SELECT * FROM sessions
            WHERE class_id = ? AND status = 'template'
              AND COALESCE(source, 'game') = 'game'
            ORDER BY id ASC
            LIMIT 1
            """,
            (class_id,),
        ).fetchone()
        if row is None:
            return None
        used = self.conn.execute(
            """
            SELECT COUNT(*) AS n FROM session_scores
            WHERE session_id = ? AND (present = 1 OR points != 0)
            """,
            (row["id"],),
        ).fetchone()
        if int(used["n"]) > 0:
            return None
        return dict(row)

    def _insert_session(
        self,
        class_id: int,
        meeting: datetime,
        header: str,
        status: str = "template",
        source: str = "game",
    ) -> dict[str, Any]:
        """Insert a session column and zero cells.

        Args:
            class_id: Classes primary key.
            meeting: Session start.
            header: Unique header label.
            status: ``template`` or ``active``.
            source: ``game`` (Begin a New Game) or ``manual`` (added column).
        """
        self.conn.execute(
            """
            INSERT INTO sessions (
                class_id, starts_at, header_label, status, log_path, source
            )
            VALUES (?, ?, ?, ?, NULL, ?)
            """,
            (class_id, meeting.isoformat(), header, status, source),
        )
        session_id = int(self.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        self._ensure_session_scores(session_id, class_id)
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return dict(row)

    def begin_game(
        self,
        class_id: int,
        today: date | None = None,
        meeting_date: date | None = None,
        set_current: bool = True,
    ) -> dict[str, Any]:
        """Start a new game, or resume only if one is already live.

        An unfinished Begin a New Game (attendance / teams / names) is
        discarded so the teacher always lands on Mark Attendance. A live
        game still resumes. Default slot is the next calendar class time
        from ``today``, even if a column already exists for that meeting.
        Extra plays use ``_2``, ``_3``, … rather than bumping the day.

        Args:
            class_id: Classes primary key.
            today: Optional reference date.
            meeting_date: Optional teacher override (any calendar day).
            set_current: When false, leave ``current_class_id`` unchanged
                (a test live class must not move the real class pointer).

        Returns:
            Full game-state payload.
        """
        cls = self.get_class(class_id)
        with self._lock:
            existing = self.conn.execute(
                """
                SELECT * FROM games
                WHERE class_id = ? AND status != 'ended'
                """,
                (class_id,),
            ).fetchone()
            if existing:
                if existing["status"] == "live":
                    self._set_scoreboard_game(int(existing["id"]))
                    if set_current:
                        self._set_current_class(class_id)
                    self.conn.commit()
                    return self._return_game_state(class_id, game_id=int(existing["id"]))
                self._discard_setup_unlocked(existing)
            self._set_scoreboard_game(None)
            if set_current:
                self._set_current_class(class_id)

            meeting = self._meeting_datetime(cls, today=today, meeting_date=meeting_date)
            unused = self._unused_template_session(class_id)
            if unused:
                frozen_through = self.conn.execute(
                    "SELECT 1 FROM subtotals WHERE through_session_id = ?",
                    (int(unused["id"]),),
                ).fetchone()
                if frozen_through:
                    unused = None
            if unused:
                header = self._label_for_meeting(
                    class_id, cls, meeting, exclude_id=int(unused["id"])
                )
                self.conn.execute(
                    """
                    UPDATE sessions
                    SET starts_at = ?, header_label = ?, status = 'active'
                    WHERE id = ?
                    """,
                    (meeting.isoformat(), header, unused["id"]),
                )
                session_id = int(unused["id"])
                owns_session = 0
                self._ensure_session_scores(session_id, class_id)
            else:
                header = self._label_for_meeting(class_id, cls, meeting)
                session = self._insert_session(class_id, meeting, header, status="active")
                session_id = int(session["id"])
                owns_session = 1
            cur = self.conn.execute(
                """
                INSERT INTO games (
                    class_id, session_id, status, created_at, owns_session
                )
                VALUES (?, ?, 'attendance', ?, ?)
                """,
                # MCK-192 (e): microseconds, so a Quit + Begin in the same
                # second (same reused rowid and session) still gets a new
                # ``game_key`` on the staff /state.
                (class_id, session_id, self._now_precise(), owns_session),
            )
            game_id = int(cur.lastrowid)
            self.conn.commit()
        return self._return_game_state(class_id, game_id=game_id)

    def set_meeting_date(
        self,
        class_id: int,
        meeting_date: date,
        time_label: str | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        """Move the open setup session to a teacher-chosen date and time.

        Allowed until Create Teams. Suffixes the header if that slot already
        has a column. Does not change the class's usual schedule.

        Args:
            class_id: Classes primary key.
            meeting_date: Chosen calendar date (today or later).
            time_label: One of the wizard times; defaults to the class time.
            today: Reference date for the past-date check (tests inject this).

        Returns:
            Updated game state.
        """
        cls = self.get_class(class_id)
        # Attendance logs may target any day in the semester window (not only today+).
        try:
            from schedule import load_semester_json
        except ImportError:
            load_semester_json = None  # type: ignore[assignment]
        first_day = None
        if load_semester_json:
            payload = load_semester_json() or {}
            raw = (payload.get("instructional") or {}).get("first_day_of_school")
            if raw:
                try:
                    first_day = date.fromisoformat(str(raw)[:10])
                except ValueError:
                    first_day = None
        if first_day and meeting_date < first_day:
            raise ValueError("Choose a date on or after the first instructional day")
        if not first_day and meeting_date < (today or date.today()):
            raise ValueError("Choose today or a future date")
        label = (time_label or cls["time"]).strip()
        if label not in TIME_OPTIONS:
            raise ValueError(f"Time must be one of: {', '.join(TIME_OPTIONS)}")
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names"}:
                raise ValueError("Date can only be changed during setup")
            meeting = datetime.combine(meeting_date, parse_time_label(label))
            header = self._label_for_meeting(
                class_id,
                cls,
                meeting,
                exclude_id=int(game["session_id"]),
                time_label=label,
            )
            self.conn.execute(
                """
                UPDATE sessions
                SET starts_at = ?, header_label = ?
                WHERE id = ?
                """,
                (meeting.isoformat(), header, game["session_id"]),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def cancel_setup(self, class_id: int) -> dict[str, Any]:
        """Abort setup or Quit a live game without keeping scores.

        Drops the in-progress game. A session this begin created is removed;
        a retargeted empty template column is restored. Live scores are not
        written as an ended class column.

        Args:
            class_id: Classes primary key.

        Returns:
            ``{ok, class_id}``.
        """
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names", "rounds", "live"}:
                raise ValueError("Quit is only available during an open game")
            self._discard_setup_unlocked(game)
            self._clear_team_lock_unlocked(int(game["class_id"]))
            self.conn.commit()
        return {"ok": True, "class_id": class_id}

    def _discard_setup_unlocked(self, game: sqlite3.Row) -> None:
        """Drop an unfinished setup game. Caller holds the lock and commits.

        Args:
            game: Open games row whose status is attendance, teams, or names.
        """
        game_id = int(game["id"])
        session_id = int(game["session_id"])
        owns = int(game["owns_session"] or 0)
        self.conn.execute("DELETE FROM point_events WHERE game_id = ?", (game_id,))
        self.conn.execute("DELETE FROM game_memberships WHERE game_id = ?", (game_id,))
        self.conn.execute("DELETE FROM team_buckets WHERE game_id = ?", (game_id,))
        self.conn.execute("DELETE FROM game_teams WHERE game_id = ?", (game_id,))
        if self._scoreboard_game_id() == game_id:
            self._set_scoreboard_game(None)
        self.conn.execute("DELETE FROM games WHERE id = ?", (game_id,))
        if owns:
            self.conn.execute(
                "DELETE FROM session_scores WHERE session_id = ?", (session_id,)
            )
            self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        else:
            self.conn.execute(
                """
                UPDATE session_scores
                SET present = 0, late = 0, points = 0, points_r1 = 0, points_r2 = 0, points_r3 = 0
                WHERE session_id = ?
                """,
                (session_id,),
            )
            self.conn.execute(
                """
                UPDATE sessions
                SET status = 'template', log_path = NULL
                WHERE id = ?
                """,
                (session_id,),
            )

    def _game_row(self, class_id: int, game_id: int | None = None) -> sqlite3.Row:
        """Load the open game, or a specific game id.

        Args:
            class_id: Classes primary key.
            game_id: Optional games primary key.

        Raises:
            KeyError: If no matching game exists.
        """
        if game_id is not None:
            row = self.conn.execute(
                "SELECT * FROM games WHERE id = ? AND class_id = ?",
                (game_id, class_id),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT * FROM games
                WHERE class_id = ? AND status != 'ended'
                """,
                (class_id,),
            ).fetchone()
        if row is None:
            raise KeyError("no open game")
        return row

    def previous_present_ids(self, class_id: int, session_id: int) -> list[int]:
        """Present student ids from the previous session column.

        First session defaults to all absent (empty list).

        Args:
            class_id: Classes primary key.
            session_id: Current session id.
        """
        with self._lock:
            current = self.conn.execute(
                "SELECT starts_at FROM sessions WHERE id = ? AND class_id = ?",
                (session_id, class_id),
            ).fetchone()
            if current is None:
                return []
            prev = self.conn.execute(
                """
                SELECT id FROM sessions
                WHERE class_id = ? AND id != ?
                  AND starts_at <= ?
                ORDER BY starts_at DESC, id DESC
                LIMIT 1
                """,
                (class_id, session_id, current["starts_at"]),
            ).fetchone()
            if prev is None:
                return []
            rows = self.conn.execute(
                """
                SELECT student_id FROM session_scores
                WHERE session_id = ? AND present = 1
                """,
                (prev["id"],),
            ).fetchall()
        return [int(r["student_id"]) for r in rows]

    def save_attendance(self, class_id: int, present_ids: list[int]) -> dict[str, Any]:
        """Mark present/absent on the open game's session and advance to teams.

        Args:
            class_id: Classes primary key.
            present_ids: Student ids who are present.

        Returns:
            Updated game state.
        """
        present_set = {int(x) for x in present_ids}
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names"}:
                raise ValueError("Attendance can only be edited during setup")
            if not present_set:
                raise ValueError("Mark at least one student present")
            self._write_attendance_unlocked(game, present_set)
            if self._named_teams_exist_locked(int(game["id"])):
                self.conn.commit()
                return self._return_game_state(class_id)
            # No fixed setup exists yet, so stale partial buckets may be reset.
            self.conn.execute(
                "DELETE FROM game_memberships WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "DELETE FROM team_buckets WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "DELETE FROM game_teams WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "UPDATE games SET status = 'teams' WHERE id = ?", (game["id"],)
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def _write_attendance_unlocked(
        self, game: sqlite3.Row, present_set: set[int]
    ) -> None:
        """Persist present/absent flags for every roster student.

        Caller holds the lock. Does not change ``games.status``.

        Args:
            game: Open games row.
            present_set: Student ids marked present.
        """
        session_id = int(game["session_id"])
        class_id = int(game["class_id"])
        students = self.conn.execute(
            "SELECT id FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0", (class_id,)
        ).fetchall()
        for row in students:
            sid = int(row["id"])
            is_present = 1 if sid in present_set else 0
            self.conn.execute(
                """
                UPDATE session_scores
                SET present = ?,
                    late = 0,
                    points = CASE WHEN ? = 0 THEN 0 ELSE points END,
                    points_r1 = CASE WHEN ? = 0 THEN 0 ELSE points_r1 END,
                    points_r2 = CASE WHEN ? = 0 THEN 0 ELSE points_r2 END,
                    points_r3 = CASE WHEN ? = 0 THEN 0 ELSE points_r3 END
                WHERE session_id = ? AND student_id = ?
                """,
                (
                    is_present,
                    is_present,
                    is_present,
                    is_present,
                    is_present,
                    session_id,
                    sid,
                ),
            )

    def finalize_attendance_only(
        self, class_id: int, present_ids: list[int]
    ) -> dict[str, Any]:
        """Save today's attendance and close without teams or live scoring.

        Writes present/absent into the week grid column, ends the session, and
        clears the open game so Take Attendance can start fresh next time.

        Args:
            class_id: Classes primary key.
            present_ids: Student ids who are present.

        Returns:
            ``{ok, class_id, session_id}``.
        """
        present_set = {int(x) for x in present_ids}
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names"}:
                raise ValueError("Attendance-only finish is only available during setup")
            if not present_set:
                raise ValueError("Mark at least one student present")
            self._write_attendance_unlocked(game, present_set)
            # Drop any partial team setup; attendance column stays.
            self.conn.execute(
                "DELETE FROM point_events WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "DELETE FROM game_memberships WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "DELETE FROM team_buckets WHERE game_id = ?", (game["id"],)
            )
            self.conn.execute(
                "DELETE FROM game_teams WHERE game_id = ?", (game["id"],)
            )
            session_id = int(game["session_id"])
            game_id = int(game["id"])
            self.conn.execute(
                """
                UPDATE sessions
                SET status = 'ended', log_path = NULL
                WHERE id = ?
                """,
                (session_id,),
            )
            self.conn.execute(
                "UPDATE games SET status = 'ended' WHERE id = ?", (game_id,)
            )
            if self._scoreboard_game_id() == game_id:
                self._set_scoreboard_game(None)
            self.conn.commit()
        return {"ok": True, "class_id": class_id, "session_id": session_id}

    def persist_end_class_column(
        self,
        class_id: int,
        present_ids: list[int],
        credits: dict[int, Any],
        *,
        include_attendance: bool = True,
        include_participation: bool = True,
        run_key: str | None = None,
        create_game: bool = True,
    ) -> dict[str, Any] | None:
        """Write attendance and +1/question participation, then end.

        End Class always passes both includes. Quit does not call this.
        Creates an open game when none exists and there is something to persist.

        Args:
            class_id: Classes primary key.
            present_ids: Roster ids marked present.
            credits: ``student_id → iterable of question keys or a count``.
            include_attendance: When False, skip the attendance write.
            include_participation: When False, zero live points so only
                attendance remains. End Class passes True.
            run_key: Live class run. The credit is added on top of the
                points already in the column (manual awards stay), once
                per run: a repeat adds only the change (MCK-72).
            create_game: When False, never begin a new game (column). End
                with no live run passes False, so a late End cannot add a
                phantom class-day column (MCK-72 follow-up).

        Returns:
            ``{ok, class_id, session_id}``, or ``None`` when there is
            nothing to write and no open game.
        """
        present_set = {int(x) for x in present_ids}
        credit_map: dict[int, int] = {}
        if not include_participation:
            credits = {}
        for raw_sid, rounds in (credits or {}).items():
            try:
                sid = int(raw_sid)
            except (TypeError, ValueError):
                continue
            if isinstance(rounds, (set, list, tuple, frozenset)):
                n = len({str(item) for item in rounds})
            else:
                try:
                    n = int(rounds)
                except (TypeError, ValueError):
                    n = 0
            if n > 0:
                credit_map[sid] = n
        claim = str(run_key or "").strip() or None
        state = (
            self._claim_live_end_state(claim, int(class_id))
            if claim is not None
            else "claimed"
        )
        if state == "busy":
            # Another End holds a fresh claim and the game is still open:
            # it is writing now, or it crashed less than
            # LIVE_END_CLAIM_STALE_SECONDS ago. Closing here would lose the
            # day (the next End would merge it into tomorrow's column), so
            # the caller must not close; the teacher retries (MCK-72).
            return {
                "ok": False,
                "class_id": int(class_id),
                "session_id": None,
                "in_progress": True,
            }
        if state == "done":
            # Another End for this run already wrote the column. A second
            # write would add a new class-day column.
            return {
                "ok": True,
                "class_id": int(class_id),
                "session_id": None,
                "already_persisted": True,
            }
        try:
            return self._persist_end_class_column_claimed(
                int(class_id),
                present_set,
                credit_map,
                include_attendance=include_attendance,
                include_participation=include_participation,
                run_key=run_key,
                create_game=create_game,
            )
        except BaseException:
            if claim is not None:
                self._release_live_end(claim)
            raise

    def _claim_live_end(self, run_key: str, class_id: int | None = None) -> bool:
        """Take this run's one End write. ``False`` when already taken.

        Args:
            run_key: ``live_class_sessions.run_key``.
            class_id: Class of the run, for the stale-claim check.
        """
        return self._claim_live_end_state(run_key, class_id) == "claimed"

    @staticmethod
    def _live_end_claim_time(raw: Any) -> datetime | None:
        """Parse a stored ``claimed_at`` as an aware UTC time.

        Claims are written in UTC (``+00:00``). A naive stamp from an
        older build is local time.
        """
        try:
            stamp = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.astimezone()  # naive = local wall time
        return stamp.astimezone(timezone.utc)

    def _prune_live_end_claims(self, keep: str | None = None) -> None:
        """Delete claims older than ``LIVE_END_CLAIM_KEEP_DAYS``.

        Runs at startup and on every End, so an idle install does not
        keep old rows. Best effort: a failed prune never blocks an End.

        Args:
            keep: Run key never pruned (the End in progress).
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=LIVE_END_CLAIM_KEEP_DAYS)
        try:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT run_key, claimed_at FROM live_end_claims"
                ).fetchall()
                old = [
                    str(row["run_key"])
                    for row in rows
                    if str(row["run_key"]) != str(keep or "")
                    and (stamp := self._live_end_claim_time(row["claimed_at"]))
                    is not None
                    and stamp < cutoff
                ]
                for key in old:
                    self.conn.execute(
                        "DELETE FROM live_end_claims WHERE run_key = ?", (key,)
                    )
        except sqlite3.Error:
            logger.warning("live end claim prune failed")

    def _claim_live_end_state(self, run_key: str, class_id: int | None = None) -> str:
        """Try to take this run's one End write.

        ``INSERT OR IGNORE`` on the primary key is atomic across workers.
        A claim older than ``LIVE_END_CLAIM_STALE_SECONDS`` whose class game
        is still open was left by a worker that died before its write
        committed (a successful write ends the game), so it is retaken with
        a compare-and-set on ``claimed_at``. Claim times are UTC.

        Args:
            run_key: ``live_class_sessions.run_key``.
            class_id: Class of the run, for the open-game check.

        Returns:
            ``"claimed"`` (this End writes), ``"done"`` (another End's write
            committed: the game is closed) or ``"busy"`` (another End holds
            a fresh claim and the game is still open: writing now, or it
            crashed under ``LIVE_END_CLAIM_STALE_SECONDS`` ago).
        """
        now = datetime.now(timezone.utc)
        stamp = now.isoformat(timespec="seconds")
        self._prune_live_end_claims(keep=run_key)
        with self._lock:
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO live_end_claims (run_key, claimed_at)
                VALUES (?, ?)
                """,
                (run_key, stamp),
            )
            if int(cur.rowcount or 0) == 1:
                return "claimed"
            if class_id is None:
                return "done"
            row = self.conn.execute(
                "SELECT claimed_at FROM live_end_claims WHERE run_key = ?",
                (run_key,),
            ).fetchone()
            if row is None:
                return "done"
            try:
                self._game_row(int(class_id))
            except KeyError:
                return "done"  # the claimed write ended the game
            claimed = self._live_end_claim_time(row["claimed_at"])
            # An unreadable stamp is treated as stale, so it cannot block
            # End forever.
            if (
                claimed is not None
                and (now - claimed).total_seconds() < LIVE_END_CLAIM_STALE_SECONDS
            ):
                return "busy"
            retake = self.conn.execute(
                """
                UPDATE live_end_claims SET claimed_at = ?
                WHERE run_key = ? AND claimed_at = ?
                """,
                (stamp, run_key, str(row["claimed_at"])),
            )
            if int(retake.rowcount or 0) == 1:
                logger.warning("live end claim retaken after a stale claim")
                return "claimed"
        return "busy"  # another End retook it first; it is writing now

    def _release_live_end(self, run_key: str) -> None:
        """Drop a claim after a failed write so a retry can persist.

        Args:
            run_key: ``live_class_sessions.run_key``.
        """
        try:
            with self._lock:
                self.conn.execute(
                    "DELETE FROM live_end_claims WHERE run_key = ?", (run_key,)
                )
        except sqlite3.Error:
            logger.warning("live end claim release failed")

    @contextlib.contextmanager
    def _write_txn(self):
        """``BEGIN IMMEDIATE`` … ``COMMIT`` on the autocommit connection.

        Caller holds ``_lock``. The write lock is taken before the first
        read, so another worker cannot read the same ledger row in between.
        A nested call joins the open transaction.
        """
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        if self.conn.in_transaction:
            self.conn.execute("COMMIT")

    def _persist_end_class_column_claimed(
        self,
        class_id: int,
        present_set: set[int],
        credit_map: dict[int, int],
        *,
        include_attendance: bool,
        include_participation: bool,
        run_key: str | None,
        create_game: bool = True,
    ) -> dict[str, Any] | None:
        """Body of ``persist_end_class_column`` once the End is claimed."""
        try:
            self._game_row(class_id)
        except KeyError:
            if not create_game:
                logger.warning(
                    "End with no live run and no open game: no column written"
                )
                return None
            if not (
                (include_attendance and present_set)
                or (include_participation and credit_map)
            ):
                return None
            self.begin_game(class_id)
        with self._lock, self._write_txn():
            game = self._game_row(class_id)
            if include_attendance:
                self._write_attendance_unlocked(game, present_set)
            session_id = int(game["session_id"])
            game_id = int(game["id"])
            if not include_participation:
                self.conn.execute(
                    """
                    UPDATE session_scores
                    SET points = 0,
                        points_r1 = 0,
                        points_r2 = 0,
                        points_r3 = 0
                    WHERE session_id = ?
                    """,
                    (session_id,),
                )
                self.conn.execute(
                    "DELETE FROM live_participation_credits WHERE session_id = ?",
                    (session_id,),
                )
            key = self._live_credit_key(run_key, session_id)
            if include_participation:
                # A credit that fell to 0 is not in credit_map; take it back.
                for row in self.conn.execute(
                    """
                    SELECT student_id FROM live_participation_credits
                    WHERE run_key = ?
                    """,
                    (key,),
                ).fetchall():
                    credit_map.setdefault(int(row["student_id"]), 0)
            for sid, n in credit_map.items():
                self._add_live_credit_unlocked(session_id, sid, key, n)
            self.conn.execute(
                """
                UPDATE sessions
                SET status = 'ended', log_path = NULL
                WHERE id = ?
                """,
                (session_id,),
            )
            self.conn.execute(
                "UPDATE games SET status = 'ended' WHERE id = ?",
                (game_id,),
            )
            if self._scoreboard_game_id() == game_id:
                self._set_scoreboard_game(game_id)
            self.conn.commit()
        return {
            "ok": True,
            "class_id": int(class_id),
            "session_id": session_id,
        }

    @staticmethod
    def _live_credit_key(run_key: str | None, session_id: int) -> str:
        """Ledger key for one live class run. No run key: the column."""
        key = str(run_key or "").strip()
        return key or f"session:{int(session_id)}"

    def _add_live_credit_unlocked(
        self, session_id: int, student_id: int, run_key: str, n: int
    ) -> None:
        """Set this run's participation credit to ``n`` on top of the column.

        Manual points in ``session_scores`` are never replaced. Only the
        difference from what this run already credited is added, so a
        repeat (End twice, or a live sync then End) does not add twice.
        Points never go below 0. Caller holds ``_lock`` inside
        ``_write_txn`` so the ledger read and the score write are atomic
        across workers.

        Args:
            session_id: Sessions primary key (the class-day column).
            student_id: Students primary key.
            run_key: ``_live_credit_key`` for the run.
            n: Distinct questions answered this run.
        """
        n = max(0, int(n))
        target = (
            float(n),
            1.0 if n >= 1 else 0.0,
            1.0 if n >= 2 else 0.0,
            1.0 if n >= 3 else 0.0,
        )
        prev = self.conn.execute(
            """
            SELECT session_id, points, points_r1, points_r2, points_r3
            FROM live_participation_credits
            WHERE run_key = ? AND student_id = ?
            """,
            (run_key, int(student_id)),
        ).fetchone()
        if prev is None:
            column = int(session_id)
            before = (0.0, 0.0, 0.0, 0.0)
        else:
            # The run's credit already sits in that column; adjust it there.
            column = int(prev["session_id"])
            before = (
                float(prev["points"]),
                float(prev["points_r1"]),
                float(prev["points_r2"]),
                float(prev["points_r3"]),
            )
        delta = tuple(after - was for after, was in zip(target, before))
        if any(delta):
            cur = self.conn.execute(
                """
                UPDATE session_scores
                SET points = MAX(0, ROUND(points + ?, 1)),
                    points_r1 = MAX(0, ROUND(points_r1 + ?, 1)),
                    points_r2 = MAX(0, ROUND(points_r2 + ?, 1)),
                    points_r3 = MAX(0, ROUND(points_r3 + ?, 1))
                WHERE session_id = ? AND student_id = ?
                """,
                (*delta, column, int(student_id)),
            )
            if cur.rowcount != 1:
                logger.warning(
                    "live credit skipped; no score row session=%s student=%s",
                    column,
                    student_id,
                )
                return
        self.conn.execute(
            """
            INSERT INTO live_participation_credits (
                run_key, student_id, session_id,
                points, points_r1, points_r2, points_r3
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (run_key, student_id) DO UPDATE SET
                points = excluded.points,
                points_r1 = excluded.points_r1,
                points_r2 = excluded.points_r2,
                points_r3 = excluded.points_r3
            """,
            (run_key, int(student_id), column, *target),
        )

    def write_live_participation(
        self,
        class_id: int,
        credits: dict[int, int],
        *,
        run_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Write this-session QH counts onto the open game without ending.

        Adds on top of manual points, once per run (MCK-72).

        Args:
            class_id: Classes primary key.
            credits: ``student_id → distinct questions answered``.
            run_key: Live class run the credits belong to.

        Returns:
            Game-state payload when an open game exists, else ``None``.
        """
        try:
            game = self._game_row(int(class_id))
        except KeyError:
            return None
        session_id = int(game["session_id"])
        key = self._live_credit_key(run_key, session_id)
        with self._lock, self._write_txn():
            self._ensure_session_scores(session_id, int(class_id))
            for raw_sid, raw_n in (credits or {}).items():
                try:
                    sid = int(raw_sid)
                    n = max(0, int(raw_n))
                except (TypeError, ValueError):
                    continue
                self._add_live_credit_unlocked(session_id, sid, key, n)
            self.conn.commit()
        return self._return_game_state(int(class_id))

    def attendance_score_rows(self, class_id: int) -> dict[str, list[dict[str, Any]]]:
        """Session meeting rows and present flags for the week grid.

        Args:
            class_id: Classes primary key.

        Returns:
            ``{sessions, scores}`` lists of plain dicts.
        """
        with self._lock:
            sessions = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT id, starts_at, status FROM sessions
                    WHERE class_id = ?
                    ORDER BY starts_at ASC, id ASC
                    """,
                    (int(class_id),),
                )
            ]
            scores = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT ss.session_id, ss.student_id, ss.present, ss.late
                    FROM session_scores ss
                    JOIN sessions se ON se.id = ss.session_id
                    WHERE se.class_id = ?
                    """,
                    (int(class_id),),
                )
            ]
        return {"sessions": sessions, "scores": scores}

    def set_setup_step(self, class_id: int, status: str) -> dict[str, Any]:
        """Move the open game between attendance / teams / names.

        Args:
            class_id: Classes primary key.
            status: ``attendance``, ``teams``, or ``names``.

        Returns:
            Updated game state.
        """
        if status not in {"attendance", "teams", "names", "rounds"}:
            raise ValueError("Setup step must be attendance, teams, names, or rounds")
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names", "rounds", "live"}:
                raise ValueError("Cannot change setup step after End Game")
            if game["status"] == "live":
                raise ValueError("Cannot return to setup during a live game")
            if status == "names":
                n_teams = self.conn.execute(
                    "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                    (game["id"],),
                ).fetchone()
                if int(n_teams["n"]) < 1:
                    raise ValueError("Assign teams before renaming them")
            if status == "rounds":
                n_teams = self.conn.execute(
                    "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                    (game["id"],),
                ).fetchone()
                if int(n_teams["n"]) < 1:
                    raise ValueError("Create teams before setting up rounds")
            self.conn.execute(
                "UPDATE games SET status = ? WHERE id = ?", (status, game["id"])
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def assign_teams(
        self,
        class_id: int,
        n_teams: int,
        mode: str,
        rng: Any | None = None,
        assignments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build teams from present students (random, balanced, or manual).

        Args:
            class_id: Classes primary key.
            n_teams: Number of teams.
            mode: ``random``, ``balanced``, or ``manual``.
            rng: Optional random.Random for tests.
            assignments: Required for ``manual``: ``{student_id, team_index}``.

        Returns:
            Updated game state including team names for the rename step.
        """
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"attendance", "teams", "names"}:
                raise ValueError("Assign teams during the setup wizard")
            if game["status"] == "attendance":
                # Promote when the UI skipped an earlier attendance POST.
                self.conn.execute(
                    "UPDATE games SET status = 'teams' WHERE id = ?",
                    (int(game["id"]),),
                )
                game = self._game_row(class_id)
            if self._named_teams_exist_locked(int(game["id"])):
                raise ValueError(
                    "Groups are already set up for this session; rename or toggle them instead."
                )
            session_id = int(game["session_id"])
            present_rows = self.conn.execute(
                """
                SELECT s.id AS id, s.last_display AS last_display, s.first_name AS first_name
                FROM session_scores ss
                JOIN students s ON s.id = ss.student_id
                WHERE ss.session_id = ? AND ss.present = 1
                """,
                (session_id,),
            ).fetchall()
            present_ids = [
                int(r["id"])
                for r in present_rows
                if not self._student_is_test_locked(int(r["id"]))
            ]
            validate_team_count(int(n_teams), len(present_ids))
            totals_map = {}
            for sid in present_ids:
                row = self.conn.execute(
                    """
                    SELECT COALESCE(SUM(points), 0) AS total
                    FROM session_scores WHERE student_id = ?
                    """,
                    (sid,),
                ).fetchone()
                totals_map[sid] = as_points(row["total"])
            if mode == "balanced":
                buckets = assign_balanced(
                    present_ids, int(n_teams), [totals_map[sid] for sid in present_ids]
                )
            elif mode == "random":
                buckets = assign_random(present_ids, int(n_teams), rng=rng)
            elif mode == "manual":
                buckets = assign_manual(present_ids, int(n_teams), assignments or [])
            else:
                raise ValueError("mode must be random, balanced, or manual")
            game_id = int(game["id"])
            self.conn.execute("DELETE FROM game_memberships WHERE game_id = ?", (game_id,))
            self.conn.execute("DELETE FROM team_buckets WHERE game_id = ?", (game_id,))
            self.conn.execute("DELETE FROM game_teams WHERE game_id = ?", (game_id,))
            for order, members in enumerate(buckets):
                cur = self.conn.execute(
                    """
                    INSERT INTO game_teams (game_id, name, color, sort_order)
                    VALUES (?, ?, ?, ?)
                    """,
                    (game_id, default_team_name(order), color_for_team(order), order),
                )
                team_id = int(cur.lastrowid)
                self.conn.execute(
                    """
                    INSERT INTO team_buckets (game_id, team_id, points)
                    VALUES (?, ?, 0)
                    """,
                    (game_id, team_id),
                )
                for sid in members:
                    self.conn.execute(
                        """
                        INSERT INTO game_memberships (game_id, team_id, student_id)
                        VALUES (?, ?, ?)
                        """,
                        (game_id, team_id, sid),
                    )
            self.conn.execute(
                """
                UPDATE games
                SET status = 'names', team_names_approved = 0
                WHERE id = ?
                """,
                (game_id,),
            )
            self._clear_team_name_poll_unlocked(game_id)
            self._snapshot_team_lock_unlocked(int(class_id))
            from board_pins import active_live_run_key
            from board_assignment_restore import record_assignments_from_state

            run_key = active_live_run_key(self.conn, int(class_id))
            if run_key:
                state = self._build_game_state_uncached(int(class_id))
                record_assignments_from_state(
                    self.conn,
                    class_id=int(class_id),
                    run_key=run_key,
                    game_state=state,
                    student_is_test_locked=self._student_is_test_locked,
                )
            self.conn.commit()
        self._forget_team_index(class_id=int(class_id))
        return self._return_game_state(class_id)

    def rename_teams(
        self,
        class_id: int,
        names: list[dict[str, Any]],
        *,
        go_live: bool = True,
        rounds: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Apply teacher team names, optionally moving the game to live scoring.

        Args:
            class_id: Classes primary key.
            names: List of ``{id, name}`` for each team.
            go_live: When False, stay on the names/rounds setup step.
            rounds: Optional rounds plan used when going live.

        Returns:
            Updated game state.
        """
        plan = normalize_rounds_config(rounds) if go_live else None
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"names", "live", "rounds"}:
                raise ValueError("Rename teams after they have been assigned")
            game_id = int(game["id"])
            for item in names:
                team_id = int(item["id"])
                name = str(item.get("name") or "").strip()
                if not name:
                    raise ValueError("Team name cannot be empty")
                cur = self.conn.execute(
                    """
                    UPDATE game_teams SET name = ?
                    WHERE id = ? AND game_id = ?
                    """,
                    (name, team_id, game_id),
                )
                if cur.rowcount != 1:
                    raise KeyError(f"team {team_id}")
            self._snapshot_team_lock_unlocked(int(class_id))
            if not go_live:
                self.conn.execute(
                    """
                    UPDATE games
                    SET status = 'rounds',
                        overlay_phase = NULL,
                        team_names_approved = 1
                    WHERE id = ?
                    """,
                    (game_id,),
                )
                self.conn.commit()
                return self._return_game_state(class_id)
            assert plan is not None
            going_live = game["status"] != "live"
            if going_live:
                first = plan[0]
                started_at, duration_sec = self._transition_clock(
                    game, self._now(), int(first["duration_sec"])
                )
                self.conn.execute(
                    """
                    UPDATE games
                    SET status = 'live',
                        overlay_phase = NULL,
                        current_round = 1,
                        round_started_at = ?,
                        round_duration_sec = ?,
                        rounds_json = ?
                    WHERE id = ?
                    """,
                    (
                        started_at,
                        duration_sec,
                        json.dumps(plan),
                        game_id,
                    ),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE games
                    SET status = 'live',
                        overlay_phase = NULL
                    WHERE id = ?
                    """,
                    (game_id,),
                )
            self._set_scoreboard_game(game_id)
            self.conn.commit()
        return self._return_game_state(class_id)

    def _clear_team_name_poll_unlocked(self, game_id: int) -> None:
        """Drop proposals and votes for one game. Caller holds the lock."""
        self.conn.execute(
            "DELETE FROM team_name_votes WHERE game_id = ?", (int(game_id),)
        )
        self.conn.execute(
            "DELETE FROM team_name_proposals WHERE game_id = ?", (int(game_id),)
        )

    def _student_team_id(self, game_id: int, student_id: int) -> int | None:
        """Return this student's team id, or None when unassigned."""
        row = self.conn.execute(
            """
            SELECT team_id FROM game_memberships
            WHERE game_id = ? AND student_id = ?
            """,
            (int(game_id), int(student_id)),
        ).fetchone()
        if row is None:
            return None
        return int(row["team_id"])

    def _tally_team_name_options(
        self, game_id: int, team_id: int
    ) -> list[dict[str, Any]]:
        """Build proposed names with vote counts for one team.

        Args:
            game_id: Open game primary key.
            team_id: ``game_teams.id``.

        Returns:
            Options sorted by votes desc, then first-proposed.
        """
        proposals = [
            dict(row)
            for row in self.conn.execute(
                """
                SELECT student_id, name, created_at
                FROM team_name_proposals
                WHERE game_id = ? AND team_id = ?
                ORDER BY created_at ASC, student_id ASC
                """,
                (int(game_id), int(team_id)),
            ).fetchall()
        ]
        votes = [
            str(row["name_key"])
            for row in self.conn.execute(
                """
                SELECT name_key FROM team_name_votes
                WHERE game_id = ? AND team_id = ?
                """,
                (int(game_id), int(team_id)),
            ).fetchall()
        ]
        buckets: dict[str, dict[str, Any]] = {}
        for row in proposals:
            key = team_name_option_key(str(row["name"]))
            if not key:
                continue
            if key not in buckets:
                buckets[key] = {
                    "name": str(row["name"]).strip(),
                    "votes": 0,
                    "first_at": str(row["created_at"] or ""),
                }
        for key in votes:
            if key not in buckets:
                buckets[key] = {"name": key, "votes": 0, "first_at": ""}
            buckets[key]["votes"] = int(buckets[key]["votes"]) + 1
        options = list(buckets.values())
        options.sort(
            key=lambda item: (-int(item["votes"]), str(item["first_at"]), str(item["name"]))
        )
        return [{"name": item["name"], "votes": int(item["votes"])} for item in options]

    def team_name_poll_for_game(self, game_id: int) -> dict[str, Any]:
        """Staff-facing poll summary with the current top-voted name per team.

        Args:
            game_id: Games primary key.

        Returns:
            ``{approved, teams:[{id, name, tentative, options}]}``.
        """
        game = self.conn.execute(
            "SELECT team_names_approved FROM games WHERE id = ?",
            (int(game_id),),
        ).fetchone()
        approved = bool(game and int(game["team_names_approved"] or 0))
        teams: list[dict[str, Any]] = []
        rows = self.conn.execute(
            """
            SELECT id, name, sort_order FROM game_teams
            WHERE game_id = ? ORDER BY sort_order
            """,
            (int(game_id),),
        ).fetchall()
        for row in rows:
            label = str(row["name"] or "").strip()
            if not label or label == "Class":
                continue
            options = self._tally_team_name_options(int(game_id), int(row["id"]))
            top = options[0]["name"] if options else ""
            teams.append(
                {
                    "id": int(row["id"]),
                    "name": label,
                    "tentative": top or label,
                    "options": options,
                }
            )
        return {"approved": approved, "teams": teams}

    def student_team_name_poll(
        self, class_id: int, student_id: int
    ) -> dict[str, Any] | None:
        """Student-facing Team Name poll for this live game, or None.

        Args:
            class_id: Classes primary key.
            student_id: Roster student id.

        Returns:
            Poll payload when the student is on a named team and names are
            not yet approved.
        """
        with self._lock:
            open_game = self.conn.execute(
                """
                SELECT id, team_names_approved FROM games
                WHERE class_id = ? AND status != 'ended'
                ORDER BY id DESC LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
            if open_game is None:
                return None
            if int(open_game["team_names_approved"] or 0):
                return None
            game_id = int(open_game["id"])
            team_id = self._student_team_id(game_id, int(student_id))
            if team_id is None:
                return None
            team = self.conn.execute(
                "SELECT name FROM game_teams WHERE id = ? AND game_id = ?",
                (team_id, game_id),
            ).fetchone()
            label = str((team or {}).get("name") or "").strip()
            if not label or label == "Class":
                return None
            proposal = self.conn.execute(
                """
                SELECT name FROM team_name_proposals
                WHERE game_id = ? AND student_id = ?
                """,
                (game_id, int(student_id)),
            ).fetchone()
            vote = self.conn.execute(
                """
                SELECT name_key FROM team_name_votes
                WHERE game_id = ? AND student_id = ?
                """,
                (game_id, int(student_id)),
            ).fetchone()
            options = self._tally_team_name_options(game_id, team_id)
            tentative = options[0]["name"] if options else label
            my_proposal = str(proposal["name"]).strip() if proposal else ""
            my_vote = ""
            if vote is not None:
                key = str(vote["name_key"])
                match = next(
                    (row["name"] for row in options if team_name_option_key(row["name"]) == key),
                    "",
                )
                my_vote = match or key
            return {
                "open": True,
                "team_id": team_id,
                "team_name": label,
                "tentative": tentative,
                "my_proposal": my_proposal,
                "my_vote": my_vote,
                "can_propose": not bool(my_proposal),
                "options": options,
            }

    def propose_team_name(
        self, class_id: int, student_id: int, name: str
    ) -> dict[str, Any]:
        """Record this student's one team-name option and vote for it if needed.

        Args:
            class_id: Classes primary key.
            student_id: Roster student id.
            name: Proposed team name.

        Returns:
            Updated student poll payload.

        Raises:
            ValueError: Empty name, already proposed, or poll closed.
        """
        cleaned = normalize_team_name_option(name)
        if not cleaned:
            raise ValueError("Enter a team name.")
        key = team_name_option_key(cleaned)
        with self._lock:
            open_game = self.conn.execute(
                """
                SELECT id, team_names_approved FROM games
                WHERE class_id = ? AND status != 'ended'
                ORDER BY id DESC LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
            if open_game is None:
                raise ValueError("No live game is running.")
            if int(open_game["team_names_approved"] or 0):
                raise ValueError("Team names are already approved.")
            game_id = int(open_game["id"])
            team_id = self._student_team_id(game_id, int(student_id))
            if team_id is None:
                raise ValueError("Join a team before naming it.")
            existing = self.conn.execute(
                """
                SELECT name FROM team_name_proposals
                WHERE game_id = ? AND student_id = ?
                """,
                (game_id, int(student_id)),
            ).fetchone()
            if existing is not None:
                raise ValueError("You already submitted a name.")
            now = self._now()
            self.conn.execute(
                """
                INSERT INTO team_name_proposals (game_id, team_id, student_id, name, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (game_id, team_id, int(student_id), cleaned, now),
            )
            voted = self.conn.execute(
                """
                SELECT 1 FROM team_name_votes
                WHERE game_id = ? AND student_id = ?
                """,
                (game_id, int(student_id)),
            ).fetchone()
            if voted is None:
                self.conn.execute(
                    """
                    INSERT INTO team_name_votes
                        (game_id, team_id, student_id, name_key, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (game_id, team_id, int(student_id), key, now),
                )
            self.conn.commit()
        poll = self.student_team_name_poll(class_id, student_id)
        if poll is None:
            raise ValueError("Team name poll is closed.")
        return poll

    def vote_team_name(
        self, class_id: int, student_id: int, name: str
    ) -> dict[str, Any]:
        """Cast or change this student's one vote for a proposed team name.

        Args:
            class_id: Classes primary key.
            student_id: Roster student id.
            name: Option to vote for.

        Returns:
            Updated student poll payload.
        """
        cleaned = normalize_team_name_option(name)
        key = team_name_option_key(cleaned)
        if not key:
            raise ValueError("Pick a team name to vote for.")
        with self._lock:
            open_game = self.conn.execute(
                """
                SELECT id, team_names_approved FROM games
                WHERE class_id = ? AND status != 'ended'
                ORDER BY id DESC LIMIT 1
                """,
                (int(class_id),),
            ).fetchone()
            if open_game is None:
                raise ValueError("No live game is running.")
            if int(open_game["team_names_approved"] or 0):
                raise ValueError("Team names are already approved.")
            game_id = int(open_game["id"])
            team_id = self._student_team_id(game_id, int(student_id))
            if team_id is None:
                raise ValueError("Join a team before voting.")
            known = self.conn.execute(
                """
                SELECT 1 FROM team_name_proposals
                WHERE game_id = ? AND team_id = ? AND lower(trim(name)) = ?
                """,
                (game_id, team_id, key),
            ).fetchone()
            if known is None:
                raise ValueError("That name is not on the ballot yet.")
            now = self._now()
            self.conn.execute(
                """
                INSERT INTO team_name_votes
                    (game_id, team_id, student_id, name_key, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(game_id, student_id) DO UPDATE SET
                    team_id = excluded.team_id,
                    name_key = excluded.name_key,
                    created_at = excluded.created_at
                """,
                (game_id, team_id, int(student_id), key, now),
            )
            self.conn.commit()
        poll = self.student_team_name_poll(class_id, student_id)
        if poll is None:
            raise ValueError("Team name poll is closed.")
        return poll

    def start_meet_teams(self, class_id: int, minutes: int = 3) -> dict[str, Any]:
        """Start the Meet the Teams overlay timer after teams are assigned.

        Sets ``overlay_phase`` to ``meet_teams`` and exposes ``round_title`` /
        ``round_ends_at_ms`` on the scoreboard for the live Zoom strip.

        Args:
            class_id: Classes primary key.
            minutes: Countdown length (clamped 1–30). Default 3.

        Returns:
            Updated game state.

        Raises:
            ValueError: When teams are not assigned yet.
        """
        minutes_i = max(1, min(30, int(minutes) if minutes is not None else 3))
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"names", "rounds"}:
                raise ValueError("Meet the Teams after teams have been assigned")
            n_teams = self.conn.execute(
                "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                (game["id"],),
            ).fetchone()
            if int(n_teams["n"]) < 2:
                raise ValueError("Create at least two teams before Meet the Teams")
            started_at, duration_sec = self._transition_clock(
                game, self._now(), minutes_i * 60
            )
            self.conn.execute(
                """
                UPDATE games
                SET overlay_phase = 'meet_teams',
                    round_started_at = ?,
                    round_duration_sec = ?,
                    current_round = 0
                WHERE id = ?
                """,
                (started_at, duration_sec, int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def mark_meet_teams_phase(self, class_id: int) -> None:
        """Show the Meet the Teams prompt without writing the countdown.

        ``start_meet_teams`` also replaces the SessionTimer. Entering
        Meet only needs ``overlay_phase``, and only once two teams exist.
        A held or running clock stays. Fewer than two teams leaves the phase.

        Args:
            class_id: Classes primary key.

        Raises:
            KeyError: This class has no game row.
        """
        with self._lock:
            game = self._game_row(class_id)
            n_teams = self.conn.execute(
                "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                (int(game["id"]),),
            ).fetchone()
            if int(n_teams["n"]) < 2:
                return
            self.conn.execute(
                "UPDATE games SET overlay_phase = 'meet_teams' WHERE id = ?",
                (int(game["id"]),),
            )
            self.conn.commit()

    def _timer_held(self, game) -> bool:
        """True when the teacher owns the one shared countdown.

        Explicit Start, Pause, Resume, and Restart set ``games.timer_held``.
        Stop clears it. The flag marks ownership of the existing clock. It
        is not a second timer and it does not store a second deadline.

        Args:
            game: Current games row.

        Returns:
            Whether round and group transitions must leave the clock columns.
        """
        try:
            return int(game["timer_held"] or 0) == 1
        except (KeyError, TypeError, ValueError, IndexError):
            return False

    def _transition_clock(self, game, started_at, duration_sec):
        """Clock columns to store for a round or group transition.

        A held teacher timer keeps its start and stored duration, including
        a paused remainder (start is NULL) and an expired countdown. An
        unheld clock takes the caller's round or overlay timing so an idle
        Start Round still applies the plan.

        Args:
            game: Current games row.
            started_at: Start timestamp the transition would apply.
            duration_sec: Duration in seconds the transition would apply.

        Returns:
            ``(round_started_at, round_duration_sec)`` to write.
        """
        if self._timer_held(game):
            return game["round_started_at"], game["round_duration_sec"]
        return started_at, int(duration_sec)

    def start_session_timer(self, class_id: int, minutes: int = 3) -> dict[str, Any]:
        """Start a stage-independent countdown without changing overlay phase.

        Creates an open game via ``begin_game`` when none exists so JOIN
        and individual MEET can use the same SessionTimer chrome. Sets
        ``timer_held`` so a later Start Round or group transition keeps
        this countdown.

        Args:
            class_id: Classes primary key.
            minutes: Countdown length (clamped 1–30). Default 3.

        Returns:
            Updated game state.
        """
        minutes_i = max(1, min(30, int(minutes) if minutes is not None else 3))
        try:
            game = self._game_row(class_id)
        except KeyError:
            self.begin_game(class_id)
            game = self._game_row(class_id)
        with self._lock:
            self.conn.execute(
                """
                UPDATE games
                SET round_started_at = ?,
                    round_duration_sec = ?,
                    timer_held = 1
                WHERE id = ?
                """,
                (self._now(), minutes_i * 60, int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def stop_session_timer(self, class_id: int) -> dict[str, Any]:
        """Clear the session countdown to idle and release teacher hold.

        This is the explicit Stop control. It is not pause and it is not
        called when the page changes. ``timer_held`` returns to 0 so a
        later round plan can supply its own duration.

        Args:
            class_id: Classes primary key.

        Returns:
            Updated game state, or an empty game payload when none exists.
        """
        try:
            game = self._game_row(class_id)
        except KeyError:
            return {"ok": True, "game": {}}
        with self._lock:
            self.conn.execute(
                """
                UPDATE games
                SET round_started_at = NULL,
                    round_duration_sec = NULL,
                    timer_held = 0
                WHERE id = ?
                """,
                (int(game["id"]),),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def pause_round_timer(self, class_id: int) -> dict[str, Any]:
        """Freeze the active Meet / round countdown at its remaining time.

        Stores remaining seconds in ``round_duration_sec`` and clears
        ``round_started_at`` so clients show a paused clock.

        Args:
            class_id: Classes primary key.

        Returns:
            Updated game state.

        Raises:
            ValueError: When no running timer is active.
        """
        with self._lock:
            game = dict(self._game_row(class_id))
            started = game.get("round_started_at")
            duration = game.get("round_duration_sec")
            if not started or not duration:
                raise ValueError("No running timer to pause")
            remaining = round_remaining_sec(str(started), int(duration))
            self.conn.execute(
                """
                UPDATE games
                SET round_started_at = NULL,
                    round_duration_sec = ?,
                    timer_held = 1
                WHERE id = ?
                """,
                (max(0, remaining), int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def resume_round_timer(self, class_id: int) -> dict[str, Any]:
        """Resume a paused Meet / round countdown from frozen remaining.

        Args:
            class_id: Classes primary key.

        Returns:
            Updated game state.

        Raises:
            ValueError: When the timer is not paused with remaining time.
        """
        with self._lock:
            game = dict(self._game_row(class_id))
            started = game.get("round_started_at")
            duration = game.get("round_duration_sec")
            if started:
                raise ValueError("Timer is already running")
            if not duration or int(duration) <= 0:
                raise ValueError("No paused timer to resume")
            self.conn.execute(
                """
                UPDATE games
                SET round_started_at = ?,
                    timer_held = 1
                WHERE id = ?
                """,
                (self._now(), int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def set_paused_timer_minutes(self, class_id: int, minutes: int) -> dict[str, Any]:
        """Set remaining session/Meet countdown to N integer minutes while paused.

        Stores ``minutes * 60`` in ``round_duration_sec`` without starting
        the clock. The timer must already be paused with remaining time.

        Args:
            class_id: Classes primary key.
            minutes: Remaining whole minutes (clamped 1–30).

        Returns:
            Updated game state.

        Raises:
            ValueError: When the timer is running, or there is no paused
                remaining time to update.
        """
        minutes_i = max(1, min(30, int(minutes)))
        with self._lock:
            game = dict(self._game_row(class_id))
            if game.get("round_started_at"):
                raise ValueError("Pause the timer before changing remaining time")
            duration = game.get("round_duration_sec")
            if not duration or int(duration) <= 0:
                raise ValueError("No paused timer to update")
            self.conn.execute(
                """
                UPDATE games
                SET round_duration_sec = ?,
                    timer_held = 1
                WHERE id = ?
                """,
                (minutes_i * 60, int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def start_anticipation(self, class_id: int) -> dict[str, Any]:
        """Signal the live overlay to run the pre-rounds anticipation sequence.

        Args:
            class_id: Classes primary key.

        Returns:
            Updated game state.

        Raises:
            ValueError: When the game is not on the rounds setup step.
        """
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] not in {"names", "rounds"}:
                raise ValueError("Anticipation starts from the Rounds setup step")
            n_teams = self.conn.execute(
                "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                (game["id"],),
            ).fetchone()
            if int(n_teams["n"]) < 2:
                raise ValueError("Create teams before anticipation")
            started_at, duration_sec = self._transition_clock(game, self._now(), 120)
            self.conn.execute(
                """
                UPDATE games
                SET status = 'rounds',
                    overlay_phase = 'anticipation',
                    round_started_at = ?,
                    round_duration_sec = ?,
                    current_round = 0
                WHERE id = ?
                """,
                (started_at, duration_sec, int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def _game_is_individual_tracking(self, game_id: int) -> bool:
        """True when the game has a single Class team (individual tracking).

        Args:
            game_id: Games primary key.

        Returns:
            Whether this is individual (not multi-team) tracking.
        """
        rows = self.conn.execute(
            """
            SELECT name FROM game_teams
            WHERE game_id = ?
            ORDER BY sort_order, id
            """,
            (int(game_id),),
        ).fetchall()
        return len(rows) == 1 and str(rows[0]["name"] or "") == "Class"

    def _require_open_only_rounds(
        self, plan: list[dict[str, Any]], *, individual: bool
    ) -> None:
        """Reject Formative and Break kinds for individual tracking.

        Open Question and Team Challenge are allowed. Formative and Break stay
        restricted in individual (Class) tracking.

        Args:
            plan: Normalized rounds plan.
            individual: Whether the game is individual Class-team tracking.

        Raises:
            ValueError: When individual tracking includes a forbidden kind.
        """
        if not individual:
            return
        allowed = {"open", "challenge"}
        for row in plan:
            kind = str(row.get("kind") or "")
            if kind not in allowed:
                raise ValueError(
                    "Individual tracking only supports Open Question and Team Challenge rounds"
                )

    def start_live_with_rounds(
        self, class_id: int, rounds: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Start live scoring from the rounds setup step.

        Typically called with a single Round 1 entry; later rounds are appended
        via :meth:`append_and_start_round`. Duplicate kinds and Break are allowed
        for team tracking. Individual tracking allows Open Question and Team
        Challenge. If the game is already live, returns current state.

        Args:
            class_id: Classes primary key.
            rounds: Teacher rounds plan (1+ entries with lengths; optional titles).

        Returns:
            Live game state.
        """
        plan = normalize_rounds_config(rounds)
        with self._lock:
            game = self._game_row(class_id)
            if str(game["status"] or "") == "live":
                return self._return_game_state(class_id)
            if game["status"] not in {"names", "rounds"}:
                raise ValueError("Set up rounds after teams are created")
            n_teams = self.conn.execute(
                "SELECT COUNT(*) AS n FROM game_teams WHERE game_id = ?",
                (game["id"],),
            ).fetchone()
            if int(n_teams["n"]) < 1:
                raise ValueError("Create teams before starting rounds")
            individual = self._game_is_individual_tracking(int(game["id"]))
            self._require_open_only_rounds(plan, individual=individual)
            first = plan[0]
            started_at, duration_sec = self._transition_clock(
                game, self._now(), int(first["duration_sec"])
            )
            self.conn.execute(
                """
                UPDATE games
                SET status = 'live',
                    overlay_phase = NULL,
                    current_round = 1,
                    round_started_at = ?,
                    round_duration_sec = ?,
                    rounds_json = ?
                WHERE id = ?
                """,
                (
                    started_at,
                    duration_sec,
                    json.dumps(plan),
                    int(game["id"]),
                ),
            )
            # Team game scoreboard only — individual Class tracking stays off ESPN.
            self._set_scoreboard_game(None if individual else int(game["id"]))
            self.conn.commit()
        return self._return_game_state(class_id)

    def start_ungamified_live(
        self, class_id: int, *, go_live: bool = True
    ) -> dict[str, Any]:
        """Create the Class team for individual tracking; optionally go live.

        Present students (or the whole roster if none are marked) sit on a
        single team named Class. When ``go_live`` is False, the game parks on
        ``rounds`` so Start Round can begin an Open Question (same path as
        team tracking). When True, goes live with one Open Question round.
        The scoreboard is never opened for individual tracking.

        Args:
            class_id: Classes primary key.
            go_live: When False, stay on rounds setup; when True, start live.

        Returns:
            Game state with status ``rounds`` or ``live``.
        """
        with self._lock:
            game = self._game_row(class_id)
            if go_live and game["status"] == "live":
                return self._return_game_state(class_id, game_id=int(game["id"]))
            if not go_live and game["status"] == "rounds" and self._game_is_individual_tracking(
                int(game["id"])
            ):
                return self._return_game_state(class_id, game_id=int(game["id"]))
            if game["status"] not in {"attendance", "teams", "names", "rounds"}:
                raise ValueError("Start scoring after attendance is marked")
            session_id = int(game["session_id"])
            present_rows = self.conn.execute(
                """
                SELECT student_id FROM session_scores
                WHERE session_id = ? AND present = 1
                """,
                (session_id,),
            ).fetchall()
            present_ids = [int(r["student_id"]) for r in present_rows]
            if not present_ids:
                present_ids = [
                    int(r["id"])
                    for r in self.conn.execute(
                        "SELECT id FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0 ORDER BY id",
                        (class_id,),
                    ).fetchall()
                ]
                for sid in present_ids:
                    self.conn.execute(
                        """
                        UPDATE session_scores SET present = 1
                        WHERE session_id = ? AND student_id = ?
                        """,
                        (session_id, sid),
                    )
            if not present_ids:
                raise ValueError("Mark at least one student present")
            game_id = int(game["id"])
            self.conn.execute("DELETE FROM game_memberships WHERE game_id = ?", (game_id,))
            self.conn.execute("DELETE FROM team_buckets WHERE game_id = ?", (game_id,))
            self.conn.execute("DELETE FROM game_teams WHERE game_id = ?", (game_id,))
            cur = self.conn.execute(
                """
                INSERT INTO game_teams (game_id, name, color, sort_order)
                VALUES (?, ?, ?, ?)
                """,
                (game_id, "Class", color_for_team(0), 0),
            )
            team_id = int(cur.lastrowid)
            self.conn.execute(
                "INSERT INTO team_buckets (game_id, team_id, points) VALUES (?, ?, 0)",
                (game_id, team_id),
            )
            for sid in present_ids:
                self.conn.execute(
                    """
                    INSERT INTO game_memberships (game_id, team_id, student_id)
                    VALUES (?, ?, ?)
                    """,
                    (game_id, team_id, sid),
                )
            open_only = normalize_rounds_config(
                [{"kind": "open", "minutes": 20}]
            )
            if go_live:
                first = open_only[0]
                started_at, duration_sec = self._transition_clock(
                    game, self._now(), int(first["duration_sec"])
                )
                self.conn.execute(
                    """
                    UPDATE games
                    SET status = 'live',
                        overlay_phase = NULL,
                        current_round = 1,
                        round_started_at = ?,
                        round_duration_sec = ?,
                        rounds_json = ?
                    WHERE id = ?
                    """,
                    (
                        started_at,
                        duration_sec,
                        json.dumps(open_only),
                        game_id,
                    ),
                )
            else:
                # Keep a SessionTimer that is already running or paused.
                # Forming the single Class team is not a reason to clear it.
                self.conn.execute(
                    """
                    UPDATE games
                    SET status = 'rounds',
                        overlay_phase = NULL,
                        current_round = 0,
                        rounds_json = ?
                    WHERE id = ?
                    """,
                    (json.dumps(open_only), game_id),
                )
            self._set_scoreboard_game(None)
            self.conn.commit()
        return self._return_game_state(class_id)

    def add_late_student(
        self,
        class_id: int,
        student_id: int,
        team_id: int,
    ) -> dict[str, Any]:
        """Put an absent roster student on a live team at zero points.

        Marks them present for this lesson and inserts a membership.
        Does not change the ESPN team-only bucket or other students.

        Args:
            class_id: Classes primary key.
            student_id: Students primary key on this roster.
            team_id: Existing team in the live game.

        Returns:
            Updated game state.
        """
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] != "live":
                raise ValueError("Add a late student during a live game")
            student = self.conn.execute(
                "SELECT id FROM students WHERE id = ? AND class_id = ?",
                (student_id, class_id),
            ).fetchone()
            if student is None:
                raise KeyError(f"student {student_id}")
            team = self.conn.execute(
                "SELECT id FROM game_teams WHERE id = ? AND game_id = ?",
                (team_id, int(game["id"])),
            ).fetchone()
            if team is None:
                raise KeyError(f"team {team_id}")
            already = self.conn.execute(
                """
                SELECT student_id FROM game_memberships
                WHERE game_id = ? AND student_id = ?
                """,
                (int(game["id"]), student_id),
            ).fetchone()
            if already:
                raise ValueError("That student is already on a team")
            session_id = int(game["session_id"])
            score = self.conn.execute(
                """
                SELECT present FROM session_scores
                WHERE session_id = ? AND student_id = ?
                """,
                (session_id, student_id),
            ).fetchone()
            if score is not None and int(score["present"] or 0):
                raise ValueError("That student is already marked present")
            if score is None:
                self.conn.execute(
                    """
                    INSERT INTO session_scores (
                        session_id, student_id, present, late,
                        points, points_r1, points_r2, points_r3
                    )
                    VALUES (?, ?, 1, 1, 0, 0, 0, 0)
                    """,
                    (session_id, student_id),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE session_scores
                    SET present = 1, late = 1, points = 0,
                        points_r1 = 0, points_r2 = 0, points_r3 = 0
                    WHERE session_id = ? AND student_id = ?
                    """,
                    (session_id, student_id),
                )
            self.conn.execute(
                """
                INSERT INTO game_memberships (game_id, team_id, student_id)
                VALUES (?, ?, ?)
                """,
                (int(game["id"]), team_id, student_id),
            )
            self._snapshot_team_lock_unlocked(int(class_id))
            self.conn.commit()
        return self._return_game_state(class_id)

    def start_round(self, class_id: int, round_number: int) -> dict[str, Any]:
        """Advance the live game to the next configured round.

        Only the next round in the teacher plan can be started. The timer
        hitting 0:00 does not advance the round.

        Args:
            class_id: Classes primary key.
            round_number: 1-based index into the configured rounds list.

        Returns:
            Updated game state. A held teacher timer keeps its countdown.
            Otherwise this round's plan supplies a fresh countdown.
        """
        target = int(round_number)
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] != "live":
                raise ValueError("Rounds start after Create Teams")
            plan = rounds_from_game_row(game)
            if target < 2 or target > len(plan):
                raise ValueError(f"round must be between 2 and {len(plan)}")
            current = int(game["current_round"] or 1)
            if target != current + 1:
                raise ValueError(f"Cannot skip to round {target}")
            nxt = plan[target - 1]
            started_at, duration_sec = self._transition_clock(
                game, self._now(), int(nxt["duration_sec"])
            )
            self.conn.execute(
                """
                UPDATE games
                SET current_round = ?,
                    round_started_at = ?,
                    round_duration_sec = ?
                WHERE id = ?
                """,
                (target, started_at, duration_sec, int(game["id"])),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def append_and_start_round(
        self, class_id: int, round_spec: dict[str, Any]
    ) -> dict[str, Any]:
        """Append one round to the live plan and start it immediately.

        Used by the sequential staff accordion (Add Round → Start Round N).
        The new entry may duplicate a prior kind or be a titled Break.

        Args:
            class_id: Classes primary key.
            round_spec: ``{kind, minutes|duration_sec, title?}`` for the next round.

        Returns:
            Updated live game state on the new round.

        Raises:
            ValueError: When the game is not live or the spec is invalid.
        """
        if not isinstance(round_spec, dict):
            raise ValueError("round must be an object")
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] != "live":
                raise ValueError("Add rounds while the class is live")
            plan = rounds_from_game_row(game)
            current = int(game["current_round"] or 1)
            if current != len(plan):
                raise ValueError("Finish or stay on the latest round before adding another")
            individual = self._game_is_individual_tracking(int(game["id"]))
            new_plan = normalize_rounds_config([*plan, round_spec])
            self._require_open_only_rounds(new_plan, individual=individual)
            target = len(new_plan)
            nxt = new_plan[target - 1]
            started_at, duration_sec = self._transition_clock(
                game, self._now(), int(nxt["duration_sec"])
            )
            self.conn.execute(
                """
                UPDATE games
                SET current_round = ?,
                    round_started_at = ?,
                    round_duration_sec = ?,
                    rounds_json = ?
                WHERE id = ?
                """,
                (
                    target,
                    started_at,
                    duration_sec,
                    json.dumps(new_plan),
                    int(game["id"]),
                ),
            )
            self.conn.commit()
        return self._return_game_state(class_id)

    def _append_log(self, session_id: int, record: dict[str, Any]) -> Path:
        """Append one JSONL scoring action under ``data/logs/``.

        Args:
            session_id: Sessions primary key.
            record: JSON-serializable log object.

        Returns:
            Path to the log file.
        """
        path = self.logs_dir / f"session-{session_id}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return path

    def _team_member_ids(self, game_id: int, team_id: int) -> list[int]:
        """Present members of a team, stable order for split remainder.

        Args:
            game_id: Games primary key.
            team_id: Game teams primary key.
        """
        rows = self.conn.execute(
            """
            SELECT m.student_id AS student_id
            FROM game_memberships m
            JOIN students s ON s.id = m.student_id
            WHERE m.game_id = ? AND m.team_id = ?
            ORDER BY s.last_display, s.first_name, s.id
            """,
            (game_id, team_id),
        ).fetchall()
        return [int(r["student_id"]) for r in rows]

    def _credit_student(
        self, session_id: int, student_id: int, amount: float, round_n: int = 1
    ) -> None:
        """Add ``amount`` to a present student's credited session score.

        Writes both the matching ``points_rN`` bucket and ``points`` (the sum).
        Team-only buckets never call this method.

        Args:
            session_id: Sessions primary key.
            student_id: Students primary key.
            amount: Signed points (stored to one decimal place).
            round_n: Current round 1–3; credits ``points_r1`` / ``points_r2`` /
                ``points_r3``.
        """
        credit = as_points(amount)
        n = int(round_n)
        if n not in (1, 2, 3):
            raise ValueError("round must be 1, 2, or 3")
        col = f"points_r{n}"
        cur = self.conn.execute(
            f"""
            UPDATE session_scores
            SET points = ROUND(points + ?, 1),
                {col} = ROUND({col} + ?, 1)
            WHERE session_id = ? AND student_id = ? AND present = 1
            """,
            (credit, credit, session_id, student_id),
        )
        if cur.rowcount != 1:
            raise KeyError(f"student {student_id} is not present this session")

    def _bump_team_bucket(self, game_id: int, team_id: int, amount: float) -> None:
        """Add ``amount`` to the persisted team-only bucket.

        Args:
            game_id: Games primary key.
            team_id: Game teams primary key.
            amount: Points (team awards are positive; stored to one decimal).
        """
        self.conn.execute(
            """
            UPDATE team_buckets
            SET points = ROUND(points + ?, 1)
            WHERE game_id = ? AND team_id = ?
            """,
            (as_points(amount), game_id, team_id),
        )

    def _insert_event(
        self,
        *,
        session_id: int,
        game_id: int,
        seq: int,
        to_kind: str,
        to_id: int,
        amount: int,
        team_rule: str | None,
        round_n: int = 1,
    ) -> dict[str, Any]:
        """Append an immutable point event and a JSONL line.

        Args:
            session_id: Sessions primary key.
            game_id: Games primary key.
            seq: Monotonic per-game sequence.
            to_kind: ``student`` or ``team``.
            to_id: Student or team id.
            amount: Signed amount.
            team_rule: Team credit rule, or None for individual events.
            round_n: Round the award belongs to (1–3).

        Returns:
            The log record written to JSONL.
        """
        ts = self._now()
        n = int(round_n) if int(round_n) in (1, 2, 3) else 1
        self.conn.execute(
            """
            INSERT INTO point_events (
                session_id, game_id, seq, ts, from_kind, from_id,
                to_kind, to_id, amount, team_rule, "round"
            )
            VALUES (?, ?, ?, ?, 'teacher', NULL, ?, ?, ?, ?, ?)
            """,
            (session_id, game_id, seq, ts, to_kind, to_id, amount, team_rule, n),
        )
        record = {
            "ts": ts,
            "seq": seq,
            "from": "teacher",
            "to_kind": to_kind,
            "to": to_id,
            "amount": amount,
            "team_rule": team_rule,
            "round": n,
        }
        log_path = self._append_log(session_id, record)
        self.conn.execute(
            "UPDATE sessions SET log_path = ? WHERE id = ?",
            (str(log_path), session_id),
        )
        return record

    def award_points(
        self,
        class_id: int,
        *,
        kind: str,
        target_id: int,
        amount: int,
        team_rule: str | None = None,
        label: str | None = None,
        member_ids: Iterable[int] | None = None,
        reverse: bool = False,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Apply a teacher award as an immutable event plus live caches.

        Individual awards change that student's credited score and the team's
        ESPN total. Team awards always add ``amount`` to the team total, then
        credit members according to ``team_rule``:

        * ``each_member`` — every member's credited score += amount
        * ``split_members`` — each member gets ``round(amount / n, 1)``;
          leftover tenths go on the team bucket so the ESPN total stays
          the full award
        * ``team_only`` — team bucket only; individuals unchanged
          (also used for a −5 team penalty)

        Positive team awards need a rule. A negative team award must use
        ``team_only``. Individual awards may be negative.
        Future TODO: students awarding points to one another.

        Args:
            class_id: Classes primary key.
            kind: ``student`` or ``team``.
            target_id: Student id or team id.
            amount: Signed integer (negative team awards require ``team_only``).
            team_rule: Required for team awards.
            label: Optional human action label (Open Question chips) stored on
                ``last_event`` for overlay/feedback.
            member_ids: Team awards only: credit just these members (LMS
                MCK-185 "Score teams": members seen present while a group
                rank was open). Others on the team get nothing. On a forward
                award the list is narrowed to current team members; on a
                ``reverse`` it is used as given, so a reversal undoes exactly
                the members the original award credited.
            reverse: Team awards only: undo an earlier award of ``-amount``
                with the same rule and ``member_ids`` (``amount`` negative,
                any rule). Split shares are recomputed from the same members,
                so the reversal cancels the original to the tenth.
            commit: False leaves the write in the caller's open transaction
                (LMS MCK-185 "Score teams": reverse + re-apply + claim commit
                together, or not at all).

        Returns:
            Updated game state (includes last_event for the scoreboard).
        """
        if amount == 0:
            raise ValueError("Amount cannot be 0")
        if kind not in {"student", "team"}:
            raise ValueError("kind must be student or team")
        if kind == "team":
            rule = (team_rule or "").strip()
            if rule not in TEAM_RULES:
                raise ValueError(
                    "Team awards need a rule: each_member, split_members, or team_only"
                )
            if amount < 0 and rule != "team_only" and not reverse:
                raise ValueError("Team penalties must use the team-only bucket")
        else:
            rule = None
            if member_ids is not None or reverse:
                raise ValueError("member_ids and reverse are for team awards")
        action_label = (label or "").strip() or None
        with self._lock:
            game = self._game_row(class_id)
            if str(game["status"] or "") in {"ended", "template"}:
                raise ValueError("Scoring is closed")
            game_id = int(game["id"])
            session_id = int(game["session_id"])
            seq = int(game["event_seq"] or 0) + 1
            round_n = int(game["current_round"] or 1)
            plan = rounds_from_game_row(game)
            if 1 <= round_n <= len(plan):
                active = plan[round_n - 1]
                if active.get("bucket") is None or str(active.get("kind") or "") == "break":
                    raise ValueError("Break rounds do not accept scores")
                score_bucket = int(active["bucket"])
            else:
                score_bucket = 1 if round_n not in (1, 2, 3) else round_n
            last_event: dict[str, Any]
            if kind == "student":
                member = self.conn.execute(
                    """
                    SELECT team_id FROM game_memberships
                    WHERE game_id = ? AND student_id = ?
                    """,
                    (game_id, target_id),
                ).fetchone()
                student = self.conn.execute(
                    "SELECT first_name FROM students WHERE id = ?",
                    (target_id,),
                ).fetchone()
                first_name = str(student["first_name"] if student else "").strip()
                signed = f"+{amount}" if amount > 0 else str(amount)
                if member is None:
                    self._credit_student(session_id, target_id, amount, score_bucket)
                    default_label = f"{first_name} {signed}".strip() or signed
                    last_event = {
                        "kind": "student",
                        "student_id": target_id,
                        "first_name": first_name,
                        "team_id": None,
                        "team_name": "",
                        "amount": amount,
                        "team_rule": None,
                        "celebrate": amount > 0,
                        "label": action_label or default_label,
                        "action_label": action_label,
                    }
                else:
                    self._credit_student(session_id, target_id, amount, score_bucket)
                    team = dict(
                        self.conn.execute(
                            "SELECT * FROM game_teams WHERE id = ?",
                            (member["team_id"],),
                        ).fetchone()
                    )
                    default_label = (
                        f"{first_name} {signed}".strip() or f"{team['name']} {signed}"
                    )
                    last_event = {
                        "kind": "student",
                        "student_id": target_id,
                        "first_name": first_name,
                        "team_id": int(team["id"]),
                        "team_name": team["name"],
                        "amount": amount,
                        "team_rule": None,
                        "celebrate": amount > 0,
                        "label": action_label or default_label,
                        "action_label": action_label,
                    }
                self._insert_event(
                    session_id=session_id,
                    game_id=game_id,
                    seq=seq,
                    to_kind="student",
                    to_id=target_id,
                    amount=amount,
                    team_rule=None,
                    round_n=round_n,
                )
            else:
                team_row = self.conn.execute(
                    "SELECT * FROM game_teams WHERE id = ? AND game_id = ?",
                    (target_id, game_id),
                ).fetchone()
                if team_row is None:
                    raise KeyError(f"team {target_id}")
                team_members = self._team_member_ids(game_id, target_id)
                if member_ids is None:
                    members = team_members
                elif reverse:
                    members = [int(sid) for sid in member_ids]
                else:
                    wanted = {int(sid) for sid in member_ids}
                    members = [sid for sid in team_members if sid in wanted]
                if rule == "each_member":
                    for sid in members:
                        self._credit_student(session_id, sid, amount, score_bucket)
                elif rule == "split_members":
                    if members or member_ids is None:
                        shares = split_amount(abs(amount), len(members))
                        if amount < 0:
                            shares = [-share for share in shares]
                    else:
                        shares = []
                    for sid, share in zip(members, shares, strict=True):
                        if share:
                            self._credit_student(session_id, sid, share, score_bucket)
                    remainder = as_points(amount - sum(shares))
                    if remainder:
                        self._bump_team_bucket(game_id, target_id, remainder)
                else:
                    self._bump_team_bucket(game_id, target_id, amount)
                signed = f"+{amount}" if amount > 0 else str(amount)
                if rule == "team_only" and amount > 0:
                    caption = f"Small Team Bonus {signed}"
                else:
                    caption = f"{team_row['name']} {signed}"
                last_event = {
                    "kind": "team",
                    "team_id": target_id,
                    "team_name": team_row["name"],
                    "amount": amount,
                    "team_rule": rule,
                    "celebrate": amount > 0,
                    "caption": caption,
                    "label": action_label or caption,
                    "action_label": action_label,
                }
                self._insert_event(
                    session_id=session_id,
                    game_id=game_id,
                    seq=seq,
                    to_kind="team",
                    to_id=target_id,
                    amount=amount,
                    team_rule=rule,
                    round_n=round_n,
                )
            self.conn.execute(
                """
                UPDATE games
                SET event_seq = ?, last_event_json = ?
                WHERE id = ?
                """,
                (seq, json.dumps(last_event), game_id),
            )
            if commit:
                self.conn.commit()
        return self._return_game_state(class_id)

    def end_game(
        self, class_id: int, meeting_date: date | None = None
    ) -> dict[str, Any]:
        """Close the live game; keep events, team scores, and credited cells.

        Individual credited scores are already on ``session_scores``. Team
        buckets and memberships stay so the session remains inspectable.
        Dashboard cells show credited scores only (not a blended formula).

        When ``meeting_date`` is provided, the session column is retargeted to
        that calendar day before ending so A&P grids land on the picker date
        (not “today” or a stale setup default).

        Args:
            class_id: Classes primary key.
            meeting_date: Optional teacher-chosen class date for the column.

        Returns:
            ``{ok, class_id, session_id, log_path, meeting_date}``.
        """
        with self._lock:
            game = self._game_row(class_id)
            if game["status"] != "live":
                raise ValueError("End Game is only available during a live game")
            session_id = int(game["session_id"])
            game_id = int(game["id"])
            if meeting_date is not None:
                cls = self.get_class(class_id)
                meeting = datetime.combine(
                    meeting_date, parse_time_label(cls["time"])
                )
                header = self._label_for_meeting(
                    class_id, cls, meeting, exclude_id=session_id
                )
                self.conn.execute(
                    """
                    UPDATE sessions
                    SET starts_at = ?, header_label = ?
                    WHERE id = ?
                    """,
                    (meeting.isoformat(), header, session_id),
                )
            log_path = self.logs_dir / f"session-{session_id}.jsonl"
            log_path.touch(exist_ok=True)
            self.conn.execute(
                """
                UPDATE sessions
                SET status = 'ended', log_path = ?
                WHERE id = ?
                """,
                (str(log_path), session_id),
            )
            self.conn.execute(
                "UPDATE games SET status = 'ended' WHERE id = ?", (game_id,)
            )
            self._set_scoreboard_game(game_id)
            self._clear_team_lock_unlocked(int(class_id))
            self.conn.commit()
            sess = self.conn.execute(
                "SELECT starts_at FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            ended_day = str(sess["starts_at"])[:10] if sess else None
        self._invalidate_student_game_memo(int(class_id), int(game_id))
        return {
            "ok": True,
            "class_id": class_id,
            "session_id": session_id,
            "log_path": str(log_path),
            "meeting_date": ended_day,
        }

    def game_state(self, class_id: int, game_id: int | None = None) -> dict[str, Any]:
        """Full teacher-game payload (setup or live).

        Team members include ``session_points`` (the lesson sum) plus
        ``points_r1`` / ``points_r2`` / ``points_r3`` for the teacher Now
        triple. Team-only ESPN buckets are not in those fields.

        During a student ``/state`` build, memo hits return a cached
        payload by reference. Treat it as read-only (no in-place mutation).

        Args:
            class_id: Classes primary key.
            game_id: Optional specific game (including just-ended).
        """
        try:
            from student_live_build_cache import memoized_game_state
        except ImportError:
            from lms.student_live_build_cache import memoized_game_state

        return memoized_game_state(
            int(class_id),
            game_id,
            lambda: self._build_game_state_uncached(class_id, game_id),
        )


    def _invalidate_student_game_memo(
        self, class_id: int, game_id: int | None = None
    ) -> None:
        """Drop in-flight student ``game_state`` memo entries after a write."""
        try:
            from student_live_build_cache import (
                invalidate_game_state,
                note_student_shared_cache_write,
            )
        except ImportError:
            from lms.student_live_build_cache import (
                invalidate_game_state,
                note_student_shared_cache_write,
            )
        invalidate_game_state(int(class_id), game_id)
        note_student_shared_cache_write(class_id=int(class_id))

    def _return_game_state(
        self, class_id: int, game_id: int | None = None
    ) -> dict[str, Any]:
        """Return fresh ``game_state`` after a mutation."""
        self._invalidate_student_game_memo(int(class_id), game_id)
        return self.game_state(class_id, game_id)

    def _build_game_state_uncached(
        self, class_id: int, game_id: int | None = None
    ) -> dict[str, Any]:
        """Build ``game_state`` without the per-student-poll memo (MCK-599)."""
        cls = self.get_class(class_id)
        with self._lock:
            game = dict(self._game_row(class_id, game_id=game_id))
            session = dict(
                self.conn.execute(
                    "SELECT * FROM sessions WHERE id = ?", (game["session_id"],)
                ).fetchone()
            )
            session["meeting_date"] = str(session["starts_at"])[:10]
            try:
                started = datetime.fromisoformat(str(session["starts_at"]))
                session["time"] = format_time_label(started.time())
            except ValueError:
                session["time"] = cls["time"]
            students = [
                dict(r)
                for r in self.conn.execute(
                    "SELECT * FROM students WHERE class_id = ? AND COALESCE(is_test_student, 0) = 0 ORDER BY last_display, first_name",
                    (class_id,),
                )
            ]
            scores = {
                int(r["student_id"]): {
                    "present": bool(r["present"]),
                    "late": bool(r["late"]),
                    "points": as_points(r["points"]),
                    "points_r1": as_points(r["points_r1"]),
                    "points_r2": as_points(r["points_r2"]),
                    "points_r3": as_points(r["points_r3"]),
                }
                for r in self.conn.execute(
                    """
                    SELECT student_id, present, late, points,
                           points_r1, points_r2, points_r3
                    FROM session_scores WHERE session_id = ?
                    """,
                    (session["id"],),
                )
            }
            teams = [
                dict(r)
                for r in self.conn.execute(
                    """
                    SELECT t.*, COALESCE(b.points, 0) AS bucket
                    FROM game_teams t
                    LEFT JOIN team_buckets b
                      ON b.team_id = t.id AND b.game_id = t.game_id
                    WHERE t.game_id = ?
                    ORDER BY t.sort_order
                    """,
                    (game["id"],),
                )
            ]
            memberships = [
                dict(r)
                for r in self.conn.execute(
                    """
                    SELECT student_id, team_id FROM game_memberships
                    WHERE game_id = ?
                    """,
                    (game["id"],),
                )
            ]
        totals = self.career_totals(class_id)
        self.attach_today_moods(class_id, students)
        hide_protected_student_fields(students)
        team_of = {int(m["student_id"]): int(m["team_id"]) for m in memberships}
        present_ids = [int(s["id"]) for s in students if scores.get(int(s["id"]), {}).get("present")]
        default_present = self.previous_present_ids(class_id, int(session["id"]))
        last_event = None
        if game.get("last_event_json"):
            try:
                last_event = json.loads(str(game["last_event_json"]))
            except json.JSONDecodeError:
                last_event = None
        round_info = self._round_fields(game)
        teams_out: list[dict[str, Any]] = []
        for team in teams:
            members = []
            individual_sum = 0.0
            for student in students:
                sid = int(student["id"])
                if team_of.get(sid) != int(team["id"]):
                    continue
                credited = member_round_points(scores.get(sid))
                individual_sum = as_points(individual_sum + credited["session_points"])
                members.append(
                    {
                        **student,
                        **credited,
                        "career_total": as_points(totals.get(sid, 0)),
                        "late": bool(scores.get(sid, {}).get("late")),
                    }
                )
            bucket = as_points(team["bucket"])
            teams_out.append(
                {
                    "id": int(team["id"]),
                    "name": team["name"],
                    "color": team["color"],
                    "sort_order": int(team["sort_order"]),
                    "bucket": bucket,
                    "individual_sum": individual_sum,
                    "score": as_points(individual_sum + bucket),
                    "members": members,
                }
            )
        return {
            "class": cls,
            "game": {
                "id": int(game["id"]),
                "status": game["status"],
                "session_id": int(game["session_id"]),
                # MCK-185 LOW-3: Quit + Begin can re-use a deleted game's id
                # (SQLite re-uses the top rowid), so pages tell games apart
                # by id plus start time.
                "created_at": str(game["created_at"] or ""),
                "event_seq": int(game["event_seq"] or 0),
                "last_event": last_event,
                "overlay_phase": str(game.get("overlay_phase") or "") or None,
                **round_info,
            },
            "session": session,
            "students": [
                {
                    **s,
                    "present": scores.get(int(s["id"]), {}).get("present", False),
                    "late": scores.get(int(s["id"]), {}).get("late", False),
                    **member_round_points(scores.get(int(s["id"]))),
                    "career_total": totals.get(int(s["id"]), 0),
                }
                for s in students
            ],
            "present_ids": present_ids,
            "default_present_ids": default_present,
            "teams": teams_out,
            "time_options": list(TIME_OPTIONS),
            "show_rank": self.get_show_rank(class_id),
        }

    def set_current_class(self, class_id: int) -> None:
        """Remember which class the teacher is viewing.

        The one scoreboard follows this class, not a leftover live game on
        another class.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            self._set_current_class(class_id)
            self.conn.commit()

    def set_stat_window(
        self, class_id: int, window: str, sort: str = "last"
    ) -> dict[str, Any]:
        """Persist the scoreboard stats period for this roster.

        Args:
            class_id: Classes primary key.
            window: ``last_class``, ``last_week``, or ``year``.
            sort: Dashboard sort passed through on the returned payload.
        """
        self.get_class(class_id)
        chosen = normalize_stat_window(window)
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO app_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (self._stat_window_key(class_id), chosen),
            )
            self.conn.commit()
        return self.dashboard(class_id, sort)

    def scoreboard(self, class_id: int | None = None) -> dict[str, Any]:
        """The one public scoreboard for the class the teacher is viewing.

        Live scores if that class has a live game. Final Score only for the
        game pinned by End Game on that same class. Begin / Quit / opening a
        different class dashboard leaves leftover boards hidden.

        Args:
            class_id: When set (LLOVES student join), pin the board to that
                class instead of the teacher's current-class pointer.
        """
        current_id = class_id if class_id is not None else self._current_class_id()
        window = (
            self._get_stat_window(current_id)
            if current_id is not None
            else DEFAULT_STAT_WINDOW
        )
        if current_id is not None:
            live_id = self._live_game_id_for_class(current_id)
            if live_id is not None:
                return self._scoreboard_payload(
                    self.game_state(current_id, game_id=live_id), live=True
                )
            phase_id = self._overlay_phase_game_id_for_class(current_id)
            if phase_id is not None:
                return self._scoreboard_payload(
                    self.game_state(current_id, game_id=phase_id), live=True
                )
            pinned_id = self._scoreboard_game_id()
            if pinned_id is not None:
                pinned = self._game_row_by_id(pinned_id)
                if (
                    pinned is not None
                    and pinned["status"] == "ended"
                    and int(pinned["class_id"]) == current_id
                ):
                    return self._scoreboard_payload(
                        self.game_state(current_id, game_id=pinned_id),
                        live=False,
                    )
        idle_leaders = (
            self._scoreboard_leaders(current_id, window) if current_id is not None else []
        )
        return {
            "ok": True,
            "live": False,
            "final": False,
            "teams": [],
            "last_event": None,
            "event_seq": 0,
            "header": None,
            "status": None,
            "game_id": None,
            "class_id": current_id,
            "round": None,
            "round_title": None,
            "round_ends_at": None,
            "round_ends_at_ms": None,
            "round_remaining_sec": None,
            "overlay_phase": None,
            "leaders": idle_leaders,
            "stat_window": window,
            "stat_window_label": stat_window_label(window),
        }

    def _live_game_id_for_class(self, class_id: int) -> int | None:
        """Return the live game id for a class, if any.

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT id FROM games
                WHERE class_id = ? AND status = 'live'
                ORDER BY id DESC
                LIMIT 1
                """,
                (class_id,),
            ).fetchone()
        return int(row["id"]) if row else None

    def _overlay_phase_game_id_for_class(self, class_id: int) -> int | None:
        """Return a setup game id that has an active live-overlay phase.

        Args:
            class_id: Classes primary key.

        Returns:
            Game id when ``overlay_phase`` is set on a names/rounds game.
        """
        with self._lock:
            row = self.conn.execute(
                """
                SELECT id FROM games
                WHERE class_id = ?
                  AND status IN ('names', 'rounds')
                  AND overlay_phase IS NOT NULL
                  AND TRIM(overlay_phase) != ''
                ORDER BY id DESC
                LIMIT 1
                """,
                (class_id,),
            ).fetchone()
        return int(row["id"]) if row else None

    def _game_row_by_id(self, game_id: int) -> sqlite3.Row | None:
        """Load a game by primary key.

        Args:
            game_id: Games primary key.
        """
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM games WHERE id = ?", (game_id,)
            ).fetchone()

    def _scoreboard_game_id(self) -> int | None:
        """Return the pinned scoreboard game id, if any."""
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (SCOREBOARD_GAME_KEY,),
            ).fetchone()
        if row is None:
            return None
        try:
            return int(row["value"])
        except (TypeError, ValueError):
            return None

    def _current_class_id(self) -> int | None:
        """Return the class the teacher last opened, if any."""
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (CURRENT_CLASS_KEY,),
            ).fetchone()
        if row is None:
            return None
        try:
            return int(row["value"])
        except (TypeError, ValueError):
            return None

    def _set_current_class(self, class_id: int) -> None:
        """Write the current-class pointer. Caller holds the lock and commits.

        Args:
            class_id: Classes primary key.
        """
        self.conn.execute(
            """
            INSERT INTO app_state (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (CURRENT_CLASS_KEY, str(int(class_id))),
        )

    def _stat_window_key(self, class_id: int) -> str:
        """Return the ``app_state`` key for a class's stats period.

        Args:
            class_id: Classes primary key.
        """
        return f"{STAT_WINDOW_KEY_PREFIX}{int(class_id)}"

    def _get_stat_window(self, class_id: int) -> str:
        """Return the saved stats window for a class (default last class).

        Args:
            class_id: Classes primary key.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (self._stat_window_key(class_id),),
            ).fetchone()
        if row is None:
            return DEFAULT_STAT_WINDOW
        raw = str(row["value"] or "").strip()
        if raw not in STAT_WINDOWS:
            return DEFAULT_STAT_WINDOW
        return raw

    def _set_scoreboard_game(self, game_id: int | None) -> None:
        """Pin the public scoreboard to a game, or clear it.

        Caller holds the lock and commits.

        Args:
            game_id: Games primary key, or ``None`` to show idle.
        """
        if game_id is None:
            self.conn.execute(
                "DELETE FROM app_state WHERE key = ?", (SCOREBOARD_GAME_KEY,)
            )
            return
        self.conn.execute(
            """
            INSERT INTO app_state (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (SCOREBOARD_GAME_KEY, str(int(game_id))),
        )

    def _scoreboard_players(self, team: dict[str, Any]) -> list[dict[str, Any]]:
        """Display names (and student ids) on a team for the public scoreboard.

        Prefers LLOVES ``codename`` when present, otherwise ``first_name``.

        Args:
            team: A ``game_state`` team dict (may include full member rows).

        Returns:
            ``[{first_name, student_id, codename?}]`` sorted by display name.
            ``student_id`` is additive for live-overlay Participants grouping.
        """
        names: list[dict[str, Any]] = []
        for member in team.get("members") or []:
            codename = str(member.get("codename") or "").strip()
            first = str(member.get("first_name") or "").strip()
            label = codename or first
            if not label:
                continue
            row: dict[str, Any] = {"first_name": label}
            if codename:
                row["codename"] = codename
            sid = int(member.get("id") or 0)
            if sid > 0:
                row["student_id"] = sid
            names.append(row)
        names.sort(key=lambda row: str(row["first_name"]).lower())
        return names

    def _ticker_first_name(self, student: dict[str, Any], roster: list[dict[str, Any]]) -> str:
        """First name for the public ticker; last name only when first names clash.

        Args:
            student: A students row.
            roster: Students in the same class.
        """
        first = str(student.get("first_name") or "").strip() or "?"
        key = first.lower()
        clashes = [
            row
            for row in roster
            if str(row.get("first_name") or "").strip().lower() == key
        ]
        if len(clashes) > 1:
            last = str(student.get("last_display") or "").strip()
            return f"{first} {last}".strip()
        return first

    def _leader_phrase(
        self,
        students: list[dict[str, Any]],
        roster: list[dict[str, Any]],
        score: float,
        *,
        plus: bool = False,
    ) -> str:
        """Compact 'Maya 12' / 'Maya & Jordan +4' for the ticker.

        Args:
            students: Named leaders in roster order.
            roster: Full class roster for first-name clashes.
            score: Points or improvement amount.
            plus: Prefix the number with + (Most Improved).
        """
        names = [self._ticker_first_name(row, roster) for row in students]
        pts = points_label(score)
        if plus and as_points(score) > 0:
            pts = f"+{pts}"
        if len(names) == 1:
            return f"{names[0]} {pts}"
        if len(names) == 2:
            return f"{names[0]} & {names[1]} {pts}"
        if len(names) == 3:
            return f"{names[0]}, {names[1]} & {names[2]} {pts}"
        return f"{names[0]} +{len(names) - 1} {pts}"

    def _session_has_credits(self, cells: dict[int, dict[str, Any]]) -> bool:
        """True when a lesson column has at least one present credited score.

        Args:
            cells: ``student_id`` to present/round-points for one session.
        """
        for cell in cells.values():
            if not cell.get("present"):
                continue
            if (
                as_points(cell.get("points_r1")) > 0
                or as_points(cell.get("points_r2")) > 0
                or as_points(cell.get("points_r3")) > 0
            ):
                return True
        return False

    def _present_slice_average(
        self,
        student_id: int,
        session_ids: list[int],
        by_session: dict[int, dict[int, dict[str, Any]]],
        key: str,
    ) -> float | None:
        """Mean of one slice across present lessons in the window.

        Absent lessons are skipped so missing a class does not count as
        zero. Returns ``None`` when the student was not present in any
        lesson in ``session_ids``. Team-only ESPN buckets never appear
        in these cells.

        Args:
            student_id: Students primary key.
            session_ids: Window sessions, oldest first.
            by_session: session_id → student_id → present/round points.
            key: ``points_r1``, ``points_r2``, or ``points_r3``.
        """
        values: list[float] = []
        for sid in session_ids:
            cell = by_session.get(sid, {}).get(student_id)
            if not cell or not cell.get("present"):
                continue
            values.append(as_points(cell.get(key)))
        if not values:
            return None
        return as_points(sum(values) / len(values))

    def _scoreboard_leaders(
        self, class_id: int, window: str | None = None
    ) -> list[str]:
        """Open Question / Team Challenge / Formative leaders and most improved.

        Uses scored class columns only (present + any round points > 0),
        skipping an empty in-progress game. The saved stats window picks
        last class, last two scored classes (a week), or every scored
        column this year. A student counts if present in at least one
        lesson in that window. Most Improved needs a prior period of the
        same shape (previous class, or previous two classes). This year
        has no prior window. First names only (last name on a clash).

        Args:
            class_id: Classes primary key.
            window: Optional ``last_class`` / ``last_week`` / ``year``.
                Defaults to the class's saved window.
        """
        chosen = (
            window
            if window in STAT_WINDOWS
            else self._get_stat_window(class_id)
        )
        with self._lock:
            sessions = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT id FROM sessions
                    WHERE class_id = ?
                    ORDER BY starts_at ASC, id ASC
                    """,
                    (class_id,),
                )
            ]
            students = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT id, first_name, last_display
                    FROM students WHERE class_id = ?
                    ORDER BY last_display, first_name
                    """,
                    (class_id,),
                )
            ]
            if not sessions:
                return []
            session_ids = [int(row["id"]) for row in sessions]
            placeholders = ",".join("?" * len(session_ids))
            score_rows = self.conn.execute(
                f"""
                SELECT session_id, student_id, present, points_r1, points_r2, points_r3
                FROM session_scores
                WHERE session_id IN ({placeholders})
                """,
                session_ids,
            ).fetchall()
        by_session: dict[int, dict[int, dict[str, Any]]] = {}
        for row in score_rows:
            by_session.setdefault(int(row["session_id"]), {})[int(row["student_id"])] = {
                "present": bool(row["present"]),
                "points_r1": as_points(row["points_r1"]),
                "points_r2": as_points(row["points_r2"]),
                "points_r3": as_points(row["points_r3"]),
            }
        scored_ids = [
            sid for sid in session_ids if self._session_has_credits(by_session.get(sid, {}))
        ]
        if not scored_ids:
            return []
        current_ids, prior_ids = leader_periods(scored_ids, chosen)
        if not current_ids:
            return []
        items: list[str] = []
        for key, leader_label, improved_label in LEADER_SLICES:
            scored: list[tuple[dict[str, Any], float]] = []
            for student in students:
                avg = self._present_slice_average(
                    int(student["id"]), current_ids, by_session, key
                )
                if avg is None:
                    continue
                scored.append((student, avg))
            if scored:
                top = max(pts for _s, pts in scored)
                if top > 0:
                    leaders = [s for s, pts in scored if pts == top]
                    items.append(
                        f"{leader_label} · {self._leader_phrase(leaders, students, top)}"
                    )
            if not prior_ids:
                continue
            climbs: list[tuple[dict[str, Any], float]] = []
            for student in students:
                sid = int(student["id"])
                cur_avg = self._present_slice_average(
                    sid, current_ids, by_session, key
                )
                prev_avg = self._present_slice_average(
                    sid, prior_ids, by_session, key
                )
                if cur_avg is None or prev_avg is None:
                    continue
                diff = as_points(cur_avg - prev_avg)
                climbs.append((student, diff))
            if not climbs:
                continue
            best = max(diff for _s, diff in climbs)
            if best <= 0:
                continue
            leaders = [s for s, diff in climbs if diff == best]
            items.append(
                f"{improved_label} · {self._leader_phrase(leaders, students, best, plus=True)}"
            )
        return items

    def _round_fields(self, game: dict[str, Any]) -> dict[str, Any]:
        """Round index, title, timer end, and remaining seconds.

        Timer expiry does not change ``current_round``. Remaining is never
        negative. Meet-the-Teams / anticipation overlay phases override the
        title and timer while the game is still in setup.

        Args:
            game: A games row dict (status, current_round, round_started_at, …).
        """
        phase = str(game.get("overlay_phase") or "").strip()
        if phase == "meet_teams":
            started_s = (
                str(game["round_started_at"]) if game.get("round_started_at") else None
            )
            # A missing duration is idle. Defaulting to 180 made a cleared
            # clock look like a paused 3:00 Meet timer.
            raw_meet = game.get("round_duration_sec")
            duration_i = 0 if raw_meet in (None, "") else int(raw_meet)
            paused = started_s is None and duration_i > 0
            return {
                "round": 0,
                "round_title": "Meet the Teams",
                "round_kind": "meet",
                "round_count": 0,
                "rounds": [],
                "round_started_at": started_s,
                "round_duration_sec": duration_i or None,
                "round_ends_at": None if paused else round_ends_at(started_s, duration_i),
                "round_ends_at_ms": None
                if paused
                else round_ends_at_ms(started_s, duration_i),
                "round_remaining_sec": round_remaining_sec(started_s, duration_i),
                "timer_paused": paused,
                "overlay_phase": phase,
            }
        if phase == "anticipation":
            started_s = (
                str(game["round_started_at"]) if game.get("round_started_at") else None
            )
            duration_i = int(game.get("round_duration_sec") or 120)
            return {
                "round": 0,
                "round_title": "Get Ready",
                "round_kind": "anticipation",
                "round_count": 0,
                "rounds": [],
                "round_started_at": started_s,
                "round_duration_sec": duration_i or None,
                "round_ends_at": round_ends_at(started_s, duration_i),
                "round_ends_at_ms": round_ends_at_ms(started_s, duration_i),
                "round_remaining_sec": round_remaining_sec(started_s, duration_i),
                "overlay_phase": phase,
            }
        plan = rounds_from_game_row(game)
        current = int(game.get("current_round") or 1)
        if current < 1 or current > len(plan):
            current = 1
        active = plan[current - 1]
        live = str(game.get("status") or "") == "live"
        # Pause stores remaining seconds and clears the start. That stored
        # clock counts while scoring is live too. Ignoring it showed the
        # round plan length instead of the frozen remainder.
        raw_stored = game.get("round_duration_sec")
        has_session_clock = bool(game.get("round_started_at")) or raw_stored not in (
            None,
            "",
        )
        started = game.get("round_started_at") if live or has_session_clock else None
        raw_dur = raw_stored if live or has_session_clock else None
        duration_i = int(raw_dur) if raw_dur not in (None, "") else int(active["duration_sec"])
        started_s = str(started) if started else None
        paused = (live or has_session_clock) and started_s is None and duration_i > 0
        return {
            "round": current,
            "round_title": str(active["title"]),
            "round_kind": str(active["kind"]),
            "round_count": len(plan),
            "rounds": plan,
            "round_started_at": started_s,
            "round_duration_sec": duration_i or None,
            "round_ends_at": None if paused else round_ends_at(started_s, duration_i),
            "round_ends_at_ms": None if paused else round_ends_at_ms(started_s, duration_i),
            "round_remaining_sec": round_remaining_sec(started_s, duration_i),
            "timer_paused": paused,
            "overlay_phase": None,
        }

    def _scoreboard_payload(self, state: dict[str, Any], live: bool) -> dict[str, Any]:
        """Build the public scoreboard JSON from a game-state payload.

        Args:
            state: Output of :meth:`game_state`.
            live: True when this game is in progress.
        """
        game = state["game"]
        class_id = int(state["class"]["id"])
        window = self._get_stat_window(class_id)
        phase = game.get("overlay_phase")
        if live and not phase and str(game.get("status") or "") == "live":
            phase = "live"
        payload = {
            "ok": True,
            "live": live,
            "final": not live,
            "game_id": game["id"],
            "class_id": class_id,
            "teams": [
                {
                    "id": t["id"],
                    "name": t["name"],
                    "color": t["color"],
                    "score": t["score"],
                    "players": self._scoreboard_players(t),
                }
                for t in state["teams"]
            ],
            "last_event": game["last_event"],
            "event_seq": game["event_seq"],
            "header": state["session"]["header_label"],
            "status": "live" if live else "ended",
            "round": game.get("round"),
            "round_title": game.get("round_title"),
            "round_ends_at": game.get("round_ends_at"),
            "round_ends_at_ms": game.get("round_ends_at_ms"),
            "round_remaining_sec": game.get("round_remaining_sec"),
            "overlay_phase": phase,
            "leaders": self._scoreboard_leaders(class_id, window),
            "stat_window": window,
            "stat_window_label": stat_window_label(window),
        }
        return payload

    def session_log_path(self, session_id: int) -> Path:
        """Return the JSONL log path for a session if it exists.

        Args:
            session_id: Sessions primary key.

        Raises:
            KeyError: If the session is unknown.
            FileNotFoundError: If no log has been written yet.
        """
        with self._lock:
            row = self.conn.execute(
                "SELECT log_path FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"session {session_id}")
        fallback = self.logs_dir / f"session-{session_id}.jsonl"
        path = Path(row["log_path"]) if row["log_path"] else fallback
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return path
