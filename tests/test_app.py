"""Unit, security, and headless PyQt6 smoke tests for Изборник (izbornik)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from izbornik.ai_parser import OpenAIAssistant, parse_list_locally
from izbornik.cache import SearchCache
from izbornik.catalogs import OpdsCatalog, parse_opds_feed, parse_opds_feed_full
from izbornik.downloader import (
    build_target_path,
    export_markdown_report,
    export_unresolved_report,
    find_existing_book,
    validate_ebook_file,
)
from izbornik.models import AppConfig, BookCandidate, BookQuery, BookRowState, FormatLink
from izbornik.net import sanitize_url_for_log, validate_http_url
from izbornik.relevance import rank_candidates, score_candidate
from izbornik.workers import AimdConcurrencyGate

SAMPLE_MD = """
# Мои книги на 2026

- [ ] Фёдор Достоевский — Преступление и наказание (перечитать)
- [x] [[Mary Shelley]] - **Frankenstein** #classic
1. [Franz Kafka — Metamorphosis](https://example.org/kafka)

| Автор | Название | Статус |
| --- | --- | --- |
| Jules Verne | Twenty Thousand Leagues Under the Seas | todo |
| 1 | Herman Melville | Moby-Dick |
"""

SAMPLE_OPDS = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/">
  <title>Test OPDS</title>
  <entry>
    <id>urn:book:1</id>
    <title>Frankenstein</title>
    <author><name>Mary Shelley</name></author>
    <dc:language>en</dc:language>
    <dc:issued>1818</dc:issued>
    <summary>A classic gothic novel.</summary>
    <link rel="http://opds-spec.org/acquisition" type="application/epub+zip" length="524288" href="/files/frankenstein.epub"/>
    <link rel="http://opds-spec.org/acquisition" type="application/fb2+zip" length="262144" href="/files/frankenstein.fb2.zip"/>
  </entry>
</feed>
"""


class TestCoreLogic(unittest.TestCase):
    def test_parse_markdown_list(self) -> None:
        items = parse_list_locally(SAMPLE_MD)
        self.assertEqual(len(items), 5)
        self.assertEqual(items[0].author, "Фёдор Достоевский")
        self.assertEqual(items[0].title, "Преступление и наказание")
        self.assertEqual(items[1].author, "Mary Shelley")
        self.assertEqual(items[1].title, "Frankenstein")
        self.assertEqual(items[2].author, "Franz Kafka")
        self.assertEqual(items[2].title, "Metamorphosis")
        self.assertEqual(items[3].author, "Jules Verne")
        self.assertEqual(items[3].title, "Twenty Thousand Leagues Under the Seas")
        self.assertEqual(items[4].author, "Herman Melville")
        self.assertEqual(items[4].title, "Moby-Dick")

    def test_parse_opds_feed(self) -> None:
        cands = parse_opds_feed(SAMPLE_OPDS, base_url="https://catalog.example/opds/search")
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual(c.title, "Frankenstein")
        self.assertEqual(c.authors, ["Mary Shelley"])
        self.assertEqual(c.language, "en")
        self.assertEqual(c.format_names, ["EPUB", "FB2"])
        self.assertEqual(c.formats[0].url, "https://catalog.example/files/frankenstein.epub")
        self.assertEqual(c.formats[0].size_label(), "512 KB")
        label = c.dropdown_label("epub")
        self.assertIn("Frankenstein", label)
        self.assertIn("[EPUB/FB2]", label)
        self.assertIn("512 KB", label)

    def test_security_xml_xxe_rejected(self) -> None:
        xxe_xml = """<?xml version="1.0"?>
        <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
        <feed xmlns="http://www.w3.org/2005/Atom"><title>&xxe;</title></feed>"""
        with self.assertRaises(ValueError):
            parse_opds_feed_full(xxe_xml, base_url="https://lib.example/opds")

        # Padded prolog (> 4 KB) must also be rejected
        padded_xxe = "<?xml version='1.0'?>\n" + (" " * 5000) + '<!DOCTYPE a [<!ENTITY b "x">]><feed/>'
        with self.assertRaises(ValueError):
            parse_opds_feed_full(padded_xxe, base_url="https://lib.example/opds")

    def test_security_url_scheme_and_cred_sanitization(self) -> None:
        self.assertEqual(validate_http_url("https://example.org/opds").hostname, "example.org")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.org/book.epub", "data:text/html,hi"):
            with self.assertRaises(ValueError):
                validate_http_url(bad)
        sanitized = sanitize_url_for_log("https://alice:supersecret@lib.example/opds")
        self.assertNotIn("supersecret", sanitized)
        self.assertIn("https://***@lib.example/opds", sanitized)

    def test_http_client_keepalive_retry_and_cross_host_auth_strip(self) -> None:
        import http.server
        import threading
        from izbornik.net import HttpClient

        state = {"flaky_calls": 0, "received_auth": []}

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                state["received_auth"].append((self.path, self.headers.get("Authorization")))
                if self.path == "/ok":
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/flaky":
                    state["flaky_calls"] += 1
                    if state["flaky_calls"] == 1:
                        body = b"Backend overloaded"
                        self.send_response(503)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        body = b"recovered"
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                elif self.path == "/redir":
                    port = self.server.server_port
                    self.send_response(302)
                    self.send_header("Location", f"http://localhost:{port}/ok")
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            client = HttpClient(username="u", password="secret", timeout=5.0)
            # Keep-Alive reuse
            d1 = client.get_json(f"http://127.0.0.1:{port}/ok")
            d2 = client.get_json(f"http://127.0.0.1:{port}/ok")
            self.assertTrue(d1["ok"] and d2["ok"])

            # 503 retry recovery
            txt, _, _ = client.get_text(f"http://127.0.0.1:{port}/flaky")
            self.assertEqual(txt, "recovered")
            self.assertEqual(state["flaky_calls"], 2)

            # Cross-host redirect (127.0.0.1 -> localhost) MUST strip Authorization header
            state["received_auth"].clear()
            d3 = client.get_json(f"http://127.0.0.1:{port}/redir")
            self.assertTrue(d3["ok"])
            auth_by_path = dict(state["received_auth"])
            self.assertIsNotNone(auth_by_path.get("/redir"))
            self.assertIsNone(auth_by_path.get("/ok"))
        finally:
            client.close()
            srv.shutdown()
            srv.server_close()

    def test_security_magic_bytes_and_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # HTML error page disguised as EPUB must be rejected
            fake_epub = base / "bad.epub"
            fake_epub.write_bytes(b"<!DOCTYPE html><html><body>503 Backend fetch failed</body></html>" + b" " * 100)
            ok, reason = validate_ebook_file(fake_epub, "epub")
            self.assertFalse(ok)
            self.assertIn("HTML", reason)

            # Valid ZIP/EPUB header passes
            real_epub = base / "good.epub"
            real_epub.write_bytes(b"PK\x03\x04" + b"\x00" * 200)
            ok2, _ = validate_ebook_file(real_epub, "epub")
            self.assertTrue(ok2)

            # Valid PDF header passes
            real_pdf = base / "good.pdf"
            real_pdf.write_bytes(b"%PDF-1.7\n" + b"0" * 200)
            self.assertTrue(validate_ebook_file(real_pdf, "pdf")[0])

            # Malicious traversal title/author stays safely inside base_dir
            evil = BookCandidate(
                id="evil",
                title="../../etc/passwd",
                authors=["../../../root"],
                formats=[FormatLink(fmt="epub", url="https://example.org/book.epub")],
            )
            dest = build_target_path(base, evil, evil.formats[0], organize_by_author=True)
            self.assertTrue(dest.resolve().is_relative_to(base.resolve()))

    def test_target_path_duplicate_and_reports(self) -> None:
        cand = BookCandidate(
            id="1",
            title="Crime / Punishment: Vol 1",
            authors=["Fyodor Dostoevsky"],
            formats=[FormatLink(fmt="epub", url="https://example.org/book.epub")],
            download_count=12480,
        )
        self.assertIn("↓ 12 480", cand.dropdown_label("epub"))

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            self.assertIsNone(find_existing_book(base, cand))
            p1 = build_target_path(base, cand, cand.formats[0], organize_by_author=False)
            self.assertEqual(p1.name, "Fyodor Dostoevsky — Crime Punishment Vol 1.epub")
            p1.write_bytes(b"PK\x03\x04" + b"x" * 200)
            self.assertEqual(find_existing_book(base, cand), p1)

            p2 = build_target_path(base, cand, cand.formats[0], organize_by_author=False)
            self.assertEqual(p2.name, "Fyodor Dostoevsky — Crime Punishment Vol 1 (2).epub")

            p3 = build_target_path(base, cand, cand.formats[0], organize_by_author=True)
            self.assertEqual(p3.parent.name, "Fyodor Dostoevsky")

            rows = [
                BookRowState(query=BookQuery(raw_line="x", title="Missing Book"), status="MISS", message="404"),
                BookRowState(
                    query=BookQuery(raw_line="y", title="Found Book"),
                    candidates=[cand],
                    status="DONE",
                    saved_path=str(p1),
                ),
            ]
            txt_report = base / "not_found.txt"
            self.assertEqual(export_unresolved_report(rows, txt_report), 1)
            self.assertIn("Missing Book", txt_report.read_text(encoding="utf-8"))

            md_report = base / "report.md"
            done_n, rem_n = export_markdown_report(rows, md_report)
            self.assertEqual((done_n, rem_n), (1, 1))
            md_body = md_report.read_text(encoding="utf-8")
            self.assertIn("- [x]", md_body)
            self.assertIn("- [ ] Missing Book", md_body)

    def test_sqlite_cache_roundtrip_and_aimd(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = SearchCache(db_path=Path(td) / "cache.db")
            cand = BookCandidate(
                id="g:1",
                title="Frankenstein",
                authors=["Mary Shelley"],
                formats=[FormatLink(fmt="epub", url="https://example.org/f.epub")],
                download_count=999,
            )
            self.assertIsNone(cache.get("gutendex", "title", "Frankenstein"))
            cache.put("gutendex", "title", "Frankenstein", [cand])
            hit = cache.get("gutendex", "title", "frankenstein")
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit[0].title, "Frankenstein")
            self.assertEqual(cache.count(), 1)
            self.assertEqual(cache.clear(), 1)
            self.assertEqual(cache.count(), 0)

        gate = AimdConcurrencyGate(initial=2, min_limit=1, max_limit=4)
        for _ in range(4):
            self.assertTrue(gate.acquire(lambda: False))
            gate.release(throttled=False)
        self.assertEqual(gate.current_limit, 3)
        self.assertTrue(gate.acquire(lambda: False))
        gate.release(throttled=True)
        self.assertEqual(gate.current_limit, 1)

    def test_gpt5_payload_omits_temperature(self) -> None:
        ai_v6 = OpenAIAssistant(api_key="test", model="gpt-6-luna")
        p6 = ai_v6._build_chat_payload("sys", "usr")
        self.assertNotIn("temperature", p6)
        self.assertEqual(p6.get("reasoning_effort"), "none")

        ai_v5 = OpenAIAssistant(api_key="test", model="gpt-5.6-luna")
        self.assertNotIn("temperature", ai_v5._build_chat_payload("sys", "usr"))

        ai_v4 = OpenAIAssistant(api_key="test", model="gpt-4.1-nano")
        self.assertEqual(ai_v4._build_chat_payload("sys", "usr").get("temperature"), 0.1)

    def test_relevance_fuzzy_and_wrong_author_penalty(self) -> None:
        q = BookQuery(raw_line="таяс афинская ефремов", title="Таяс Афинская", author="Иван Ефремов")
        right_book = BookCandidate(
            id="1",
            title="Таис Афинская",
            authors=["Ефремов Иван Антонович"],
            formats=[FormatLink(fmt="epub", url="https://example.org/1.epub")],
        )
        wrong_author_book = BookCandidate(
            id="2",
            title="Таис Афинская: критический разбор",
            authors=["Неизвестный Критик"],
            formats=[FormatLink(fmt="epub", url="https://example.org/2.epub")],
        )
        ranked = rank_candidates(q, [wrong_author_book, right_book])
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0].id, "1")
        self.assertGreater(score_candidate(q, right_book), score_candidate(q, wrong_author_book))

        # Unrelated noise must be dropped below MIN_ACCEPT_SCORE (no false-positive [OK])
        q_pearl = BookQuery(raw_line="x", title="Книга Почему", author="Джуда Перл", alt_queries=["The Book of Why"])
        noise = BookCandidate(
            id="noise",
            title="Новая книга о сыроедении, или Почему коровы хищники",
            authors=["Другой Автор"],
            formats=[FormatLink(fmt="epub", url="https://example.org/n.epub")],
        )
        self.assertEqual(rank_candidates(q_pearl, [noise]), [])

        # Cross-script transliterated author match (Джуда Перл <-> Judea Pearl)
        real_en = BookCandidate(
            id="pearl",
            title="The Book of Why",
            authors=["Judea Pearl"],
            formats=[FormatLink(fmt="epub", url="https://example.org/p.epub")],
        )
        self.assertEqual([c.id for c in rank_candidates(q_pearl, [noise, real_en])], ["pearl"])

        # Whole-word boundary check: 'Traction' must NOT match 'The Maine Attraction'
        q_traction = BookQuery(
            raw_line="x",
            title="Тракшн",
            author="Гэбриел Вайнберг, Джастин Мэрс",
            alt_queries=["Traction"],
        )
        bad_attraction = BookCandidate(
            id="att",
            title="Соблазны на берегу озера [The Maine Attraction]",
            authors=["Уинстон Энн Мэри"],
            formats=[FormatLink(fmt="epub", url="https://example.org/a.epub")],
        )
        self.assertEqual(rank_candidates(q_traction, [bad_attraction]), [])

        # Zero title overlap must NOT match another book by the same/similar author surname
        q_other = BookQuery(raw_line="x", title="Очевидно круто", author="Эйприл Данфорд")
        wrong_danford = BookCandidate(
            id="dan",
            title="Смерть в сумасшедшем доме",
            authors=["Данфорд Кэролайн"],
            formats=[FormatLink(fmt="epub", url="https://example.org/d.epub")],
        )
        self.assertEqual(rank_candidates(q_other, [wrong_danford]), [])

    def test_opds_navigation_feed_and_author_fallback(self) -> None:
        root_xml = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>OPDS Root</title>
          <link rel="search" type="application/atom+xml" href="/opds/search?searchTerm={searchTerms}"/>
        </feed>"""

        search_hub_books_miss = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Поиск книг</title>
            <link rel="subsection" type="application/atom+xml;profile=opds-catalog" href="/opds/search?searchType=books&amp;searchTerm=q"/>
          </entry>
          <entry>
            <title>Поиск авторов</title>
            <link rel="subsection" type="application/atom+xml;profile=opds-catalog" href="/opds/search?searchType=authors&amp;searchTerm=a"/>
          </entry>
        </feed>"""

        empty_books = """<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"/>"""

        authors_list = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Ефремов Иван Антонович</title>
            <link rel="subsection" type="application/atom+xml;profile=opds-catalog" href="/opds/author/42"/>
          </entry>
        </feed>"""

        author_hub = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Книги по сериям</title>
            <link type="application/atom+xml;profile=opds-catalog" href="/opds/author/42/authorsequences"/>
          </entry>
          <entry>
            <title>Книги вне серий</title>
            <link type="application/atom+xml;profile=opds-catalog" href="/opds/author/42/authorsequenceless"/>
          </entry>
          <entry>
            <title>Все книги по алфавиту</title>
            <link type="application/atom+xml;profile=opds-catalog" href="/opds/author/42/alphabet"/>
          </entry>
        </feed>"""

        author_books = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>urn:book:42</id>
            <title>Таис Афинская</title>
            <author><name>Ефремов Иван Антонович</name></author>
            <content type="text/html">Размер: 540 Kb&lt;br/&gt;Скачиваний: 12 340&lt;br/&gt;Язык: ru</content>
            <link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip" href="/b/42/epub"/>
          </entry>
        </feed>"""

        class FakeHttp:
            def get_text(self, url: str, headers=None):
                if url.endswith("/opds"):
                    return root_xml, "application/atom+xml", "https://lib.example/opds"
                if "searchType=books" in url:
                    return empty_books, "application/atom+xml", url
                if "searchType=authors" in url:
                    return authors_list, "application/atom+xml", url
                if url.endswith("/opds/author/42"):
                    return author_hub, "application/atom+xml", url
                if url.endswith("/opds/author/42/alphabet"):
                    return author_books, "application/atom+xml", url
                if url.endswith("/opds/author/42/authorsequences"):
                    return empty_books, "application/atom+xml", url
                return search_hub_books_miss, "application/atom+xml", url

        cat = OpdsCatalog(FakeHttp(), root_url="https://lib.example/opds")  # type: ignore[arg-type]
        q = BookQuery(raw_line="таяс афинская ефремов", title="Таяс Афинская", author="Иван Ефремов")
        hits = cat.search_book(q)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].title, "Таис Афинская")
        self.assertEqual(hits[0].download_count, 12340)
        self.assertEqual(hits[0].language, "ru")
        self.assertEqual(hits[0].formats[0].size_label(), "540 KB")

        q_author_only = BookQuery(raw_line="Иван Ефремов", title="Иван Ефремов", author="")
        hits2 = cat.search_book(q_author_only)
        self.assertEqual(len(hits2), 1)
        self.assertEqual(hits2[0].title, "Таис Афинская")

        cat_tmpl = OpdsCatalog(
            FakeHttp(),  # type: ignore[arg-type]
            root_url="https://lib.example/opds/search?q={searchTerms}&page={startPage?}",
        )
        built = cat_tmpl._build_search_url("Иван Ефремов")
        self.assertNotIn("page=", built)

        q_multi = BookQuery(raw_line="x", title="Книга", author="Вячеслав Уточкин; Константин Сахнов")
        self.assertEqual(q_multi.author_surname, "Уточкин")

        learned = OpdsCatalog._learn_template(
            "https://lib.example/opds/search?searchType=books&searchTerm=%D0%9A%D0%BD%D0%B8%D0%B3%D0%B0",
            "Книга",
        )
        self.assertEqual(
            learned,
            "https://lib.example/opds/search?searchType=books&searchTerm={searchTerms}",
        )

    def test_session_persistence_and_resume(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PyQt6.QtWidgets import QApplication
        from izbornik.session import load_session, save_session
        from izbornik.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            session_file = td_path / "session.json"
            done_book_file = td_path / "book1.epub"
            done_book_file.write_bytes(b"PK\x03\x04" + b"0" * 200)

            c1 = BookCandidate(
                id="b:1",
                title="Book One",
                authors=["Author A"],
                formats=[
                    FormatLink(fmt="epub", url="https://example.org/1.epub", size_bytes=12000),
                    FormatLink(fmt="fb2", url="https://example.org/1.fb2", size_bytes=10000),
                ],
                download_count=500,
            )
            c2 = BookCandidate(
                id="b:2",
                title="Book Two",
                authors=["Author B"],
                formats=[FormatLink(fmt="fb2", url="https://example.org/2.fb2", size_bytes=9000)],
            )
            rows = [
                BookRowState(
                    query=BookQuery(raw_line="b1", title="Book One", author="Author A"),
                    candidates=[c1],
                    selected_candidate_idx=0,
                    selected_format="epub",
                    checked=False,
                    status="DONE",
                    message="EPUB · 12 KB",
                    saved_path=str(done_book_file),
                ),
                BookRowState(
                    query=BookQuery(raw_line="b2", title="Book Two", author="Author B"),
                    candidates=[c2],
                    selected_candidate_idx=0,
                    selected_format="fb2",
                    checked=True,
                    status="DL",
                ),
                BookRowState(
                    query=BookQuery(raw_line="b3", title="Book Three"),
                    status="SEARCH",
                ),
            ]
            save_session("Book One\nBook Two\nBook Three", rows, path=session_file)

            raw_loaded, loaded_rows = load_session(path=session_file)
            self.assertIn("Book Two", raw_loaded)
            self.assertEqual(len(loaded_rows), 3)
            self.assertEqual(loaded_rows[0].status, "DONE")
            self.assertFalse(loaded_rows[0].checked)
            self.assertEqual(loaded_rows[1].status, "OK")
            self.assertTrue(loaded_rows[1].checked)
            self.assertEqual(loaded_rows[2].status, "WAIT")

            win = MainWindow(session_path=session_file, config=AppConfig())
            self.assertEqual(len(win.rows), 3)
            self.assertEqual(win.table.rowCount(), 3)
            self.assertIn("ДОКАЧАТЬ (1)", win.download_btn.text())
            self.assertIn("ДОИСКАТЬ (1)", win.resume_search_btn.text())
            win.close()

    def test_gui_smoke_and_filters(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PyQt6.QtWidgets import QApplication
        from izbornik.ui import MainWindow, SettingsDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            clean_cfg = AppConfig(openai_api_key="", custom_opds_url="http://localhost:8080/opds")
            win = MainWindow(session_path=Path(td) / "session.json", config=clean_cfg)
            win.input_edit.setPlainText(SAMPLE_MD.strip())
            queries = parse_list_locally(SAMPLE_MD)
            win._populate_queries(queries)
            sample_cands = [
                BookCandidate(
                    id="g:1",
                    title="Crime and Punishment",
                    authors=["Fyodor Dostoevsky"],
                    formats=[
                        FormatLink(fmt="epub", url="https://example.org/1.epub", size_bytes=642000),
                        FormatLink(fmt="fb2", url="https://example.org/1.fb2", size_bytes=480000),
                    ],
                    language="en",
                    download_count=48210,
                    source="OPDS 1.2",
                    summary="Psychological drama set in Saint Petersburg.",
                ),
                BookCandidate(
                    id="g:2",
                    title="Crime and Punishment (Abridged)",
                    authors=["Fyodor Dostoevsky"],
                    formats=[FormatLink(fmt="txt", url="https://example.org/2.txt", size_bytes=210000)],
                    language="en",
                    download_count=3105,
                    source="OPDS 1.2",
                ),
            ]
            win._on_row_search_result(0, sample_cands, "MULTI", "Найдено вариантов: 2")
            win._on_row_search_result(1, sample_cands[:1], "OK", "Найдено 1 издание")
            win._on_row_search_result(2, [], "MISS", "Ничего не найдено")

            # Verify table filter tabs work
            win._set_table_filter("MISS")
            self.assertTrue(win.table.isRowHidden(0))
            self.assertFalse(win.table.isRowHidden(2))
            win._set_table_filter("ALL")
            self.assertFalse(win.table.isRowHidden(0))

            win.table.selectRow(0)
            win._update_inspector()
            win._apply_theme("light")
            win._apply_theme("dark")
            dlg = SettingsDialog(win.config, win)
            self.assertIsNotNone(dlg)

            win.show()
            app.processEvents()
            out_path = os.environ.get("IZBORNIK_RENDER_PREVIEW")
            if out_path:
                Path(out_path).parent.mkdir(parents=True, exist_ok=True)
                win.grab().save(out_path)
            win.close()


if __name__ == "__main__":
    unittest.main()
