"""Core data models and persistent configuration for Изборник (izbornik)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

APP_NAME = "izbornik"
APP_DISPLAY_NAME = "Изборник"
APP_VERSION = "1.1.0"
CONFIG_DIR = Path.home() / ".config" / APP_NAME
CONFIG_PATH = CONFIG_DIR / "config.json"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads" / APP_NAME


@dataclass
class FormatLink:
    """A single downloadable format variant for a book candidate."""

    fmt: str  # normalized lowercase: epub, fb2, pdf, mobi, txt, azw3, djvu
    url: str
    mime: str = ""
    size_bytes: Optional[int] = None

    def size_label(self) -> str:
        if not self.size_bytes or self.size_bytes <= 0:
            return ""
        if self.size_bytes < 1024:
            return f"{self.size_bytes} B"
        if self.size_bytes < 1024 * 1024:
            return f"{self.size_bytes / 1024:.0f} KB"
        return f"{self.size_bytes / (1024 * 1024):.1f} MB"


@dataclass
class BookCandidate:
    """A concrete edition returned by a catalog backend."""

    id: str
    title: str
    authors: list[str] = field(default_factory=list)
    formats: list[FormatLink] = field(default_factory=list)
    language: str = ""
    download_count: Optional[int] = None
    edition_count: Optional[int] = None
    published: str = ""
    series: str = ""
    summary: str = ""
    source: str = ""
    info_url: str = ""

    @property
    def author_display(self) -> str:
        return ", ".join(self.authors) if self.authors else "Неизвестный автор"

    @property
    def format_names(self) -> list[str]:
        seen: list[str] = []
        for f in self.formats:
            name = f.fmt.upper()
            if name not in seen:
                seen.append(name)
        return seen

    def best_link(self, preferred_format: str = "epub") -> Optional[FormatLink]:
        if not self.formats:
            return None
        pref = preferred_format.lower().strip()
        if pref and pref != "auto":
            for link in self.formats:
                if link.fmt.lower() == pref:
                    return link
        # Default preference order
        order = ("epub", "fb2", "mobi", "pdf", "txt", "azw3")
        for wanted in order:
            for link in self.formats:
                if link.fmt.lower() == wanted:
                    return link
        return self.formats[0]

    def dropdown_label(self, preferred_format: str = "epub") -> str:
        """Compact, information-dense monochrome label for selection dropdown."""
        title_short = self.title if len(self.title) <= 44 else self.title[:41] + "..."
        author_short = (
            self.author_display
            if len(self.author_display) <= 26
            else self.author_display[:23] + "..."
        )
        parts = [f"{title_short} — {author_short}"]

        fmts = "/".join(self.format_names[:3])
        if fmts:
            parts.append(f"[{fmts}]")

        if self.download_count is not None:
            parts.append(f"↓ {self.download_count:,}".replace(",", " "))
        elif self.edition_count is not None:
            parts.append(f"ed. {self.edition_count}")

        link = self.best_link(preferred_format)
        if link and link.size_label():
            parts.append(link.size_label())

        if self.language:
            parts.append(self.language.upper()[:3])

        return "  |  ".join(parts)


@dataclass
class BookQuery:
    """A single book extracted from arbitrary user text / Markdown."""

    raw_line: str
    title: str
    author: str = ""
    series: str = ""
    alt_queries: list[str] = field(default_factory=list)
    language: str = ""

    @property
    def display_query(self) -> str:
        if self.author and self.title:
            return f"{self.author} — {self.title}"
        return self.title or self.author or self.raw_line

    @property
    def author_surname(self) -> str:
        # Handle multi-author strings like "Ян Шрайбер; Бренда Ромеро"
        first_author = self.author.split(";")[0].split(",")[0].strip()
        parts = [p.strip(",.;:") for p in first_author.split() if p.strip(",.;:")]
        if not parts:
            return ""
        if len(parts) == 2:
            # Prefer last token for "Имя Фамилия" unless first looks like surname with initial
            return parts[0] if len(parts[1]) <= 2 else parts[1]
        return max(parts, key=len)

    def title_attempts(self) -> list[str]:
        """Title-focused queries first (OPDS book indexes match titles, not 'Title Author')."""
        from .relevance import extra_query_variants

        raw_attempts: list[str] = []
        if self.title:
            raw_attempts.append(self.title)
            raw_attempts.extend(extra_query_variants(self.title))
        for alt in self.alt_queries:
            if alt and alt.strip():
                raw_attempts.append(alt.strip())
        if self.author and self.title:
            raw_attempts.append(f"{self.title} {self.author_surname or self.author}")
        if self.author and not self.title:
            raw_attempts.append(self.author)

        seen: set[str] = set()
        result: list[str] = []
        for q in raw_attempts:
            key = q.lower().strip()
            if key and key not in seen:
                seen.add(key)
                result.append(q.strip())
        return result

    def search_attempts(self) -> list[str]:
        return self.title_attempts()


@dataclass
class BookRowState:
    """UI row state linking a parsed query to search results and download status."""

    query: BookQuery
    candidates: list[BookCandidate] = field(default_factory=list)
    selected_candidate_idx: int = 0
    selected_format: str = "auto"
    checked: bool = False
    status: str = "WAIT"  # WAIT, SEARCH, OK, MULTI, MISS, DL, DONE, ERR
    message: str = ""
    saved_path: str = ""

    @property
    def selected_candidate(self) -> Optional[BookCandidate]:
        if 0 <= self.selected_candidate_idx < len(self.candidates):
            return self.candidates[self.selected_candidate_idx]
        return None


@dataclass
class CatalogPreset:
    """Catalog source definition."""

    id: str
    name: str
    kind: str  # gutendex, standard_ebooks, openlibrary, opds
    url: str
    description: str = ""


BUILTIN_CATALOGS: list[CatalogPreset] = [
    CatalogPreset(
        id="gutendex",
        name="Project Gutenberg (Gutendex)",
        kind="gutendex",
        url="https://gutendex.com/books",
        description="Открытая библиотека (70 000+ книг, есть счётчик скачиваний, EPUB/TXT)",
    ),
    CatalogPreset(
        id="standard_ebooks",
        name="Standard Ebooks (OPDS 1.2)",
        kind="opds",
        url="https://standardebooks.org/feeds/opds/all",
        description="Выверенные издания в общественном достоянии (OPDS 1.2, EPUB)",
    ),
    CatalogPreset(
        id="openlibrary",
        name="Open Library (Internet Archive)",
        kind="openlibrary",
        url="https://openlibrary.org/search.json",
        description="Международный каталог открытых изданий (EPUB/PDF/TXT, число изданий)",
    ),
    CatalogPreset(
        id="custom_opds",
        name="Свой OPDS 1.2 каталог (Calibre / Kavita / URL)",
        kind="opds",
        url="",
        description="Любой стандартный OPDS 1.2 каталог или локальный сервер Calibre/Kavita",
    ),
]


@dataclass
class AppConfig:
    """User configuration persisted locally."""

    theme: str = "dark"  # dark | light
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-6-luna"
    use_ai_parse: bool = True
    use_ai_rerank: bool = True
    cascade_fallback: bool = False
    auto_convert_calibre: bool = False
    catalog_id: str = "gutendex"
    custom_opds_url: str = ""
    custom_opds_username: str = ""
    custom_opds_password: str = ""
    proxy_url: str = ""
    preferred_format: str = "epub"
    download_dir: str = str(DEFAULT_DOWNLOAD_DIR)
    organize_by_author: bool = False
    request_delay_sec: float = 0.35

    @classmethod
    def load(cls) -> "AppConfig":
        cfg = cls()
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                for key, val in data.items():
                    if hasattr(cfg, key):
                        setattr(cfg, key, val)
            except Exception:
                pass
        if not cfg.openai_api_key:
            env_key = os.environ.get("OPENAI_API_KEY", "").strip()
            if env_key:
                cfg.openai_api_key = env_key
        return cfg

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(CONFIG_DIR, 0o700)
        except OSError:
            pass
        CONFIG_PATH.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
