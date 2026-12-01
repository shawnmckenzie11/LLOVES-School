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
from html import unescape
from urllib.parse import unquote, urlparse

from PIL import Image, ImageDraw, ImageFont

SNAPSHOT_WIDTH = 640
SNAPSHOT_HEIGHT = 480
SNAPSHOT_RENDER_VERSION = 3
SNAPSHOT_DIR = "board-snapshots"
_HEX = re.compile(r"^[a-f0-9]{32}$")
_RGB = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$", re.IGNORECASE)
_MODULE_FILE_PATH_RE = re.compile(
    r"/(?:api/classes|staff/class)/(\d+)/module-files/(.+)$", re.IGNORECASE
)

_NEUTRAL_BACKGROUND_RGB = (245, 245, 245)

_LIVE_QUESTION_MARKER = "/live-question-images/"
_SVG_MAX_MARKUP_CHARS = 65536
_SVG_ATTR_REF_RE = re.compile(
    r"""(?:\bhref|\bxlink:href|\bsrc)\s*=\s*(?:(['"])(.*?)\1|([^\s>]+))""",
    re.IGNORECASE | re.DOTALL,
)
_SVG_CSS_URL_RE = re.compile(
    r"""url\s*\(\s*(['"]?)([^'")]+)\1\s*\)""",
    re.IGNORECASE,
)
_SVG_CSS_IMPORT_QUOTED_RE = re.compile(
    r"""@import\s+(['"])([^'"]+)\1""",
    re.IGNORECASE,
)
_SVG_CSS_IMPORT_URL_RE = re.compile(
    r"""@import\s+url\s*\(\s*(['"]?)([^'")]+)\1\s*\)""",
    re.IGNORECASE,
)


def _normalized_svg_ref(raw: str) -> str:
    """Normalize an SVG URL/reference after entity decoding and trimming."""
    return unescape(str(raw or "").strip())


def _svg_external_ref_allowed(ref: str) -> bool:
    """Return True when a reference is an in-document fragment or inline data image."""
    text = _normalized_svg_ref(ref)
    if not text:
        return True
    low = text.lower()
    if low.startswith("#"):
        return True
    if low.startswith("data:image/"):
        return True
    return False


def _svg_collect_external_refs(markup: str) -> list[str]:
    """Collect attribute and CSS references that might load external content."""
    refs: list[str] = []
    for match in _SVG_ATTR_REF_RE.finditer(markup):
        quoted = match.group(2)
        if quoted is not None:
            refs.append(quoted)
            continue
        unquoted = match.group(3)
        if unquoted:
            refs.append(unquoted)
    for match in _SVG_CSS_URL_RE.finditer(markup):
        refs.append(match.group(2))
    for match in _SVG_CSS_IMPORT_QUOTED_RE.finditer(markup):
        refs.append(match.group(2))
    for match in _SVG_CSS_IMPORT_URL_RE.finditer(markup):
        refs.append(match.group(2))
    return refs


def _safe_live_question_basename(filename: str) -> str | None:
    """Return a single-file name safe to read under a class upload folder."""
    name = unquote(str(filename or "").strip())
    if not name or name in {".", ".."} or ".." in name:
        return None
    if "/" in name or "\\" in name:
        return None
    base = Path(name).name
    if not base or base in {".", ".."} or base != name:
        return None
    return base


def _svg_is_safe_to_rasterize(data: bytes) -> bool:
    """Reject SVGs that pull external resources before PyMuPDF rasterizes them."""
    text = data.decode("utf-8", errors="ignore")
    if len(text) > _SVG_MAX_MARKUP_CHARS:
        return False
    sample = text.lower()
    if "<!doctype" in sample or "<!entity" in sample:
        return False
    if re.search(r"\bfile:", sample):
        return False
    for ref in _svg_collect_external_refs(text):
        if not _svg_external_ref_allowed(ref):
            return False
    return True



def _confined_file(path: Path, root: Path) -> Path | None:
    """Return ``path`` when it resolves inside ``root`` and is a regular file."""
    if not root:
        return None
    try:
        allowed = root.resolve()
        resolved = path.resolve()
        resolved.relative_to(allowed)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    return resolved


def _confined_snapshot_path(school: Any, class_id: int, path: Path | None) -> Path | None:
    """Ensure a board-snapshot file path stays under this class's snapshot directory."""
    if path is None:
        return None
    data = Path(getattr(school, "data_dir", "") or "")
    if not data:
        return None
    root = (data / SNAPSHOT_DIR / str(int(class_id))).resolve()
    return _confined_file(path, root)


