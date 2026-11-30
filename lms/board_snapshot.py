"""MCK-558: one PNG snapshot per board, referenced by vote options.

The vote stores only a path to this file. A later wipe or MCK-557
cleanup can drop the one board file. Image bytes never go into the
vote payload.
"""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont

SNAPSHOT_WIDTH = 640
SNAPSHOT_HEIGHT = 480
SNAPSHOT_RENDER_VERSION = 2
SNAPSHOT_DIR = "board-snapshots"
_HEX = re.compile(r"^[a-f0-9]{32}$")
_RGB = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$", re.IGNORECASE)


def snapshot_id(run_key: str, board_key: str) -> str:
    """Stable id for one board's snapshot file.

    Args:
        run_key: Question board run key.
        board_key: ``solo:<id>`` or ``team:<n>``.
    """
    raw = (
        f"v{SNAPSHOT_RENDER_VERSION}\0"
        f"{str(run_key or '').strip()}\0"
        f"{str(board_key or '').strip()}"
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def snapshot_url(session_id: int, prompt_id: int, digest: str) -> str:
    """Signed-in URL for one board snapshot.

    Args:
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        digest: Value from :func:`snapshot_id`.
    """
    return (
        f"/api/live-sessions/{int(session_id)}"
        f"/questions/{int(prompt_id)}/board-snapshots/{digest}.png"
    )


def snapshot_belongs_to_prompt(
    school: Any, session_id: int, prompt_id: int, digest: str
) -> bool:
    """True when ``digest`` is the snapshot id of a board on this prompt's run.

    A snapshot from a different prompt, or a digest that is not a
    stored board key on this run, does not belong.
    """
    token = str(digest or "").strip().lower()
    if not _HEX.match(token):
        return False
    session = school.get_live_session(int(session_id))
    if session is None:
        return False
    with school._lock:
        row = school.conn.execute(
            "SELECT live_session_id FROM live_session_prompts WHERE id = ?",
            (int(prompt_id),),
        ).fetchone()
    if row is None or int(row["live_session_id"]) != int(session_id):
        return False
    try:
        from question_board import question_run_key
    except ImportError:
        from lms.question_board import question_run_key
    run_key = question_run_key(str(session.get("run_key") or ""), int(prompt_id))
    if not run_key:
        return False
    seen: set[str] = set()
    for item in school.boards.load_keys(run_key, None):
        key = str(item.get("board_key") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        if snapshot_id(run_key, key) == token:
            return True
    return False


def snapshot_path(school: Any, class_id: int, digest: str) -> Path | None:
    """Filesystem path for a stored board snapshot, or ``None`` if the id is bad."""
    token = str(digest or "").strip().lower()
    if not _HEX.match(token):
        return None
    root = Path(getattr(school, "data_dir", "") or "")
    if not root:
        return None
    return root / SNAPSHOT_DIR / str(int(class_id)) / f"{token}.png"


def _parse_color(raw: Any, default: str = "#111827") -> tuple[int, int, int]:
    """Return an RGB tuple from a CSS hex colour."""
    text = str(raw or "").strip() or default
    match = _RGB.match(text)
    if not match:
        text = default
        match = _RGB.match(text)
    hex_color = match.group(1)
    if len(hex_color) == 3:
        hex_color = "".join(ch * 2 for ch in hex_color)
    return tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _points(raw: Any) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for item in raw or []:
        try:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                x, y = float(item[0]), float(item[1])
            elif isinstance(item, dict):
                x, y = float(item.get("x")), float(item.get("y"))
            else:
                continue
        except (TypeError, ValueError):
            continue
        out.append((x, y))
    return out


def _load_snapshot_background(
    school: Any, class_id: int, image_url: str
) -> bytes | None:
    """Load bytes for a stored live-question image used under board ink."""
    text = str(image_url or "").strip()
    if not text or text.startswith("data:"):
        return None
    parsed = urlparse(text)
    path = parsed.path if parsed.scheme or parsed.netloc else text
    marker = "/live-question-images/"
    if marker not in path:
        return None
    tail = path.split(marker, 1)[-1].strip("/")
    if not tail:
        return None
    parts = tail.split("/", 1)
    folder_id = parts[0] if len(parts) > 1 else str(int(class_id))
    filename = parts[-1]
    root = Path(getattr(school, "data_dir", "") or "")
    if not root:
        return None
    candidate = root / "live-question-images" / folder_id / filename
    if not candidate.is_file():
        candidate = root / "live-question-images" / str(int(class_id)) / filename
    if not candidate.is_file():
        return None
    try:
        return candidate.read_bytes()
    except OSError:
        return None


def render_board_png(
    strokes: list[dict[str, Any]] | None,
    texts: list[dict[str, Any]] | None = None,
    equations: list[dict[str, Any]] | None = None,
    *,
    background: bytes | None = None,
) -> bytes:
    """Paint stored ink onto a white PNG, optionally compositing a background.

    Returns empty bytes when no visible ink remains after painting.
    """
    width, height = SNAPSHOT_WIDTH, SNAPSHOT_HEIGHT
    image = Image.new("RGB", (width, height), (255, 255, 255))
    if background:
        try:
            under = Image.open(io.BytesIO(background)).convert("RGB")
            under = under.resize((width, height), Image.Resampling.LANCZOS)
            image.paste(under, (0, 0))
        except Exception:
            pass
    draw = ImageDraw.Draw(image)
    painted = False
    for stroke in strokes or []:
        pts = _points(stroke.get("points") if isinstance(stroke, dict) else None)
        if not pts:
            continue
        color = _parse_color(stroke.get("color") if isinstance(stroke, dict) else "")
        xy = [(x * width, y * height) for x, y in pts]
        if len(xy) == 1:
            x, y = xy[0]
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=color)
        else:
            draw.line(xy, fill=color, width=3, joint="curve")
        painted = True
    font = ImageFont.load_default()
    for label in texts or []:
        if not isinstance(label, dict):
            continue
        body = str(label.get("text") or "").strip()
        if not body:
            continue
        try:
            x = float(label.get("x") or 0) * width
            y = float(label.get("y") or 0) * height
        except (TypeError, ValueError):
            continue
        draw.text((x, y), body, fill=_parse_color(label.get("color")), font=font)
        painted = True
    for eq in equations or []:
        if not isinstance(eq, dict):
            continue
        latex = str(eq.get("latex") or "").strip()
        if not latex:
            continue
        try:
            x = float(eq.get("x") or 0) * width
            y = float(eq.get("y") or 0) * height
        except (TypeError, ValueError):
            continue
        draw.text((x, y), latex, fill=_parse_color(eq.get("color")), font=font)
        painted = True
    if not painted:
        return b""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def snapshot_is_usable(blob: bytes) -> bool:
    """True when the bytes are a non-blank PNG with visible ink."""
    if not blob or len(blob) < 64 or not blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    try:
        image = Image.open(io.BytesIO(blob))
        image.load()
    except Exception:
        return False
    if image.width < 8 or image.height < 8:
        return False
    sample = image.convert("RGB")
    extrema = sample.getextrema()
    # A nearly all-white or all-one-colour tile is a failed snapshot.
    if all(lo == hi for lo, hi in extrema) and all(
        lo >= 250 for lo, _hi in extrema
    ):
        return False
    return True


def load_board_view(school: Any, run_key: str, board_key: str) -> dict[str, Any]:
    """Fold stored ink for one board, without feedback-layer strokes."""
    try:
        from board_ops import fold_one_board
    except ImportError:
        from lms.board_ops import fold_one_board

    key = str(board_key or "").strip()
    run = str(run_key or "").strip()
    if not key or not run:
        return {"strokes": [], "texts": []}
    rows = school.boards.load_keys(run, [key])
    return fold_one_board(rows, include_feedback=False)


def ensure_board_snapshot(
    school: Any,
    *,
    class_id: int,
    session_id: int,
    prompt_id: int,
    run_key: str,
    board_key: str,
    background_image_url: str = "",
) -> str:
    """Write the board's snapshot once if needed, and return its signed-in URL.

    Args:
        school: Open school database.
        class_id: Game-show ``classes.id``.
        session_id: ``live_class_sessions.id``.
        prompt_id: ``live_session_prompts.id``.
        run_key: Question board run key.
        board_key: Board the option came from.

    Returns:
        The snapshot URL.

    Raises:
        ValueError: The board has no usable ink snapshot.
    """
    digest = snapshot_id(run_key, board_key)
    path = snapshot_path(school, int(class_id), digest)
    if path is None:
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    if path.is_file():
        blob = path.read_bytes()
        if snapshot_is_usable(blob):
            return snapshot_url(int(session_id), int(prompt_id), digest)
    view = load_board_view(school, run_key, board_key)
    background = _load_snapshot_background(
        school, int(class_id), background_image_url
    )
    blob = render_board_png(
        list(view.get("strokes") or []),
        list(view.get("texts") or []),
        list(view.get("equations") or []),
        background=background,
    )
    if not snapshot_is_usable(blob):
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return snapshot_url(int(session_id), int(prompt_id), digest)
