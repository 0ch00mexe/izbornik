"""Atomic local session persistence so large batches (500+ books) survive restarts."""

from __future__ import annotations

import datetime
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .models import (
    CONFIG_DIR,
    BookCandidate,
    BookQuery,
    BookRowState,
    FormatLink,
)

SESSION_PATH = CONFIG_DIR / "session.json"


def _row_to_dict(row: BookRowState) -> dict:
    return {
        "query": asdict(row.query),
        "candidates": [
            {
                "id": c.id,
                "title": c.title,
                "authors": list(c.authors),
                "formats": [asdict(f) for f in c.formats],
                "language": c.language,
                "download_count": c.download_count,
                "edition_count": c.edition_count,
                "published": c.published,
                "series": c.series,
                "summary": c.summary,
                "source": c.source,
                "info_url": c.info_url,
            }
            for c in row.candidates
        ],
        "selected_candidate_idx": row.selected_candidate_idx,
        "selected_format": row.selected_format,
        "checked": row.checked,
        "status": row.status,
        "message": row.message,
        "saved_path": row.saved_path,
    }


def _row_from_dict(data: dict) -> Optional[BookRowState]:
    q_raw = data.get("query")
    if not isinstance(q_raw, dict):
        return None
    query = BookQuery(
        raw_line=str(q_raw.get("raw_line") or ""),
        title=str(q_raw.get("title") or ""),
        author=str(q_raw.get("author") or ""),
        series=str(q_raw.get("series") or ""),
        alt_queries=[str(a) for a in (q_raw.get("alt_queries") or []) if a],
        language=str(q_raw.get("language") or ""),
    )

    candidates: list[BookCandidate] = []
    for c_raw in data.get("candidates") or []:
        if not isinstance(c_raw, dict):
            continue
        formats: list[FormatLink] = []
        for f_raw in c_raw.get("formats") or []:
            if not isinstance(f_raw, dict):
                continue
            formats.append(
                FormatLink(
                    fmt=str(f_raw.get("fmt") or ""),
                    url=str(f_raw.get("url") or ""),
                    mime=str(f_raw.get("mime") or ""),
                    size_bytes=f_raw.get("size_bytes"),
                )
            )
        candidates.append(
            BookCandidate(
                id=str(c_raw.get("id") or ""),
                title=str(c_raw.get("title") or "Без названия"),
                authors=[str(a) for a in (c_raw.get("authors") or []) if a],
                formats=formats,
                language=str(c_raw.get("language") or ""),
                download_count=c_raw.get("download_count"),
                edition_count=c_raw.get("edition_count"),
                published=str(c_raw.get("published") or ""),
                series=str(c_raw.get("series") or ""),
                summary=str(c_raw.get("summary") or ""),
                source=str(c_raw.get("source") or ""),
                info_url=str(c_raw.get("info_url") or ""),
            )
        )

    status = str(data.get("status") or "WAIT")
    # Interrupted in-flight states become clean resumable states on next launch
    if status == "SEARCH":
        status = "WAIT"
    elif status == "DL":
        status = "MULTI" if len(candidates) > 1 else ("OK" if candidates else "WAIT")

    saved_path = str(data.get("saved_path") or "")
    checked = bool(data.get("checked", False))
    if status in ("DONE", "EXISTS"):
        # If the downloaded file was deleted externally, allow re-downloading it
        if saved_path and not Path(saved_path).exists():
            status = "MULTI" if len(candidates) > 1 else ("OK" if candidates else "WAIT")
            saved_path = ""
            checked = bool(candidates)
        else:
            checked = False

    sel_idx = int(data.get("selected_candidate_idx", 0) or 0)
    if candidates:
        sel_idx = min(max(sel_idx, 0), len(candidates) - 1)
    else:
        sel_idx = 0

    return BookRowState(
        query=query,
        candidates=candidates,
        selected_candidate_idx=sel_idx,
        selected_format=str(data.get("selected_format") or "auto"),
        checked=checked,
        status=status,
        message=str(data.get("message") or ""),
        saved_path=saved_path,
    )


def save_session(
    raw_text: str,
    rows: list[BookRowState],
    path: Path = SESSION_PATH,
) -> None:
    """Atomically write current input list and all row states to disk with 0600 permissions from creation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    payload = {
        "version": 1,
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "raw_text": raw_text,
        "rows": [_row_to_dict(r) for r in rows],
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(encoded)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def load_session(path: Path = SESSION_PATH) -> tuple[str, list[BookRowState]]:
    """Load persisted session state; returns ('', []) if absent or unreadable."""
    if not path.exists():
        return "", []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return "", []
    raw_text = str(data.get("raw_text") or "")
    rows: list[BookRowState] = []
    for item in data.get("rows") or []:
        if isinstance(item, dict):
            row = _row_from_dict(item)
            if row is not None:
                rows.append(row)
    return raw_text, rows


def clear_session(path: Path = SESSION_PATH) -> None:
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