def _background_bytes_for_url(
    school: Any, class_id: int, image_url: str
) -> bytes | None:
    """Load background bytes, or a truthy placeholder when the URL is refused."""
    wanted = str(image_url or "").strip()
    if not wanted:
        return None
    loaded = _load_snapshot_background(school, int(class_id), wanted)
    if loaded is not None:
        return loaded
    return b"\x00"


def _looks_like_svg(data: bytes) -> bool:
    """Return True when bytes look like an SVG document."""
    head = data[:1024].lstrip().lower()
    return head.startswith(b"<svg") or head.startswith(b"<?xml")


def _rasterize_background_fitz(data: bytes, width: int, height: int) -> bytes | None:
    """Rasterize SVG bytes to PNG at the board size using PyMuPDF."""
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError:
            return None
    if not _svg_is_safe_to_rasterize(data):
        return None
    doc = None
    try:
        doc = fitz.open(stream=data, filetype="svg")
        page = doc[0]
        rect = page.rect
        if rect.width <= 0 or rect.height <= 0:
            return None
        matrix = fitz.Matrix(width / float(rect.width), height / float(rect.height))
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png")
    except Exception:
        return None
    finally:
        if doc is not None:
            doc.close()


def _background_layer_image(
    background: bytes, width: int, height: int
) -> Image.Image | None:
    """Decode background bytes to an RGB image at board size, when possible."""
    if not background:
        return None
    try:
        img = Image.open(io.BytesIO(background))
        img.load()
        return img.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    except Exception:
        pass
    if _looks_like_svg(background):
        raster = _rasterize_background_fitz(background, width, height)
        if raster:
            try:
                img = Image.open(io.BytesIO(raster))
                img.load()
                return img.convert("RGB")
            except Exception:
                pass
    return None


