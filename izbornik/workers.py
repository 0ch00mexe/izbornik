"""Background QThread workers: AIMD parallel search, second-wave AI miss retry, and verified batch downloads."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from .ai_parser import OpenAIAssistant, parse_list_locally
from .cache import SearchCache
from .catalogs import CascadeCatalog, OpdsCatalog, build_catalog
from .downloader import (
    build_target_path,
    convert_ebook_if_needed,
    find_existing_book,
    validate_ebook_file,
)
from .models import AppConfig, BookCandidate, BookQuery, BookRowState
from .net import HttpClient, sanitize_url_for_log
from .relevance import score_candidate


class AimdConcurrencyGate:
    """Additive-Increase / Multiplicative-Decrease concurrency limiter to fly on fast servers and avoid 503s."""

    def __init__(self, initial: int = 2, min_limit: int = 1, max_limit: int = 4) -> None:
        self._limit = initial
        self._min = min_limit
        self._max = max_limit
        self._inflight = 0
        self._streak = 0
        self._cooldown_until = 0.0
        self._cond = threading.Condition()

    @property
    def current_limit(self) -> int:
        with self._cond:
            return self._limit

    def acquire(self, cancel_check) -> bool:
        with self._cond:
            while not cancel_check():
                now = time.monotonic()
                if now < self._cooldown_until:
                    self._cond.wait(timeout=min(self._cooldown_until - now, 0.25))
                    continue
                if self._inflight < self._limit:
                    self._inflight += 1
                    return True
                self._cond.wait(timeout=0.15)
            return False

    def release(self, throttled: bool = False) -> None:
        with self._cond:
            self._inflight = max(0, self._inflight - 1)
            if throttled:
                self._limit = max(self._min, self._limit // 2)
                self._streak = 0
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + 2.5)
            else:
                self._streak += 1
                if self._streak >= 4 and self._limit < self._max:
                    self._limit += 1
                    self._streak = 0
            self._cond.notify_all()


def _unwrap_opds(catalog) -> Optional[OpdsCatalog]:
    if isinstance(catalog, OpdsCatalog):
        return catalog
    if isinstance(catalog, CascadeCatalog) and isinstance(catalog.primary, OpdsCatalog):
        return catalog.primary
    return None


class ParseAndSearchWorker(QThread):
    """Parses arbitrary user text, runs AIMD-throttled cached search, checks disk duplicates, and reranks."""

    log = pyqtSignal(str)
    stage_changed = pyqtSignal(str)
    queries_ready = pyqtSignal(list)  # list[BookQuery]
    query_updated = pyqtSignal(int, object)  # row_idx, BookQuery
    row_updated = pyqtSignal(int, list, str, str)  # row_idx, candidates, status, message
    row_existing = pyqtSignal(int, str)  # row_idx, existing_file_path
    rerank_applied = pyqtSignal(dict)  # {row_idx: best_candidate_idx}
    progress = pyqtSignal(int, int)  # current, total
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(
        self,
        raw_text: str,
        config: AppConfig,
        resume_rows: Optional[list[BookRowState]] = None,
        retry_misses_with_ai: bool = False,
    ) -> None:
        super().__init__()
        self.raw_text = raw_text
        self.config = config
        self.resume_rows = resume_rows
        self.retry_misses_with_ai = retry_misses_with_ai
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            cache = SearchCache()
            if self.resume_rows is not None and self.retry_misses_with_ai:
                queries = [r.query for r in self.resume_rows]
                missed_pairs = [(i, r.query) for i, r in enumerate(self.resume_rows) if r.status == "MISS"]
                if not missed_pairs:
                    self.finished_ok.emit("Нет ненайденных позиций для повторного подбора")
                    return
                if not self.config.openai_api_key.strip():
                    self.failed.emit("Укажите OpenAI API-ключ в настройках для ИИ-переформулировки.")
                    return
                self.stage_changed.emit(f"ИИ-ПЕРЕФОРМУЛИРОВКА MISS ({len(missed_pairs)})")
                self.log.emit(f"[AI] Переформулировка {len(missed_pairs)} ненайденных книг...")
                ai = OpenAIAssistant(
                    api_key=self.config.openai_api_key,
                    base_url=self.config.openai_base_url,
                    model=self.config.openai_model,
                    proxy_url=self.config.proxy_url,
                )
                improved = ai.reformulate_misses(missed_pairs)
                indices_to_search: list[int] = []
                for idx, new_q in improved.items():
                    queries[idx] = new_q
                    self.query_updated.emit(idx, new_q)
                    indices_to_search.append(idx)
                if not indices_to_search:
                    self.finished_ok.emit("ИИ не предложил новых вариантов поиска")
                    return
                self.log.emit(f"[OK] Получено новых формулировок: {len(indices_to_search)}")
            elif self.resume_rows is not None:
                queries = [r.query for r in self.resume_rows]
                indices_to_search = [
                    i for i, r in enumerate(self.resume_rows) if r.status in ("WAIT", "SEARCH", "ERR")
                ]
                if not indices_to_search:
                    self.finished_ok.emit("Все позиции уже обработаны")
                    return
                self.log.emit(f"[OK] Продолжение поиска: осталось {len(indices_to_search)} из {len(queries)}")
            else:
                queries = self._parse_input()
                if self._cancelled:
                    self.finished_ok.emit("Операция отменена")
                    return
                if not queries:
                    self.failed.emit("Не удалось извлечь ни одной книги из текста.")
                    return
                self.queries_ready.emit(queries)
                self.log.emit(f"[OK] Извлечено позиций: {len(queries)}")
                indices_to_search = list(range(len(queries)))

            catalog = build_catalog(
                catalog_id=self.config.catalog_id,
                custom_opds_url=self.config.custom_opds_url,
                proxy_url=self.config.proxy_url,
                username=self.config.custom_opds_username,
                password=self.config.custom_opds_password,
                cache=cache,
                cascade_fallback=self.config.cascade_fallback,
            )

            opds_cat = _unwrap_opds(catalog)
            if opds_cat is not None:
                try:
                    tmpl = opds_cat._discover_search_template()
                    self.log.emit(f"[OPDS] Шаблон поиска: {sanitize_url_for_log(tmpl or '')}")
                except Exception as exc:
                    self.failed.emit(f"Не удалось открыть OPDS-каталог: {exc}")
                    return

            self.stage_changed.emit(f"ПОИСК: {catalog.name.upper()}")
            total = len(indices_to_search)
            multi_for_rerank: list[tuple[int, BookQuery, list[BookCandidate]]] = []
            completed = 0
            base_dir = Path(self.config.download_dir).expanduser()

            is_custom_opds = self.config.catalog_id == "custom_opds"
            if is_custom_opds or self.config.request_delay_sec >= 0.8:
                max_cap = 1
            else:
                max_cap = 4
            gate = AimdConcurrencyGate(initial=min(2, max_cap), min_limit=1, max_limit=max_cap)

            def _search_one(row_idx: int) -> tuple[int, list[BookCandidate], Optional[Exception]]:
                if not gate.acquire(lambda: self._cancelled):
                    return row_idx, [], None
                throttled = False
                try:
                    q = queries[row_idx]
                    self.row_updated.emit(row_idx, [], "SEARCH", "Поиск...")
                    alts_str = f" | alt: {', '.join(q.alt_queries)}" if q.alt_queries else ""
                    self.log.emit(f"[FIND] title={q.title!r}, author={q.author!r}{alts_str}")
                    cands = catalog.search_book(q, limit=12)
                    if self.config.request_delay_sec > 0 and not self._cancelled:
                        time.sleep(min(self.config.request_delay_sec, 0.8))
                    return row_idx, cands, None
                except Exception as exc:
                    err_txt = str(exc).lower()
                    if any(tok in err_txt for tok in ("503", "429", "timed out", "timeout", "502", "504")):
                        throttled = True
                    return row_idx, [], exc
                finally:
                    gate.release(throttled=throttled)

            def _handle_result(idx: int, candidates: list[BookCandidate], err: Optional[Exception]) -> None:
                nonlocal completed
                q = queries[idx]
                if err is not None:
                    self.row_updated.emit(idx, [], "ERR", sanitize_url_for_log(str(err))[:120])
                    self.log.emit(f"[ERR] {q.display_query}: {sanitize_url_for_log(str(err))}")
                elif not candidates:
                    self.row_updated.emit(idx, [], "MISS", "Ничего не найдено")
                    self.log.emit(f"[MISS] {q.display_query}")
                else:
                    existing = find_existing_book(
                        base_dir, candidates[0], organize_by_author=self.config.organize_by_author
                    )
                    if existing is not None:
                        self.row_updated.emit(idx, candidates, "EXISTS", f"Уже на диске · {existing.name}")
                        self.row_existing.emit(idx, str(existing))
                        self.log.emit(f"[EXISTS] {q.display_query} -> {existing.name}")
                    elif len(candidates) == 1:
                        self.row_updated.emit(idx, candidates, "OK", "Найдено 1 издание")
                        self.log.emit(f"[OK] {q.display_query} -> {candidates[0].title}")
                    else:
                        self.row_updated.emit(
                            idx,
                            candidates,
                            "MULTI",
                            f"Найдено вариантов: {len(candidates)}",
                        )
                        s0 = score_candidate(q, candidates[0])
                        s1 = score_candidate(q, candidates[1])
                        if not (s0 >= 1000 and s0 - s1 >= 250):
                            multi_for_rerank.append((idx, q, candidates))
                        self.log.emit(f"[MULTI] {q.display_query} -> {len(candidates)} вариантов")
                completed += 1
                self.progress.emit(completed, total)

            # Warm up OPDS direct templates on the first item before fan-out
            first_idx = indices_to_search[0]
            r_idx, r_cands, r_err = _search_one(first_idx)
            if self._cancelled:
                self.finished_ok.emit("Поиск остановлен (прогресс сохранён)")
                return
            _handle_result(r_idx, r_cands, r_err)
            if opds_cat is not None and opds_cat._books_search_template:
                self.log.emit(f"[OPDS] Прямой поиск книг: {sanitize_url_for_log(opds_cat._books_search_template)}")

            remaining = indices_to_search[1:]
            if remaining and not self._cancelled:
                with ThreadPoolExecutor(max_workers=max_cap) as pool:
                    future_map = {pool.submit(_search_one, idx): idx for idx in remaining}

                    for fut in as_completed(future_map):
                        if self._cancelled:
                            pool.shutdown(wait=False, cancel_futures=True)
                            self.finished_ok.emit("Поиск остановлен (прогресс сохранён)")
                            return
                        idx, candidates, err = fut.result()
                        _handle_result(idx, candidates, err)

            if (
                not self._cancelled
                and self.config.use_ai_rerank
                and self.config.openai_api_key.strip()
                and multi_for_rerank
            ):
                self.stage_changed.emit("ИИ-ПОДБОР ЛУЧШИХ ИЗДАНИЙ")
                self.log.emit(
                    f"[AI] Отправка {len(multi_for_rerank)} спорных позиций в {self.config.openai_model}..."
                )
                try:
                    ai = OpenAIAssistant(
                        api_key=self.config.openai_api_key,
                        base_url=self.config.openai_base_url,
                        model=self.config.openai_model,
                        proxy_url=self.config.proxy_url,
                    )
                    picks = ai.rerank_candidates(multi_for_rerank)
                    if picks:
                        self.rerank_applied.emit(picks)
                        self.log.emit(f"[OK] ИИ выбрал оптимальные издания для {len(picks)} позиций")
                except Exception as exc:
                    self.log.emit(f"[WARN] ИИ-ранжирование пропущено: {exc}")

            self.finished_ok.emit(f"Поиск завершён ({total} поз.)")
        except Exception as exc:
            self.failed.emit(sanitize_url_for_log(str(exc)))

    def _parse_input(self) -> list[BookQuery]:
        if self.config.use_ai_parse and self.config.openai_api_key.strip():
            self.stage_changed.emit(f"ИИ-РАЗБОР СПИСКА ({self.config.openai_model})")
            self.log.emit(f"[AI] Разбор текста через {self.config.openai_model}...")
            try:
                ai = OpenAIAssistant(
                    api_key=self.config.openai_api_key,
                    base_url=self.config.openai_base_url,
                    model=self.config.openai_model,
                    proxy_url=self.config.proxy_url,
                )
                extracted = ai.extract_books(self.raw_text)
                if extracted:
                    return extracted
                self.log.emit("[WARN] GPT вернул пустой список, пробую локальный парсер")
            except Exception as exc:
                self.log.emit(f"[WARN] Ошибка GPT API ({exc}), переключение на локальный парсер")
        else:
            self.stage_changed.emit("ЛОКАЛЬНЫЙ РАЗБОР СПИСКА")
            self.log.emit("[LOCAL] Разбор текста встроенным парсером Markdown/TXT...")
        return parse_list_locally(self.raw_text)


class SingleReSearchWorker(QThread):
    """Re-searches a single row after the user edits its query."""

    done = pyqtSignal(int, list, str, str)

    def __init__(self, row_idx: int, query: BookQuery, config: AppConfig) -> None:
        super().__init__()
        self.row_idx = row_idx
        self.query = query
        self.config = config

    def run(self) -> None:
        catalog = None
        try:
            catalog = build_catalog(
                catalog_id=self.config.catalog_id,
                custom_opds_url=self.config.custom_opds_url,
                proxy_url=self.config.proxy_url,
                username=self.config.custom_opds_username,
                password=self.config.custom_opds_password,
                cache=SearchCache(),
                cascade_fallback=self.config.cascade_fallback,
            )
            candidates = catalog.search_book(self.query, limit=15)
            if not candidates:
                self.done.emit(self.row_idx, [], "MISS", "Ничего не найдено")
            elif len(candidates) == 1:
                self.done.emit(self.row_idx, candidates, "OK", "Найдено 1 издание")
            else:
                self.done.emit(
                    self.row_idx,
                    candidates,
                    "MULTI",
                    f"Найдено вариантов: {len(candidates)}",
                )
        except Exception as exc:
            self.done.emit(self.row_idx, [], "ERR", sanitize_url_for_log(str(exc))[:120])
        finally:
            if catalog is not None:
                catalog.http.close()


class BatchDownloadWorker(QThread):
    """Downloads checked rows with magic-byte validation, duplicate skipping, and optional Calibre conversion."""

    log = pyqtSignal(str)
    row_status = pyqtSignal(int, str, str, str)
    progress = pyqtSignal(int, int, int)
    finished_ok = pyqtSignal(int, int, str)

    def __init__(self, tasks: list[tuple[int, BookRowState]], config: AppConfig) -> None:
        super().__init__()
        self.tasks = tasks
        self.config = config
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        http = HttpClient(
            proxy_url=self.config.proxy_url,
            username=self.config.custom_opds_username,
            password=self.config.custom_opds_password,
            timeout=30.0,
        )
        base_dir = Path(self.config.download_dir).expanduser()
        base_dir.mkdir(parents=True, exist_ok=True)

        total = len(self.tasks)
        done = 0
        ok_count = 0
        err_count = 0
        total_bytes = 0

        try:
            for idx, (row_idx, row) in enumerate(self.tasks):
                if self._cancelled:
                    self.log.emit("[WARN] Загрузка остановлена пользователем")
                    break

                cand = row.selected_candidate
                if not cand:
                    err_count += 1
                    done += 1
                    self.row_status.emit(row_idx, "ERR", "Не выбрано издание", "")
                    self.progress.emit(done, total, total_bytes)
                    continue

                pref = row.selected_format if row.selected_format != "auto" else self.config.preferred_format
                link = cand.best_link(pref)
                if not link:
                    err_count += 1
                    done += 1
                    self.row_status.emit(row_idx, "ERR", "Нет доступного файла", "")
                    self.progress.emit(done, total, total_bytes)
                    continue

                dest_path = build_target_path(
                    base_dir=base_dir,
                    candidate=cand,
                    link=link,
                    organize_by_author=self.config.organize_by_author,
                )
                self.row_status.emit(row_idx, "DL", f"Загрузка ({link.fmt.upper()})...", "")
                self.log.emit(f"[DL] {cand.title} [{link.fmt.upper()}] -> {dest_path.name}")

                try:
                    written = http.download_file(
                        url=link.url,
                        dest_path=dest_path,
                        expected_format=link.fmt,
                        cancel_check=lambda: self._cancelled,
                        validator=validate_ebook_file,
                    )
                    final_path = dest_path
                    final_fmt = link.fmt.upper()
                    if (
                        self.config.auto_convert_calibre
                        and self.config.preferred_format != "auto"
                        and link.fmt.lower() != self.config.preferred_format.lower()
                    ):
                        self.row_status.emit(
                            row_idx, "DL", f"Конвертация -> {self.config.preferred_format.upper()}...", ""
                        )
                        converted = convert_ebook_if_needed(dest_path, self.config.preferred_format)
                        if converted is not None:
                            final_path = converted
                            final_fmt = f"{link.fmt.upper()}->{self.config.preferred_format.upper()}"
                            self.log.emit(f"[CONV] {dest_path.name} -> {converted.name}")

                    total_bytes += written
                    ok_count += 1
                    size_kb = written / 1024
                    self.row_status.emit(
                        row_idx,
                        "DONE",
                        f"{final_fmt} · {size_kb:.0f} KB",
                        str(final_path),
                    )
                    self.log.emit(f"[DONE] {final_path.name} ({size_kb:.0f} KB)")
                except InterruptedError:
                    self.row_status.emit(row_idx, "OK", "Отменено", "")
                    break
                except Exception as exc:
                    err_count += 1
                    msg = sanitize_url_for_log(str(exc))
                    self.row_status.emit(row_idx, "ERR", msg[:110], "")
                    self.log.emit(f"[ERR] {cand.title}: {msg}")

                done += 1
                self.progress.emit(done, total, total_bytes)

                if idx < total - 1 and self.config.request_delay_sec > 0 and not self._cancelled:
                    time.sleep(min(self.config.request_delay_sec, 1.0))
        finally:
            http.close()

        summary = f"Загружено: {ok_count} / {total}" + (f", ошибок: {err_count}" if err_count else "")
        self.finished_ok.emit(ok_count, err_count, summary)
