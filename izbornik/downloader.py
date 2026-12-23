"""Safe path computation, magic-byte file verification, duplicate checks, Calibre conversion, and exports."""

from __future__ import annotations

import datetime
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, Optional

from .models import BookCandidate, BookRowState, FormatLink

_UNSAFE_FS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_HTML_SIGNATURES = (b"<!doctype html", b"<html", b"<head", b"<?xml version=\"1.0\" encoding=\"utf-8\"?><!doctype html")


def sanitize_filename(name: str, max_len: int = 110) -> str:
    clean = _UNSAFE_FS_RE.sub(" ", name)
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    clean = clean.replace("..", ".")
    if not clean or clean.upper() in _WINDOWS_RESERVED:
        clean = "untitled"
    if len(clean) > max_len:
        clean = clean[:max_len].rstrip(" .")
    return clean or "untitled"


def _ensure_within_base(base_dir: Path, target: Path) -> Path:
    """Prevent path traversal outside base_dir."""
    resolved_base = base_dir.expanduser().resolve()
    resolved_target = target.expanduser().resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError(f"Небезопасный путь сохранения за пределами папки загрузок: {target}")
    return target


def candidate_stem(candidate: BookCandidate, organize_by_author: bool = False) -> tuple[str, str]:
    """Return (author_folder_or_empty, filename_stem) for a candidate."""
    author = sanitize_filename(candidate.author_display, max_len=60)
    title = sanitize_filename(candidate.title, max_len=100)
    if organize_by_author:
        return author, title
    stem = f"{author} — {title}" if candidate.authors else title
    return "", stem


def find_existing_book(
    base_dir: Path,
    candidate: BookCandidate,
    organize_by_author: bool = False,
) -> Optional[Path]:
    """Check whether a book with the same sanitized author/title already exists in base_dir."""
    if not base_dir.exists():
        return None
    sub, stem = candidate_stem(candidate, organize_by_author=organize_by_author)
    folder = (base_dir / sub) if sub else base_dir
    if not folder.exists():
        return None
    for ext in ("epub", "fb2", "fb2.zip", "pdf", "mobi", "azw3", "djvu", "txt"):
        probe = folder / f"{stem}.{ext}"
        if probe.is_file() and probe.stat().st_size > 128:
            return probe
    return None


def build_target_path(
    base_dir: Path,
    candidate: BookCandidate,
    link: FormatLink,
    organize_by_author: bool = False,
) -> Path:
    """Compute a collision-safe, traversal-checked local file path for a downloaded book."""
    ext = re.sub(r"[^a-z0-9.]+", "", link.fmt.lower().strip(".")) or "bin"
    if link.url.lower().endswith(".fb2.zip") and ext == "fb2":
        ext = "fb2.zip"

    sub, stem = candidate_stem(candidate, organize_by_author=organize_by_author)
    folder = (base_dir / sub) if sub else base_dir

    dest = _ensure_within_base(base_dir, folder / f"{stem}.{ext}")
    if not dest.exists():
        return dest

    idx = 2
    while True:
        alt = _ensure_within_base(base_dir, folder / f"{stem} ({idx}).{ext}")
        if not alt.exists():
            return alt
        idx += 1


def validate_ebook_file(path: Path, expected_format: str) -> tuple[bool, str]:
    """Verify downloaded file header magic bytes to reject HTML 503/404 error pages saved as ebooks."""
    if not path.is_file():
        return False, "Файл не найден на диске"
    size = path.stat().st_size
    if size < 64:
        return False, f"Подозрительно маленький файл ({size} байт)"

    with open(path, "rb") as fp:
        head = fp.read(512)

    head_stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    fmt = expected_format.lower().strip(".")

    # Always reject HTML error pages when expecting an ebook binary/XML format
    if fmt != "html" and any(head_stripped.startswith(sig) for sig in _HTML_SIGNATURES):
        return False, f"Сервер вернул HTML-страницу вместо {fmt.upper() or 'книги'}"

    if fmt in ("epub", "fb2.zip"):
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            return False, f"Некорректный заголовок ZIP/{fmt.upper()} (возможно, ошибка сервера)"
    elif fmt == "fb2":
        is_zip = head.startswith((b"PK\x03\x04", b"PK\x05\x06"))
        is_xml = head_stripped.startswith((b"<?xml", b"<fictionbook"))
        if not (is_zip or is_xml):
            return False, "Некорректный заголовок FB2 (ожидался XML или ZIP)"
    elif fmt == "pdf":
        if not head.lstrip().startswith(b"%PDF-"):
            return False, "Некорректный заголовок PDF"
    elif fmt == "djvu":
        if not head.startswith(b"AT&TFORM"):
            return False, "Некорректный заголовок DJVU"
    elif fmt in ("mobi", "azw3"):
        if size < 256:
            return False, f"Слишком маленький файл {fmt.upper()}"

    return True, "OK"


def has_calibre_converter() -> bool:
    return shutil.which("ebook-convert") is not None


def convert_ebook_if_needed(source_path: Path, target_format: str) -> Optional[Path]:
    """Convert a downloaded ebook using Calibre's ebook-convert CLI if installed."""
    fmt = target_format.lower().strip(".")
    if not fmt or fmt == "auto":
        return None
    if source_path.suffix.lower().lstrip(".") == fmt:
        return None
    converter = shutil.which("ebook-convert")
    if not converter:
        return None

    # Handle .fb2.zip cleanly
    if source_path.name.lower().endswith(".fb2.zip"):
        stem = source_path.name[: -len(".fb2.zip")]
    else:
        stem = source_path.stem
    out_path = source_path.with_name(f"{stem}.{fmt}")
    if out_path.exists():
        return out_path

    try:
        proc = subprocess.run(
            [converter, str(source_path.resolve()), str(out_path.resolve())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120,
            check=False,
        )
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 128:
            return out_path
    except Exception:
        pass
    if out_path.exists():
        try:
            out_path.unlink()
        except OSError:
            pass
    return None


def export_unresolved_report(rows: Iterable[BookRowState], dest: Path) -> int:
    """Write missed or failed entries to a plain text file for later retry."""
    lines: list[str] = []
    for row in rows:
        if row.status in ("MISS", "ERR"):
            reason = row.message or row.status
            lines.append(f"{row.query.display_query}  # [{row.status}] {reason}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def export_markdown_report(rows: Iterable[BookRowState], dest: Path) -> tuple[int, int]:
    """Export an Obsidian-ready Markdown checklist report of downloaded and remaining books."""
    rows_list = list(rows)
    done_rows = [r for r in rows_list if r.status in ("DONE", "EXISTS")]
    pending_rows = [r for r in rows_list if r.status not in ("DONE", "EXISTS")]

    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# Отчёт Изборника ({ts})",
        "",
        f"Всего: **{len(rows_list)}** · Получено: **{len(done_rows)}** · Осталось: **{len(pending_rows)}**",
        "",
    ]
    if done_rows:
        lines.append("## Скачано / в библиотеке")
        lines.append("")
        for r in done_rows:
            cand = r.selected_candidate
            title = f"{cand.author_display} — {cand.title}" if cand else r.query.display_query
            fname = Path(r.saved_path).name if r.saved_path else r.message
            lines.append(f"- [x] {title} (`{fname}`)")
        lines.append("")
    if pending_rows:
        lines.append("## Осталось найти / скачать")
        lines.append("")
        for r in pending_rows:
            lines.append(f"- [ ] {r.query.display_query} — `{r.status}` {r.message}")
        lines.append("")

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines), encoding="utf-8")
    return len(done_rows), len(pending_rows)