def snapshot_id_v2(run_key: str, board_key: str, board_seq: int | None = None) -> str:
    """Digest for render v2, the same bytes main stored.

    Main hashed ``v2\\0{run}\\0{board}`` with nothing after the board key.

    Args:
        run_key: Question board run key.
        board_key: Board key.
        board_seq: Ignored. Kept so older callers still import.
    """
    _ = board_seq
    raw = (
        f"v2\0"
        f"{str(run_key or '').strip()}\0"
        f"{str(board_key or '').strip()}"
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def snapshot_id_v1(run_key: str, board_key: str) -> str:
    """Digest used before MCK-568 composited backgrounds (render v1).

    Args:
        run_key: Question board run key.
        board_key: ``solo:<id>`` or ``team:<n>``.
    """
    raw = f"{str(run_key or '').strip()}\0{str(board_key or '').strip()}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def snapshot_id(
    run_key: str, board_key: str, board_seq: int | None = None
) -> str:
    """Stable id for one board's snapshot file.

    Args:
        run_key: Question board run key.
        board_key: ``solo:<id>`` or ``team:<n>``.
        board_seq: Highest sequence included. Omit for legacy callers.
    """
    raw = (
        f"v{SNAPSHOT_RENDER_VERSION}\0"
        f"{str(run_key or '').strip()}\0"
        f"{str(board_key or '').strip()}\0"
        f"{int(board_seq or 0)}"
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def snapshot_digests_for_board(
    school: Any, run_key: str, board_key: str
) -> tuple[str, str, str]:
    """Return v3 head-seq, v2 seq-0, and v1 legacy digests for one board."""
    head = 0
    try:
        rows = school.boards.load_keys(str(run_key), [str(board_key)])
        head = max((int(r.get("board_seq") or 0) for r in rows), default=0)
    except Exception:
        head = 0
    v3 = snapshot_id(run_key, board_key, head)
    v2 = snapshot_id_v2(run_key, board_key, 0)
    v1 = snapshot_id_v1(run_key, board_key)
    return v3, v2, v1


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
        v3, v2, v1 = snapshot_digests_for_board(school, run_key, key)
        if token in {v3, v2, v1}:
            return True
    return False


def resolve_snapshot_file(
    school: Any,
    class_id: int,
    session_id: int,
    prompt_id: int,
    digest: str,
) -> Path | None:
    """Resolve a snapshot PNG on disk for an authorized digest.

    Catch-up and older vote tiles may still reference a v1 digest while
    a newer v2 file exists for the same board, or the reverse.
    """
    token = str(digest or "").strip().lower()
    if not snapshot_belongs_to_prompt(school, int(session_id), int(prompt_id), token):
        return None
    direct = snapshot_path(school, int(class_id), token)
    confined = _confined_snapshot_path(school, int(class_id), direct)
    if confined is not None:
        return confined
    try:
        from question_board import question_run_key
    except ImportError:
        from lms.question_board import question_run_key

    session = school.get_live_session(int(session_id))
    if session is None:
        return None
    run_key = question_run_key(str(session.get("run_key") or ""), int(prompt_id))
    if not run_key:
        return None
    seen: set[str] = set()
    for item in school.boards.load_keys(run_key, None):
        key = str(item.get("board_key") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        v3, v2, v1 = snapshot_digests_for_board(school, run_key, key)
        if token not in {v3, v2, v1}:
            continue
        for alt in {v3, v2, v1, token}:
            candidate = snapshot_path(school, int(class_id), alt)
            confined = _confined_snapshot_path(school, int(class_id), candidate)
            if confined is not None:
                return confined
    return None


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


def _read_path_bytes(path: Path) -> bytes | None:
    """Read one image file from disk when it exists."""
    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _load_live_question_image_bytes(
    school: Any, class_id: int, path: str
) -> bytes | None:
    """Load bytes from this class's confined ``live-question-images`` folder only."""
    if _LIVE_QUESTION_MARKER not in path:
        return None
    tail = unquote(path.split(_LIVE_QUESTION_MARKER, 1)[-1].strip("/"))
    if not tail or ".." in tail.split("/"):
        return None
    segments = [seg for seg in tail.split("/") if seg]
    if not segments:
        return None
    if len(segments) >= 2:
        try:
            folder = int(segments[0])
        except ValueError:
            return None
        if folder != int(class_id):
            return None
        filename = segments[-1]
    else:
        filename = segments[0]
    safe_name = _safe_live_question_basename(filename)
    if safe_name is None:
        return None
    root = Path(getattr(school, "data_dir", "") or "")
    if not root:
        return None
    base = (root / "live-question-images" / str(int(class_id))).resolve()
    candidate = base / safe_name
    confined = _confined_file(candidate, base)
    if confined is None:
        return None
    return _read_path_bytes(confined)


def _load_module_file_background_bytes(
    school: Any, class_id: int, path: str
) -> bytes | None:
    """Load one pack module-file image the same way the module-file route does."""
    match = _MODULE_FILE_PATH_RE.search(path)
    if match is None:
        return None
    cid = int(match.group(1))
    if cid != int(class_id):
        cid = int(class_id)
    rel = unquote(match.group(2).strip("/"))
    try:
        from components import library_file_path
    except ImportError:
        from lms.components import library_file_path
    try:
        from question_math import module_file_lookup_relpaths
    except ImportError:
        from lms.question_math import module_file_lookup_relpaths
    try:
        cls = school.enrich_class(school.game.get_class(cid))
    except (KeyError, AttributeError):
        return None
    try:
        from app import _ready_library
    except ImportError:
        from lms.app import _ready_library
    library_id, _error = _ready_library(school, cls)
    if not library_id:
        return None
    data_dir = Path(getattr(school, "data_dir", "") or "")
    for candidate in module_file_lookup_relpaths(rel):
        target = library_file_path(school, data_dir, int(library_id), candidate)
        if target is not None:
            data = _read_path_bytes(target)
            if data is not None:
                return data
    return None


def _load_student_board_image_bytes(
    school: Any, class_id: int, path: str
) -> bytes | None:
    """Load one confined student upload from ``board-images`` storage.

    Args:
        school: Open school database.
        class_id: ``classes.id``.
        path: Request path containing ``/board-images/``.
    """
    try:
        from board_student_images import (
            BOARD_IMAGES_DIR,
            board_image_file,
            parse_board_image_api_path,
        )
    except ImportError:
        from lms.board_student_images import (
            BOARD_IMAGES_DIR,
            board_image_file,
            parse_board_image_api_path,
        )
    parsed = parse_board_image_api_path(path)
    if parsed is None:
        marker = f"/{BOARD_IMAGES_DIR}/"
        if marker not in path:
            return None
        head, tail = path.split(marker, 1)
        prefix = head.rstrip("/")
        class_match = re.search(r"/classes/(\d+)$", prefix)
        if class_match is None or int(class_match.group(1)) != int(class_id):
            return None
        parts = [p for p in tail.strip("/").split("/") if p]
        if len(parts) != 3:
            return None
        parsed = (int(class_id), parts[0], parts[1], parts[2])
    cid, run_segment, board_segment, filename = parsed
    if int(cid) != int(class_id):
        return None
    target = board_image_file(
        school, int(class_id), str(run_segment), str(board_segment), str(filename)
    )
    if target is None or not target.is_file():
        return None
    return _read_path_bytes(target)


def _load_snapshot_background(
    school: Any, class_id: int, image_url: str
) -> bytes | None:
    """Load image bytes for board ink backgrounds and question stems."""
    text = str(image_url or "").strip()
    if not text or text.startswith("data:"):
        return None
    parsed = urlparse(text)
    path = parsed.path if parsed.scheme or parsed.netloc else text
    student = _load_student_board_image_bytes(school, int(class_id), path)
    if student is not None:
        return student
    data = _load_live_question_image_bytes(school, int(class_id), path)
    if data is not None:
        return data
    try:
        from curriculum_bank_images import _static_file, file_for_curriculum_image_url
    except ImportError:
        from lms.curriculum_bank_images import _static_file, file_for_curriculum_image_url
    static = _static_file(path if path.startswith("/static/") else text)
    if static is not None:
        return _read_path_bytes(static[0])
    curriculum = file_for_curriculum_image_url(path)
    if curriculum is not None:
        return _read_path_bytes(curriculum)
    return _load_module_file_background_bytes(school, int(class_id), path)


def _paste_board_image_layer(
    image: Image.Image,
    board_image: dict[str, Any] | None,
    student_bytes: bytes | None,
) -> bool:
    """Composite a student upload under future ink on a snapshot tile.

    Args:
        image: Mutable RGB canvas.
        board_image: Folded ``board_image`` with url and normalized rect.
        student_bytes: Loaded JPEG/PNG bytes when already resolved.

    Returns:
        True when a visible image layer was painted.
    """
    if not isinstance(board_image, dict):
        return False
    data = student_bytes
    if data is None:
        return False
    try:
        under = Image.open(io.BytesIO(data))
        under.load()
        under = under.convert("RGB")
    except Exception:
        return False
    width, height = image.size
    try:
        x = float(board_image.get("x") or 0) * width
        y = float(board_image.get("y") or 0) * height
        w = float(board_image.get("w") or 0) * width
        h = float(board_image.get("h") or 0) * height
    except (TypeError, ValueError):
        return False
    if w <= 1 or h <= 1:
        return False
    gap = Image.new("RGB", (int(round(w)), int(round(h))), _NEUTRAL_BACKGROUND_RGB)
    fitted = under.resize(gap.size, Image.Resampling.LANCZOS)
    gap.paste(fitted, (0, 0))
    image.paste(gap, (int(round(x)), int(round(y))))
    return True


def render_board_png(
    strokes: list[dict[str, Any]] | None,
    texts: list[dict[str, Any]] | None = None,
    equations: list[dict[str, Any]] | None = None,
    *,
    background: bytes | None = None,
    board_image: dict[str, Any] | None = None,
    student_image_bytes: bytes | None = None,
) -> bytes:
    """Paint stored ink onto a white PNG, optionally compositing a background.

    Returns empty bytes when no visible ink remains after painting.
    """
    width, height = SNAPSHOT_WIDTH, SNAPSHOT_HEIGHT
    image = Image.new("RGB", (width, height), (255, 255, 255))
    if background:
        under = _background_layer_image(background, width, height)
        if under is not None:
            image.paste(under, (0, 0))
        else:
            image = Image.new("RGB", (width, height), _NEUTRAL_BACKGROUND_RGB)
    student_layer = False
    if board_image and student_image_bytes:
        student_layer = _paste_board_image_layer(image, board_image, student_image_bytes)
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
    if not painted and not student_layer:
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
    head = 0
    try:
        rows = school.boards.load_keys(str(run_key), [str(board_key)])
        head = max((int(r.get("board_seq") or 0) for r in rows), default=0)
    except Exception:
        head = 0
    digest = snapshot_id(run_key, board_key, head)
    path = snapshot_path(school, int(class_id), digest)
    if path is None:
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    if path.is_file():
        blob = path.read_bytes()
        if snapshot_is_usable(blob):
            return snapshot_url(int(session_id), int(prompt_id), digest)
    view = load_board_view(school, run_key, board_key)
    background = _background_bytes_for_url(
        school, int(class_id), background_image_url
    )
    board_image = view.get("board_image") if isinstance(view.get("board_image"), dict) else None
    student_bytes = None
    if board_image:
        try:
            from board_student_images import board_image_url_matches_board
        except ImportError:
            from lms.board_student_images import board_image_url_matches_board
        img_url = str(board_image.get("url") or "")
        if board_image_url_matches_board(img_url, int(class_id), run_key, board_key):
            student_bytes = _load_snapshot_background(school, int(class_id), img_url)
        else:
            board_image = None
    blob = render_board_png(
        list(view.get("strokes") or []),
        list(view.get("texts") or []),
        list(view.get("equations") or []),
        background=background,
        board_image=board_image if student_bytes else None,
        student_image_bytes=student_bytes,
    )
    if not snapshot_is_usable(blob):
        raise ValueError("Show Your Work votes need a picture for each kept board.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return snapshot_url(int(session_id), int(prompt_id), digest)
