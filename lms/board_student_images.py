"""Confined student board image uploads (MCK-573).

Files live under ``board-images/{class_id}/{run_key}/{board_key}/``, not
``live-question-images``. Each object is keyed by content hash. The
board stores only the public URL and a normalized contain-fit rect.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import io
import os
import re
import shutil
import struct
import threading
import time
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
_STORED_IMAGE = re.compile(r"^[a-f0-9]{64}\.jpg$")
BOARD_IMAGE_API_PATH_RE = re.compile(
    r"^/api/classes/(?P<cid>\d+)/board-images/"
    r"(?P<run>[A-Za-z0-9._~-]+)/(?P<board>[A-Za-z0-9._~-]+)/(?P<file>[a-f0-9]{64}\.jpg)$",
    re.IGNORECASE,
)
MAX_PIXEL_AREA = MAX_PIXEL_DIMENSION * MAX_PIXEL_DIMENSION
# A picture that has never been attached stays until this many seconds
# after it was written. A picture that was attached and then replaced is
# deleted as soon as nothing references it.
BOARD_IMAGE_GRACE_SECONDS = 120
# Solo boards. Team boards use MAX_NEVER_ATTACHED_TEAM_BOARD_IMAGES.
MAX_UNREFERENCED_BOARD_IMAGES = 5
MAX_NEVER_ATTACHED_TEAM_BOARD_IMAGES = 10
BOARD_IMAGE_PENDING_TEAM_MESSAGE = (
    "Your team just added a few pictures. Try again in a minute."
)
BOARD_IMAGE_PENDING_SOLO_MESSAGE = (
    "You just added a few pictures. Try again in a minute."
)
# Kept for callers that still import the team sentence.
BOARD_IMAGE_PENDING_MESSAGE = BOARD_IMAGE_PENDING_TEAM_MESSAGE
BOARD_IMAGE_LOCKS_DIR = "board-image-locks"



_BOARD_THREAD_LOCKS: dict[str, threading.Lock] = {}
_BOARD_THREAD_GUARD = threading.Lock()


def _board_thread_lock(key: str) -> threading.Lock:
    """Return the in-process lock for one class board.

    ``fcntl.flock`` is owned by the process, so threads in one gunicorn
    worker need this as well as the file lock.

    Args:
        key: ``class_id`` plus the safe board segment.
    """
    with _BOARD_THREAD_GUARD:
        lock = _BOARD_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BOARD_THREAD_LOCKS[key] = lock
        return lock


def _refuse_school_lock_held(school: Any) -> None:
    """Raise when this thread already holds the school database lock.

    Upload and attach take the board lock first and the school lock second.
    ``school._lock`` is reentrant, so a caller that still holds it cannot
    drop that hold by entering another ``with school._lock``. Taking the
    board lock in that state deadlocks the worker whose upload is waiting
    for the school lock. Callers delete files only after they release it.

    Args:
        school: Open school database. A stub with no lock is allowed.

    Raises:
        RuntimeError: This thread owns ``school._lock``.
    """
    lock = getattr(school, "_lock", None)
    owned = getattr(lock, "_is_owned", None)
    if callable(owned) and owned():
        raise RuntimeError("board_image_lock acquired while school._lock is held")


def pending_board_image_cap(board_key: str) -> int:
    """How many never-attached uploads this board may keep.

    A team board is shared by several phones, so it keeps more waiting
    pictures than a solo board. A file that was attached and then replaced
    does not count.

    Args:
        board_key: ``team:<n>`` or ``solo:<id>``.
    """
    if str(board_key or "").startswith("team:"):
        return MAX_NEVER_ATTACHED_TEAM_BOARD_IMAGES
    return MAX_UNREFERENCED_BOARD_IMAGES


def pending_board_image_message(board_key: str) -> str:
    """The calm refusal when this board is full of never-attached pictures.

    A solo board does not say "your team".

    Args:
        board_key: ``team:<n>`` or ``solo:<id>``.
    """
    if str(board_key or "").startswith("team:"):
        return BOARD_IMAGE_PENDING_TEAM_MESSAGE
    return BOARD_IMAGE_PENDING_SOLO_MESSAGE


@contextlib.contextmanager
def board_image_lock(school: Any, class_id: int, board_key: str):
    """Serialize image writes and stale deletes for one class board.

    Refuses to run while this thread holds ``school._lock``. See
    ``_refuse_school_lock_held``.

    Gunicorn workers are separate processes, so this takes an exclusive
    ``fcntl.flock`` on a lock file outside the image tree. Threads in the
    worker that already holds that flock also take a ``threading.Lock``.
    Deleting a class removes the lock directory after those locks are released.

    Args:
        school: Open school database. ``data_dir`` is the lock parent.
        class_id: ``classes.id``.
        board_key: Destination board, such as ``team:0``.

    Raises:
        RuntimeError: This thread already holds ``school._lock``.
    """
    _refuse_school_lock_held(school)
    key = f"{int(class_id)}:{_safe_board_segment(board_key)}"
    thread_lock = _board_thread_lock(key)
    thread_lock.acquire()
    handle = None
    try:
        data = Path(getattr(school, "data_dir", "") or "")
        if str(data):
            lock_dir = data / BOARD_IMAGE_LOCKS_DIR / str(int(class_id))
            lock_dir.mkdir(parents=True, exist_ok=True)
            handle = open(lock_dir / f"{_safe_board_segment(board_key)}.lock", "a+")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        thread_lock.release()


def _safe_board_segment(board_key: str) -> str:
    """One path segment for a board key such as ``solo:12`` or ``team:1``.

    Args:
        board_key: Destination board key.

    Returns:
        Non-empty slug safe for a directory name.
    """
    text = str(board_key or "").strip()
    if not text:
        return "_"
    out = text.replace(":", "~")
    out = re.sub(r"[^A-Za-z0-9._~-]+", "_", out)
    return out[:120] or "_"


def _board_key_from_segment(segment: str) -> str:
    """Reverse ``_safe_board_segment`` for one stored upload path.

    Args:
        segment: URL folder segment for a board key.

    Returns:
        Canonical board key text.
    """
    text = str(segment or "").strip()
    if "~" in text:
        return text.replace("~", ":", 1)
    return text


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


def _board_images_anchor(school: Any) -> Path | None:
    """Resolved ``board-images`` root under the school data directory.

    Args:
        school: Open school database.
    """
    data = Path(getattr(school, "data_dir", "") or "")
    if not data:
        return None
    return (data / BOARD_IMAGES_DIR).resolve()


def board_run_root(school: Any, class_id: int, run_key: str) -> Path:
    """Resolved directory for one class and run, without a board segment.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.

    Raises:
        ValueError: The path would escape ``board-images/``.
    """
    anchor = _board_images_anchor(school)
    if anchor is None:
        raise ValueError("board image storage is not configured")
    class_root = (anchor / str(int(class_id))).resolve()
    resolved = (class_root / _safe_run_segment(run_key)).resolve()
    try:
        resolved.relative_to(class_root)
    except ValueError as exc:
        raise ValueError("invalid board image path") from exc
    return resolved


def board_image_root(school: Any, class_id: int, run_key: str, board_key: str) -> Path:
    """Resolved directory for one student board within a run.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.
        board_key: ``solo:`` or ``team:`` key tied to the upload.
    """
    return board_run_root(school, int(class_id), run_key) / _safe_board_segment(board_key)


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


def _png_declared_size(raw: bytes) -> tuple[int, int] | None:
    """Read width and height from a PNG header without inflating pixels.

    Args:
        raw: Uploaded bytes.

    Returns:
        Pair when a PNG IHDR chunk is present, else ``None``.
    """
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) < 33:
        return None
    offset = 8
    while offset + 12 <= len(raw):
        length = struct.unpack(">I", raw[offset : offset + 4])[0]
        chunk_type = raw[offset + 4 : offset + 8]
        data_start = offset + 8
        data_end = data_start + length
        if data_end + 4 > len(raw):
            return None
        if chunk_type == b"IHDR" and length >= 8:
            width, height = struct.unpack(">II", raw[data_start : data_start + 8])
            try:
                from team_draw import _reject_oversized_png
            except ImportError:
                from lms.team_draw import _reject_oversized_png

            _reject_oversized_png(int(width), int(height))
            return int(width), int(height)
        offset = data_end + 4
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
    declared = _png_declared_size(raw)
    try:
        image = Image.open(io.BytesIO(raw))
        w, h = image.size
        if w <= 0 or h <= 0:
            raise ValueError("image has no pixels")
        if max(w, h) > MAX_PIXEL_DIMENSION or int(w) * int(h) > MAX_PIXEL_AREA:
            raise ValueError(f"image is too large ({MAX_PIXEL_DIMENSION}px max on a side)")
        image.load()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("image could not be read") from exc
    w, h = image.size
    if declared is not None and (int(w), int(h)) != declared:
        raise ValueError("image could not be read")
    if w <= 0 or h <= 0:
        raise ValueError("image has no pixels")
    if max(w, h) > MAX_PIXEL_DIMENSION:
        raise ValueError(f"image is too large ({MAX_PIXEL_DIMENSION}px max on a side)")
    image = ImageOps.exif_transpose(image)
    w, h = image.size
    image = image.convert("RGB")
    long_side = max(w, h)
    if long_side > LONG_SIDE_PX:
        scale = LONG_SIDE_PX / float(long_side)
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        image = image.resize((nw, nh), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=88)
    out = buf.getvalue()
    if len(out) > MAX_UPLOAD_BYTES:
        raise ValueError("image is too large after processing (1 MB max)")
    return out, ".jpg"



def _board_image_filename_sets(
    school: Any, class_id: int, run_key: str, board_key: str
) -> tuple[set[str], set[str]]:
    """Return the current filenames and every filename that was ever attached.

    The current image and the submitted copy stay on disk. Every other
    ``board_image_set`` filename was attached and can be deleted as soon
    as nothing references it. A file that never appears here is still
    waiting to be attached.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for this board.
        board_key: Destination board.

    Returns:
        ``(referenced, ever_attached)`` basename sets.
    """
    referenced: set[str] = set()
    attached: set[str] = set()
    boards = getattr(school, "boards", None)
    if boards is not None:
        try:
            rows = boards.load_keys(str(run_key), [str(board_key)])
        except Exception:
            rows = []
        latest: str | None = None
        ordered = sorted(rows or [], key=lambda row: int(row.get("board_seq") or 0))
        for row in ordered:
            try:
                payload = json.loads(str(row.get("op") or "{}"))
            except json.JSONDecodeError:
                continue
            kind = str(payload.get("type") or "")
            if kind == "board_image_remove":
                latest = None
                continue
            if kind != "board_image_set":
                continue
            parsed = parse_board_image_api_path(str(payload.get("url") or ""))
            latest = str(parsed[3]) if parsed is not None else None
            if latest:
                attached.add(latest)
        if latest:
            referenced.add(latest)
    lock = getattr(school, "_lock", None) or _NullLock()
    with lock:
        try:
            copy = school.conn.execute(
                """
                SELECT strokes_json FROM board_answer_copies
                WHERE class_id = ? AND run_key = ? AND board_key = ?
                """,
                (int(class_id), str(run_key), str(board_key)),
            ).fetchone()
        except Exception:
            copy = None
    if copy is not None:
        raw = copy[0] if not hasattr(copy, "keys") else copy["strokes_json"]
        if raw:
            try:
                blob = json.loads(str(raw))
            except json.JSONDecodeError:
                blob = {}
            if isinstance(blob, dict):
                image = blob.get("board_image")
                if isinstance(image, dict):
                    parsed = parse_board_image_api_path(str(image.get("url") or ""))
                    if parsed is not None:
                        name = str(parsed[3])
                        referenced.add(name)
                        attached.add(name)
    return referenced, attached


def _referenced_board_image_filenames(
    school: Any, class_id: int, run_key: str, board_key: str
) -> set[str]:
    """Basenames of the current image and the submitted copy, if any.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for this board.
        board_key: Destination board.
    """
    referenced, _attached = _board_image_filename_sets(
        school, class_id, run_key, board_key
    )
    return referenced

_PENDING_MARKER_SUFFIX = ".pending"


def _pending_marker_path(folder: Path, filename: str) -> Path:
    """Sidecar that marks a fresh store of one content-named JPEG.

    Args:
        folder: Confined board directory.
        filename: Stored basename, such as ``<sha256>.jpg``.
    """
    return folder / f".{filename}{_PENDING_MARKER_SUFFIX}"


def _mark_image_pending(folder: Path, filename: str) -> None:
    """Record that this hash was stored again and is waiting to be attached.

    The op log still lists every earlier ``board_image_set`` of this hash.
    Without this marker, retention treats the new bytes as a replaced
    picture and deletes them on the next upload.

    Args:
        folder: Confined board directory.
        filename: Stored basename.
    """
    _pending_marker_path(folder, filename).write_bytes(b"")


def _clear_image_pending(folder: Path, filename: str) -> None:
    """Drop the fresh-store marker once the picture is attached or deleted.

    Args:
        folder: Confined board directory.
        filename: Stored basename.
    """
    try:
        _pending_marker_path(folder, filename).unlink()
    except OSError:
        pass


def _restored_pending_names(folder: Path) -> set[str]:
    """Filenames stored again after they were attached.

    A marker whose JPEG is gone is removed. Those names are pending, so
    they use the grace window instead of the replaced-file delete.

    Args:
        folder: Confined board directory.
    """
    found: set[str] = set()
    if not folder.is_dir():
        return found
    suffix = _PENDING_MARKER_SUFFIX
    for child in folder.iterdir():
        name = child.name
        if not (name.startswith(".") and name.endswith(suffix) and child.is_file()):
            continue
        filename = name[1 : -len(suffix)]
        if not _STORED_IMAGE.match(filename):
            continue
        if not (folder / filename).is_file():
            try:
                child.unlink()
            except OSError:
                pass
            continue
        found.add(filename)
    return found


def _live_image_name_sets(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    folder: Path,
) -> tuple[set[str], set[str]]:
    """Current filenames, and replaced filenames that are still deletable.

    A fresh store drops its hash from the replaced set until the next
    attach. The caller holds ``board_image_lock``.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for this board.
        board_key: Destination board.
        folder: Confined board directory.

    Returns:
        ``(referenced, replaced)`` basename sets.
    """
    referenced, attached = _board_image_filename_sets(
        school, int(class_id), str(run_key), str(board_key)
    )
    return referenced, attached - _restored_pending_names(folder)


def _clear_pending_for_attached_ops(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    ops: list[dict[str, Any]],
) -> None:
    """A ``board_image_set`` ends the fresh-store grace for that hash.

    The caller holds ``board_image_lock``. The file stays because it is
    now the current image. The next replacement can delete it at once.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key the op is for.
        board_key: Board the op is for.
        ops: Ops just stored.
    """
    try:
        folder = board_image_root(school, int(class_id), run_key, board_key)
    except ValueError:
        return
    for op in ops:
        if not isinstance(op, dict) or str(op.get("type") or "") != "board_image_set":
            continue
        parsed = parse_board_image_api_path(str(op.get("url") or ""))
        if parsed is None:
            continue
        _clear_image_pending(folder, str(parsed[3]))


def _delete_stale_board_images(
    folder: Path,
    keep_names: set[str],
    *,
    not_after: float | None = None,
    attached: set[str] | None = None,
) -> None:
    """Remove stored JPEGs this request is allowed to replace.

    Temp writes (a leading dot or a ``.tmp`` suffix) are never removed.
    A file that was attached and is no longer referenced is deleted now.
    A file that was never attached stays until ``not_after``.

    Args:
        folder: Confined board directory.
        keep_names: Basenames to retain (current image and submitted copy).
        not_after: POSIX time before which a never-attached file is stale.
        attached: Basenames that have appeared in a ``board_image_set``.
    """
    if not folder.is_dir():
        return
    previously = attached or set()
    for child in folder.iterdir():
        if not child.is_file():
            continue
        name = child.name
        if name in keep_names:
            continue
        if name.startswith(".") or name.endswith(".tmp"):
            continue
        try:
            if (
                name not in previously
                and not_after is not None
                and child.stat().st_mtime > not_after
            ):
                continue
            child.unlink()
            _clear_image_pending(folder, name)
        except OSError:
            pass



class BoardImageMissing(FileNotFoundError):
    """A board_image_set names a JPEG that is not on disk.

    The attach is refused and the previous image stays current.
    """


def _class_still_stored(school: Any, class_id: int) -> bool:
    """True when ``classes`` still has this id.

    A missing table or a read error leaves the upload allowed. A missing
    row refuses it, so a delete that already committed cannot be followed
    by a new file once this process gets the board lock.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
    """
    conn = getattr(school, "conn", None)
    if conn is None:
        return True
    lock = getattr(school, "_lock", None) or _NullLock()
    try:
        with lock:
            row = conn.execute(
                "SELECT 1 FROM classes WHERE id = ?",
                (int(class_id),),
            ).fetchone()
    except Exception:
        return True
    return row is not None


def _unreferenced_jpegs(folder: Path, keep_names: set[str]) -> list[Path]:
    """Stored JPEGs in ``folder`` that retention may drop.

    Args:
        folder: Confined board directory.
        keep_names: Current image and submitted-copy basenames.
    """
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for child in folder.iterdir():
        if not child.is_file():
            continue
        name = child.name
        if name in keep_names or name.startswith(".") or name.endswith(".tmp"):
            continue
        if not _STORED_IMAGE.match(name):
            continue
        found.append(child)
    return found


def prune_unreferenced_board_images(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    *,
    written_at: float,
) -> None:
    """Delete replaced images now, and never-attached images past the grace window.

    The caller holds ``board_image_lock`` for this board. A file that was
    attached and is no longer the current image or the submitted copy is
    deleted even inside the grace window. A file that has never been
    attached stays until ``written_at`` minus ``BOARD_IMAGE_GRACE_SECONDS``.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for this board.
        board_key: Destination board.
        written_at: POSIX time of the request that is pruning.
    """
    try:
        folder = board_image_root(school, int(class_id), run_key, board_key)
    except ValueError:
        return
    referenced, attached = _live_image_name_sets(
        school, int(class_id), run_key, board_key, folder
    )
    _delete_stale_board_images(
        folder,
        referenced,
        not_after=float(written_at) - BOARD_IMAGE_GRACE_SECONDS,
        attached=attached,
    )


def _stored_board_image_path(
    school: Any, class_id: int, run_key: str, board_key: str, url: str
) -> Path | None:
    """Path of an allowed board image URL.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key the op is for.
        board_key: Board the op is for.
        url: Client ``board_image_set`` URL.

    Returns:
        The JPEG path, or None when the URL is not for this board.
    """
    if not board_image_url_allowed(url, int(class_id), str(run_key), str(board_key)):
        return None
    parsed = parse_board_image_api_path(url)
    if parsed is None:
        return None
    try:
        folder = board_image_root(school, int(class_id), run_key, board_key)
    except ValueError:
        return None
    return folder / str(parsed[3])


def require_attached_board_images(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    ops: list[dict[str, Any]],
) -> None:
    """Refuse a board_image_set whose JPEG is not on disk.

    The caller holds ``board_image_lock``. A URL for another board is
    left for sanitize to drop.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key the op is for.
        board_key: Board the op is for.
        ops: Ops about to be stored.

    Raises:
        BoardImageMissing: An allowed image URL has no file.
    """
    for op in ops:
        if not isinstance(op, dict) or str(op.get("type") or "") != "board_image_set":
            continue
        path = _stored_board_image_path(
            school,
            int(class_id),
            str(run_key),
            str(board_key),
            str(op.get("url") or ""),
        )
        if path is None:
            continue
        if not path.is_file():
            raise BoardImageMissing(
                "That picture isn't on the board anymore. Upload it again."
            )


def finish_board_image_ops(
    school: Any,
    class_id: int | None,
    run_key: str,
    board_key: str,
    ops: list[dict[str, Any]],
    append: Any,
) -> Any:
    """Store ops and prune under one board lock when the batch changes an image.

    The file check, the append, and the grace prune share the lock so a
    second attach cannot delete the JPEG between the check and the commit.

    Args:
        school: Open school database.
        class_id: ``classes.id``. ``None`` stores without an image check.
        run_key: Run key.
        board_key: Destination board.
        ops: Ops about to be stored.
        append: Zero-arg callable that stores ``ops``.

    Returns:
        Whatever ``append`` returns.

    Raises:
        BoardImageMissing: A board_image_set file is gone. ``append`` is not called.
    """
    image_batch = any(
        isinstance(op, dict)
        and str(op.get("type") or "") in {"board_image_set", "board_image_remove"}
        for op in ops
    )
    if class_id is None or not image_batch:
        return append()
    with board_image_lock(school, int(class_id), board_key):
        require_attached_board_images(
            school, int(class_id), str(run_key), str(board_key), ops
        )
        saved = append()
        _clear_pending_for_attached_ops(
            school, int(class_id), str(run_key), str(board_key), ops
        )
        prune_unreferenced_board_images(
            school,
            int(class_id),
            str(run_key),
            str(board_key),
            written_at=time.time(),
        )
        return saved


def store_student_board_image(
    school: Any,
    class_id: int,
    run_key: str,
    board_key: str,
    uploaded: Any,
) -> dict[str, str]:
    """Validate, re-encode, and store one student board image atomically.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for retention paths.
        board_key: Destination board.
        uploaded: Flask file storage or raw bytes.

    Returns:
        Dict with ``image_url`` and ``filename``.

    Raises:
        ValueError: The upload is missing or invalid, the class is gone,
            team boards refused the upload, or this board already has its
            never-attached pictures (five on a solo board, ten on a team board).
    """
    try:
        from board_contribution import is_team_board_key, refuse_team_board_image_writes
    except ImportError:
        from lms.board_contribution import is_team_board_key, refuse_team_board_image_writes
    if is_team_board_key(str(board_key)):
        refuse_team_board_image_writes(str(board_key), [{"type": "board_image_set"}])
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
    folder = board_image_root(school, int(class_id), run_key, board_key)
    with board_image_lock(school, int(class_id), board_key):
        if not _class_still_stored(school, int(class_id)):
            raise ValueError("This class is no longer available.")
        written_at = time.time()
        folder.mkdir(parents=True, exist_ok=True)
        # Aged unreferenced files free a slot before the cap is applied.
        # The new JPEG is not on disk yet, so this prune cannot remove it.
        prune_unreferenced_board_images(
            school,
            int(class_id),
            run_key,
            board_key,
            written_at=written_at,
        )
        target = folder / stored_name
        referenced, attached = _live_image_name_sets(
            school, int(class_id), run_key, board_key, folder
        )
        waiting = [
            path
            for path in _unreferenced_jpegs(folder, referenced)
            if path.name not in attached
        ]
        if not target.is_file() and len(waiting) >= pending_board_image_cap(board_key):
            raise ValueError(pending_board_image_message(board_key))
        if not target.is_file():
            tmp = folder / f".{stored_name}.tmp"
            tmp.write_bytes(encoded)
            os.replace(tmp, target)
        # A fresh store is pending even when the hash was attached before.
        # Touch the mtime so the grace window starts now, and drop the
        # hash from the replaced set until the next attach.
        os.utime(target, None)
        _mark_image_pending(folder, stored_name)
    url = (
        f"/api/classes/{int(class_id)}/{BOARD_IMAGES_DIR}/"
        f"{_safe_run_segment(run_key)}/"
        f"{_safe_board_segment(board_key)}/{stored_name}"
    )
    return {"filename": stored_name, "image_url": url}


def parse_board_image_api_path(path: str) -> tuple[int, str, str, str] | None:
    """Parse a confined board-images API path.

    Args:
        path: Full path starting with ``/api/classes/``.

    Returns:
        Tuple or None when the shape does not match.
    """
    token = str(path or "").strip().split("?", 1)[0]
    if not token.startswith("/"):
        return None
    match = BOARD_IMAGE_API_PATH_RE.fullmatch(token)
    if match is None:
        return None
    run_segment = match.group("run")
    board_segment = match.group("board")
    if run_segment in {".", ".."} or board_segment in {".", ".."}:
        return None
    try:
        class_id = int(match.group("cid"))
    except ValueError:
        return None
    filename = str(match.group("file") or "").lower()
    if not _STORED_IMAGE.fullmatch(filename):
        return None
    return class_id, run_segment, board_segment, filename



def board_image_file(
    school: Any,
    class_id: int,
    run_segment: str,
    board_segment: str,
    filename: str,
) -> Path | None:
    """Confined path to one stored board image file.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_segment: URL path segment for the run (not the raw run key).
        board_segment: URL path segment for the board key.
        filename: Stored basename.
    """
    anchor = _board_images_anchor(school)
    if anchor is None:
        return None
    base = (anchor / str(int(class_id)) / str(run_segment) / str(board_segment)).resolve()
    try:
        base.relative_to(anchor)
    except ValueError:
        return None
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


def board_image_url_allowed(
    url: str, class_id: int, run_key: str, board_key: str
) -> bool:
    """True when a stored board image URL points at this class, run, and board."""
    token = str(url or "").strip().split("?", 1)[0]
    if not BOARD_IMAGE_API_PATH_RE.fullmatch(token):
        return False
    parsed = parse_board_image_api_path(token)
    if parsed is None:
        return False
    cid, run_segment, board_segment, _name = parsed
    if int(cid) != int(class_id):
        return False
    if _safe_run_segment(run_key) != str(run_segment):
        return False
    return _safe_board_segment(board_key) == str(board_segment)


def board_image_url_matches_board(
    url: str, class_id: int, run_key: str, board_key: str
) -> bool:
    """True when ``url`` is confined to this class, run, and board."""
    return board_image_url_allowed(url, class_id, run_key, board_key)



def _coerce_board_image_set_op(
    op: dict[str, Any],
    class_id: int,
    run_key: str,
    board_key: str,
) -> dict[str, Any] | None:
    """Return a cleaned board_image_set op or None when the URL is rejected."""
    rect = normalize_board_image_rect(op)
    url = str(op.get("url") or "").strip()
    if not url or rect is None:
        return None
    if not board_image_url_allowed(url, int(class_id), str(run_key), str(board_key)):
        return None
    image_id = str(op.get("id") or "board-image").strip()[:80] or "board-image"
    return {"type": "board_image_set", "id": image_id, "url": url, **rect}


def sanitize_board_image_ops(
    ops: list[dict[str, Any]],
    class_id: int,
    run_key: str,
    board_key: str,
    *,
    owner: str = "",
) -> list[dict[str, Any]]:
    """Drop hostile board image ops before any store append."""
    try:
        from board_contribution import refuse_team_board_image_writes
    except ImportError:
        from lms.board_contribution import refuse_team_board_image_writes
    refuse_team_board_image_writes(str(board_key), ops, owner=str(owner or ""))
    cleaned: list[dict[str, Any]] = []
    for raw in ops:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or "").strip()
        if kind == "board_image_set":
            item = _coerce_board_image_set_op(raw, int(class_id), str(run_key), str(board_key))
            if item is not None:
                cleaned.append(item)
            continue
        if kind == "board_image_remove":
            image_id = str(raw.get("id") or "board-image").strip()[:80] or "board-image"
            cleaned.append({"type": "board_image_remove", "id": image_id})
            continue
        cleaned.append(raw)
    return cleaned


def _live_session_id_for_run_key(school: Any, run_key: str) -> int | None:
    """Resolve ``live_class_sessions.id`` for a question board run key."""
    try:
        from question_board import parse_board_run_key
    except ImportError:
        from lms.question_board import parse_board_run_key
    try:
        parsed = parse_board_run_key(str(run_key or ""))
    except ValueError:
        return None
    if str(parsed.kind or "") != "question" or parsed.n is None:
        return None
    with getattr(school, "_lock", None) or _NullLock():
        row = school.conn.execute(
            "SELECT live_session_id FROM live_session_prompts WHERE id = ?",
            (int(parsed.n),),
        ).fetchone()
    if row is None:
        return None
    try:
        return int(row["live_session_id"])
    except (TypeError, ValueError, KeyError):
        return None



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
    board_segment: str,
    *,
    teacher_user_id: int | None = None,
) -> bool:
    """True when ``student_id`` or the class teacher may GET this image file.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        student_id: Authenticated roster id or None.
        run_segment: URL folder segment for the run.
        board_segment: URL folder segment for the board key.
        teacher_user_id: Staff user id when a teacher is logged in.
    """
    if teacher_user_id is not None:
        try:
            if school.teacher_owns_class(int(teacher_user_id), int(class_id)):
                return True
        except (AttributeError, TypeError, ValueError):
            pass
    board_key = _board_key_from_segment(board_segment)
    for run_key in run_keys_for_segment(school, int(class_id), run_segment):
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
        sid = _live_session_id_for_run_key(school, str(run_key))
        if sid is None:
            return out
        for member in school.list_live_session_team_members(sid, order):
            try:
                out.add(int(member["student_id"]))
            except (TypeError, ValueError, KeyError):
                continue
    return out




def retain_board_images(
    school: Any, class_id: int, run_key: str, board_key: str
) -> None:
    """Delete unreferenced JPEGs older than the grace window.

    The current image and the submitted copy stay. A teammate's upload
    from the last ``BOARD_IMAGE_GRACE_SECONDS`` stays too.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Run key for this board.
        board_key: Destination board.
    """
    try:
        board_image_root(school, int(class_id), run_key, board_key)
    except ValueError:
        return
    with board_image_lock(school, int(class_id), board_key):
        prune_unreferenced_board_images(
            school,
            int(class_id),
            run_key,
            board_key,
            written_at=time.time(),
        )



def _copy_has_answer_content(
    blob: dict[str, Any], text: Any, draft: Any, feedback: Any
) -> bool:
    """True when a copy still has ink, labels, typed text, or feedback.

    ``board_image`` is not content. An image-only copy is empty once that
    key is removed.

    Args:
        blob: Parsed ``strokes_json`` without ``board_image``.
        text: Typed answer column.
        draft: Shared draft column.
        feedback: Teacher feedback column.
    """
    strokes = blob.get("strokes")
    texts = blob.get("texts")
    if isinstance(strokes, list) and len(strokes) > 0:
        return True
    if isinstance(texts, list) and len(texts) > 0:
        return True
    if str(text or "").strip() or str(draft or "").strip() or str(feedback or "").strip():
        return True
    return False


def clear_deleted_run_copy_images(school: Any, class_id: int, run_key: str) -> None:
    """Drop image pointers on copies after this run's files are removed.

    Used when the run itself is being deleted (Lesson Slides delete).
    A copy that still has strokes, labels, typed text, a draft, or
    feedback keeps its row with ``board_image`` removed. A copy with
    nothing else is deleted so it cannot point at a missing file.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Participation run key whose image folders are purged.
    """
    key = str(run_key or "").strip()
    if not key:
        return
    prefix = key + "~"
    lock = getattr(school, "_lock", None) or _NullLock()
    with lock:
        rows = school.conn.execute(
            """
            SELECT id, run_key, strokes_json, text, draft_text, feedback_text
            FROM board_answer_copies
            WHERE class_id = ?
            """,
            (int(class_id),),
        ).fetchall()
        for row in rows:
            run = str(row["run_key"] or "")
            if run != key and not str(run).startswith(prefix):
                continue
            try:
                blob = json.loads(str(row["strokes_json"] or "{}"))
            except json.JSONDecodeError:
                blob = {}
            if not isinstance(blob, dict):
                blob = {}
            blob.pop("board_image", None)
            if not _copy_has_answer_content(
                blob, row["text"], row["draft_text"], row["feedback_text"]
            ):
                school.conn.execute(
                    "DELETE FROM board_answer_copies WHERE id = ?",
                    (int(row["id"]),),
                )
                continue
            encoded = json.dumps(
                blob, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
            school.conn.execute(
                """
                UPDATE board_answer_copies
                SET strokes_json = ?, byte_size = ?
                WHERE id = ?
                """,
                (encoded, len(encoded.encode("utf-8")), int(row["id"])),
            )
        school.conn.commit()


def _purge_one_board_dir(school: Any, class_id: int, folder: Path) -> None:
    """Delete one board directory while holding that board's lock.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        folder: ``board-images/{class}/{run}/{board}``.
    """
    board_key = _board_key_from_segment(folder.name)
    with board_image_lock(school, int(class_id), board_key):
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
        elif folder.is_file():
            try:
                folder.unlink()
            except OSError:
                pass


def _purge_run_dir(school: Any, class_id: int, run_dir: Path) -> None:
    """Delete every board under one run, each under its own lock.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_dir: ``board-images/{class}/{run}``.
    """
    if not run_dir.exists():
        return
    if run_dir.is_file():
        try:
            run_dir.unlink()
        except OSError:
            pass
        return
    for board_dir in list(run_dir.iterdir()):
        if board_dir.is_dir():
            _purge_one_board_dir(school, int(class_id), board_dir)
        elif board_dir.is_file():
            try:
                board_dir.unlink()
            except OSError:
                pass
    shutil.rmtree(run_dir, ignore_errors=True)


def _remove_board_image_locks(school: Any, class_id: int) -> None:
    """Remove ``board-image-locks/{class_id}`` after its locks are released.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
    """
    data = Path(getattr(school, "data_dir", "") or "")
    if not str(data):
        return
    target = data / BOARD_IMAGE_LOCKS_DIR / str(int(class_id))
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)


def purge_board_images_for_run_family(school: Any, class_id: int, run_key: str) -> None:
    """Delete image folders for one run key and its ``~`` suffixes.

    Each board directory is removed while that board's lock is held, so an
    upload cannot land a file in the middle of the delete.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Session or link run key, without a question suffix.
    """
    anchor = _board_images_anchor(school)
    if anchor is None:
        return
    class_root = (anchor / str(int(class_id))).resolve()
    try:
        class_root.relative_to(anchor.resolve())
    except ValueError:
        return
    if not class_root.is_dir():
        return
    prefix = _safe_run_segment(run_key)
    if not prefix or prefix in {".", ".."}:
        return
    for child in list(class_root.iterdir()):
        name = child.name
        if name != prefix and not name.startswith(prefix + "~"):
            continue
        try:
            child.resolve().relative_to(class_root)
        except ValueError:
            continue
        if child.is_dir():
            _purge_run_dir(school, int(class_id), child)
        elif child.is_file():
            try:
                child.unlink()
            except OSError:
                pass


def purge_board_images_for_class(school: Any, class_id: int) -> None:
    """Delete one class's board images and its lock directory.

    Called after the class row is gone. Each board is deleted under its
    lock. The lock directory is removed only after those locks are released.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
    """
    anchor = _board_images_anchor(school)
    if anchor is not None:
        target = (anchor / str(int(class_id))).resolve()
        try:
            target.relative_to(anchor.resolve())
        except ValueError:
            target = None
        if target is not None and target.is_dir():
            for child in list(target.iterdir()):
                if child.is_dir():
                    _purge_run_dir(school, int(class_id), child)
                elif child.is_file():
                    try:
                        child.unlink()
                    except OSError:
                        pass
            shutil.rmtree(target, ignore_errors=True)
    _remove_board_image_locks(school, int(class_id))


class _NullLock:
    """No-op lock when the school object has no mutex."""

    def __enter__(self) -> _NullLock:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def purge_board_images_for_board(
    school: Any, class_id: int, run_key: str, board_key: str
) -> None:
    """Delete every stored image for one board.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.
        board_key: Destination board.
    """
    try:
        folder = board_image_root(school, int(class_id), run_key, board_key)
    except ValueError:
        return
    with board_image_lock(school, int(class_id), board_key):
        if not folder.is_dir():
            return
        for child in list(folder.iterdir()):
            if child.is_file():
                try:
                    child.unlink()
                except OSError:
                    pass
        try:
            folder.rmdir()
        except OSError:
            pass


def purge_board_images_for_run(school: Any, class_id: int, run_key: str) -> None:
    """Delete every file under one run's board-images folder.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        run_key: Question or catch-up run key.
    """
    try:
        folder = board_run_root(school, int(class_id), run_key)
    except ValueError:
        return
    _purge_run_dir(school, int(class_id), folder)
