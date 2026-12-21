"""Main PyQt6 desktop interface styled strictly in the 0ch00mexe Design System."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .ai_parser import OpenAIAssistant, _split_author_title
from .cache import SearchCache
from .downloader import export_markdown_report, export_unresolved_report, has_calibre_converter
from .models import (
    APP_DISPLAY_NAME,
    APP_NAME,
    APP_VERSION,
    BUILTIN_CATALOGS,
    AppConfig,
    BookCandidate,
    BookQuery,
    BookRowState,
)
from .session import SESSION_PATH, clear_session, load_session, save_session
from .theme import build_stylesheet, get_palette
from .workers import BatchDownloadWorker, ParseAndSearchWorker, SingleReSearchWorker

STATUS_LABELS: dict[str, str] = {
    "WAIT": "○ [WAIT]",
    "SEARCH": "◌ [FIND]",
    "OK": "● [OK]",
    "MULTI": "◐ [LIST]",
    "MISS": "○ [MISS]",
    "EXISTS": "● [DISK]",
    "DL": "◌ [DL]",
    "DONE": "● [DONE]",
    "ERR": "× [ERR]",
}

SAMPLE_PLACEHOLDER = """Вставьте список книг в любом формате (Markdown, чек-лист, заметки, таблица) или перетащите .md / .txt файл сюда.

Пример:
- [ ] Фёдор Достоевский — Преступление и наказание
- [ ] Mary Shelley - Frankenstein
1. Franz Kafka — Metamorphosis (перечитать)
| Автор | Книга |
| Jules Verne | Twenty Thousand Leagues Under the Seas |"""


class DotGridCanvas(QWidget):
    """Canvas widget with a delicate 24x24px dot-grid texture per 0ch00mexe spec."""

    def __init__(self, theme: str = "dark", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._theme = theme

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        palette = get_palette(self._theme)
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(palette.bg_canvas))
        r, g, b, a = palette.dot_rgba
        painter.setPen(QColor(r, g, b, a))
        step = 24
        w = self.width()
        h = self.height()
        for y in range(12, h, step):
            for x in range(12, w, step):
                painter.drawPoint(x, y)
        painter.end()


class DropTextEdit(QPlainTextEdit):
    """Text area accepting drag-and-drop of .md / .txt / .csv files."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            chunks: list[str] = []
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    path = Path(url.toLocalFile())
                    if path.is_file():
                        try:
                            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
                        except OSError:
                            pass
            if chunks:
                existing = self.toPlainText().strip()
                combined = (existing + "\n\n" if existing else "") + "\n\n".join(chunks)
                self.setPlainText(combined)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class SettingsDialog(QDialog):
    """Configuration dialog for OpenAI GPT API, Custom OPDS 1.2 server, and network proxy."""

    def __init__(self, config: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle(f"~/{APP_NAME} · НАСТРОЙКИ")
        self.setMinimumWidth(560)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(16)

        # Section 01: OpenAI API
        sec1 = QLabel("// 01 · OPENAI GPT API")
        sec1.setObjectName("SectionHeader")
        root.addWidget(sec1)

        card1 = QFrame()
        card1.setObjectName("Panel")
        f1 = QFormLayout(card1)
        f1.setContentsMargins(16, 14, 16, 14)
        f1.setSpacing(10)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit(self.config.openai_api_key)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("sk-...")
        self.toggle_key_btn = QPushButton("ПОКАЗАТЬ")
        self.toggle_key_btn.setObjectName("GhostButton")
        self.toggle_key_btn.clicked.connect(self._toggle_key_visibility)
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.toggle_key_btn)
        f1.addRow("API-ключ:", key_row)

        self.base_url_edit = QLineEdit(self.config.openai_base_url)
        self.base_url_edit.setPlaceholderText("https://api.openai.com/v1")
        f1.addRow("Base URL:", self.base_url_edit)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        for m in (
            "gpt-6-luna",
            "gpt-5.6-luna",
            "gpt-5-nano",
            "gpt-5.4-nano",
            "gpt-5-mini",
            "gpt-5.4-mini",
            "gpt-4.1-nano",
        ):
            self.model_combo.addItem(m)
        self.model_combo.setCurrentText(self.config.openai_model)
        self.fetch_models_btn = QPushButton("СПИСОК API")
        self.fetch_models_btn.setObjectName("GhostButton")
        self.fetch_models_btn.setToolTip("Загрузить актуальный список моделей с вашего API-ключа")
        self.fetch_models_btn.clicked.connect(self._fetch_live_models)
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.fetch_models_btn)
        f1.addRow("Модель:", model_row)

        root.addWidget(card1)

        # Section 02: Custom OPDS 1.2
        sec2 = QLabel("// 02 · СВОЙ OPDS 1.2 КАТАЛОГ И СЕТЬ")
        sec2.setObjectName("SectionHeader")
        root.addWidget(sec2)

        card2 = QFrame()
        card2.setObjectName("Panel")
        f2 = QFormLayout(card2)
        f2.setContentsMargins(16, 14, 16, 14)
        f2.setSpacing(10)

        self.opds_url_edit = QLineEdit(self.config.custom_opds_url)
        self.opds_url_edit.setPlaceholderText("http://localhost:8080/opds или шаблон с {searchTerms}")
        f2.addRow("OPDS URL:", self.opds_url_edit)

        auth_row = QHBoxLayout()
        self.opds_user_edit = QLineEdit(self.config.custom_opds_username)
        self.opds_user_edit.setPlaceholderText("Логин (опционально)")
        self.opds_pass_edit = QLineEdit(self.config.custom_opds_password)
        self.opds_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.opds_pass_edit.setPlaceholderText("Пароль (опционально)")
        auth_row.addWidget(self.opds_user_edit)
        auth_row.addWidget(self.opds_pass_edit)
        f2.addRow("Basic Auth:", auth_row)

        self.proxy_edit = QLineEdit(self.config.proxy_url)
        self.proxy_edit.setPlaceholderText("socks5h://127.0.0.1:9050 или http://127.0.0.1:8080")
        f2.addRow("Прокси:", self.proxy_edit)

        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0.0, 10.0)
        self.delay_spin.setSingleStep(0.15)
        self.delay_spin.setSuffix(" сек")
        self.delay_spin.setValue(self.config.request_delay_sec)
        f2.addRow("Пауза запросов:", self.delay_spin)

        calibre_ok = has_calibre_converter()
        self.calibre_cb = QCheckBox(
            "Автоконвертация в выбранный формат (Calibre ebook-convert: "
            + ("найден)" if calibre_ok else "не установлен)")
        )
        self.calibre_cb.setChecked(self.config.auto_convert_calibre and calibre_ok)
        self.calibre_cb.setEnabled(calibre_ok)
        f2.addRow("Конвертер:", self.calibre_cb)

        cache_row = QHBoxLayout()
        self._cache = SearchCache()
        self.cache_lbl = QLabel(f"Записей в кэше: {self._cache.count()}")
        self.cache_lbl.setObjectName("MonoMeta")
        clear_cache_btn = QPushButton("ОЧИСТИТЬ КЭШ")
        clear_cache_btn.setObjectName("GhostButton")
        clear_cache_btn.clicked.connect(self._clear_cache)
        cache_row.addWidget(self.cache_lbl, 1)
        cache_row.addWidget(clear_cache_btn)
        f2.addRow("Кэш поиска:", cache_row)

        note = QLabel("Ключ, кэш и настройки хранятся локально в ~/.config/izbornik/ (chmod 600).")
        note.setObjectName("MonoMeta")
        note.setWordWrap(True)
        f2.addRow("", note)

        root.addWidget(card2)

        # Actions
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("ОТМЕНА")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("СОХРАНИТЬ")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _toggle_key_visibility(self) -> None:
        if self.api_key_edit.echoMode() == QLineEdit.EchoMode.Password:
            self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.toggle_key_btn.setText("СКРЫТЬ")
        else:
            self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.toggle_key_btn.setText("ПОКАЗАТЬ")

    def _fetch_live_models(self) -> None:
        api_key = self.api_key_edit.text().strip()
        if not api_key:
            QMessageBox.information(self, "API-ключ", "Сначала введите OpenAI API-ключ.")
            return
        self.fetch_models_btn.setEnabled(False)
        self.fetch_models_btn.setText("ЗАГРУЗКА...")
        QApplication.processEvents()
        try:
            ai = OpenAIAssistant(
                api_key=api_key,
                base_url=self.base_url_edit.text().strip() or "https://api.openai.com/v1",
                model=self.model_combo.currentText().strip() or "gpt-6-luna",
                proxy_url=self.proxy_edit.text().strip(),
            )
            models = ai.list_models()
            if not models:
                QMessageBox.information(self, "Модели", "API не вернул подходящих текстовых моделей.")
                return
            current = self.model_combo.currentText().strip()
            self.model_combo.clear()
            for mid in models:
                self.model_combo.addItem(mid)
            if current in models:
                self.model_combo.setCurrentText(current)
            QMessageBox.information(self, "Модели обновлены", f"Загружено моделей из API: {len(models)}")
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка загрузки моделей", str(exc))
        finally:
            self.fetch_models_btn.setEnabled(True)
            self.fetch_models_btn.setText("СПИСОК API")

    def _clear_cache(self) -> None:
        removed = self._cache.clear()
        self.cache_lbl.setText(f"Очищено записей: {removed}")

    def _save(self) -> None:
        self.config.openai_api_key = self.api_key_edit.text().strip()
        self.config.openai_base_url = self.base_url_edit.text().strip() or "https://api.openai.com/v1"
        self.config.openai_model = self.model_combo.currentText().strip() or "gpt-6-luna"
        self.config.custom_opds_url = self.opds_url_edit.text().strip()
        self.config.custom_opds_username = self.opds_user_edit.text().strip()
        self.config.custom_opds_password = self.opds_pass_edit.text()
        self.config.proxy_url = self.proxy_edit.text().strip()
        self.config.request_delay_sec = float(self.delay_spin.value())
        self.config.auto_convert_calibre = self.calibre_cb.isChecked()
        self.config.save()
        self.accept()


