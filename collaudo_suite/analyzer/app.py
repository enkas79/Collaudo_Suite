from __future__ import annotations

import json
import os
import re
import textwrap
import time
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import psutil
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QObject, QSettings, QStandardPaths, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..app_info import log_startup
from ..checklist.dialogs import StructuredControlDialog
from ..checklist.procedures import TechnicalProcedureLibrary
from ..checklist.structured_controls import StructuredControl, build_structured_control
from ..control_exchange import ExternalControl
from ..pdf_viewer import show_guide_pdf
from ..styles import ANALYZER_QSS, enable_styled_combo_popup
from .ai_engine.benchmark import run_benchmark_suite
from .ai_engine.cache_manager import AICacheManager
from .ai_engine.config import load_ai_config, save_ai_config
from .ai_engine.model_installer import ensure_configured_ai_models, missing_ai_models
from .exporters import export_report
from .memory_ui import MemoryPanel
from .models import AnalysisParams, AnalysisReport
from .review_ui import ReviewRecordsPanel
from .semantic import MODEL_FILE, SEED, TechnicalDictionary, default_model_dir
from .worker import AnalysisWorker


class ModelInstallWorker(QThread):
    """Scarica e installa automaticamente i modelli AI mancanti fuori dal thread GUI."""

    log_message = Signal(str)
    status_update = Signal(str)
    progress_update = Signal(int)
    install_finished = Signal(object)
    install_failed = Signal(str)

    def __init__(
        self,
        ai_config,
        *,
        include_embedding: bool = True,
        include_llm: bool = True,
        silent: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.ai_config = ai_config
        self.include_embedding = include_embedding
        self.include_llm = include_llm
        self.silent = silent

    def _check_stop(self) -> None:
        if self.isInterruptionRequested():
            raise InterruptedError("Download modelli AI annullato.")

    def run(self) -> None:
        try:
            results = ensure_configured_ai_models(
                self.ai_config,
                include_embedding=self.include_embedding,
                include_llm=self.include_llm,
                log=self.log_message.emit,
                status=self.status_update.emit,
                progress=self.progress_update.emit,
                check_stop=self._check_stop,
            )
            self.install_finished.emit(results)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.install_failed.emit(str(exc))


class BenchmarkWorker(QObject):
    """Esegue il benchmark hardware/modelli AI fuori dal thread GUI."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, ai_config) -> None:
        super().__init__()
        self.ai_config = ai_config

    def run(self) -> None:
        try:
            res = run_benchmark_suite(self.ai_config, use_cache=False)
            self.finished.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class ReportExportWorker(QObject):
    """Esporta il report di Analyzer fuori dal thread della GUI."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, report: AnalysisReport, path: str, selected_filter: str) -> None:
        super().__init__()
        self.report = report
        self.path = path
        self.selected_filter = selected_filter

    def run(self) -> None:
        try:
            saved_paths = export_report(self.report, self.path, self.selected_filter)
            self.finished.emit(saved_paths)
        except Exception as exc:
            self.failed.emit(str(exc))


class AnalyzerWindow(QMainWindow):
    controls_ready = Signal(object)
    SIDEBAR_WIDTH = 385

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Analyzer anomalie")
        self.settings = QSettings("CollaudoTools", "Collaudo Suite - Analyzer")
        self.selected_files: list[str] = []
        self.analysis_report: AnalysisReport | None = None
        self.worker: AnalysisWorker | None = None
        self._export_thread: QThread | None = None
        self._export_worker: ReportExportWorker | None = None
        self._bench_thread: QThread | None = None
        self._bench_worker: BenchmarkWorker | None = None
        self._model_worker: ModelInstallWorker | None = None
        self._model_silent: bool = True
        self._last_dir: str = ""
        self.canvas: FigureCanvasQTAgg | None = None
        log_startup("AnalyzerWindow: load_ai_config()")
        self.ai_config = load_ai_config()
        self._process = psutil.Process(os.getpid())
        self._analysis_start_ts: float | None = None
        log_startup("AnalyzerWindow: building widgets")

        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(self.SIDEBAR_WIDTH)
        side_outer = QVBoxLayout(self.sidebar)
        side_outer.setContentsMargins(0, 0, 0, 0)
        side_outer.setSpacing(0)

        controls_frame = QFrame()
        controls_frame.setObjectName("sidebarControls")
        controls_layout = QVBoxLayout(controls_frame)
        controls_layout.setContentsMargins(14, 12, 14, 8)
        controls_layout.setSpacing(7)

        title_row = QHBoxLayout()
        title = QLabel("CONFIGURAZIONE ANALISI")
        title.setObjectName("sidebarTitle")
        title_row.addWidget(title, 1)
        help_btn = QPushButton("?")
        help_btn.setObjectName("btnMiniHelp")
        help_btn.clicked.connect(self.show_help)
        title_row.addWidget(help_btn)
        controls_layout.addLayout(title_row)

        controls_layout.addWidget(self._section_label("INPUT"))
        self.btn_select = QPushButton("Seleziona file Excel")
        self.btn_select.clicked.connect(self.select_files)
        controls_layout.addWidget(self.btn_select)
        self.lbl_files = QLabel("Nessun file selezionato.")
        self.lbl_files.setWordWrap(True)
        self.lbl_files.setObjectName("fileLabel")
        controls_layout.addWidget(self.lbl_files)

        controls_layout.addWidget(self._separator())
        controls_layout.addWidget(self._section_label("RICERCA"))
        controls_layout.addWidget(QLabel("Profilo di ricerca"))
        self.combo_profile = QComboBox()
        for label, key in (("Ampio", "ampio"), ("Bilanciato", "bilanciato"),
                           ("Restrittivo", "restrittivo"), ("Personalizzato", "custom")):
            self.combo_profile.addItem(label, key)
        self.combo_profile.setCurrentIndex(3)
        enable_styled_combo_popup(self.combo_profile)
        self.combo_profile.setToolTip("Applica parametri predefiniti, sempre modificabili.")
        controls_layout.addWidget(self.combo_profile)
        self.txt_key = self._line_edit(placeholder="Parola chiave opzionale")
        controls_layout.addWidget(self.txt_key)

        search_grid = QGridLayout()
        search_grid.addWidget(QLabel("Soglia key"), 0, 0)
        search_grid.addWidget(QLabel("Soglia gruppi"), 0, 1)
        search_grid.addWidget(QLabel("Min. occ."), 0, 2)
        self.spin_keyword_threshold = self._spinbox(1, 100, 70)
        self.spin_thresh = self._spinbox(0, 100, 70)
        self.spin_occ = self._spinbox(1, 10000, 3)
        search_grid.addWidget(self.spin_keyword_threshold, 1, 0)
        search_grid.addWidget(self.spin_thresh, 1, 1)
        search_grid.addWidget(self.spin_occ, 1, 2)
        controls_layout.addLayout(search_grid)

        controls_layout.addWidget(self._separator())
        self.source_dialog = QDialog(self)
        self.source_dialog.setWindowTitle("Origine dati e foglio Excel")
        self.source_dialog.setMinimumWidth(480)
        source_layout = QVBoxLayout(self.source_dialog)
        source_layout.addWidget(self._section_label("ORIGINE DATI"))
        coord_grid = QGridLayout()
        coord_grid.addWidget(QLabel("Riga start"), 0, 0)
        coord_grid.addWidget(QLabel("Col. analisi"), 0, 1)
        coord_grid.addWidget(QLabel("Col. data"), 0, 2)
        coord_grid.addWidget(QLabel("Col. responsabile"), 0, 3)
        self.txt_start = self._line_edit("14")
        self.txt_col = self._line_edit("B")
        self.txt_date = self._line_edit("E")
        self.txt_owner = self._line_edit("J")
        coord_grid.addWidget(self.txt_start, 1, 0)
        coord_grid.addWidget(self.txt_col, 1, 1)
        coord_grid.addWidget(self.txt_date, 1, 2)
        coord_grid.addWidget(self.txt_owner, 1, 3)
        source_layout.addLayout(coord_grid)

        period_grid = QGridLayout()
        period_grid.addWidget(QLabel("Anomalie negli ultimi"), 0, 0)
        self.combo_period = QComboBox()
        self.combo_period.addItem("1 mese", 1)
        self.combo_period.addItem("3 mesi", 3)
        self.combo_period.addItem("6 mesi", 6)
        self.combo_period.addItem("1 anno", 12)
        self.combo_period.addItem("Nessun limite", 0)
        self.combo_period.setCurrentIndex(3)
        enable_styled_combo_popup(self.combo_period)
        period_grid.addWidget(self.combo_period, 1, 0)
        controls_layout.addLayout(period_grid)

        sheet_grid = QGridLayout()
        sheet_grid.addWidget(QLabel("Foglio Excel"), 0, 0)
        self.txt_sheet = self._line_edit("Punti Aperti")
        sheet_grid.addWidget(self.txt_sheet, 1, 0)
        self.chk_all_sheets = QCheckBox("Tutti i fogli")
        self.chk_all_sheets.stateChanged.connect(self._toggle_sheet_field)
        sheet_grid.addWidget(self.chk_all_sheets, 1, 1)
        source_layout.addWidget(self._section_label("FOGLIO EXCEL"))
        source_layout.addLayout(sheet_grid)
        source_buttons = QHBoxLayout()
        save_source = QPushButton("Salva impostazioni")
        save_source.clicked.connect(self._accept_source_settings)
        cancel_source = QPushButton("Annulla")
        cancel_source.clicked.connect(self.source_dialog.reject)
        source_buttons.addStretch(1)
        source_buttons.addWidget(save_source)
        source_buttons.addWidget(cancel_source)
        source_layout.addLayout(source_buttons)
        self.lbl_source = QLabel("")
        self.lbl_source.setWordWrap(True)
        self.lbl_source.setToolTip("Modifica da Strumenti > Origine dati e foglio Excel")
        controls_layout.addWidget(self.lbl_source)

        self.chk_stem = QCheckBox("Stemming italiano")
        self.chk_stem.setChecked(True)
        controls_layout.addWidget(self.chk_stem)

        controls_layout.addWidget(self._separator())
        controls_layout.addWidget(self._section_label("ANALISI AVANZATA"))
        self.combo_algo = QComboBox()
        self.combo_algo.addItem("Semantico ONNX - consigliato", "semantico")
        self.combo_algo.addItem("AI Ibrido (OpenVINO + LLM)", "ibrido")
        self.combo_algo.addItem("Classico (senza ONNX)", "combinato")
        enable_styled_combo_popup(self.combo_algo)
        controls_layout.addWidget(self.combo_algo)

        self.txt_model = self._line_edit("")
        self.txt_model.setPlaceholderText(default_model_dir())
        self.txt_model.setToolTip("Vuoto: rileva automaticamente models/MiniLM oppure la cartella modello locale utente.")
        self.btn_model = QPushButton("Scegli cartella modello")
        self.btn_model.clicked.connect(self._choose_model)
        self.btn_auto_model = QPushButton("Rileva cartella modello")
        self.btn_auto_model.clicked.connect(self._reset_model)
        self.lbl_model = QLabel("")
        self.lbl_model.setWordWrap(True)
        self.txt_model.editingFinished.connect(self._refresh_model)
        self.txt_dictionary = self._line_edit("")
        self.txt_dictionary.setPlaceholderText("Dizionario_tecnico.csv (incluso)")
        self.txt_dictionary.setToolTip(str(SEED))
        self.btn_dictionary = QPushButton("Scegli dizionario CSV")
        self.btn_dictionary.clicked.connect(self._choose_dictionary)
        self.btn_default_dictionary = QPushButton("Usa dizionario incluso")
        self.btn_default_dictionary.clicked.connect(self._reset_dictionary)
        self.lbl_dictionary = QLabel("")
        self.lbl_dictionary.setWordWrap(True)
        self.chk_memory = QCheckBox("Usa memoria associazioni validate")
        self.chk_memory.setChecked(True)
        self.chk_memory.setToolTip("Solo raggruppamento semantico/ibrido; non ricerca keyword.")
        self._onnx_only_widgets = (self.txt_model, self.btn_model, self.btn_auto_model, self.lbl_model)
        self._semantic_widgets = (
            self.txt_model,
            self.btn_model,
            self.btn_auto_model,
            self.lbl_model,
            self.txt_dictionary,
            self.btn_dictionary,
            self.btn_default_dictionary,
            self.lbl_dictionary,
            self.chk_memory,
        )
        for widget in self._semantic_widgets:
            controls_layout.addWidget(widget)
        self.txt_dictionary.editingFinished.connect(self._refresh_dictionary)

        # Sezione dedicata: Configurazione motore AI ibrida OpenVINO
        self.ai_config_widget = QWidget()
        ai_layout = QVBoxLayout(self.ai_config_widget)
        ai_layout.setContentsMargins(0, 4, 0, 0)
        ai_layout.setSpacing(6)
        ai_layout.addWidget(self._section_label("CONFIGURAZIONE MOTORE AI"))

        ai_layout.addWidget(QLabel("Modalita operativa"))
        self.combo_ai_mode = QComboBox()
        self.combo_ai_mode.addItem("VELOCE (solo embedding)", "VELOCE")
        self.combo_ai_mode.addItem("IBRIDA (predefinita)", "IBRIDA")
        self.combo_ai_mode.addItem("APPROFONDITA (LLM esteso)", "APPROFONDITA")
        enable_styled_combo_popup(self.combo_ai_mode)
        ai_layout.addWidget(self.combo_ai_mode)

        ai_layout.addWidget(QLabel("Modello embedding"))
        self.combo_embedding_model = QComboBox()
        for emb_id, spec in self.ai_config.embedding_models.items():
            self.combo_embedding_model.addItem(f"{spec.display_name} [{spec.license}]", emb_id)
        enable_styled_combo_popup(self.combo_embedding_model)
        self.combo_embedding_model.activated.connect(self._on_embedding_model_picked)
        self.combo_embedding_model.currentIndexChanged.connect(self._refresh_ai_status)
        ai_layout.addWidget(self.combo_embedding_model)

        self.chk_llm_enabled = QCheckBox("Attiva LLM locale (OpenVINO GenAI)")
        self.chk_llm_enabled.setChecked(True)
        self.chk_llm_enabled.toggled.connect(self._refresh_ai_status)
        ai_layout.addWidget(self.chk_llm_enabled)

        ai_layout.addWidget(QLabel("Modello LLM"))
        self.combo_llm_model = QComboBox()
        for llm_id, spec in self.ai_config.llm_models.items():
            self.combo_llm_model.addItem(f"{spec.display_name} [{spec.license}]", llm_id)
        enable_styled_combo_popup(self.combo_llm_model)
        self.combo_llm_model.currentIndexChanged.connect(self._refresh_ai_status)
        ai_layout.addWidget(self.combo_llm_model)

        ai_grid = QGridLayout()
        ai_grid.addWidget(QLabel("Dispositivo"), 0, 0)
        ai_grid.addWidget(QLabel("Thread"), 0, 1)
        ai_grid.addWidget(QLabel("Soglia AI"), 0, 2)
        self.combo_ai_device = QComboBox()
        for dev in ("AUTO", "CPU", "GPU", "NPU"):
            self.combo_ai_device.addItem(dev, dev)
        enable_styled_combo_popup(self.combo_ai_device)
        self.spin_ai_threads = self._spinbox(1, 16, 4)
        self.spin_ai_class_thresh = self._spinbox(0, 100, 70)
        ai_grid.addWidget(self.combo_ai_device, 1, 0)
        ai_grid.addWidget(self.spin_ai_threads, 1, 1)
        ai_grid.addWidget(self.spin_ai_class_thresh, 1, 2)
        ai_layout.addLayout(ai_grid)

        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setWordWrap(True)
        ai_layout.addWidget(self.lbl_ai_status)

        self.lbl_cache_status = QLabel("")
        self.lbl_cache_status.setWordWrap(True)
        ai_layout.addWidget(self.lbl_cache_status)

        self.btn_download_ai = QPushButton("Scarica / Verifica modelli AI")
        self.btn_download_ai.clicked.connect(lambda: self.ensure_models_background(silent=False))
        ai_layout.addWidget(self.btn_download_ai)

        self.btn_clear_cache = QPushButton("Svuota cache AI...")
        self.btn_clear_cache.clicked.connect(self.clear_ai_cache_dialog)
        ai_layout.addWidget(self.btn_clear_cache)

        self.btn_benchmark_ai = QPushButton("Benchmark AI (CPU / GPU / NPU)")
        self.btn_benchmark_ai.clicked.connect(self.run_ai_benchmark)
        ai_layout.addWidget(self.btn_benchmark_ai)
        controls_layout.addWidget(self.ai_config_widget)

        self.advanced_widget = QWidget()
        advanced = QGridLayout(self.advanced_widget)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.addWidget(QLabel("Limite n2"), 0, 0)
        advanced.addWidget(QLabel("Max bucket"), 0, 1)
        self.spin_exhaustive = self._spinbox(100, 20000, 1800, 100)
        self.spin_bucket = self._spinbox(50, 10000, 900, 50)
        advanced.addWidget(self.spin_exhaustive, 1, 0)
        advanced.addWidget(self.spin_bucket, 1, 1)
        controls_layout.addWidget(self.advanced_widget)

        scroll = QScrollArea()
        scroll.setObjectName("sidebarScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(controls_frame)
        side_outer.addWidget(scroll, 1)

        actions = QFrame()
        action_layout = QGridLayout(actions)
        action_layout.setContentsMargins(14, 8, 14, 12)
        self.btn_analyze = QPushButton("Avvia analisi")
        self.btn_analyze.setObjectName("btnStart")
        self.btn_analyze.clicked.connect(self.start_analysis)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setObjectName("btnStop")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_analysis)
        self.btn_export = QPushButton("Esporta report")
        self.btn_export.setObjectName("btnExport")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.export_analysis_report)
        self.btn_exit = QPushButton("Esci")
        self.btn_exit.setObjectName("btnExit")
        self.btn_exit.clicked.connect(lambda: self.window().close())
        action_layout.addWidget(self.btn_analyze, 0, 0)
        action_layout.addWidget(self.btn_stop, 0, 1)
        action_layout.addWidget(self.btn_export, 1, 0)
        action_layout.addWidget(self.btn_exit, 1, 1)
        side_outer.addWidget(actions)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(12, 12, 12, 10)
        header = QLabel("Analisi anomalie e preparazione controlli")
        header.setObjectName("contentTitle")
        content_layout.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.txt_out = QTextEdit()
        self.txt_out.setReadOnly(True)
        self.txt_out.setPlaceholderText("Avvia un'analisi per visualizzare il log.")
        self.tabs.addTab(self.txt_out, "Report testuale")

        chart_tab = QWidget()
        self.layout_chart = QVBoxLayout(chart_tab)
        self.tabs.addTab(chart_tab, "Grafico")
        self.tabs.setTabEnabled(1, False)

        controls_tab = QWidget()
        controls_tab_layout = QVBoxLayout(controls_tab)
        intro = QLabel("Verifica e modifica il testo operativo prima di inviarlo alla Checklist.")
        intro.setWordWrap(True)
        controls_tab_layout.addWidget(intro)
        self.controls_table = QTableWidget(0, 8)
        self.controls_table.setHorizontalHeaderLabels(
            ["Usa", "Anomalia originale", "Controllo da eseguire", "Occ.", "Data", "Macchina", "Categoria", "Ticket"]
        )
        self.controls_table.verticalHeader().setVisible(False)
        self.controls_table.setWordWrap(True)
        self.controls_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header_view = self.controls_table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col in (3, 4, 5, 6, 7):
            header_view.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.controls_table.cellDoubleClicked.connect(lambda _r, _c: self._inspect_selected_control())
        self._structured_controls_by_row: list[StructuredControl] = []
        controls_tab_layout.addWidget(self.controls_table, 1)

        buttons = QHBoxLayout()
        select_all = QPushButton("Seleziona tutti")
        select_all.clicked.connect(lambda: self._set_all_controls_checked(True))
        deselect_all = QPushButton("Deseleziona tutti")
        deselect_all.clicked.connect(lambda: self._set_all_controls_checked(False))
        self.btn_inspect_control = QPushButton("Dettaglio 5W+1H / Valida...")
        self.btn_inspect_control.clicked.connect(self._inspect_selected_control)
        self.btn_send_controls = QPushButton("Invia alla Checklist")
        self.btn_send_controls.setEnabled(False)
        self.btn_send_controls.clicked.connect(self.send_controls_to_checklist)
        buttons.addWidget(select_all)
        buttons.addWidget(deselect_all)
        buttons.addWidget(self.btn_inspect_control)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_send_controls)
        controls_tab_layout.addLayout(buttons)
        self.tabs.addTab(controls_tab, "Controlli per Checklist")
        log_startup("AnalyzerWindow: MemoryPanel")
        self.memory_panel = MemoryPanel(self)
        self.tabs.addTab(self.memory_panel, "Memoria associazioni")
        log_startup("AnalyzerWindow: ReviewRecordsPanel")
        self.review_records_panel = ReviewRecordsPanel(self)
        self.review_records_panel.memory_updated.connect(self.memory_panel.refresh)
        self.tabs.addTab(self.review_records_panel, "Revisione gruppi e record")
        content_layout.addWidget(self.tabs, 1)

        status = QFrame()
        status_layout = QHBoxLayout(status)
        status_layout.setContentsMargins(8, 5, 8, 5)
        self.lbl_status = QLabel("Pronto.")
        self.lbl_elapsed = QLabel("0.0 s")
        self.lbl_ram = QLabel("")
        self.pbar = QProgressBar()
        self.pbar.setTextVisible(True)
        self.pbar.setFixedHeight(14)
        status_layout.addWidget(self.lbl_status, 1)
        status_layout.addWidget(self.lbl_elapsed)
        status_layout.addWidget(self.lbl_ram)
        status_layout.addWidget(self.pbar)
        content_layout.addWidget(status)

        root.addWidget(self.sidebar)
        root.addWidget(content, 1)
        log_startup("AnalyzerWindow: apply_stylesheet")
        self.apply_stylesheet()
        log_startup("AnalyzerWindow: _load_settings")
        self._load_settings()
        log_startup("AnalyzerWindow: _toggle_semantic_fields")
        self._toggle_semantic_fields()
        log_startup("AnalyzerWindow: _refresh_model")
        self._refresh_model()
        log_startup("AnalyzerWindow: _refresh_dictionary")
        self._refresh_dictionary()
        log_startup("AnalyzerWindow: _refresh_ai_status")
        self._refresh_ai_status()
        log_startup("AnalyzerWindow: _refresh_source_summary")
        self._refresh_source_summary()
        log_startup("AnalyzerWindow: _sync_search_profile")
        self._sync_search_profile()
        log_startup("AnalyzerWindow: _update_telemetry")
        self._update_telemetry()
        log_startup("AnalyzerWindow: done")
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setInterval(1500)
        self._telemetry_timer.timeout.connect(self._update_telemetry)
        self._telemetry_timer.start()
        self.combo_profile.activated.connect(self._apply_search_profile)
        for spin in self._profile_spins():
            spin.valueChanged.connect(self._sync_search_profile)
        self.combo_algo.currentIndexChanged.connect(self._engine_changed)
        self.chk_stem.toggled.connect(self._sync_search_profile)

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionTitle")
        return label

    @staticmethod
    def _separator() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setObjectName("separator")
        return line

    @staticmethod
    def _line_edit(text: str = "", placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(text)
        edit.setPlaceholderText(placeholder)
        edit.setMinimumHeight(29)
        return edit

    @staticmethod
    def _spinbox(minimum: int, maximum: int, value: int, step: int = 1) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setSingleStep(step)
        spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return spin

    def _refresh_source_summary(self):
        sheet = "Tutti i fogli" if self.chk_all_sheets.isChecked() else self.txt_sheet.text()
        self.lbl_source.setText(
            f"{sheet} | riga {self.txt_start.text()} | testo {self.txt_col.text()} | "
            f"data {self.txt_date.text() or '-'} | resp. {self.txt_owner.text() or '-'}"
        )

    def _accept_source_settings(self):
        from .excel_utils import cell_to_indices, col_to_index
        try:
            row, _ = cell_to_indices(self.txt_start.text())
            if row >= 1048576 or col_to_index(self.txt_col.text()) >= 16384:
                raise ValueError("Riga o colonna oltre i limiti di Excel.")
            if self.txt_date.text().strip() and col_to_index(self.txt_date.text()) >= 16384:
                raise ValueError("Colonna data oltre i limiti di Excel.")
            if self.txt_owner.text().strip() and col_to_index(self.txt_owner.text()) >= 16384:
                raise ValueError("Colonna responsabile oltre i limiti di Excel.")
            if not self.chk_all_sheets.isChecked() and not self.txt_sheet.text().strip():
                raise ValueError("Indicare il nome del foglio oppure selezionare Tutti i fogli.")
        except ValueError as exc:
            QMessageBox.warning(self.source_dialog, "Origine dati non valida", str(exc))
            return
        self.source_dialog.accept()

    def show_source_settings(self):
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Analisi in corso", "Terminare l'analisi prima di modificare la sorgente.")
            return
        fields = (self.txt_start, self.txt_col, self.txt_date, self.txt_owner, self.txt_sheet)
        snapshot = [field.text() for field in fields]
        all_sheets = self.chk_all_sheets.isChecked()
        if self.source_dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_source_settings()
            self.settings.sync()
        else:
            for field, value in zip(fields, snapshot, strict=True):
                field.setText(value)
            self.chk_all_sheets.setChecked(all_sheets)
        self._refresh_source_summary()

    def show_classification_settings(self):
        from .classification import SEED_RULES, ClassificationRules
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Analisi in corso", "Terminare l'analisi prima di modificare le regole.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Regole di classificazione")
        dialog.setMinimumWidth(520)
        layout = QVBoxLayout(dialog)
        label = QLabel("Regole JSON per le categorie tecniche proposte. Vuoto = regole incluse. Non sostituiscono la valutazione tecnica.")
        label.setWordWrap(True)
        layout.addWidget(label)
        path = self._line_edit(self.classification_path, str(SEED_RULES))
        layout.addWidget(path)
        choose = QPushButton("Scegli file JSON")
        choose.clicked.connect(lambda: self._choose_classification_file(path, dialog))
        layout.addWidget(choose)
        reset = QPushButton("Usa regole incluse")
        reset.clicked.connect(path.clear)
        layout.addWidget(reset)
        save = QPushButton("Salva impostazioni")
        cancel = QPushButton("Annulla")
        def accept():
            try:
                ClassificationRules(path.text().strip())
            except Exception as exc:
                QMessageBox.warning(dialog, "Regole non valide", str(exc))
                return
            self.classification_path = path.text().strip()
            self._save_settings()
            self.settings.sync()
            dialog.accept()
        save.clicked.connect(accept)
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(save)
        layout.addWidget(cancel)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    @staticmethod
    def _choose_classification_file(field, parent):
        path, _ = QFileDialog.getOpenFileName(parent, "Regole di classificazione", field.text(), "JSON (*.json)")
        if path:
            field.setText(path)

    def _toggle_sheet_field(self) -> None:
        self.txt_sheet.setEnabled(not self.chk_all_sheets.isChecked())

    # Le soglie dei due motori non sono direttamente confrontabili.
    _CLASSIC_PROFILES: ClassVar[dict[str, tuple[int, ...]]] = {
        "ampio": (50, 45, 2, 5000, 2000),
        "bilanciato": (65, 55, 2, 5000, 1500),
        "restrittivo": (85, 80, 3, 1800, 900),
    }
    _SEMANTIC_PROFILES: ClassVar[dict[str, tuple[int, ...]]] = {
        "ampio": (60, 65, 2),
        "bilanciato": (70, 75, 2),
        "restrittivo": (80, 85, 3),
    }

    def _semantic_selected(self) -> bool:
        return self.combo_algo.currentData() == "semantico"

    def _hybrid_selected(self) -> bool:
        return self.combo_algo.currentData() == "ibrido"

    def _vector_engine_selected(self) -> bool:
        return self.combo_algo.currentData() in {"semantico", "ibrido"}

    def _profile_spins(self) -> tuple[QSpinBox, ...]:
        return (self.spin_keyword_threshold, self.spin_thresh, self.spin_occ,
                self.spin_exhaustive, self.spin_bucket)

    def _profiles(self):
        return self._SEMANTIC_PROFILES if self._vector_engine_selected() else self._CLASSIC_PROFILES

    def _apply_search_profile(self, index: int) -> None:
        values = self._profiles().get(self.combo_profile.itemData(index))
        if values is None:
            return
        for spin, value in zip(self._profile_spins(), values, strict=False):
            spin.setValue(value)
        self.chk_stem.setChecked(not self._vector_engine_selected())
        self._sync_search_profile()

    def _sync_search_profile(self, *_args: object) -> None:
        values = tuple(spin.value() for spin in self._profile_spins())
        if self._vector_engine_selected():
            values = values[:3]
        key = next((name for name, preset in self._profiles().items() if preset == values), "custom")
        if not self._vector_engine_selected() and not self.chk_stem.isChecked():
            key = "custom"
        self.combo_profile.setCurrentIndex(self.combo_profile.findData(key))

    def _engine_changed(self, *_args):
        self._toggle_semantic_fields()
        if self._vector_engine_selected():
            self._restore_semantic_profile()
        else:
            self._store_semantic_profile()
            self._apply_search_profile(self.combo_profile.findData("bilanciato"))
        self._sync_search_profile()
        self._refresh_ai_status()

    def _toggle_semantic_fields(self, *_args) -> None:
        vector_on = self._vector_engine_selected()
        onnx_on = self._semantic_selected()
        hybrid_on = self._hybrid_selected()
        for widget in self._semantic_widgets:
            widget.setVisible(vector_on)
        for widget in self._onnx_only_widgets:
            widget.setVisible(onnx_on)
        self.ai_config_widget.setVisible(hybrid_on)
        self.chk_stem.setVisible(not vector_on)
        self.advanced_widget.setVisible(not vector_on)
        if vector_on:
            self.chk_stem.setChecked(False)

    def _on_embedding_model_picked(self, *_args) -> None:
        emb_id = str(self.combo_embedding_model.currentData() or "")
        if emb_id in self.ai_config.embedding_models:
            calibrated = self.ai_config.embedding_models[emb_id].calibrated_threshold
            self.spin_thresh.setValue(calibrated)
        self._refresh_ai_status()

    def _refresh_ai_status(self, *_args) -> None:
        emb_id = str(self.combo_embedding_model.currentData() or self.ai_config.embedding_model)
        llm_id = str(self.combo_llm_model.currentData() or self.ai_config.llm_model)
        llm_on = self.chk_llm_enabled.isChecked()
        self.combo_llm_model.setEnabled(llm_on)
        try:
            emb_spec = self.ai_config.get_embedding_spec(emb_id)
            custom_emb = self.txt_model.text().strip() if emb_spec.backend == "onnx" else ""
            emb_dir = self.ai_config.resolve_embedding_dir(emb_id, custom_emb)
            emb_ok = self.ai_config.is_embedding_dir_ready(emb_id, emb_dir)
            emb_txt = f"Emb OK ({emb_spec.calibrated_threshold}%)" if emb_ok else f"Emb assente ({emb_dir.name})"

            if not llm_on:
                llm_txt = "LLM disattivato"
            else:
                llm_dir = self.ai_config.resolve_llm_dir(llm_id)
                llm_ok = self.ai_config.is_llm_dir_ready(llm_id, llm_dir)
                llm_txt = "LLM pronto" if llm_ok else f"LLM non scaricato ({llm_dir.name})"
            self.lbl_ai_status.setText(f"{emb_txt} | {llm_txt}")
        except Exception as exc:
            self.lbl_ai_status.setText(f"Stato AI: {exc}")
        self._refresh_cache_status()

    def _refresh_cache_status(self) -> None:
        try:
            cfg = self._current_ai_config()
            cache = AICacheManager(max_mb=cfg.cache_max_mb)
            st = cache.stats()
            self.lbl_cache_status.setText(
                f"Cache AI: {st['cached_embeddings']} emb | {st['cached_llm']} LLM | "
                f"{st['db_size_mb']:.2f}/{st['max_mb']:.0f} MB"
            )
        except Exception as exc:
            self.lbl_cache_status.setText(f"Cache AI: non disponibile ({exc})")

    def clear_ai_cache_dialog(self) -> None:
        """Dialogo selettivo per svuotare la cache AI senza toccare la memoria associazioni."""
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Analisi in corso", "Attendere il termine dell'analisi corrente.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Gestione cache AI")
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)

        info = QLabel(
            "Seleziona l'ambito di pulizia della cache locale (ai_cache.sqlite3).\n"
            "La memoria delle associazioni validate (associations.sqlite3) non viene mai modificata."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        combo_scope = QComboBox()
        combo_scope.addItem("Tutta la cache AI (embedding + LLM)", ("all", None))
        combo_scope.addItem("Solo cache embedding", ("embeddings", None))
        combo_scope.addItem("Solo cache risposte LLM", ("llm", None))
        combo_scope.addItem("Voci più vecchie di 30 giorni", ("all", 30))
        enable_styled_combo_popup(combo_scope)
        layout.addWidget(combo_scope)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_exec = QPushButton("Svuota")
        btn_cancel = QPushButton("Annulla")
        btn_exec.clicked.connect(dialog.accept)
        btn_cancel.clicked.connect(dialog.reject)
        buttons.addWidget(btn_exec)
        buttons.addWidget(btn_cancel)
        layout.addLayout(buttons)

        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            scope, older_days = combo_scope.currentData()
        finally:
            dialog.deleteLater()

        cfg = self._current_ai_config()
        cache = AICacheManager(max_mb=cfg.cache_max_mb)
        deleted = cache.clear(scope=str(scope), older_than_days=older_days)
        self._refresh_cache_status()
        QMessageBox.information(
            self,
            "Cache AI aggiornata",
            f"Voci rimosse dalla cache AI: {deleted}.\n"
            "La memoria delle associazioni validate è rimasta intatta.",
        )

    def ensure_models_background(self, *, silent: bool = True) -> None:
        """Controlla se LLM/embedding configurati sono assenti e li scarica/installa in background."""
        cfg = self._current_ai_config()
        if silent and not cfg.auto_download_models:
            return
        if self._model_worker is not None and self._model_worker.isRunning():
            if not silent:
                QMessageBox.information(self, "Download in corso", "Il download dei modelli AI è già in corso.")
            return

        include_llm = cfg.llm_enabled
        include_embedding = (not silent) or cfg.embedding_model != "minilm_onnx" or not cfg.is_embedding_dir_ready("minilm_onnx")
        missing = missing_ai_models(
            cfg,
            include_embedding=include_embedding,
            include_llm=include_llm,
        )
        if not missing:
            self._refresh_ai_status()
            if not silent:
                QMessageBox.information(
                    self,
                    "Modelli AI pronti",
                    "Tutti i modelli AI configurati risultano già installati e pronti.",
                )
            return

        self._model_silent = silent
        self.btn_download_ai.setEnabled(False)
        missing_names = ", ".join(mid for _k, mid, _d in missing)
        self.lbl_ai_status.setText(f"Download automatico modelli AI ({missing_names})...")
        if self.worker is None or not self.worker.isRunning():
            self.lbl_status.setText(f"Download modelli AI ({missing_names})...")
            self.pbar.setValue(0)
        if not silent:
            self._append_log(f"Avvio download e installazione modelli AI mancanti: {missing_names}\n")

        worker = ModelInstallWorker(
            cfg,
            include_embedding=include_embedding,
            include_llm=include_llm,
            silent=silent,
        )
        worker.status_update.connect(self._on_model_install_status)
        worker.progress_update.connect(self._on_model_install_progress)
        worker.log_message.connect(self._on_model_install_log)
        worker.install_finished.connect(self._on_model_install_finished)
        worker.install_failed.connect(self._on_model_install_failed)
        worker.finished.connect(self._on_model_install_thread_finished)
        self._model_worker = worker
        worker.start()

    def _on_model_install_status(self, message: str) -> None:
        self.lbl_ai_status.setText(message)
        if self.worker is None or not self.worker.isRunning():
            self.lbl_status.setText(message)

    def _on_model_install_progress(self, value: int) -> None:
        if self.worker is None or not self.worker.isRunning():
            self.pbar.setValue(value)

    def _on_model_install_log(self, message: str) -> None:
        if not self._model_silent:
            self._append_log(message)

    def _on_model_install_finished(self, results: object) -> None:
        self._refresh_ai_status()
        self._refresh_model()
        if self.worker is None or not self.worker.isRunning():
            self.lbl_status.setText("Modelli AI pronti.")
            self.pbar.setValue(100)
        if not self._model_silent and isinstance(results, list):
            details = "\n".join(
                f"- {r.display_name}: {r.target_dir}"
                for r in results
            )
            QMessageBox.information(
                self,
                "Modelli AI installati",
                f"Download e installazione completati:\n{details}",
            )

    def _on_model_install_failed(self, message: str) -> None:
        self._refresh_ai_status()
        if self.worker is None or not self.worker.isRunning():
            self.lbl_status.setText("Download modelli AI non riuscito.")
        if not self._model_silent:
            QMessageBox.warning(
                self,
                "Download modelli AI",
                f"Impossibile completare il download dei modelli AI.\n\nDettaglio: {message}",
            )

    def _on_model_install_thread_finished(self) -> None:
        self.btn_download_ai.setEnabled(True)
        worker = self._model_worker
        self._model_worker = None
        if worker is not None:
            worker.wait(2000)
            worker.deleteLater()

    def _update_telemetry(self) -> None:
        try:
            ram_mb = self._process.memory_info().rss / (1024 * 1024)
            sys_avail_gb = psutil.virtual_memory().available / (1024**3)
            self.lbl_ram.setText(f"RAM app: {ram_mb:.0f} MB (libera: {sys_avail_gb:.1f} GB)")
        except Exception:
            pass
        if self._analysis_start_ts is not None:
            elapsed = max(0.0, time.perf_counter() - self._analysis_start_ts)
            self.lbl_elapsed.setText(f"{elapsed:.1f} s")

    def run_ai_benchmark(self) -> None:
        if self._bench_thread is not None:
            QMessageBox.information(self, "Benchmark in corso", "Un benchmark AI è già in esecuzione.")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Analisi in corso", "Attendere il termine dell'analisi corrente.")
            return
        self._save_settings()
        self.btn_benchmark_ai.setEnabled(False)
        self.lbl_status.setText("Benchmark AI in corso...")
        self.txt_out.clear()
        self._append_log("Avvio benchmark reale OpenVINO (CPU / GPU / NPU) e modelli embedding disponibili...\n")

        worker = BenchmarkWorker(self._current_ai_config())
        thread = QThread()
        worker.moveToThread(thread)
        worker.finished.connect(self._on_benchmark_finished)
        worker.failed.connect(self._on_benchmark_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_benchmark_thread_finished)
        self._bench_thread = thread
        self._bench_worker = worker
        thread.start()

    def _on_benchmark_finished(self, report: object) -> None:
        self.lbl_status.setText("Benchmark AI completato.")
        if not isinstance(report, dict):
            return
        hw = report.get("hardware", {})
        self._append_log(
            f"\nOpenVINO: {hw.get('openvino_version')} | RAM libera: {hw.get('available_ram_gb')}/{hw.get('total_ram_gb')} GB\n"
        )
        for dev in hw.get("devices", []):
            self._append_log(
                f"  - {dev.get('name')}: {dev.get('full_name')} | bench={dev.get('benchmark_ms')} ms | {dev.get('notes', '')}\n"
            )
        origin = report.get("dataset_origin", "synthetic_test")
        notes = report.get("dataset_notes", "")
        self._append_log(
            f"\nDataset ({report.get('dataset', 'independent')}, origine={origin}): "
            f"{report.get('dataset_anomalies')} anomalie, {report.get('ground_truth_pairs')} coppie etichettate"
            + (f" — {notes}" if notes else "")
            + "\n"
        )
        for r in report.get("results", []):
            if not r.get("available"):
                self._append_log(f"  - {r.get('engine_name')}: NON DISPONIBILE ({r.get('reason_unavailable')})\n")
            else:
                self._append_log(
                    f"  - {r.get('engine_name')} ({r.get('device')}): P={r.get('precision')} R={r.get('recall')} "
                    f"F1={r.get('f1')} ClustF1={r.get('cluster_accuracy')} "
                    f"FP={r.get('false_positives')} FN={r.get('false_negatives')} "
                    f"LLM={r.get('llm_calls', 0)} T={r.get('total_time_sec')}s "
                    f"({r.get('avg_ms_per_anomaly')} ms/anom) RAM={r.get('peak_ram_mb')} MB\n"
                )
        self._append_log("\nDettaglio JSON benchmark:\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    def _on_benchmark_failed(self, message: str) -> None:
        self.lbl_status.setText("Errore benchmark.")
        QMessageBox.critical(self, "Errore benchmark AI", message)

    def _on_benchmark_thread_finished(self) -> None:
        self.btn_benchmark_ai.setEnabled(True)
        thread = self._bench_thread
        self._bench_thread = None
        self._bench_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def _current_ai_config(self):
        cfg = load_ai_config()
        cfg.active_mode = str(self.combo_ai_mode.currentData() or cfg.active_mode)
        cfg.embedding_model = str(self.combo_embedding_model.currentData() or cfg.embedding_model)
        cfg.llm_model = str(self.combo_llm_model.currentData() or cfg.llm_model)
        cfg.llm_enabled = self.chk_llm_enabled.isChecked()
        cfg.device = str(self.combo_ai_device.currentData() or cfg.device)
        cfg.threads = self.spin_ai_threads.value()
        cfg.classification_threshold = self.spin_ai_class_thresh.value()
        cfg.similarity_threshold = self.spin_thresh.value()
        return cfg

    def _choose_model(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Cartella modello ONNX", self.txt_model.text() or default_model_dir())
        if path:
            self.txt_model.setText(path)
            self._refresh_model()

    def _reset_model(self) -> None:
        self.txt_model.clear()
        self._refresh_model()

    def _refresh_model(self) -> None:
        automatic = default_model_dir()
        self.txt_model.setPlaceholderText(automatic)
        directory = Path(self.txt_model.text().strip() or automatic).expanduser()
        missing = [name for name in (MODEL_FILE, 'tokenizer.json') if not (directory / name).is_file()]
        if missing:
            self.lbl_model.setText("Modello non pronto: manca " + ", ".join(missing) + ".")
        else:
            self.lbl_model.setText("File modello presenti; checksum verificati all'analisi.")
        self.lbl_model.setToolTip(str(directory))

    def _choose_dictionary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Dizionario tecnico (anche SharePoint sincronizzato)", self.txt_dictionary.text() or str(SEED), "CSV (*.csv)")
        if path:
            self.txt_dictionary.setText(path)
            self._refresh_dictionary()

    def _reset_dictionary(self) -> None:
        self.txt_dictionary.clear()
        self._refresh_dictionary()

    def _refresh_dictionary(self) -> None:
        try:
            d = TechnicalDictionary(self.txt_dictionary.text().strip())
            name = "Dizionario incluso" if not self.txt_dictionary.text().strip() else d.path.name
            self.lbl_dictionary.setText(f"{name}: {len(d.aliases)} regole attive, {d.inactive_rows} inattive.")
            self.lbl_dictionary.setToolTip(str(d.path))
        except Exception as exc:
            self.lbl_dictionary.setText(f"Dizionario non valido: {exc}")

    def _store_semantic_profile(self):
        self.settings.setValue("semantic_keyword_threshold", self.spin_keyword_threshold.value())
        self.settings.setValue("semantic_threshold", self.spin_thresh.value())
        self.settings.setValue("semantic_min_occurrences", self.spin_occ.value())

    def _restore_semantic_profile(self):
        for key, spin, default in (("semantic_keyword_threshold", self.spin_keyword_threshold, 70),
                                   ("semantic_threshold", self.spin_thresh, 75),
                                   ("semantic_min_occurrences", self.spin_occ, 2)):
            try:
                spin.setValue(int(self.settings.value(key, default)))
            except (TypeError, ValueError):
                spin.setValue(default)
        self.chk_stem.setChecked(False)

    def _load_settings(self) -> None:
        saved_model = str(self.settings.value("model_dir", "") or "")
        auto_model = Path(default_model_dir())
        if saved_model and not all((Path(saved_model) / n).is_file() for n in (MODEL_FILE, "tokenizer.json")) and all((auto_model / n).is_file() for n in (MODEL_FILE, "tokenizer.json")):
            saved_model = ""
        self.txt_model.setText(saved_model)
        # 1.8: nuova preferenza; default e il dizionario incluso aggiornato.
        self.txt_dictionary.setText(str(self.settings.value("dictionary_path_v18", "") or ""))
        self.chk_memory.setChecked(str(self.settings.value("use_association_memory", True)).lower() in {"true", "1", "yes"})
        self.txt_start.setText(str(self.settings.value("start_cell", "14")))
        self.txt_col.setText(str(self.settings.value("target_col", "B")))
        self.txt_date.setText(str(self.settings.value("date_col", "E")))
        saved_owner = self.settings.value("owner_col", "J")
        self.txt_owner.setText("J" if saved_owner is None else str(saved_owner))
        self.txt_sheet.setText(str(self.settings.value("sheet_name", "Punti Aperti")))
        all_sheets_val = self.settings.value("analyze_all_sheets", False)
        all_sheets = (
            all_sheets_val
            if isinstance(all_sheets_val, bool)
            else str(all_sheets_val).lower() in {"true", "1", "yes"}
        )
        self.chk_all_sheets.setChecked(all_sheets)
        self._toggle_sheet_field()

        stemming_val = self.settings.value("stemming", True)
        stemming = (
            stemming_val
            if isinstance(stemming_val, bool)
            else str(stemming_val).lower() in {"true", "1", "yes"}
        )
        self.chk_stem.setChecked(stemming)

        try:
            saved_period = int(self.settings.value("period_months", 12))
        except (TypeError, ValueError):
            saved_period = 12
        period_idx = self.combo_period.findData(saved_period)
        if period_idx >= 0:
            self.combo_period.setCurrentIndex(period_idx)

        # ONNX e il default al primo avvio per compatibilita; ibrido e salvabile nelle preferenze.
        saved_algo = str(self.settings.value("selected_algorithm", "semantico") or "semantico")
        algo_idx = self.combo_algo.findData(saved_algo)
        self.combo_algo.setCurrentIndex(algo_idx if algo_idx >= 0 else self.combo_algo.findData("semantico"))

        # Ripristina impostazioni AI ibrida
        ai_mode = str(self.settings.value("ai_mode", self.ai_config.active_mode) or "IBRIDA")
        if (idx := self.combo_ai_mode.findData(ai_mode)) >= 0:
            self.combo_ai_mode.setCurrentIndex(idx)
        emb_id = str(self.settings.value("ai_embedding_model", self.ai_config.embedding_model) or self.ai_config.embedding_model)
        if (idx := self.combo_embedding_model.findData(emb_id)) >= 0:
            self.combo_embedding_model.setCurrentIndex(idx)
        llm_id = str(self.settings.value("ai_llm_model", self.ai_config.llm_model) or self.ai_config.llm_model)
        if (idx := self.combo_llm_model.findData(llm_id)) >= 0:
            self.combo_llm_model.setCurrentIndex(idx)
        llm_en_val = self.settings.value("ai_llm_enabled", self.ai_config.llm_enabled)
        self.chk_llm_enabled.setChecked(
            llm_en_val if isinstance(llm_en_val, bool) else str(llm_en_val).lower() in {"true", "1", "yes"}
        )
        dev_val = str(self.settings.value("ai_device", self.ai_config.device) or "AUTO")
        if (idx := self.combo_ai_device.findData(dev_val)) >= 0:
            self.combo_ai_device.setCurrentIndex(idx)
        for key_s, spin_w, fallback_v in (
            ("ai_threads", self.spin_ai_threads, self.ai_config.threads),
            ("ai_class_threshold", self.spin_ai_class_thresh, self.ai_config.classification_threshold),
        ):
            try:
                spin_w.setValue(int(self.settings.value(key_s, fallback_v)))
            except (TypeError, ValueError):
                spin_w.setValue(fallback_v)

        self._restore_semantic_profile()
        for key, spin, default in (("exhaustive_limit", self.spin_exhaustive, 1800),
                                   ("max_bucket_size", self.spin_bucket, 900)):
            try:
                spin.setValue(int(self.settings.value(key, default)))
            except (TypeError, ValueError):
                spin.setValue(default)

        self._last_dir = str(self.settings.value("last_dir", ""))
        self.classification_path = str(self.settings.value("classification_path", "") or "")

    def _save_source_settings(self):
        self.settings.setValue("start_cell", self.txt_start.text().strip() or "14")
        self.settings.setValue("target_col", self.txt_col.text().strip() or "B")
        self.settings.setValue("date_col", self.txt_date.text().strip())
        self.settings.setValue("owner_col", self.txt_owner.text().strip())
        self.settings.setValue("sheet_name", self.txt_sheet.text().strip() or "Punti Aperti")
        self.settings.setValue("analyze_all_sheets", self.chk_all_sheets.isChecked())

    def _save_settings(self) -> None:
        self.settings.setValue("model_dir", self.txt_model.text().strip())
        self.settings.setValue("dictionary_path_v18", self.txt_dictionary.text().strip())
        self.settings.setValue("use_association_memory", self.chk_memory.isChecked())
        self._save_source_settings()
        self.settings.setValue("stemming", self.chk_stem.isChecked())
        period_data = self.combo_period.currentData()
        self.settings.setValue("period_months", int(period_data if period_data is not None else 12))
        if self._vector_engine_selected():
            self._store_semantic_profile()
        self.settings.setValue("selected_algorithm", str(self.combo_algo.currentData() or "semantico"))
        self.settings.setValue("ai_mode", str(self.combo_ai_mode.currentData() or "IBRIDA"))
        self.settings.setValue("ai_embedding_model", str(self.combo_embedding_model.currentData() or "qwen3_embedding_0_6b"))
        self.settings.setValue("ai_llm_model", str(self.combo_llm_model.currentData() or "qwen3_4b_int4"))
        self.settings.setValue("ai_llm_enabled", self.chk_llm_enabled.isChecked())
        self.settings.setValue("ai_device", str(self.combo_ai_device.currentData() or "AUTO"))
        self.settings.setValue("ai_threads", self.spin_ai_threads.value())
        self.settings.setValue("ai_class_threshold", self.spin_ai_class_thresh.value())
        try:
            save_ai_config(self._current_ai_config())
        except Exception:
            pass
        self.settings.setValue("exhaustive_limit", self.spin_exhaustive.value())
        self.settings.setValue("max_bucket_size", self.spin_bucket.value())
        self.settings.setValue("last_dir", self._last_dir)
        self.settings.setValue("classification_path", self.classification_path)

    def show_help(self) -> None:
        show_guide_pdf(self)

    def select_files(self) -> None:
        start_dir = self._last_dir if self._last_dir and Path(self._last_dir).exists() else ""
        files, _ = QFileDialog.getOpenFileNames(self, "Apri Excel", start_dir, "Excel (*.xlsx *.xlsm *.xls)")
        if not files:
            return
        self._last_dir = str(Path(files[0]).parent)
        self._save_settings()
        self.selected_files = files
        names = [os.path.basename(path) for path in files[:3]]
        extra = "" if len(files) <= 3 else f" (+{len(files) - 3})"
        self.lbl_files.setText(f"{len(files)} file: " + ", ".join(names) + extra)

    def _collect_params(self) -> AnalysisParams:
        return AnalysisParams(
            files=self.selected_files,
            keyword=self.txt_key.text().strip(),
            keyword_threshold=self.spin_keyword_threshold.value(),
            period_months=int(self.combo_period.currentData() if self.combo_period.currentData() is not None else 12),
            threshold=self.spin_thresh.value(),
            min_occurrences=self.spin_occ.value(),
            start_cell=self.txt_start.text().strip().upper(),
            target_col=self.txt_col.text().strip().upper(),
            date_col=self.txt_date.text().strip().upper(),
            owner_col=self.txt_owner.text().strip().upper(),
            sheet_name=self.txt_sheet.text().strip() or "Punti Aperti",
            analyze_all_sheets=self.chk_all_sheets.isChecked(),
            stemming=self.chk_stem.isChecked() if not self._vector_engine_selected() else False,
            algorithm=str(self.combo_algo.currentData() or "semantico"),
            use_memory=self.chk_memory.isChecked(),
            model_dir=self.txt_model.text().strip(),
            dictionary_path=self.txt_dictionary.text().strip(),
            classification_path=self.classification_path,
            exhaustive_limit=self.spin_exhaustive.value(),
            max_bucket_size=self.spin_bucket.value(),
            ai_mode=str(self.combo_ai_mode.currentData() or "IBRIDA"),
            embedding_model=str(self.combo_embedding_model.currentData() or "qwen3_embedding_0_6b"),
            llm_model=str(self.combo_llm_model.currentData() or "qwen3_4b_int4"),
            llm_enabled=self.chk_llm_enabled.isChecked(),
            ai_device=str(self.combo_ai_device.currentData() or "AUTO"),
            ai_threads=self.spin_ai_threads.value(),
            ai_class_threshold=self.spin_ai_class_thresh.value(),
        )

    def start_analysis(self) -> None:
        if not self.selected_files:
            QMessageBox.warning(self, "File mancanti", "Seleziona almeno un file Excel.")
            return
        if self.worker is not None and self.worker.isRunning():
            return
        self._save_settings()
        self._analysis_start_ts = time.perf_counter()
        self.lbl_elapsed.setText("0.0 s")
        self.btn_analyze.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_export.setEnabled(False)
        self.btn_send_controls.setEnabled(False)
        self.analysis_report = None
        self.memory_panel.set_report(None)
        self.memory_panel.set_busy(True)
        self.review_records_panel.set_report(None)
        self.review_records_panel.set_busy(True)
        self.txt_out.clear()
        self.controls_table.setRowCount(0)
        self._clear_chart()
        self.pbar.setValue(0)
        self.tabs.setCurrentIndex(0)

        try:
            params = self._collect_params()
        except Exception as exc:
            self._analysis_ended()
            QMessageBox.critical(self, "Parametri non validi", str(exc))
            return

        worker = AnalysisWorker(params)
        worker.log_message.connect(self._append_log)
        worker.progress_update.connect(self.pbar.setValue)
        worker.status_update.connect(self.lbl_status.setText)
        worker.analysis_finished.connect(self.on_finished)
        worker.error_occurred.connect(self.on_error)
        worker.finished.connect(self._on_analysis_worker_finished)
        self.worker = worker
        worker.start()

    def _on_analysis_worker_finished(self) -> None:
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.wait(2000)
            worker.deleteLater()

    def _append_log(self, message: str) -> None:
        self.txt_out.insertPlainText(message)
        self.txt_out.moveCursor(QTextCursor.MoveOperation.End)

    def stop_analysis(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.btn_stop.setEnabled(False)
            self.lbl_status.setText("Arresto in corso...")

    def on_error(self, message: str) -> None:
        self._analysis_ended()
        self.lbl_status.setText("Errore.")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("Errore analisi")
        main, _, details = message.partition("\n\nDettagli tecnici:\n")
        box.setText(main)
        if details:
            box.setDetailedText(details)
        try:
            box.exec()
        finally:
            box.deleteLater()

    def on_finished(self, report: AnalysisReport) -> None:
        self.analysis_report = report
        self._analysis_ended()
        self.memory_panel.set_report(report)
        self.review_records_panel.set_report(report)
        self._refresh_model()
        self._refresh_dictionary()
        self._refresh_ai_status()
        if report.mode == "cancelled":
            self.lbl_status.setText("Analisi interrotta.")
            return
        self.lbl_status.setText("Completato.")
        self.btn_export.setEnabled(
            bool(
                report.has_results
                or report.review_groups
                or report.isolated_records
                or report.excluded_records
                or report.unverified_date_records
                or report.metadata
                or report.warnings
                or report.errors
            )
        )
        if report.mode == "no_keywords" and report.summary:
            self.generate_embedded_chart(report.summary)
            self.tabs.setTabEnabled(1, True)
        self._populate_controls_table(report)
        if self.controls_table.rowCount():
            self.btn_send_controls.setEnabled(True)
            self.tabs.setCurrentIndex(2)
        elif report.review_groups or report.memory_conflicts:
            self.tabs.setCurrentIndex(4)

    def _analysis_ended(self) -> None:
        self._update_telemetry()
        self._analysis_start_ts = None
        self.btn_analyze.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.memory_panel.set_busy(False)
        self.review_records_panel.set_busy(False)

    def _clear_chart(self) -> None:
        if self.canvas:
            self.layout_chart.removeWidget(self.canvas)
            self.canvas.figure.clear()
            self.canvas.deleteLater()
            self.canvas = None
        self.tabs.setTabEnabled(1, False)

    def generate_embedded_chart(self, summary: list[dict[str, object]]) -> None:
        self._clear_chart()
        top = sorted(summary, key=lambda row: int(row.get("NUMERO DI OCCORRENZE", 0)), reverse=True)[:20]
        if not top:
            return
        labels = [str(row.get("CONCETTO BREVE", "N/D")) for row in top]
        values = [int(row.get("NUMERO DI OCCORRENZE", 0)) for row in top]
        figure = Figure(figsize=(6.4, 3.8), dpi=100)
        axis = figure.add_subplot(111)
        positions = list(range(len(labels)))
        axis.bar(positions, values)
        axis.set_title("Primi 20 gruppi per occorrenze")
        axis.set_ylabel("Occorrenze")
        axis.set_xticks(positions)
        axis.set_xticklabels(["\n".join(textwrap.wrap(label, 16)) for label in labels], rotation=45, ha="right", fontsize=9)
        figure.tight_layout()
        self.canvas = FigureCanvasQTAgg(figure)
        self.layout_chart.addWidget(self.canvas)

    @staticmethod
    def _suggest_control(original: str) -> str:
        text = re.sub(r"\s+", " ", str(original or "")).strip()
        text = re.sub(r"^(?:(?:[-•*\u2022]+|\d+[.)]+)\s*)+", "", text).strip()
        if not text:
            return ""
        lowered = text.casefold()
        action_starts = ("verific", "controll", "accert", "esegu", "misur", "prov", "impost", "registr", "ispezion", "test")
        if lowered.startswith(action_starts):
            return text[0].upper() + text[1:]
        cleaned = text[0].lower() + text[1:] if len(text) > 1 and text[0].isupper() and not text[:2].isupper() else text
        return f"Verificare: {cleaned}"

    def _populate_controls_table(self, report: AnalysisReport) -> None:
        rows: list[tuple[str, int, str, str, str, StructuredControl]] = []
        try:
            proc_library = TechnicalProcedureLibrary()
        except Exception:
            proc_library = None

        machines_by_group: dict[object, list[str]] = {}
        for drow in report.detail:
            gid = drow.get("ID_GRUPPO")
            cfg = str(drow.get("CONFIGURAZIONE_MACCHINA", "") or "").strip()
            if gid is not None and cfg and cfg != "N/D":
                machines_by_group.setdefault(gid, []).append(cfg)

        def category(row: dict[str, object]) -> str:
            parts = [str(row.get("CATEGORIA PROPOSTA", "")), str(row.get("CODICI_TECNICI", ""))]
            return " | ".join(p for p in parts if p and p != "Non classificata")

        if report.mode == "no_keywords":
            for row in report.summary:
                original = str(row.get("CONCETTO PRINCIPALE DEL GRUPPO", ""))
                occ = int(row.get("NUMERO DI OCCORRENZE", 1) or 1)
                latest_date = str(row.get("DATA PIU RECENTE", ""))
                cat_text = category(row)
                gid = row.get("ID_GRUPPO")
                machine_vals = sorted(set(machines_by_group.get(gid, [])))
                machine_label = ", ".join(machine_vals[:3])
                involved_orders = row.get("COMMESSE COINVOLTE")
                structured = build_structured_control(
                    origin_anomaly=original,
                    title=str(row.get("SINTESI_LLM", "") or row.get("CONCETTO BREVE", "") or ""),
                    machine_config=machine_label,
                    category=str(row.get("CATEGORIA PROPOSTA", "") or ""),
                    technical_codes=str(row.get("CODICI_TECNICI", "") or ""),
                    occurrences=occ,
                    involved_orders=involved_orders if isinstance(involved_orders, int) else None,
                    responsible=str(row.get("RESPONSABILE", "") or ""),
                    symptom=str(row.get("SINTOMO", "") or ""),
                    failure_mode=str(row.get("MODALITA_GUASTO", "") or ""),
                    operating_condition=str(row.get("CONDIZIONE_OPERATIVA", "") or ""),
                    confirmed_cause=str(row.get("CAUSA_CONFERMATA", "") or ""),
                    corrective_action=str(row.get("INTERVENTO_LLM", "") or ""),
                    llm_only=bool(row.get("SINTESI_LLM") and not row.get("CONCETTO VALIDATO")),
                    procedure_library=proc_library,
                )
                rows.append((original, occ, latest_date, cat_text, machine_label, structured))
        elif report.mode == "with_keywords":
            for row in report.summary:
                original = str(row.get("TESTO TROVATO", ""))
                latest_date = str(row.get("DATA", ""))
                cat_text = category(row)
                machine_label = str(row.get("CONFIGURAZIONE_MACCHINA", "") or "")
                if machine_label == "N/D":
                    machine_label = ""
                structured = build_structured_control(
                    origin_anomaly=original,
                    machine_config=machine_label,
                    category=str(row.get("CATEGORIA PROPOSTA", "") or ""),
                    technical_codes=str(row.get("CODICI_TECNICI", "") or ""),
                    occurrences=1,
                    responsible=str(row.get("RESPONSABILE", "") or ""),
                    procedure_library=proc_library,
                )
                rows.append((original, 1, latest_date, cat_text, machine_label, structured))

        self._structured_controls_by_row = []
        self.controls_table.setRowCount(len(rows))
        for index, (original, occurrences, latest_date, technical_codes, machine_label, structured) in enumerate(rows):
            self._structured_controls_by_row.append(structured)
            use_item = QTableWidgetItem("")
            use_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            use_item.setCheckState(Qt.CheckState.Checked)
            self.controls_table.setItem(index, 0, use_item)

            original_item = QTableWidgetItem(original)
            original_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.controls_table.setItem(index, 1, original_item)

            ctrl_item = QTableWidgetItem(original or structured.origin_anomaly)
            ctrl_item.setToolTip(
                f"ID: {structured.control_id} | Stato: {structured.validation_status}\n"
                f"Tolleranza: {structured.tolerance}\nProcedura: {structured.reference_procedure}"
            )
            self.controls_table.setItem(index, 2, ctrl_item)

            occ_item = QTableWidgetItem(str(occurrences))
            occ_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.controls_table.setItem(index, 3, occ_item)
            self.controls_table.setItem(index, 4, QTableWidgetItem(latest_date))
            self.controls_table.setItem(index, 5, QTableWidgetItem(machine_label))
            self.controls_table.setItem(index, 6, QTableWidgetItem(technical_codes))
            self.controls_table.setItem(index, 7, QTableWidgetItem(", ".join(structured.map_tickets)))
        self.controls_table.resizeRowsToContents()

    def _inspect_selected_control(self) -> None:
        row = self.controls_table.currentRow()
        if row < 0 or row >= len(self._structured_controls_by_row):
            QMessageBox.information(self, "Dettaglio controllo", "Seleziona una riga nella tabella controlli.")
            return
        current = self._structured_controls_by_row[row]
        dlg = StructuredControlDialog(current, default_operator="", editable=True, parent=self)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                updated = dlg.result_control
                self._structured_controls_by_row[row] = updated
                ctrl_item = self.controls_table.item(row, 2)
                if ctrl_item is not None:
                    ctrl_item.setText(updated.compact_text())
                    ctrl_item.setToolTip(
                        f"ID: {updated.control_id} | Stato: {updated.validation_status}\n"
                        f"Tolleranza: {updated.tolerance}\nProcedura: {updated.reference_procedure}"
                    )
                machine_item = self.controls_table.item(row, 5)
                if machine_item is not None and updated.machine_config != "Non specificata":
                    machine_item.setText(updated.machine_config)
                ticket_item = self.controls_table.item(row, 7)
                if ticket_item is not None:
                    ticket_item.setText(", ".join(updated.map_tickets))
        finally:
            dlg.deleteLater()

    def _set_all_controls_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.controls_table.rowCount()):
            item = self.controls_table.item(row, 0)
            if item:
                item.setCheckState(state)

    def selected_controls(self) -> list[ExternalControl]:
        controls: list[ExternalControl] = []
        for row in range(self.controls_table.rowCount()):
            use_item = self.controls_table.item(row, 0)
            if not use_item or use_item.checkState() != Qt.CheckState.Checked:
                continue
            def value(col: int, r: int = row) -> str:
                item = self.controls_table.item(r, col)
                return item.text().strip() if item else ""
            control_text = value(2)
            if not control_text:
                continue
            try:
                occurrences = max(1, int(value(3) or "1"))
            except ValueError:
                occurrences = 1
            structured_payload: dict[str, object] = {}
            original_text = value(1)
            if 0 <= row < len(self._structured_controls_by_row):
                struct_obj = StructuredControl.from_dict(self._structured_controls_by_row[row].to_dict())
                if control_text != original_text:
                    struct_obj.what_check = control_text
                structured_payload = struct_obj.to_dict()
            controls.append(ExternalControl(
                control=control_text,
                original=original_text,
                occurrences=occurrences,
                latest_date=value(4),
                machine=value(5),
                category=value(6),
                ticket=value(7),
                source="Analyzer",
                structured=structured_payload,
            ))
        return controls

    def _choose_export_mode(self) -> bool | None:
        """Chiede la vista del report (essenziale a 4 colonne o completa) all'avvio dell'export."""
        saved_val = self.settings.value("export_essential", True)
        default_essential = (
            saved_val
            if isinstance(saved_val, bool)
            else str(saved_val).lower() in {"true", "1", "yes"}
        )
        dialog = QDialog(self)
        dialog.setWindowTitle("Esporta report")
        dialog.setMinimumWidth(440)
        layout = QVBoxLayout(dialog)

        title = QLabel("Scegli la vista del report da esportare:")
        layout.addWidget(title)

        radio_essential = QRadioButton("Report essenziale (4 colonne)")
        radio_essential.setChecked(default_essential)
        desc_essential = QLabel(
            "   Concetto principale gruppo, Occorrenze, Data più recente, Responsabile\n"
            "   (applicato a PDF, Excel, Word, Text e CSV)."
        )
        desc_essential.setWordWrap(True)

        radio_full = QRadioButton("Report completo")
        radio_full.setChecked(not default_essential)
        desc_full = QLabel(
            "   Tutte le colonne, KPI, grafico, dettaglio e metadati."
        )
        desc_full.setWordWrap(True)

        layout.addWidget(radio_essential)
        layout.addWidget(desc_essential)
        layout.addWidget(radio_full)
        layout.addWidget(desc_full)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_continue = QPushButton("Continua...")
        btn_continue.setDefault(True)
        btn_cancel = QPushButton("Annulla")
        btn_continue.clicked.connect(dialog.accept)
        btn_cancel.clicked.connect(dialog.reject)
        buttons.addWidget(btn_continue)
        buttons.addWidget(btn_cancel)
        layout.addLayout(buttons)

        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            essential = radio_essential.isChecked()
            self.settings.setValue("export_essential", essential)
            return essential
        finally:
            dialog.deleteLater()

    def export_analysis_report(self) -> None:
        if not self.analysis_report:
            return
        if self._export_thread is not None:
            QMessageBox.information(self, "Export in corso", "Un'esportazione del report è già in corso, attendere.")
            return
        essential = self._choose_export_mode()
        if essential is None:
            return
        start_dir = self._last_dir if self._last_dir and Path(self._last_dir).exists() else str(self._downloads_dir())
        filters = (
            "PDF essenziale (*.pdf);;Excel essenziale (*.xlsx);;Word essenziale (*.docx);;Text essenziale (*.txt);;CSV essenziale (*.csv)"
            if essential
            else "Excel (*.xlsx);;PDF (*.pdf);;Word (*.docx);;Text (*.txt);;CSV (*.csv)"
        )
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Salva report",
            str(Path(start_dir) / ("Report_Analisi_Essenziale" if essential else "Report_Analisi")),
            filters,
        )
        if not path:
            return
        self._last_dir = str(Path(path).parent)
        self._save_settings()
        report_to_export = replace(
            self.analysis_report,
            metadata={**self.analysis_report.metadata, "export_mode": "essential" if essential else "full"},
        )
        self._start_report_export(report_to_export, path, selected_filter)

    def _start_report_export(self, report: AnalysisReport, path: str, selected_filter: str) -> None:
        worker = ReportExportWorker(report, path, selected_filter)
        thread = QThread()
        worker.moveToThread(thread)
        worker.finished.connect(self._on_export_finished)
        worker.failed.connect(self._on_export_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_export_thread_finished)
        self._export_thread = thread
        self._export_worker = worker
        self.btn_export.setEnabled(False)
        self.lbl_status.setText("Esportazione report in corso...")
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        thread.start()

    def _on_export_finished(self, saved_paths: object) -> None:
        paths = [str(p) for p in saved_paths]
        self.lbl_status.setText("Report esportato.")
        QMessageBox.information(self, "Export completato", "File salvati:\n" + "\n".join(paths))

    def _on_export_failed(self, message: str) -> None:
        self.lbl_status.setText("Errore esportazione.")
        QMessageBox.critical(self, "Errore export", message)

    def _on_export_thread_finished(self) -> None:
        QApplication.restoreOverrideCursor()
        self.btn_export.setEnabled(
            bool(
                self.analysis_report
                and (
                    self.analysis_report.has_results
                    or self.analysis_report.review_groups
                    or self.analysis_report.isolated_records
                    or self.analysis_report.excluded_records
                    or self.analysis_report.unverified_date_records
                    or self.analysis_report.metadata
                    or self.analysis_report.warnings
                    or self.analysis_report.errors
                )
            )
        )
        thread = self._export_thread
        self._export_thread = None
        self._export_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def send_controls_to_checklist(self) -> None:
        controls = self.selected_controls()
        if not controls:
            QMessageBox.warning(self, "Nessun controllo", "Seleziona almeno un controllo valido.")
            return
        self.controls_ready.emit(controls)

    @staticmethod
    def _downloads_dir() -> Path:
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        return Path(location) if location else Path.home() / "Downloads"

    def wait_for_background_tasks(self, timeout_ms: int = 5000) -> None:
        if hasattr(self, "_telemetry_timer") and self._telemetry_timer.isActive():
            self._telemetry_timer.stop()
        if self.worker is not None and not self.worker.isFinished():
            self.worker.stop()
            self.worker.wait(timeout_ms)
        if self._export_thread is not None and not self._export_thread.isFinished():
            self._export_thread.quit()
            self._export_thread.wait(timeout_ms)
        if self._bench_thread is not None and not self._bench_thread.isFinished():
            self._bench_thread.quit()
            self._bench_thread.wait(timeout_ms)
        if self._model_worker is not None and self._model_worker.isRunning():
            self._model_worker.requestInterruption()
            self._model_worker.wait(timeout_ms)

    def closeEvent(self, event) -> None:
        self._save_settings()
        self.wait_for_background_tasks(1500)
        event.accept()

    def apply_stylesheet(self) -> None:
        self.setStyleSheet(ANALYZER_QSS)
