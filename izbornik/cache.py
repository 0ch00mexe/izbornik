"""Local SQLite TTL cache for catalog searches and author bibliographies."""

from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .models import CONFIG_DIR, BookCandidate, FormatLink

CACHE_DB_PATH = CONFIG_DIR / "cache.db"
HIT_TTL_SEC = 24 * 3600
EMPTY_TTL_SEC = 10 * 60


def _serialize_candidates(candidates: list[BookCandidate]) -> str:
    payload = [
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
        for c in candidates
    ]
    return json.dumps(payload, ensure_ascii=False)


def _deserialize_candidates(raw: str) -> list[BookCandidate]:
    data = json.loads(raw)
    result: list[BookCandidate] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        formats = [
            FormatLink(
                fmt=str(f.get("fmt") or ""),
                url=str(f.get("url") or ""),
                mime=str(f.get("mime") or ""),
                size_bytes=f.get("size_bytes"),
            )
            for f in (item.get("formats") or [])
            if isinstance(f, dict)
        ]
        result.append(
            BookCandidate(
                id=str(item.get("id") or ""),
                title=str(item.get("title") or "Без названия"),
                authors=[str(a) for a in (item.get("authors") or []) if a],
                formats=formats,
                language=str(item.get("language") or ""),
                download_count=item.get("download_count"),
                edition_count=item.get("edition_count"),
                published=str(item.get("published") or ""),
                series=str(item.get("series") or ""),
                summary=str(item.get("summary") or ""),
                source=str(item.get("source") or ""),
                info_url=str(item.get("info_url") or ""),
            )
        )
    return result


class SearchCache:
    """Thread-safe SQLite cache storing catalog search hits and author bibliographies."""

    def __init__(self, db_path: Path = CACHE_DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload   TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5.0)

    def get(self, namespace: str, kind: str, query: str) -> Optional[list[BookCandidate]]:
        key = f"v2|{namespace}|{kind}|{query.strip().lower()}"
        now = time.time()
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    row = conn.execute(
                        "SELECT payload, expires_at FROM search_cache WHERE cache_key = ?",
                        (key,),
                    ).fetchone()
                    if not row:
                        return None
                    payload, expires_at = row
                    if now > float(expires_at):
                        conn.execute("DELETE FROM search_cache WHERE cache_key = ?", (key,))
                        conn.commit()
                        return None
                    return _deserialize_candidates(payload)
            except Exception:
                return None

    def put(
        self,
        namespace: str,
        kind: str,
        query: str,
        candidates: list[BookCandidate],
        ttl_sec: Optional[int] = None,
    ) -> None:
        key = f"v2|{namespace}|{kind}|{query.strip().lower()}"
        ttl = ttl_sec if ttl_sec is not None else (HIT_TTL_SEC if candidates else EMPTY_TTL_SEC)
        expires_at = time.time() + ttl
        payload = _serialize_candidates(candidates)
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    conn.execute(
                        """
                        INSERT INTO search_cache (cache_key, payload, expires_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            payload = excluded.payload,
                            expires_at = excluded.expires_at
                        """,
                        (key, payload, expires_at),
                    )
                    conn.commit()
            except Exception:
                pass

    def clear(self) -> int:
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    cur = conn.execute("DELETE FROM search_cache")
                    conn.commit()
                    return cur.rowcount or 0
            except Exception:
                return 0

    def count(self) -> int:
        with self._lock:
            try:
                with closing(self._connect()) as conn:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM search_cache WHERE expires_at > ?",
                        (time.time(),),
                    ).fetchone()
                    return int(row[0]) if row else 0
            except Exception:
                return 0