class MainWindow(QMainWindow):
    """Primary desktop window for opds-fetch in strict 0ch00mexe design."""

    def __init__(
        self,
        session_path: Path = SESSION_PATH,
        config: Optional[AppConfig] = None,
    ) -> None:
        super().__init__()
        self.config = config if config is not None else AppConfig.load()
        self.session_path = session_path
        self.rows: list[BookRowState] = []
        self._search_worker: Optional[ParseAndSearchWorker] = None
        self._dl_worker: Optional[BatchDownloadWorker] = None
        self._single_workers: list[SingleReSearchWorker] = []
        self._search_active = False
        self._dl_active = False
        self._restoring_session = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._flush_session)

        self.setWindowTitle(f"{APP_DISPLAY_NAME} — ~/{APP_NAME}")
        self.resize(1320, 820)
        self.setMinimumSize(980, 640)

        self._build_ui()
        self._bind_shortcuts()
        self._apply_theme(self.config.theme)
        self._refresh_header_status()
        self._restore_saved_session()

    def _build_ui(self) -> None:
        self.canvas = DotGridCanvas(self.config.theme)
        self.setCentralWidget(self.canvas)

        outer = QVBoxLayout(self.canvas)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # === TERMINAL TOP BAR (42px) ===
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(44)
        tb_layout = QHBoxLayout(top_bar)
        tb_layout.setContentsMargins(16, 0, 16, 0)
        tb_layout.setSpacing(10)

        dot1 = QLabel()
        dot1.setObjectName("DotActive")
        dot2 = QLabel()
        dot2.setObjectName("DotMuted")
        dot3 = QLabel()
        dot3.setObjectName("DotMuted")
        tb_layout.addWidget(dot1)
        tb_layout.addWidget(dot2)
        tb_layout.addWidget(dot3)
        tb_layout.addSpacing(6)

        path_lbl = QLabel(f"~/{APP_NAME}_")
        path_lbl.setObjectName("TerminalPath")
        tb_layout.addWidget(path_lbl)

        self.ai_badge = QLabel("GPT: OFF")
        self.ai_badge.setObjectName("Badge")
        tb_layout.addWidget(self.ai_badge)

        tb_layout.addStretch(1)

        self.status_banner = QLabel(f"OPDS-1.2 / LOCAL-FIRST / v{APP_VERSION}")
        self.status_banner.setObjectName("TerminalStatus")
        tb_layout.addWidget(self.status_banner)

        tb_layout.addSpacing(8)
        self.theme_btn = QPushButton("LIGHT")
        self.theme_btn.setObjectName("GhostButton")
        self.theme_btn.clicked.connect(self._toggle_theme)
        tb_layout.addWidget(self.theme_btn)

        self.settings_btn = QPushButton("НАСТРОЙКИ")
        self.settings_btn.setObjectName("GhostButton")
        self.settings_btn.clicked.connect(self._open_settings)
        tb_layout.addWidget(self.settings_btn)

        outer.addWidget(top_bar)

        # === MAIN WORKSPACE ===
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 18, 20, 18)
        body_layout.setSpacing(14)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # --- LEFT PANEL: INPUT & SOURCE ---
        left_panel = QFrame()
        left_panel.setObjectName("Panel")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(16, 16, 16, 16)
        left_layout.setSpacing(12)

        l_hdr = QHBoxLayout()
        sec1 = QLabel("// 01 · СПИСОК КНИГ")
        sec1.setObjectName("SectionHeader")
        l_hdr.addWidget(sec1)
        l_hdr.addStretch(1)

        open_btn = QPushButton("ОТКРЫТЬ ФАЙЛ")
        open_btn.setObjectName("GhostButton")
        open_btn.clicked.connect(self._open_text_file)
        l_hdr.addWidget(open_btn)

        clear_btn = QPushButton("ОЧИСТИТЬ")
        clear_btn.setObjectName("GhostButton")
        clear_btn.clicked.connect(self._clear_input)
        l_hdr.addWidget(clear_btn)
        left_layout.addLayout(l_hdr)

        self.input_edit = DropTextEdit()
        self.input_edit.setPlaceholderText(SAMPLE_PLACEHOLDER)
        self.input_edit.textChanged.connect(self._schedule_session_save)
        left_layout.addWidget(self.input_edit, 1)

        # Catalog & Format Controls
        div1 = QFrame()
        div1.setObjectName("Divider")
        left_layout.addWidget(div1)

        cat_lbl = QLabel("КАТАЛОГ ПОИСКА")
        cat_lbl.setObjectName("MonoMeta")
        left_layout.addWidget(cat_lbl)

        self.catalog_combo = QComboBox()
        for preset in BUILTIN_CATALOGS:
            self.catalog_combo.addItem(preset.name, preset.id)
        idx = self.catalog_combo.findData(self.config.catalog_id)
        if idx >= 0:
            self.catalog_combo.setCurrentIndex(idx)
        self.catalog_combo.currentIndexChanged.connect(self._on_catalog_changed)
        left_layout.addWidget(self.catalog_combo)

        self.catalog_desc = QLabel()
        self.catalog_desc.setObjectName("SecondaryText")
        self.catalog_desc.setWordWrap(True)
        left_layout.addWidget(self.catalog_desc)

        fmt_row = QHBoxLayout()
        fmt_lbl = QLabel("ФОРМАТ:")
        fmt_lbl.setObjectName("MonoMeta")
        self.format_combo = QComboBox()
        for fmt in ("epub", "fb2", "pdf", "mobi", "txt", "auto"):
            self.format_combo.addItem(fmt.upper(), fmt)
        fidx = self.format_combo.findData(self.config.preferred_format)
        if fidx >= 0:
            self.format_combo.setCurrentIndex(fidx)
        self.format_combo.currentIndexChanged.connect(self._on_preferred_format_changed)
        fmt_row.addWidget(fmt_lbl)
        fmt_row.addWidget(self.format_combo, 1)
        left_layout.addLayout(fmt_row)

        self.ai_parse_cb = QCheckBox("ИИ-разбор произвольного текста (GPT)")
        self.ai_parse_cb.setChecked(self.config.use_ai_parse)
        self.ai_parse_cb.toggled.connect(self._on_ai_toggles_changed)
        left_layout.addWidget(self.ai_parse_cb)

        self.ai_rerank_cb = QCheckBox("ИИ-автовыбор лучшего издания")
        self.ai_rerank_cb.setChecked(self.config.use_ai_rerank)
        self.ai_rerank_cb.toggled.connect(self._on_ai_toggles_changed)
        left_layout.addWidget(self.ai_rerank_cb)

        self.cascade_cb = QCheckBox("Каскад открытых библиотек при [MISS]")
        self.cascade_cb.setChecked(self.config.cascade_fallback)
        self.cascade_cb.toggled.connect(self._on_ai_toggles_changed)
        left_layout.addWidget(self.cascade_cb)

        search_row = QHBoxLayout()
        self.search_btn = QPushButton("РАЗОБРАТЬ И НАЙТИ →")
        self.search_btn.setObjectName("PrimaryButton")
        self.search_btn.clicked.connect(self._start_parse_and_search)
        self.resume_search_btn = QPushButton("ДОИСКАТЬ")
        self.resume_search_btn.setVisible(False)
        self.resume_search_btn.setToolTip("Продолжить поиск только для необработанных/ошибочных строк")
        self.resume_search_btn.clicked.connect(self._resume_pending_search)
        self.ai_retry_miss_btn = QPushButton("ИИ-ДОПОИСК")
        self.ai_retry_miss_btn.setVisible(False)
        self.ai_retry_miss_btn.setToolTip("Переформулировать [MISS] через GPT и повторить поиск")
        self.ai_retry_miss_btn.clicked.connect(self._retry_misses_with_ai)
        self.stop_search_btn = QPushButton("СТОП")
        self.stop_search_btn.setVisible(False)
        self.stop_search_btn.clicked.connect(self._cancel_search)
        search_row.addWidget(self.search_btn, 1)
        search_row.addWidget(self.resume_search_btn)
        search_row.addWidget(self.ai_retry_miss_btn)
        search_row.addWidget(self.stop_search_btn)
        left_layout.addLayout(search_row)

        splitter.addWidget(left_panel)

        # --- RIGHT PANEL: CONFIRMATION TABLE & DOWNLOAD ---
        right_panel = QFrame()
        right_panel.setObjectName("Panel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(16, 16, 16, 16)
        right_layout.setSpacing(12)

        r_hdr = QHBoxLayout()
        sec2 = QLabel("// 02 · ПОДТВЕРЖДЕНИЕ")
        sec2.setObjectName("SectionHeader")
        r_hdr.addWidget(sec2)
        r_hdr.addStretch(1)

        self.counts_lbl = QLabel("ВСЕГО: 00 · СКАЧ.: 00 · ОСТ.: 00")
        self.counts_lbl.setObjectName("MonoMeta")
        r_hdr.addWidget(self.counts_lbl)
        r_hdr.addSpacing(8)

        sel_all_btn = QPushButton("ВСЕ")
        sel_all_btn.setObjectName("GhostButton")
        sel_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        r_hdr.addWidget(sel_all_btn)

        sel_none_btn = QPushButton("СНЯТЬ")
        sel_none_btn.setObjectName("GhostButton")
        sel_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        r_hdr.addWidget(sel_none_btn)

        export_btn = QPushButton("ОТЧЁТ .MD")
        export_btn.setObjectName("GhostButton")
        export_btn.setToolTip("Экспортировать Markdown-отчёт (скачано / осталось)")
        export_btn.clicked.connect(self._export_markdown)
        r_hdr.addWidget(export_btn)

        export_miss_btn = QPushButton("MISS .TXT")
        export_miss_btn.setObjectName("GhostButton")
        export_miss_btn.setToolTip("Сохранить список ненайденных книг в .txt")
        export_miss_btn.clicked.connect(self._export_missed)
        r_hdr.addWidget(export_miss_btn)

        reset_btn = QPushButton("СБРОС")
        reset_btn.setObjectName("GhostButton")
        reset_btn.setToolTip("Очистить сохранённую сессию и таблицу")
        reset_btn.clicked.connect(self._reset_session)
        r_hdr.addWidget(reset_btn)
        right_layout.addLayout(r_hdr)

        # Filter bar for large lists (100-500+ books)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self._active_filter = "ALL"
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
        for fkey, flabel in (
            ("ALL", "ВСЕ"),
            ("MULTI", "СПОРНЫЕ"),
            ("MISS", "MISS"),
            ("ERR", "ERR"),
            ("DONE", "СКАЧАНЫ"),
        ):
            fb = QPushButton(flabel)
            fb.setObjectName("FilterTab")
            fb.setCheckable(True)
            if fkey == "ALL":
                fb.setChecked(True)
            fb.clicked.connect(lambda _=False, k=fkey: self._set_table_filter(k))
            self._filter_group.addButton(fb)
            self._filter_buttons[fkey] = fb
            filter_row.addWidget(fb)

        filter_row.addSpacing(8)
        self.table_search_edit = QLineEdit()
        self.table_search_edit.setPlaceholderText("Фильтр по таблице (Ctrl+F)...")
        self.table_search_edit.setClearButtonEnabled(True)
        self.table_search_edit.textChanged.connect(self._apply_table_filter)
        filter_row.addWidget(self.table_search_edit, 1)
        right_layout.addLayout(filter_row)

        # Confirmation Table
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["", "СТАТУС", "ЗАПРОС", "ИЗДАНИЕ (ВЫБОР / СКАЧИВАНИЯ / РАЗМЕР)", "ФОРМАТ", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_inspector)

        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 36)
        self.table.setColumnWidth(1, 96)
        self.table.setColumnWidth(2, 220)
        self.table.setColumnWidth(4, 106)
        self.table.setColumnWidth(5, 42)
        right_layout.addWidget(self.table, 1)

        # Selected Edition Inspector Strip
        inspector = QFrame()
        inspector.setObjectName("SubtlePanel")
        insp_layout = QVBoxLayout(inspector)
        insp_layout.setContentsMargins(12, 10, 12, 10)
        insp_layout.setSpacing(4)
        self.inspector_title = QLabel("ВЫБЕРИТЕ СТРОКУ В ТАБЛИЦЕ ДЛЯ ПРОСМОТРА МЕТАДАННЫХ")
        self.inspector_title.setObjectName("MonoValue")
        self.inspector_meta = QLabel("Автор · Издание · Скачивания · Форматы · Язык")
        self.inspector_meta.setObjectName("MonoMeta")
        self.inspector_meta.setWordWrap(True)
        insp_layout.addWidget(self.inspector_title)
        insp_layout.addWidget(self.inspector_meta)
        right_layout.addWidget(inspector)

        # Section 03: Batch Download Controls
        div2 = QFrame()
        div2.setObjectName("Divider")
        right_layout.addWidget(div2)

        dl_top = QHBoxLayout()
        sec3 = QLabel("// 03 · ПАКЕТНАЯ ЗАГРУЗКА")
        sec3.setObjectName("SectionHeader")
        dl_top.addWidget(sec3)
        dl_top.addStretch(1)

        self.progress_meta = QLabel("ГОТОВ К РАБОТЕ")
        self.progress_meta.setObjectName("MonoMeta")
        dl_top.addWidget(self.progress_meta)
        right_layout.addLayout(dl_top)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        right_layout.addWidget(self.progress_bar)

        dl_controls = QHBoxLayout()
        dl_controls.setSpacing(10)

        self.dir_edit = QLineEdit(self._pretty_path(self.config.download_dir))
        self.dir_edit.setReadOnly(True)
        self.dir_edit.setCursorPosition(0)
        dl_controls.addWidget(self.dir_edit, 1)

        pick_dir_btn = QPushButton("ПАПКА...")
        pick_dir_btn.clicked.connect(self._pick_download_dir)
        dl_controls.addWidget(pick_dir_btn)

        open_dir_btn = QPushButton("ОТКРЫТЬ")
        open_dir_btn.setObjectName("GhostButton")
        open_dir_btn.clicked.connect(self._open_download_dir)
        dl_controls.addWidget(open_dir_btn)

        self.by_author_cb = QCheckBox("Папки по авторам")
        self.by_author_cb.setChecked(self.config.organize_by_author)
        self.by_author_cb.toggled.connect(self._on_organize_toggled)
        dl_controls.addWidget(self.by_author_cb)

        self.log_toggle_btn = QPushButton("$ ЖУРНАЛ")
        self.log_toggle_btn.setObjectName("GhostButton")
        self.log_toggle_btn.clicked.connect(self._toggle_log_panel)
        dl_controls.addWidget(self.log_toggle_btn)

        self.cancel_dl_btn = QPushButton("ОТМЕНА")
        self.cancel_dl_btn.setVisible(False)
        self.cancel_dl_btn.clicked.connect(self._cancel_download)
        dl_controls.addWidget(self.cancel_dl_btn)

        self.download_btn = QPushButton("СКАЧАТЬ ВЫБРАННОЕ →")
        self.download_btn.setObjectName("PrimaryButton")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._start_download)
        dl_controls.addWidget(self.download_btn)

        right_layout.addLayout(dl_controls)

        # Collapsible monospace event log
        self.log_output = QPlainTextEdit()
        self.log_output.setObjectName("LogOutput")
        self.log_output.setReadOnly(True)
        self.log_output.setMaximumHeight(125)
        self.log_output.setVisible(False)
        right_layout.addWidget(self.log_output)

        splitter.addWidget(right_panel)
        splitter.setSizes([380, 900])

        body_layout.addWidget(splitter, 1)
        outer.addWidget(body, 1)

        self._update_catalog_desc()

    # === Theme & Status Helpers ===

    def _apply_theme(self, theme: str) -> None:
        self.config.theme = theme
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(theme))
        self.canvas.set_theme(theme)
        self.theme_btn.setText("LIGHT" if theme == "dark" else "DARK")

    def _toggle_theme(self) -> None:
        next_theme = "light" if self.config.theme == "dark" else "dark"
        self._apply_theme(next_theme)
        self.config.save()

    def _refresh_header_status(self) -> None:
        if self.config.openai_api_key.strip():
            self.ai_badge.setText(f"GPT: {self.config.openai_model}")
        else:
            self.ai_badge.setText("GPT: OFF (LOCAL)")

    def _update_catalog_desc(self) -> None:
        cid = self.catalog_combo.currentData()
        preset = next((c for c in BUILTIN_CATALOGS if c.id == cid), None)
        if preset:
            extra = ""
            if cid == "custom_opds":
                url = self.config.custom_opds_url.strip()
                extra = f"\nURL: {url}" if url else "\nУкажите URL каталога в окне «НАСТРОЙКИ»."
            self.catalog_desc.setText(preset.description + extra)

    def _append_log(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_output.appendPlainText(f"[{ts}] {msg}")

    def _toggle_log_panel(self) -> None:
        vis = not self.log_output.isVisible()
        self.log_output.setVisible(vis)
        self.log_toggle_btn.setText("$ ЖУРНАЛ ▲" if vis else "$ ЖУРНАЛ")

    # === Config Events ===

    def _on_catalog_changed(self) -> None:
        self.config.catalog_id = str(self.catalog_combo.currentData() or "gutendex")
        self.config.save()
        self._update_catalog_desc()

    def _on_preferred_format_changed(self) -> None:
        self.config.preferred_format = str(self.format_combo.currentData() or "epub")
        self.config.save()
        # Update format selectors for existing rows
        for idx, row in enumerate(self.rows):
            if row.candidates:
                self._refresh_row_dropdowns(idx)

    def _on_ai_toggles_changed(self) -> None:
        self.config.use_ai_parse = self.ai_parse_cb.isChecked()
        self.config.use_ai_rerank = self.ai_rerank_cb.isChecked()
        self.config.cascade_fallback = self.cascade_cb.isChecked()
        self.config.save()

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._open_text_file)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_table_filter)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self.table, activated=self._toggle_selected_row_check)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.table, activated=self._research_selected_row)

    def _focus_table_filter(self) -> None:
        self.table_search_edit.setFocus()
        self.table_search_edit.selectAll()

    def _toggle_selected_row_check(self) -> None:
        r = self.table.currentRow()
        if 0 <= r < len(self.rows) and self.rows[r].candidates:
            cb = self._get_row_checkbox(r)
            if cb and cb.isEnabled():
                cb.setChecked(not cb.isChecked())

    def _research_selected_row(self) -> None:
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            self._prompt_research_row(r)

    def _set_table_filter(self, filter_key: str) -> None:
        self._active_filter = filter_key
        self._apply_table_filter()

    def _apply_table_filter(self) -> None:
        needle = self.table_search_edit.text().strip().lower()
        for idx, row in enumerate(self.rows):
            status_ok = True
            if self._active_filter == "MULTI":
                status_ok = row.status == "MULTI"
            elif self._active_filter == "MISS":
                status_ok = row.status == "MISS"
            elif self._active_filter == "ERR":
                status_ok = row.status == "ERR"
            elif self._active_filter == "DONE":
                status_ok = row.status in ("DONE", "EXISTS")

            text_ok = True
            if needle:
                cand = row.selected_candidate
                hay = f"{row.query.display_query} {cand.title if cand else ''} {cand.author_display if cand else ''}".lower()
                text_ok = needle in hay

            self.table.setRowHidden(idx, not (status_ok and text_ok))

    def _on_organize_toggled(self) -> None:
        self.config.organize_by_author = self.by_author_cb.isChecked()
        self.config.save()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_header_status()
            self._update_catalog_desc()
            self._append_log("[OK] Настройки сохранены")

    def _open_text_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть список книг",
            str(Path.home()),
            "Текстовые файлы (*.md *.txt *.csv *.org *.rst);;Все файлы (*)",
        )
        if path:
            try:
                content = Path(path).read_text(encoding="utf-8", errors="replace")
                self.input_edit.setPlainText(content)
                self._append_log(f"[OK] Загружен файл: {Path(path).name}")
            except OSError as exc:
                QMessageBox.warning(self, "Ошибка чтения", str(exc))

    def _clear_input(self) -> None:
        self.input_edit.clear()

    def _pick_download_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Папка для сохранения книг", self.config.download_dir
        )
        if chosen:
            self.config.download_dir = chosen
            self.config.save()
            self.dir_edit.setText(self._pretty_path(chosen))
            self.dir_edit.setCursorPosition(0)

    @staticmethod
    def _pretty_path(raw: str) -> str:
        home = str(Path.home())
        if raw.startswith(home):
            return "~" + raw[len(home):]
        return raw

    def _open_download_dir(self) -> None:
        target = Path(self.config.download_dir).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # === Session Persistence & Recovery ===

    def _schedule_session_save(self) -> None:
        if not self._restoring_session:
            self._save_timer.start()

    def _flush_session(self) -> None:
        if self._restoring_session:
            return
        try:
            save_session(self.input_edit.toPlainText(), self.rows, path=self.session_path)
        except Exception:
            pass

    def _restore_saved_session(self) -> None:
        raw_text, saved_rows = load_session(path=self.session_path)
        if not raw_text and not saved_rows:
            return
        self._restoring_session = True
        try:
            if raw_text:
                self.input_edit.setPlainText(raw_text)
            if saved_rows:
                self.rows = saved_rows
                self.table.setRowCount(len(self.rows))
                for idx, row in enumerate(self.rows):
                    self._init_table_row(idx, row)
                    cb = self._get_row_checkbox(idx)
                    if cb:
                        cb.blockSignals(True)
                        cb.setEnabled(bool(row.candidates))
                        cb.setChecked(row.checked)
                        cb.blockSignals(False)
                    self._refresh_row_dropdowns(idx)
                    # Restore exact saved per-row format choice
                    fmt_combo = self.table.cellWidget(idx, 4)
                    if isinstance(fmt_combo, QComboBox) and row.selected_format:
                        pos = fmt_combo.findData(row.selected_format)
                        if pos >= 0:
                            fmt_combo.blockSignals(True)
                            fmt_combo.setCurrentIndex(pos)
                            fmt_combo.blockSignals(False)
                done_cnt = sum(1 for r in self.rows if r.status == "DONE")
                pending_dl = sum(1 for r in self.rows if r.checked and r.candidates)
                pending_search = sum(1 for r in self.rows if r.status in ("WAIT", "ERR"))
                self.progress_meta.setText(
                    f"СЕССИЯ ВОССТАНОВЛЕНА · СКАЧАНО: {done_cnt:02d} · В ОЧЕРЕДИ: {pending_dl:02d}"
                )
                self._append_log(
                    f"[OK] Восстановлена сессия: всего {len(self.rows)}, скачано {done_cnt}, "
                    f"к загрузке {pending_dl}"
                    + (f", недоискано {pending_search}" if pending_search else "")
                )
                self.table.selectRow(0)
        finally:
            self._restoring_session = False
        self._update_counts()

    def _reset_session(self) -> None:
        if (self._search_worker and self._search_worker.isRunning()) or (
            self._dl_worker and self._dl_worker.isRunning()
        ):
            QMessageBox.information(self, "Операция выполняется", "Сначала остановите поиск или загрузку.")
            return
        if self.rows:
            ans = QMessageBox.question(
                self,
                "Сбросить сессию?",
                "Очистить таблицу результатов и сохранённый прогресс? Уже скачанные файлы на диске останутся.",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.rows.clear()
        self.table.setRowCount(0)
        clear_session(path=self.session_path)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_meta.setText("СЕССИЯ ОЧИЩЕНА")
        self.inspector_title.setText("ВЫБЕРИТЕ СТРОКУ В ТАБЛИЦЕ ДЛЯ ПРОСМОТРА МЕТАДАННЫХ")
        self.inspector_meta.setText("Автор · Издание · Скачивания · Форматы · Язык")
        self._update_counts()

    def closeEvent(self, event) -> None:
        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.cancel()
            self._search_worker.wait(1500)
        if self._dl_worker and self._dl_worker.isRunning():
            self._dl_worker.cancel()
            self._dl_worker.wait(1500)
        for sw in list(self._single_workers):
            if sw.isRunning():
                sw.wait(800)
        self._flush_session()
        super().closeEvent(event)

    # === Parse & Search Pipeline ===

    def _start_parse_and_search(self) -> None:
        if self._dl_active:
            QMessageBox.information(
                self,
                "Идёт загрузка",
                "Дождитесь окончания текущей загрузки или нажмите «ОТМЕНА» перед запуском нового списка.",
            )
            return
        raw_text = self.input_edit.toPlainText().strip()
        if not raw_text:
            QMessageBox.information(self, "Пустой список", "Вставьте список книг или откройте .md / .txt файл.")
            return
        if self.config.catalog_id == "custom_opds" and not self.config.custom_opds_url.strip():
            QMessageBox.information(
                self,
                "Не задан OPDS URL",
                "Для своего OPDS-каталога укажите URL в окне «НАСТРОЙКИ».",
            )
            self._open_settings()
            return

        self.rows.clear()
        self.table.setRowCount(0)
        self._search_active = True
        self._update_counts()
        self.search_btn.setEnabled(False)
        self.resume_search_btn.setVisible(False)
        self.ai_retry_miss_btn.setVisible(False)
        self.stop_search_btn.setVisible(True)
        self.download_btn.setEnabled(False)
        self.progress_bar.setRange(0, 0)  # indeterminate during parse
        self.progress_meta.setText("ЗАПУСК РАЗБОРА...")

        self._launch_search_worker(ParseAndSearchWorker(raw_text, self.config))

    def _resume_pending_search(self) -> None:
        if not self.rows:
            return
        pending = sum(1 for r in self.rows if r.status in ("WAIT", "SEARCH", "ERR"))
        if pending == 0:
            return
        self.search_btn.setEnabled(False)
        self.resume_search_btn.setVisible(False)
        self.ai_retry_miss_btn.setVisible(False)
        self.stop_search_btn.setVisible(True)
        self.progress_bar.setRange(0, pending)
        self.progress_bar.setValue(0)
        self.progress_meta.setText(f"ПРОДОЛЖЕНИЕ ПОИСКА: 00 / {pending:02d}")
        self._launch_search_worker(
            ParseAndSearchWorker(self.input_edit.toPlainText(), self.config, resume_rows=list(self.rows))
        )

    def _retry_misses_with_ai(self) -> None:
        if not self.rows:
            return
        missed = sum(1 for r in self.rows if r.status == "MISS")
        if missed == 0:
            return
        self.search_btn.setEnabled(False)
        self.resume_search_btn.setVisible(False)
        self.ai_retry_miss_btn.setVisible(False)
        self.stop_search_btn.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.progress_meta.setText(f"ИИ-ДОПОИСК ({missed})...")
        self._launch_search_worker(
            ParseAndSearchWorker(
                self.input_edit.toPlainText(),
                self.config,
                resume_rows=list(self.rows),
                retry_misses_with_ai=True,
            )
        )

    def _launch_search_worker(self, worker: ParseAndSearchWorker) -> None:
        self._search_active = True
        self._search_worker = worker
        self._search_worker.log.connect(self._append_log)
        self._search_worker.stage_changed.connect(self._on_stage_changed)
        self._search_worker.queries_ready.connect(self._populate_queries)
        self._search_worker.query_updated.connect(self._on_query_updated)
        self._search_worker.row_updated.connect(self._on_row_search_result)
        self._search_worker.row_existing.connect(self._on_row_existing_path)
        self._search_worker.rerank_applied.connect(self._on_rerank_applied)
        self._search_worker.progress.connect(self._on_search_progress)
        self._search_worker.finished_ok.connect(self._on_search_finished)
        self._search_worker.failed.connect(self._on_search_failed)
        self._search_worker.start()

    def _on_query_updated(self, row_idx: int, new_query: BookQuery) -> None:
        if 0 <= row_idx < len(self.rows):
            self.rows[row_idx].query = new_query
            q_item = self.table.item(row_idx, 2)
            if q_item:
                q_item.setText(new_query.display_query)

    def _on_row_existing_path(self, row_idx: int, path_str: str) -> None:
        if 0 <= row_idx < len(self.rows):
            self.rows[row_idx].saved_path = path_str
            self.rows[row_idx].checked = False
            cb = self._get_row_checkbox(row_idx)
            if cb:
                cb.blockSignals(True)
                cb.setChecked(False)
                cb.blockSignals(False)
            self._update_counts()

    def _cancel_search(self) -> None:
        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.cancel()
            self.progress_meta.setText("ОСТАНОВКА...")

    def _on_stage_changed(self, text: str) -> None:
        self.progress_meta.setText(text)

    def _populate_queries(self, queries: list[BookQuery]) -> None:
        self.rows = [BookRowState(query=q, selected_format=self.config.preferred_format) for q in queries]
        self.table.setRowCount(len(self.rows))
        self.progress_bar.setRange(0, max(len(self.rows), 1))
        self.progress_bar.setValue(0)

        for idx, row in enumerate(self.rows):
            self._init_table_row(idx, row)
        self._update_counts()
        self._flush_session()

    def _init_table_row(self, idx: int, row: BookRowState) -> None:
        # Col 0: Checkbox
        cb_wrap = QWidget()
        cb_layout = QHBoxLayout(cb_wrap)
        cb_layout.setContentsMargins(0, 0, 0, 0)
        cb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cb = QCheckBox()
        cb.setChecked(row.checked)
        cb.setEnabled(False)
        cb.toggled.connect(lambda checked, r=idx: self._on_row_checked(r, checked))
        cb_layout.addWidget(cb)
        self.table.setCellWidget(idx, 0, cb_wrap)

        # Col 1: Status
        st_item = QTableWidgetItem(STATUS_LABELS.get(row.status, row.status))
        st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(idx, 1, st_item)

        # Col 2: Query
        q_item = QTableWidgetItem(row.query.display_query)
        q_item.setToolTip(f"Исходная строка:\n{row.query.raw_line}")
        self.table.setItem(idx, 2, q_item)

        # Col 3: Candidate dropdown
        cand_combo = QComboBox()
        cand_combo.setEnabled(False)
        cand_combo.addItem("Ожидание поиска...")
        cand_combo.view().setMinimumWidth(520)
        cand_combo.currentIndexChanged.connect(lambda cidx, r=idx: self._on_candidate_selected(r, cidx))
        self.table.setCellWidget(idx, 3, cand_combo)

        # Col 4: Format dropdown
        fmt_combo = QComboBox()
        fmt_combo.setEnabled(False)
        fmt_combo.addItem("—")
        fmt_combo.currentIndexChanged.connect(lambda fidx, r=idx: self._on_row_format_selected(r, fidx))
        self.table.setCellWidget(idx, 4, fmt_combo)

        # Col 5: Edit & re-search button
        btn_wrap = QWidget()
        btn_layout = QHBoxLayout(btn_wrap)
        btn_layout.setContentsMargins(2, 2, 2, 2)
        btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        retry_btn = QPushButton("↻")
        retry_btn.setObjectName("TinyButton")
        retry_btn.setToolTip("Изменить запрос и повторить поиск")
        retry_btn.clicked.connect(lambda _=False, r=idx: self._prompt_research_row(r))
        btn_layout.addWidget(retry_btn)
        self.table.setCellWidget(idx, 5, btn_wrap)

    def _get_row_checkbox(self, idx: int) -> Optional[QCheckBox]:
        wrap = self.table.cellWidget(idx, 0)
        return wrap.findChild(QCheckBox) if wrap else None

    def _on_row_checked(self, row_idx: int, checked: bool) -> None:
        if 0 <= row_idx < len(self.rows):
            self.rows[row_idx].checked = checked
            self._update_counts()
            self._schedule_session_save()

    def _on_row_search_result(
        self, row_idx: int, candidates: list[BookCandidate], status: str, message: str
    ) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        row.candidates = candidates
        row.status = status
        row.message = message
        row.selected_candidate_idx = 0

        st_item = self.table.item(row_idx, 1)
        if st_item:
            st_item.setText(STATUS_LABELS.get(status, status))
            st_item.setToolTip(message)

        cb = self._get_row_checkbox(row_idx)
        if candidates:
            should_check = status != "EXISTS"
            row.checked = should_check
            if cb:
                cb.blockSignals(True)
                cb.setEnabled(True)
                cb.setChecked(should_check)
                cb.blockSignals(False)
        else:
            row.checked = False
            if cb:
                cb.blockSignals(True)
                cb.setChecked(False)
                cb.setEnabled(False)
                cb.blockSignals(False)

        self._refresh_row_dropdowns(row_idx)
        self._apply_table_filter()
        self._update_counts()
        if self.table.currentRow() == row_idx:
            self._update_inspector()
        if status != "SEARCH":
            self._schedule_session_save()

    def _refresh_row_dropdowns(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        cand_combo = self.table.cellWidget(row_idx, 3)
        fmt_combo = self.table.cellWidget(row_idx, 4)
        if not isinstance(cand_combo, QComboBox) or not isinstance(fmt_combo, QComboBox):
            return

        cand_combo.blockSignals(True)
        cand_combo.clear()
        if not row.candidates:
            cand_combo.addItem(row.message or "Ничего не найдено")
            cand_combo.setEnabled(False)
        else:
            for c in row.candidates:
                cand_combo.addItem(c.dropdown_label(self.config.preferred_format))
            safe_idx = min(max(row.selected_candidate_idx, 0), len(row.candidates) - 1)
            row.selected_candidate_idx = safe_idx
            cand_combo.setCurrentIndex(safe_idx)
            cand_combo.setEnabled(True)
        cand_combo.blockSignals(False)

        self._populate_format_combo(row_idx)

    def _populate_format_combo(self, row_idx: int) -> None:
        row = self.rows[row_idx]
        fmt_combo = self.table.cellWidget(row_idx, 4)
        if not isinstance(fmt_combo, QComboBox):
            return
        fmt_combo.blockSignals(True)
        fmt_combo.clear()
        cand = row.selected_candidate
        if not cand or not cand.formats:
            fmt_combo.addItem("—")
            fmt_combo.setEnabled(False)
            row.selected_format = "auto"
        else:
            seen: list[str] = []
            for f in cand.formats:
                if f.fmt not in seen:
                    seen.append(f.fmt)
                    fmt_combo.addItem(f.fmt.upper(), f.fmt)
            best = cand.best_link(self.config.preferred_format)
            target_fmt = best.fmt if best else seen[0]
            pos = fmt_combo.findData(target_fmt)
            fmt_combo.setCurrentIndex(pos if pos >= 0 else 0)
            row.selected_format = str(fmt_combo.currentData() or target_fmt)
            fmt_combo.setEnabled(True)
        fmt_combo.blockSignals(False)

    def _on_candidate_selected(self, row_idx: int, cand_idx: int) -> None:
        if 0 <= row_idx < len(self.rows) and cand_idx >= 0:
            self.rows[row_idx].selected_candidate_idx = cand_idx
            self._populate_format_combo(row_idx)
            self._update_inspector()
            self._schedule_session_save()

    def _on_row_format_selected(self, row_idx: int, fmt_idx: int) -> None:
        if 0 <= row_idx < len(self.rows) and fmt_idx >= 0:
            fmt_combo = self.table.cellWidget(row_idx, 4)
            if isinstance(fmt_combo, QComboBox):
                self.rows[row_idx].selected_format = str(fmt_combo.currentData() or "auto")
                self._update_inspector()
                self._schedule_session_save()

    def _on_rerank_applied(self, picks: dict[int, int]) -> None:
        for row_idx, best_idx in picks.items():
            if 0 <= row_idx < len(self.rows):
                row = self.rows[row_idx]
                if 0 <= best_idx < len(row.candidates):
                    row.selected_candidate_idx = best_idx
                    self._refresh_row_dropdowns(row_idx)
        self._update_inspector()
        self._flush_session()

    def _on_search_progress(self, current: int, total: int) -> None:
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(current)
        self.progress_meta.setText(f"ПОИСК: {current:02d} / {total:02d}")

    def _on_search_finished(self, summary: str) -> None:
        self._search_active = False
        self.search_btn.setEnabled(True)
        self.stop_search_btn.setVisible(False)
        self.progress_meta.setText(summary.upper())
        self._flush_session()
        self._update_counts()
        if self.rows and self.table.currentRow() < 0:
            self.table.selectRow(0)

    def _on_search_failed(self, error: str) -> None:
        self._search_active = False
        self.search_btn.setEnabled(True)
        self.stop_search_btn.setVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_meta.setText("ОШИБКА ПОИСКА")
        self._append_log(f"[ERR] {error}")
        self._update_counts()
        QMessageBox.warning(self, "Ошибка", error)

    # === Single Row Re-Search ===

    def _prompt_research_row(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        text, ok = QInputDialog.getText(
            self,
            "Уточнить поисковый запрос",
            "Введите название или «Автор — Название»:",
            text=row.query.display_query,
        )
        if not ok or not text.strip():
            return

        author, title = _split_author_title(text.strip())
        new_q = BookQuery(raw_line=row.query.raw_line, title=title, author=author)
        row.query = new_q
        q_item = self.table.item(row_idx, 2)
        if q_item:
            q_item.setText(new_q.display_query)

        self._on_row_search_result(row_idx, [], "SEARCH", "Повторный поиск...")
        worker = SingleReSearchWorker(row_idx, new_q, self.config)
        worker.done.connect(self._on_row_search_result)
        worker.finished.connect(lambda w=worker: self._cleanup_single_worker(w))
        self._single_workers.append(worker)
        worker.start()

    def _cleanup_single_worker(self, worker: SingleReSearchWorker) -> None:
        if worker in self._single_workers:
            self._single_workers.remove(worker)

    # === Inspector & Selection Helpers ===

    def _update_inspector(self) -> None:
        row_idx = self.table.currentRow()
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        cand = row.selected_candidate
        if not cand:
            self.inspector_title.setText(f"{row.query.display_query}")
            self.inspector_meta.setText(f"Статус: {row.status} · {row.message or 'Нет кандидатов'}")
            return

        self.inspector_title.setText(f"{cand.title} — {cand.author_display}")
        meta_parts = [f"Источник: {cand.source}"]
        if cand.download_count is not None:
            meta_parts.append(f"Скачиваний: {cand.download_count:,}".replace(",", " "))
        elif cand.edition_count is not None:
            meta_parts.append(f"Изданий: {cand.edition_count}")
        if cand.language:
            meta_parts.append(f"Язык: {cand.language.upper()}")
        if cand.published:
            meta_parts.append(f"Год: {cand.published}")
        meta_parts.append("Форматы: " + ", ".join(cand.format_names))
        link = cand.best_link(row.selected_format)
        if link and link.size_label():
            meta_parts.append(f"Размер: {link.size_label()}")
        if row.saved_path:
            meta_parts.append(f"Файл: {row.saved_path}")

        line = "  ·  ".join(meta_parts)
        if cand.summary:
            line += f"\n{cand.summary[:220]}"
        self.inspector_meta.setText(line)

    def _set_all_checked(self, value: bool) -> None:
        has_undownloaded = any(r.candidates and r.status not in ("DONE", "EXISTS") for r in self.rows)
        for idx, row in enumerate(self.rows):
            if not row.candidates or self.table.isRowHidden(idx):
                continue
            target_val = value
            if value and has_undownloaded and row.status in ("DONE", "EXISTS"):
                target_val = False
            row.checked = target_val
            cb = self._get_row_checkbox(idx)
            if cb:
                cb.blockSignals(True)
                cb.setChecked(target_val)
                cb.blockSignals(False)
        self._update_counts()
        self._schedule_session_save()

    def _update_counts(self) -> None:
        total = len(self.rows)
        done = sum(1 for r in self.rows if r.status in ("DONE", "EXISTS"))
        selected = sum(1 for r in self.rows if r.checked and r.candidates)
        err_cnt = sum(1 for r in self.rows if r.status == "ERR")
        miss_cnt = sum(1 for r in self.rows if r.status == "MISS")
        multi_cnt = sum(1 for r in self.rows if r.status == "MULTI")
        pending_search = sum(1 for r in self.rows if r.status in ("WAIT", "ERR"))
        err_part = f" · ОШИБ.: {err_cnt:02d}" if err_cnt else ""
        self.counts_lbl.setText(
            f"ВСЕГО: {total:02d} · СКАЧ.: {done:02d} · К ЗАГР.: {selected:02d}{err_part}"
        )
        # Update filter tab badges
        self._filter_buttons["ALL"].setText(f"ВСЕ ({total})")
        self._filter_buttons["MULTI"].setText(f"СПОРНЫЕ ({multi_cnt})")
        self._filter_buttons["MISS"].setText(f"MISS ({miss_cnt})")
        self._filter_buttons["ERR"].setText(f"ERR ({err_cnt})")
        self._filter_buttons["DONE"].setText(f"СКАЧАНЫ ({done})")

        search_busy = self._search_active
        dl_busy = self._dl_active
        # Allow downloading already-found books in parallel even while a large search is running
        self.download_btn.setEnabled(selected > 0 and not dl_busy)
        if done > 0 and selected > 0:
            self.download_btn.setText(f"ДОКАЧАТЬ ({selected}) →")
        else:
            self.download_btn.setText("СКАЧАТЬ ВЫБРАННОЕ →")
        self.resume_search_btn.setVisible(pending_search > 0 and not search_busy)
        if pending_search > 0:
            self.resume_search_btn.setText(f"ДОИСКАТЬ ({pending_search})")
        can_ai_miss = miss_cnt > 0 and bool(self.config.openai_api_key.strip()) and not search_busy
        self.ai_retry_miss_btn.setVisible(can_ai_miss)
        if can_ai_miss:
            self.ai_retry_miss_btn.setText(f"ИИ-ДОПОИСК ({miss_cnt})")

    # === Batch Download ===

    def _start_download(self) -> None:
        tasks = [(idx, row) for idx, row in enumerate(self.rows) if row.checked and row.candidates]
        if not tasks:
            return

        self._dl_active = True
        self.download_btn.setEnabled(False)
        self.cancel_dl_btn.setVisible(True)
        self.progress_bar.setRange(0, len(tasks))
        self.progress_bar.setValue(0)
        self.progress_meta.setText(f"ЗАГРУЗКА: 00 / {len(tasks):02d}")

        self._dl_worker = BatchDownloadWorker(tasks, self.config)
        self._dl_worker.log.connect(self._append_log)
        self._dl_worker.row_status.connect(self._on_dl_row_status)
        self._dl_worker.progress.connect(self._on_dl_progress)
        self._dl_worker.finished_ok.connect(self._on_dl_finished)
        self._dl_worker.start()

    def _cancel_download(self) -> None:
        if self._dl_worker and self._dl_worker.isRunning():
            self._dl_worker.cancel()
            self.progress_meta.setText("ОТМЕНА ЗАГРУЗКИ...")

    def _on_dl_row_status(self, row_idx: int, status: str, message: str, saved_path: str) -> None:
        if not (0 <= row_idx < len(self.rows)):
            return
        row = self.rows[row_idx]
        row.status = status
        row.message = message
        if saved_path:
            row.saved_path = saved_path
        if status == "DONE":
            row.checked = False
            cb = self._get_row_checkbox(row_idx)
            if cb:
                cb.blockSignals(True)
                cb.setChecked(False)
                cb.blockSignals(False)
        st_item = self.table.item(row_idx, 1)
        if st_item:
            st_item.setText(STATUS_LABELS.get(status, status))
            st_item.setToolTip(message)
        if self.table.currentRow() == row_idx:
            self._update_inspector()
        if status in ("DONE", "ERR"):
            self._flush_session()
            self._update_counts()

    def _on_dl_progress(self, done: int, total: int, total_bytes: int) -> None:
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(done)
        mb = total_bytes / (1024 * 1024)
        self.progress_meta.setText(f"ЗАГРУЗКА: {done:02d} / {total:02d} · {mb:.2f} MB")

    def _on_dl_finished(self, ok_count: int, err_count: int, summary: str) -> None:
        self._dl_active = False
        self.cancel_dl_btn.setVisible(False)
        self.progress_meta.setText(summary.upper())
        self._append_log(f"[OK] {summary}")
        self._flush_session()
        self._apply_table_filter()
        self._update_counts()

    def _export_markdown(self) -> None:
        if not self.rows:
            QMessageBox.information(self, "Отчёт", "Таблица пуста — нечего экспортировать.")
            return
        default_path = str(Path(self.config.download_dir).expanduser() / "report.md")
        dest, _ = QFileDialog.getSaveFileName(
            self, "Сохранить Markdown-отчёт", default_path, "Markdown (*.md)"
        )
        if dest:
            done_n, rem_n = export_markdown_report(self.rows, Path(dest))
            self._append_log(f"[OK] Отчёт сохранён в {dest} (получено: {done_n}, осталось: {rem_n})")

    def _export_missed(self) -> None:
        missed_count = sum(1 for r in self.rows if r.status in ("MISS", "ERR"))
        if missed_count == 0:
            QMessageBox.information(self, "Экспорт", "Нет ненайденных или ошибочных позиций.")
            return
        default_path = str(Path(self.config.download_dir).expanduser() / "not_found.txt")
        dest, _ = QFileDialog.getSaveFileName(
            self, "Сохранить список ненайденных книг", default_path, "Text (*.txt)"
        )
        if dest:
            written = export_unresolved_report(self.rows, Path(dest))
            self._append_log(f"[OK] Экспортировано {written} строк в {dest}")
