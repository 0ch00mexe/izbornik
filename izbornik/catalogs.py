"""Universal OPDS 1.2 Atom XML catalog client (OpenSearch, Navigation Feeds, and Author traversal)."""

from __future__ import annotations

import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Optional

from .cache import SearchCache
from .models import BookCandidate, BookQuery, FormatLink
from .net import HttpClient, validate_http_url
from .relevance import author_match_score, rank_candidates, score_candidate

MIME_TO_FORMAT: dict[str, str] = {
    "application/epub+zip": "epub",
    "application/epub": "epub",
    "application/fb2+zip": "fb2",
    "application/fb2+xml": "fb2",
    "application/x-fictionbook+xml": "fb2",
    "application/x-fictionbook": "fb2",
    "text/fb2+xml": "fb2",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/x-kindle-application": "azw3",
    "application/vnd.amazon.ebook": "azw3",
    "image/vnd.djvu": "djvu",
    "text/plain": "txt",
    "text/html": "html",
}

OPDS_ACQUISITION_PREFIX = "http://opds-spec.org/acquisition"

_SIZE_TEXT_RE = re.compile(r"(?:размер|size)\s*[:=]\s*([\d.,]+)\s*(kb|mb|кб|мб|b|б)", re.I)
_DOWNLOADS_TEXT_RE = re.compile(
    r"(?:скачивани[йя]|скачан[оа]|downloads?)\s*[:=]?\s*([\d\s,]+)", re.I
)
_LANG_TEXT_RE = re.compile(r"(?:язык|language|lang)\s*[:=]\s*([a-zа-я]{2,12})", re.I)
_SERIES_TEXT_RE = re.compile(r"(?:серия|series)\s*[:=]\s*([^\n<;]{2,80})", re.I)
_UNSAFE_XML_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.I)


@dataclass
class OpdsNavEntry:
    """A navigation link entry inside an OPDS 1.2 Navigation Feed."""

    title: str
    href: str
    content: str = ""


@dataclass
class OpdsFeedResult:
    """Parsed OPDS 1.2 feed containing acquisition books, navigation subsections, and next page link."""

    books: list[BookCandidate]
    subsections: list[OpdsNavEntry]
    next_url: Optional[str] = None


def _normalize_mime_to_format(mime: str, href: str = "") -> Optional[str]:
    clean_mime = mime.split(";")[0].strip().lower()
    if clean_mime in MIME_TO_FORMAT:
        return MIME_TO_FORMAT[clean_mime]
    if "epub" in clean_mime:
        return "epub"
    if "fb2" in clean_mime or "fictionbook" in clean_mime:
        return "fb2"
    if "pdf" in clean_mime:
        return "pdf"
    if "mobi" in clean_mime:
        return "mobi"
    if "djvu" in clean_mime:
        return "djvu"
    path = urllib.parse.urlparse(href).path.lower()
    for ext in ("epub", "fb2.zip", "fb2", "pdf", "mobi", "azw3", "djvu", "txt"):
        if path.endswith("." + ext) or path.endswith("/" + ext):
            return "fb2" if ext == "fb2.zip" else ext
    return None


def _parse_size_from_text(text: str) -> Optional[int]:
    m = _SIZE_TEXT_RE.search(text)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", "."))
        unit = m.group(2).lower()
        if unit in ("mb", "мб"):
            return int(val * 1024 * 1024)
        if unit in ("kb", "кб"):
            return int(val * 1024)
        return int(val)
    except ValueError:
        return None


def _parse_downloads_from_text(text: str) -> Optional[int]:
    m = _DOWNLOADS_TEXT_RE.search(text)
    if not m:
        return None
    digits = re.sub(r"\D+", "", m.group(1))
    return int(digits) if digits else None


def _safe_fromstring(xml_text: str) -> ET.Element:
    """Parse XML safely by rejecting DOCTYPE/ENTITY declarations (blocks XXE & Billion Laughs)."""
    if _UNSAFE_XML_RE.search(xml_text[:4096]):
        raise ValueError("Отклонён небезопасный XML-документ (обнаружены DOCTYPE/ENTITY)")
    return ET.fromstring(xml_text)


def _is_strong_hit(query: BookQuery, candidates: list[BookCandidate]) -> bool:
    if not candidates:
        return False
    best = max(score_candidate(query, c) for c in candidates)
    if query.author.strip():
        return best >= 570
    return best >= 600


