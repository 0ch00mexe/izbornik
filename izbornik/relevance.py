"""Deterministic relevance scoring, Cyrillic normalization, and fuzzy Levenshtein matching."""

from __future__ import annotations

import re
from typing import Iterable

from .models import BookCandidate, BookQuery

_PUNCT_RE = re.compile(r"[«»\"'!.,?;:()\[\]{}—–\-_/\\]+")
_SPACE_RE = re.compile(r"\s+")
_DOUBLE_CONSONANT_RE = re.compile(r"([бвгджзклмнпрстфхцчшщbcdfghjklmnpqrstvwxz])\1", re.I)

MIN_ACCEPT_SCORE = 55

_CYR_TO_LAT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit_to_lat(text: str) -> str:
    """Fold Cyrillic characters to Latin for cross-script author matching (e.g. Перл <-> Pearl)."""
    out = []
    for ch in norm_text(text):
        out.append(_CYR_TO_LAT.get(ch, ch))
    return "".join(out)

STOP_WORDS: frozenset[str] = frozenset(
    {
        "и",
        "в",
        "во",
        "на",
        "с",
        "со",
        "к",
        "ко",
        "по",
        "о",
        "об",
        "от",
        "до",
        "из",
        "у",
        "за",
        "над",
        "под",
        "для",
        "не",
        "ни",
        "the",
        "a",
        "an",
        "of",
        "and",
        "in",
        "on",
        "to",
        "for",
    }
)


def norm_text(text: str) -> str:
    """Lowercase, fold ё->е, strip punctuation, collapse spaces."""
    s = text.lower().replace("ё", "е")
    s = _PUNCT_RE.sub(" ", s)
    return _SPACE_RE.sub(" ", s).strip()


def levenshtein(a: str, b: str) -> int:
    m, n = len(a), len(b)
    if not m:
        return n
    if not n:
        return m
    prev = list(range(n + 1))
    curr = [0] * (n + 1)
    for i in range(1, m + 1):
        curr[0] = i
        ca = a[i - 1]
        for j in range(1, n + 1):
            cost = 0 if ca == b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev, curr = curr, prev
    return prev[n]


def similarity(a: str, b: str) -> float:
    max_len = max(len(a), len(b))
    return 1.0 - (levenshtein(a, b) / max_len) if max_len else 1.0


def _contains_phrase(haystack: str, needle: str) -> bool:
    """Whole-word phrase containment so 'traction' never matches 'attraction'."""
    if not haystack or not needle:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack))


def extra_query_variants(title: str) -> list[str]:
    """Generate selective fallback query variants (ё->е, collapsed double consonants, short stem)."""
    variants: list[str] = []
    clean = title.strip()
    if not clean:
        return variants

    # 1. Fold ё -> е if present (some strict catalogs distinguish them)
    if "ё" in clean or "Ё" in clean:
        variants.append(clean.replace("ё", "е").replace("Ё", "Е"))

    # 2. Strip subtitle after ':' or ' — ' or '.'
    for sep in (":", " — ", " - ", ". "):
        if sep in clean:
            head = clean.split(sep, 1)[0].strip()
            if len(head) >= 4 and head.lower() != clean.lower():
                variants.append(head)
            break

    # 3. Collapse double consonants for multi-word titles (common remembered typo)
    normed = norm_text(clean)
    if len(normed.split()) >= 2:
        collapsed = _DOUBLE_CONSONANT_RE.sub(r"\1", normed)
        if collapsed != normed:
            variants.append(collapsed)

    # Deduplicate preserving order
    seen = {clean.lower()}
    out: list[str] = []
    for v in variants:
        k = v.lower().strip()
        if k and k not in seen:
            seen.add(k)
            out.append(v.strip())
    return out[:3]


def author_match_score(wanted_author: str, candidate_author: str) -> tuple[int, bool]:
    """Score author alignment handling 'Leo Tolstoy' vs 'Tolstoy Lev Nikolaevich' and RU<->EN scripts."""
    wa = norm_text(wanted_author)
    ca = norm_text(candidate_author)
    if not wa or not ca:
        return 0, False
    if wa in ca or ca in wa:
        return 70, True

    w_tokens = [t for t in wa.split() if len(t) >= 2 and t not in STOP_WORDS]
    c_tokens = [t for t in ca.split() if len(t) >= 2 and t not in STOP_WORDS]
    if not w_tokens or not c_tokens:
        return 0, False

    w_lat = [translit_to_lat(t) for t in w_tokens]
    c_lat = [translit_to_lat(t) for t in c_tokens]

    exact_hits = 0
    fuzzy_hits = 0
    for wt, wtl in zip(w_tokens, w_lat):
        if any(wt in ct or ct in wt for ct in c_tokens):
            exact_hits += 1
        elif any(similarity(wt, ct) >= 0.78 for ct in c_tokens):
            fuzzy_hits += 1
        elif len(wtl) >= 4 and any(wtl in ctl or ctl in wtl or similarity(wtl, ctl) >= 0.75 for ctl in c_lat):
            fuzzy_hits += 1

    total_hits = exact_hits + fuzzy_hits
    if total_hits == 0:
        return 0, False
    if total_hits == len(w_tokens):
        return (70 if exact_hits == len(w_tokens) else 55), True
    # Any strong surname/token match (>= 4 chars, similarity >= 0.80) counts as a real author match
    strong_token_hit = False
    for wt, wtl in zip(w_tokens, w_lat):
        if len(wt) < 4:
            continue
        if any(wt in ct or similarity(wt, ct) >= 0.80 for ct in c_tokens):
            strong_token_hit = True
            break
        if len(wtl) >= 4 and any(wtl in ctl or similarity(wtl, ctl) >= 0.80 for ctl in c_lat):
            strong_token_hit = True
            break
    if strong_token_hit:
        return 50, True
    partial = total_hits * 10
    return partial, partial >= 45


