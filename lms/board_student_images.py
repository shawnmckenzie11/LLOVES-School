"""Confined student board image uploads (MCK-573).

Files live under ``board-images/{class_id}/{run_key}/``, not
``live-question-images``. Each object is keyed by content hash. The
board stores only the public URL and a normalized contain-fit rect.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

try:
    from board_snapshot import _confined_file
except ImportError:
    from lms.board_snapshot import _confined_file

BOARD_IMAGES_DIR = "board-images"
MARKER = f"/{BOARD_IMAGES_DIR}/"
MAX_UPLOAD_BYTES = 1_048_576
MAX_PIXEL_DIMENSION = 4096
LONG_SIDE_PX = 1600
_SAFE_RUN = re.compile(r"[^A-Za-z0-9._~-]+")


def _safe_run_segment(run_key: str) -> str:
    """One path segment for a run key.

    Args:
        run_key: Board run key from question_board.

    Returns:
        Non-empty slug safe for a directory name.
    """
    text = str(run_key or "").strip()
    if not text:
        return "_"
    out = _SAFE_RUN.sub("_", text)
    return out[:200] or "_"


def board_image_root(school: Any, class_id: int, run_key: str) -> Path:
    """Resolved directory for one class and run.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.
    """
    data = Path(getattr(school, "data_dir", "") or "")
    return (data / BOARD_IMAGES_DIR / str(int(class_id)) / _safe_run_segment(run_key)).resolve()


def _detect_format(raw: bytes) -> str | None:
    """Return a file extension from magic bytes, or None when unsupported.

    SVG and unknown types are refused.
    """
    if not raw or raw[:4] == b"<svg" or raw.lstrip()[:5] == b"<?xml":
        return None
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WEBP":
        return ".webp"
    return None


def _reencode_image(raw: bytes) -> tuple[bytes, str]:
    """Decode, strip metadata, cap pixels, and encode as JPEG.

    Args:
        raw: Uploaded bytes after size and magic checks.

    Returns:
        JPEG bytes and ``.jpg``.

    Raises:
        ValueError: Unreadable or over dimension limits.
    """
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except Exception as exc:
        raise ValueError("image could not be read") from exc
    w, h = image.size
    if w <= 0 or h <= 0:
        raise ValueError("image has no pixels")
    if max(w, h) > MAX_PIXEL_DIMENSION:
        raise ValueError(f"image is too large ({MAX_PIXEL_DIMENSION}px max on a side)")
    image = ImageOps.exif_transpose(image)
    image = image.convert("RGB")
    long_side = max(w, h)
    if long_side > LONG_SIDE_PX:
        scale = LONG_SIDE_PX / float(long_side)
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        image = image.resize((nw, nh), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=88, optimize=True)
    out = buf.getvalue()
    if len(out) > MAX_UPLOAD_BYTES:
        raise ValueError("image is too large after processing (1 MB max)")
    return out, ".jpg"


def store_student_board_image(
    school: Any,
    class_id: int,
    run_key: str,
    uploaded: Any,
) -> dict[str, str]:
    """Validate, re-encode, and store one student board image atomically.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for retention paths.
        uploaded: Flask file storage or raw bytes.

    Returns:
        Dict with ``image_url`` and ``filename``.

    Raises:
        ValueError: When the upload is missing or invalid.
    """
    raw = b""
    if hasattr(uploaded, "read"):
        raw = uploaded.read() or b""
    elif isinstance(uploaded, (bytes, bytearray)):
        raw = bytes(uploaded)
    if not raw:
        raise ValueError("image required")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("image is too large (1 MB max)")
    if _detect_format(raw) is None:
        raise ValueError("image must be jpeg, png, or webp")
    encoded, ext = _reencode_image(raw)
    digest = hashlib.sha256(encoded).hexdigest()
    stored_name = f"{digest}{ext}"
    folder = board_image_root(school, int(class_id), run_key)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / stored_name
    if not target.is_file():
        tmp = folder / f".{stored_name}.tmp"
        tmp.write_bytes(encoded)
        os.replace(tmp, target)
    url = (
        f"/api/classes/{int(class_id)}/{BOARD_IMAGES_DIR}/"
        f"{_safe_run_segment(run_key)}/{stored_name}"
    )
    return {"filename": stored_name, "image_url": url}


def parse_board_image_api_path(path: str) -> tuple[int, str, str] | None:
    """Parse a board-images API path into class id, run segment, and filename.

    Args:
        path: URL path (with or without ``/api``).

    Returns:
        Tuple or None when the shape does not match.
    """
    text = str(path or "").strip()
    if MARKER not in text:
        return None
    tail = text.split(MARKER, 1)[-1].strip("/")
    parts = [p for p in tail.split("/") if p]
    if len(parts) != 3:
        return None
    try:
        class_id = int(parts[0])
    except ValueError:
        return None
    run_segment, filename = parts[1], parts[2]
    if ".." in run_segment or ".." in filename:
        return None
    safe = Path(filename).name
    if safe != filename or not safe:
        return None
    return class_id, run_segment, safe


def board_image_file(
    school: Any,
    class_id: int,
    run_segment: str,
    filename: str,
) -> Path | None:
    """Confined path to one stored board image file.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_segment: URL path segment for the run (not the raw run key).
        filename: Stored basename.
    """
    root = Path(getattr(school, "data_dir", "") or "")
    if not root:
        return None
    base = (root / BOARD_IMAGES_DIR / str(int(class_id)) / str(run_segment)).resolve()
    candidate = base / Path(str(filename)).name
    return _confined_file(candidate, base)


def normalize_board_image_rect(raw: dict[str, Any] | None) -> dict[str, float] | None:
    """Clamp a contain-fit rect to 0–1 board coordinates.

    Args:
        raw: Client ``{x, y, w, h}`` in normalized board space.

    Returns:
        Rounded rect, or ``None`` when values are not usable.
    """
    if not isinstance(raw, dict):
        return None
    try:
        x = float(raw.get("x"))
        y = float(raw.get("y"))
        w = float(raw.get("w"))
        h = float(raw.get("h"))
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    x = max(0.0, min(1.0, x))
    y = max(0.0, min(1.0, y))
    w = max(0.0, min(1.0 - x, w))
    h = max(0.0, min(1.0 - y, h))
    if w <= 0 or h <= 0:
        return None
    return {
        "x": round(x, 5),
        "y": round(y, 5),
        "w": round(w, 5),
        "h": round(h, 5),
    }


def board_image_url_allowed(url: str, class_id: int, run_key: str) -> bool:
    """True when a stored board image URL points at this class and run.

    Args:
        url: Public URL from a ``board_image_set`` op.
        class_id: ``classes.id``.
        run_key: Question run key.
    """
    text = str(url or "").strip()
    if not text or ".." in text or text.lower().startswith("data:"):
        return False
    parsed = parse_board_image_api_path(text if text.startswith("/") else f"/{text.lstrip('/')}")
    if parsed is None:
        return False
    cid, run_segment, _name = parsed
    if int(cid) != int(class_id):
        return False
    return _safe_run_segment(run_key) == str(run_segment)


def run_keys_for_segment(school: Any, class_id: int, run_segment: str) -> list[str]:
    """Run keys whose safe folder segment matches one stored upload path.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_segment: One directory name under ``board-images/{class_id}/``.
    """
    segment = str(run_segment or "").strip()
    if not segment:
        return []
    found: list[str] = []
    with getattr(school, "_lock", None) or _NullLock():
        try:
            rows = school.conn.execute(
                """
                SELECT DISTINCT run_key FROM board_answer_copies
                WHERE class_id = ?
                """,
                (int(class_id),),
            ).fetchall()
        except Exception:
            rows = []
    for row in rows or []:
        key = str(row[0] if not hasattr(row, "keys") else row["run_key"])
        if _safe_run_segment(key) == segment:
            found.append(key)
    if not found and segment:
        found.append(segment)
    return found


def can_read_board_image_path(
    school: Any,
    class_id: int,
    student_id: int | None,
    run_segment: str,
    *,
    teacher_user_id: int | None = None,
) -> bool:
    """True when ``student_id`` or the class teacher may GET this image file.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        student_id: Authenticated roster id or None.
        run_segment: URL folder segment for the run.
        teacher_user_id: Staff user id when a teacher is logged in.
    """
    if teacher_user_id is not None:
        try:
            if school.teacher_owns_class(int(teacher_user_id), int(class_id)):
                return True
        except (AttributeError, TypeError, ValueError):
            pass
    for run_key in run_keys_for_segment(school, int(class_id), run_segment):
        with getattr(school, "_lock", None) or _NullLock():
            try:
                rows = school.conn.execute(
                    """
                    SELECT board_key FROM board_answer_copies
                    WHERE class_id = ? AND run_key = ?
                    """,
                    (int(class_id), str(run_key)),
                ).fetchall()
            except Exception:
                rows = []
        for row in rows or []:
            board_key = str(row[0] if not hasattr(row, "keys") else row["board_key"])
            if can_read_board_image(
                school,
                int(class_id),
                student_id,
                run_key=str(run_key),
                board_key=board_key,
            ):
                return True
    return False


def can_read_board_image(
    school: Any,
    class_id: int,
    student_id: int | None,
    *,
    run_key: str,
    board_key: str,
    teacher_user_id: int | None = None,
) -> bool:
    """True when this roster member may GET a board image for this run.

    The uploader, teammates on the same board, and the class teacher may read.
    Logged-out and other students are denied.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        student_id: Authenticated roster id, or None when logged out.
        run_key: Full run key (matches stored files under a safe segment).
        board_key: ``solo:`` or ``team:`` key tied to the image.
    """
    if teacher_user_id is not None:
        try:
            if school.teacher_owns_class(int(teacher_user_id), int(class_id)):
                return True
        except (AttributeError, TypeError, ValueError):
            pass
    if student_id is None:
        return False
    try:
        sid = int(student_id)
    except (TypeError, ValueError):
        return False
    if sid <= 0:
        return False
    members = _members_for_board_key(school, int(class_id), str(run_key), str(board_key))
    return sid in members


def _members_for_board_key(
    school: Any, class_id: int, run_key: str, board_key: str
) -> set[int]:
    """Roster ids allowed to read images on this board key.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question run key.
        board_key: ``solo:`` or ``team:`` key.
    """
    import json

    out: set[int] = set()
    key = str(board_key or "").strip()
    if key.startswith("solo:"):
        try:
            out.add(int(key.split(":", 1)[1]))
        except (TypeError, ValueError, IndexError):
            pass
    row = None
    with getattr(school, "_lock", None) or _NullLock():
        try:
            row = school.conn.execute(
                """
                SELECT member_ids_json, submitted_by FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (int(class_id), str(run_key), key),
            ).fetchone()
        except Exception:
            row = None
    if row is not None:
        try:
            out.add(int(row["submitted_by"]))
        except (TypeError, ValueError, KeyError):
            pass
        try:
            raw = row["member_ids_json"]
            parsed = json.loads(raw or "[]")
            if isinstance(parsed, list):
                for item in parsed:
                    try:
                        out.add(int(item))
                    except (TypeError, ValueError):
                        continue
        except (TypeError, ValueError, KeyError):
            pass
    if key.startswith("team:"):
        try:
            order = int(key.split(":", 1)[1])
        except (TypeError, ValueError, IndexError):
            return out
        session_row = school.conn.execute(
            """
            SELECT live_session_id FROM live_class_sessions
            WHERE class_id = ? AND status IN ('active', 'ended')
            ORDER BY id DESC LIMIT 1
            """,
            (int(class_id),),
        ).fetchone()
        if session_row is None:
            return out
        sid = int(session_row["live_session_id"])
        for member in school.list_live_session_team_members(sid, None):
            try:
                if int(member.get("team_sort_order") or -1) != order:
                    continue
                out.add(int(member["student_id"]))
            except (TypeError, ValueError, KeyError):
                continue
    return out


class _NullLock:
    """No-op lock when the school object has no mutex."""

    def __enter__(self) -> _NullLock:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def purge_board_images_for_run(school: Any, class_id: int, run_key: str) -> None:
    """Delete every file under one run's board-images folder.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.
    """
    folder = board_image_root(school, int(class_id), run_key)
    if not folder.is_dir():
        return
    for child in folder.iterdir():
        if child.is_file():
            try:
                child.unlink()
            except OSError:
                pass
    try:
        folder.rmdir()
    except OSError:
        pass