class OpdsCatalog:
    """Strict OPDS 1.2 Atom XML catalog client querying only the user-specified OPDS URL."""

    OPDS_HEADERS = {"Accept": "application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.5"}

    def __init__(
        self,
        http: HttpClient,
        root_url: str,
        name: str = "OPDS 1.2",
        cache: Optional[SearchCache] = None,
    ) -> None:
        validate_http_url(root_url)
        self.http = http
        self.cache = cache
        self.root_url = root_url.strip()
        self.name = name
        self._search_template: Optional[str] = None
        self._books_search_template: Optional[str] = None
        self._authors_search_template: Optional[str] = None
        self._resolved_root: str = self.root_url

    @property
    def cache_namespace(self) -> str:
        parsed = urllib.parse.urlparse(self.root_url)
        return f"opds:{parsed.netloc.lower()}{parsed.path.rstrip('/').lower()}"

    def _discover_search_template(self) -> Optional[str]:
        if self._search_template is not None:
            return self._search_template or None
        if not self.root_url:
            raise ValueError("Не указан URL OPDS-каталога")

        if "{searchTerms}" in self.root_url:
            self._search_template = self.root_url
            return self._search_template

        xml_text, _, final_url = self.http.get_text(self.root_url, headers=self.OPDS_HEADERS)
        self._resolved_root = final_url
        root = _safe_fromstring(xml_text)

        opensearch_href: Optional[str] = None
        direct_template_href: Optional[str] = None
        direct_search_href: Optional[str] = None

        for elem in root.iter():
            if _local_tag(elem.tag) != "link":
                continue
            rel = (elem.attrib.get("rel") or "").lower()
            ltype = (elem.attrib.get("type") or "").lower()
            href = (elem.attrib.get("href") or "").strip()
            if not href or "search" not in rel:
                continue
            abs_href = urllib.parse.urljoin(final_url, href)
            if "opensearchdescription" in ltype:
                opensearch_href = abs_href
            elif "{searchTerms}" in abs_href:
                if "atom" in ltype or "opds" in ltype or not direct_template_href:
                    direct_template_href = abs_href
            elif not direct_search_href:
                direct_search_href = abs_href

        if direct_template_href:
            self._search_template = direct_template_href
            return self._search_template

        if opensearch_href:
            try:
                os_text, _, os_final = self.http.get_text(opensearch_href, headers=self.OPDS_HEADERS)
                os_root = _safe_fromstring(os_text)
                for elem in os_root.iter():
                    if _local_tag(elem.tag) == "Url":
                        tmpl = (elem.attrib.get("template") or "").strip()
                        utype = (elem.attrib.get("type") or "").lower()
                        if tmpl and ("atom" in utype or "opds" in utype or not self._search_template):
                            self._search_template = urllib.parse.urljoin(os_final, tmpl)
                            if "atom" in utype or "opds" in utype:
                                break
            except Exception:
                pass

        if not self._search_template and direct_search_href:
            sep = "&" if "?" in direct_search_href else "?"
            self._search_template = f"{direct_search_href}{sep}query={{searchTerms}}"

        if not self._search_template:
            sep = "&" if "?" in final_url else "?"
            self._search_template = f"{final_url}{sep}query={{searchTerms}}"

        return self._search_template

    @staticmethod
    def _substitute_template(template: str, query: str) -> str:
        encoded = urllib.parse.quote(query.strip(), safe="")
        url = template.replace("{searchTerms}", encoded)
        url = re.sub(r"[&?][a-zA-Z0-9_.-]+=\{[^}]+\?\}", "", url)
        url = re.sub(r"\{[^}]+\?\}", "", url)
        return url

    def _build_search_url(self, query: str, template: Optional[str] = None) -> str:
        tmpl = template or self._discover_search_template()
        if not tmpl:
            raise ValueError("Не удалось определить адрес поиска OPDS-каталога")
        return self._substitute_template(tmpl, query)

    @staticmethod
    def _learn_template(href: str, query: str) -> Optional[str]:
        """If a navigation hub link embeds the searched query, derive a reusable {searchTerms} template."""
        clean_q = query.strip()
        if not clean_q:
            return None
        for variant in (
            urllib.parse.quote(clean_q, safe=""),
            urllib.parse.quote_plus(clean_q),
            clean_q,
        ):
            if variant and variant in href:
                return href.replace(variant, "{searchTerms}", 1)
        return None

    def _fetch_feed(self, url: str) -> OpdsFeedResult:
        xml_text, _, final_url = self.http.get_text(url, headers=self.OPDS_HEADERS)
        return parse_opds_feed_full(xml_text, base_url=final_url, source_name=self.name)

    def _collect_books_from_url(
        self,
        url: str,
        limit: int = 25,
        max_pages: int = 3,
        max_nav_hops: int = 3,
        learn_from_query: Optional[str] = None,
    ) -> list[BookCandidate]:
        """Follow up to max_nav_hops OPDS 1.2 navigation feeds until books are reached, then paginate."""
        books: list[BookCandidate] = []
        current_url: Optional[str] = url
        visited: set[str] = set()
        nav_hops = 0
        pages = 0

        while current_url and len(books) < limit and pages < max_pages:
            if current_url in visited:
                break
            visited.add(current_url)
            feed = self._fetch_feed(current_url)
            if feed.books:
                books.extend(feed.books)
                current_url = feed.next_url
                pages += 1
            elif feed.subsections and nav_hops < max_nav_hops:
                if learn_from_query and nav_hops == 0 and not self._authors_search_template:
                    a_nav = _pick_nav_entry(
                        feed.subsections,
                        prefer_keywords=("searchtype=authors", "поиск автор", "автор", "authors", "author"),
                    )
                    if a_nav:
                        learned_a = self._learn_template(a_nav.href, learn_from_query)
                        if learned_a:
                            self._authors_search_template = learned_a

                chosen = _pick_nav_entry(
                    feed.subsections,
                    prefer_keywords=(
                        "searchtype=books",
                        "все книги",
                        "по алфавиту",
                        "alphabet",
                        "all books",
                        "поиск книг",
                        "по дате",
                        "books",
                        "title",
                        "книг",
                    ),
                    avoid_keywords=(
                        "сери",
                        "series",
                        "вне сери",
                        "searchtype=authors",
                        "поиск автор",
                        "жанр",
                        "genre",
                    ),
                )
                if not chosen or chosen.href in visited:
                    break
                if learn_from_query and nav_hops == 0 and not self._books_search_template:
                    learned_b = self._learn_template(chosen.href, learn_from_query)
                    if learned_b:
                        self._books_search_template = learned_b
                current_url = chosen.href
                nav_hops += 1
            else:
                break

        return books[:limit]

    def search(self, query: str, limit: int = 20) -> list[BookCandidate]:
        if self._books_search_template:
            search_url = self._build_search_url(query, template=self._books_search_template)
            return self._collect_books_from_url(search_url, limit=limit, max_pages=1, max_nav_hops=2)
        search_url = self._build_search_url(query)
        return self._collect_books_from_url(
            search_url, limit=limit, max_pages=1, max_nav_hops=2, learn_from_query=query
        )

    def _cached_search(self, query: str, limit: int = 20) -> list[BookCandidate]:
        if self.cache is not None:
            cached = self.cache.get(self.cache_namespace, "title", query)
            if cached is not None:
                return cached[:limit]
        hits = self.search(query, limit=limit)
        if self.cache is not None:
            self.cache.put(self.cache_namespace, "title", query, hits)
        return hits

    def search_by_author(self, author_query: str, limit: int = 40) -> list[BookCandidate]:
        """OPDS 1.2 author bibliography traversal with SQLite cache."""
        if not author_query.strip():
            return []
        if self.cache is not None:
            cached = self.cache.get(self.cache_namespace, "author", author_query)
            if cached is not None:
                return cached[:limit]

        if self._authors_search_template:
            authors_feed = self._fetch_feed(
                self._build_search_url(author_query, template=self._authors_search_template)
            )
        else:
            search_url = self._build_search_url(author_query)
            root_feed = self._fetch_feed(search_url)
            authors_feed = root_feed
            if root_feed.subsections and not root_feed.books:
                authors_nav = _pick_nav_entry(
                    root_feed.subsections,
                    prefer_keywords=("searchtype=authors", "поиск автор", "автор", "authors", "author"),
                )
                if authors_nav:
                    learned_a = self._learn_template(authors_nav.href, author_query)
                    if learned_a:
                        self._authors_search_template = learned_a
                    authors_feed = self._fetch_feed(authors_nav.href)

        if authors_feed.books:
            res = authors_feed.books[:limit]
            if self.cache is not None:
                self.cache.put(self.cache_namespace, "author", author_query, res)
            return res

        if not authors_feed.subsections:
            if self.cache is not None:
                self.cache.put(self.cache_namespace, "author", author_query, [])
            return []

        scored_authors: list[tuple[int, OpdsNavEntry]] = []
        for entry in authors_feed.subsections[:20]:
            sc, hit = author_match_score(author_query, entry.title)
            if hit and sc >= 45:
                scored_authors.append((sc, entry))
        if not scored_authors:
            if self.cache is not None:
                self.cache.put(self.cache_namespace, "author", author_query, [])
            return []
        scored_authors.sort(key=lambda x: x[0], reverse=True)

        collected: list[BookCandidate] = []
        for _, author_entry in scored_authors[:2]:
            try:
                author_books = self._collect_books_from_url(
                    author_entry.href, limit=limit, max_pages=2, max_nav_hops=3
                )
                collected.extend(author_books)
                if collected:
                    break
            except Exception:
                continue
        res = collected[:limit]
        if self.cache is not None:
            self.cache.put(self.cache_namespace, "author", author_query, res)
        return res

    def search_book(self, book_query: BookQuery, limit: int = 15) -> list[BookCandidate]:
        """Fast multi-pool OPDS 1.2 search with a hard per-book wall-clock budget."""
        pool: list[BookCandidate] = []
        deadline = time.monotonic() + 24.0

        for idx, attempt in enumerate(book_query.title_attempts()[:2]):
            if idx > 0 and time.monotonic() > deadline:
                break
            try:
                hits = self._cached_search(attempt, limit=20)
            except Exception:
                if idx == 0 and not pool:
                    raise
                continue
            if hits:
                pool.extend(hits)
                if _is_strong_hit(book_query, pool):
                    break

        if time.monotonic() > deadline:
            return rank_candidates(book_query, pool, limit=limit) if pool else []

        author_candidates_q: list[str] = []
        if book_query.author.strip():
            for q in (book_query.author_surname, book_query.author):
                if q.strip() and q.strip() not in author_candidates_q:
                    author_candidates_q.append(q.strip())
        elif not pool and book_query.title.strip():
            words = [w for w in book_query.title.split() if len(w) >= 3]
            if 1 <= len(words) <= 3:
                author_candidates_q.append(book_query.title.strip())
                if len(words) >= 2:
                    author_candidates_q.append(max(words, key=len))

        if author_candidates_q and not _is_strong_hit(book_query, pool):
            for author_q in author_candidates_q[:1]:
                if time.monotonic() > deadline:
                    break
                try:
                    author_books = self.search_by_author(author_q, limit=40)
                except Exception:
                    continue
                if author_books:
                    pool.extend(author_books)
                    if _is_strong_hit(book_query, pool):
                        break

        if not pool:
            return []
        return rank_candidates(book_query, pool, limit=limit)