def score_candidate(query: BookQuery, candidate: BookCandidate) -> int:
    """Deterministic relevance score (exact title, fuzzy title, author alignment, wrong-author penalty)."""
    pt = norm_text(query.title)
    ct = norm_text(candidate.title)

    title_score = 0
    if pt and ct:
        if ct == pt:
            title_score = 1000
        elif _contains_phrase(ct, pt):
            title_score = 620
        elif _contains_phrase(pt, ct) and len(ct) >= 4:
            title_score = 420
        else:
            p_words = [w for w in pt.split() if w not in STOP_WORDS]
            c_words = [w for w in ct.split() if w not in STOP_WORDS]
            if p_words and c_words:
                exact_w = sum(
                    1
                    for w in p_words
                    if w in c_words or (len(w) >= 5 and any(cw.startswith(w[:5]) for cw in c_words))
                )
                if exact_w == len(p_words):
                    title_score = 520
                else:
                    title_score = exact_w * 45
                    # Fuzzy typo recovery via Levenshtein
                    if title_score < 150:
                        fuzzy_w = 0
                        for w in p_words:
                            if w in c_words or len(w) < 4:
                                continue
                            best = max((similarity(w, cw) for cw in c_words), default=0.0)
                            if best > 0.74:
                                fuzzy_w += 1
                        if fuzzy_w > 0:
                            title_score += 260 * min(fuzzy_w, 2)

    # Also check alt_queries with whole-word boundaries (skip tiny generic words < 5 chars)
    if title_score < 600 and ct:
        for alt in query.alt_queries:
            na = norm_text(alt)
            if not na or na == pt or len(na) < 5:
                continue
            if ct == na:
                title_score = max(title_score, 900)
            elif _contains_phrase(ct, na):
                title_score = max(title_score, 560)

    # Author scoring
    author_score = 0
    author_matched = False
    if query.author.strip():
        a_score, a_hit = author_match_score(query.author, candidate.author_display)
        author_score = a_score
        author_matched = a_hit
        # Guard against entity confusion (title mistakenly put into author)
        if not author_matched and pt and norm_text(query.author) == pt:
            author_matched = True
        # When a specific book title was requested alongside an author, never accept a book with 0 title overlap
        if pt and title_score == 0:
            return 0
        # Wrong-author penalty: suppresses unrelated books / biographies by other authors
        if not author_matched and title_score > 15:
            title_score = 15
    elif title_score == 0 and query.title.strip():
        # Author-only query placed into title (e.g. "Иван Ефремов")
        a_score, a_hit = author_match_score(query.title, candidate.author_display)
        if a_hit:
            author_score = a_score
            author_matched = True

    # Series bonus
    series_score = 0
    if query.series and candidate.series:
        qs = norm_text(query.series)
        cs = norm_text(candidate.series)
        if qs and cs:
            if qs == cs:
                series_score = 60
            elif qs in cs or cs in qs:
                series_score = 30

    # Small format bonus (prefer entries with richer ebook formats)
    fmt_bonus = 5 if any(f.fmt in ("epub", "fb2") for f in candidate.formats) else 0

    return title_score + author_score + series_score + fmt_bonus


def candidate_dedup_key(candidate: BookCandidate) -> str:
    if candidate.id:
        return f"id:{candidate.id}"
    surname = norm_text(candidate.author_display).split(" ")[0] if candidate.authors else ""
    return f"{norm_text(candidate.title)}|{surname}"


def rank_candidates(
    query: BookQuery,
    candidates: Iterable[BookCandidate],
    limit: int = 15,
    min_score: int = MIN_ACCEPT_SCORE,
) -> list[BookCandidate]:
    """Deduplicate, filter out irrelevant noise below min_score, and sort best-first."""
    pool: dict[str, tuple[BookCandidate, int]] = {}
    for cand in candidates:
        sc = score_candidate(query, cand)
        if sc < min_score:
            continue
        key = candidate_dedup_key(cand)
        prev = pool.get(key)
        if prev is None or sc > prev[1]:
            pool[key] = (cand, sc)

    ranked = sorted(
        pool.values(),
        key=lambda pair: (
            pair[1],
            pair[0].download_count or 0,
            pair[0].edition_count or 0,
            len(pair[0].formats),
        ),
        reverse=True,
    )
    return [c for c, _ in ranked[:limit]]