def _pick_nav_entry(
    entries: list[OpdsNavEntry],
    prefer_keywords: tuple[str, ...],
    avoid_keywords: tuple[str, ...] = (),
) -> Optional[OpdsNavEntry]:
    if not entries:
        return None
    for kw in prefer_keywords:
        for entry in entries:
            haystack = f"{entry.title} {entry.href} {entry.content}".lower()
            if kw in haystack and not any(ak in haystack for ak in avoid_keywords):
                return entry
    for kw in prefer_keywords:
        for entry in entries:
            haystack = f"{entry.title} {entry.href} {entry.content}".lower()
            if kw in haystack:
                return entry
    for entry in entries:
        haystack = f"{entry.title} {entry.href} {entry.content}".lower()
        if not any(ak in haystack for ak in avoid_keywords):
            return entry
    return entries[0]


def parse_opds_feed_full(
    xml_text: str,
    base_url: str,
    source_name: str = "OPDS 1.2",
) -> OpdsFeedResult:
    """Parse an Atom/OPDS 1.2 XML feed into acquisition books, navigation subsections, and next page link."""
    root = _safe_fromstring(xml_text)
    books: list[BookCandidate] = []
    subsections: list[OpdsNavEntry] = []
    next_url: Optional[str] = None

    for child in root:
        if _local_tag(child.tag) == "link":
            rel = (child.attrib.get("rel") or "").lower()
            href = (child.attrib.get("href") or "").strip()
            if rel == "next" and href and not next_url:
                next_url = urllib.parse.urljoin(base_url, href)

    for entry in root.iter():
        if _local_tag(entry.tag) != "entry":
            continue

        entry_id = ""
        title = ""
        authors: list[str] = []
        language = ""
        published = ""
        series = ""
        raw_content = ""
        summary = ""
        info_url = ""
        formats: list[FormatLink] = []
        nav_href = ""

        for child in entry:
            ctag = _local_tag(child.tag)
            if ctag == "id" and child.text:
                entry_id = child.text.strip()
            elif ctag == "title" and child.text:
                title = child.text.strip()
            elif ctag == "author":
                for sub in child:
                    if _local_tag(sub.tag) == "name" and sub.text:
                        authors.append(sub.text.strip())
            elif ctag == "creator" and child.text:
                authors.append(child.text.strip())
            elif ctag == "language" and child.text:
                language = child.text.strip()
            elif ctag in ("issued", "published", "updated") and child.text and not published:
                published = child.text.strip()[:10]
            elif ctag in ("summary", "content") and child.text:
                text_block = re.sub(r"<br\s*/?>", "\n", child.text, flags=re.I)
                text_block = re.sub(r"<[^>]+>", " ", text_block)
                raw_content += "\n" + text_block
                if not summary:
                    summary = re.sub(r"\s+", " ", text_block).strip()[:300]
            elif ctag == "link":
                rel = (child.attrib.get("rel") or "").lower()
                href = (child.attrib.get("href") or "").strip()
                ltype = (child.attrib.get("type") or "").strip()
                length_raw = (child.attrib.get("length") or "").strip()
                if not href:
                    continue
                abs_url = urllib.parse.urljoin(base_url, href)
                if rel.startswith(OPDS_ACQUISITION_PREFIX) or rel == "enclosure":
                    fmt = _normalize_mime_to_format(ltype, abs_url)
                    if fmt and fmt != "html":
                        size_b = int(length_raw) if length_raw.isdigit() else None
                        if not any(f.fmt == fmt and f.url == abs_url for f in formats):
                            formats.append(FormatLink(fmt=fmt, url=abs_url, mime=ltype, size_bytes=size_b))
                elif (
                    "subsection" in rel
                    or "opds-catalog" in ltype.lower()
                    or ("atom+xml" in ltype.lower() and rel not in ("related", "self", "next", "previous"))
                ):
                    if not nav_href:
                        nav_href = abs_url
                elif rel == "alternate" and not info_url:
                    info_url = abs_url

        if formats:
            text_size = _parse_size_from_text(raw_content)
            if text_size:
                for f in formats:
                    if f.size_bytes is None:
                        f.size_bytes = text_size
            dl_count = _parse_downloads_from_text(raw_content)
            if not language:
                lm = _LANG_TEXT_RE.search(raw_content)
                if lm:
                    language = lm.group(1).strip()
            if not series:
                sm = _SERIES_TEXT_RE.search(raw_content)
                if sm:
                    series = sm.group(1).strip()

            books.append(
                BookCandidate(
                    id=entry_id or f"opds:{len(books)}",
                    title=title or "Без названия",
                    authors=authors,
                    formats=formats,
                    language=language,
                    download_count=dl_count,
                    published=published,
                    series=series,
                    summary=summary,
                    source=source_name,
                    info_url=info_url,
                )
            )
        elif nav_href and title:
            subsections.append(OpdsNavEntry(title=title, href=nav_href, content=summary))

    return OpdsFeedResult(books=books, subsections=subsections, next_url=next_url)


def parse_opds_feed(
    xml_text: str,
    base_url: str,
    source_name: str = "OPDS 1.2",
    limit: int = 12,
) -> list[BookCandidate]:
    """Compatibility wrapper returning acquisition BookCandidates from an OPDS 1.2 feed."""
    return parse_opds_feed_full(xml_text, base_url=base_url, source_name=source_name).books[:limit]


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def build_catalog(
    opds_url: str,
    proxy_url: str = "",
    username: str = "",
    password: str = "",
    timeout: float = 12.0,
    cache: Optional[SearchCache] = None,
) -> OpdsCatalog:
    """Create an OPDS 1.2 catalog client bound strictly to the user-supplied URL."""
    url = opds_url.strip()
    if not url:
        raise ValueError("Укажите URL OPDS 1.2 каталога")
    http = HttpClient(proxy_url=proxy_url, username=username, password=password, timeout=timeout)
    host = urllib.parse.urlparse(url).hostname or "OPDS 1.2"
    return OpdsCatalog(http, root_url=url, name=host, cache=cache)
