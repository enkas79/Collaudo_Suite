from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QDate,
    QObject,
    QSettings,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QCompleter,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..app_info import get_app_version
from ..control_exchange import ExternalControl, import_controls
from ..styles import CHECKLIST_TABLE_QSS
from .core import (
    ChecklistItem,
    ChecklistRecord,
    available_map_filters,
    build_ticket_url,
    export_pdf,
    get_default_map_xlsx_path,
    ticket_desc_sort_key,
)
from .dialogs import ProcedureLibraryDialog, SamplingConfigDialog, StructuredControlDialog
from .procedures import TechnicalProcedureLibrary
from .sampling import (
    SAMPLING_MODE_RANDOM,
    SAMPLING_MODE_RISK_MIXED,
    MapPoolCandidate,
    MapPopulationStats,
    RiskSamplingConfig,
    SamplingAudit,
    load_enriched_map_pool,
    select_checklist_controls,
)
from .structured_controls import (
    ORIGIN_AI_GENERATED,
    StructuredControl,
    build_structured_control,
)

APP_NAME = "Collaudo Suite - Checklist"
ORG_NAME = "CollaudoTools"
PROJECT_VERSION = get_app_version()

COL_N = 0
COL_KIND = 1
COL_TICKET = 2
COL_TEXT = 3
COL_PASS = 4
COL_NOPASS = 5
COL_NOTE = 6

_SECTION_TITLES = {
    "CONTROLLI OBBLIGATORI DI SICUREZZA",
    "SEGNALAZIONI MAP",
    "CONTROLLI IMPORTATI DA ANALYZER",
}


class MapLoadWorker(QObject):
    """Carica e filtra il file MAP con metadati di rischio senza bloccare il thread GUI."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, path: Path, filter_text: str, reference_date: date, months_back: int | None) -> None:
        super().__init__()
        self.path = path
        self.filter_text = filter_text
        self.reference_date = reference_date
        self.months_back = months_back

    def run(self) -> None:
        try:
            candidates, stats = load_enriched_map_pool(
                self.path,
                self.filter_text,
                reference_date=self.reference_date,
                months_back=self.months_back,
            )
            self.finished.emit((candidates, stats))
        except Exception as exc:
            self.failed.emit(str(exc))


class PdfExportWorker(QObject):
    """Genera il PDF della checklist fuori dal thread della GUI."""

    finished = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        records: list[ChecklistRecord],
        output_path: Path,
        header_info: dict[str, str],
        *,
        sampling_audit: dict[str, Any] | None = None,
        seed: int | None = None,
    ) -> None:
        super().__init__()
        self.records = records
        self.output_path = output_path
        self.header_info = header_info
        self.sampling_audit = sampling_audit
        self.seed = seed

    def run(self) -> None:
        try:
            path = export_pdf(
                self.records,
                self.output_path,
                source_random="",
                header_info=self.header_info,
                seed=self.seed,
                sampling_audit=self.sampling_audit,
            )
            self.finished.emit(str(path))
        except Exception as exc:
            self.failed.emit(str(exc))


class MapFiltersWorker(QObject):
    """Legge le famiglie Commercial code dal file MAP fuori dal thread GUI."""

    finished = Signal(object)

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def run(self) -> None:
        try:
            options = available_map_filters(self.path if self.path.exists() else None)
        except Exception:
            options = available_map_filters(None)
        self.finished.emit(options)


class ChecklistWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1280, 780)
        self.settings = QSettings(ORG_NAME, APP_NAME)
        self.map_pool: list[ChecklistItem] = []
        self._map_candidates: list[MapPoolCandidate] = []
        self._map_population_stats: MapPopulationStats | None = None
        self.external_items: list[ChecklistItem] = []
        self.current_items: list[ChecklistItem] = []
        self.table_row_to_item_index: list[int | None] = []
        self.current_project_path: Path | None = None
        self.last_autosave_path: Path | None = None
        self.procedure_library = TechnicalProcedureLibrary()
        self.sampling_config = RiskSamplingConfig()
        self.last_sampling_audit: SamplingAudit | None = None
        self._dirty = False
        self._map_load_thread: QThread | None = None
        self._map_load_worker: MapLoadWorker | None = None
        self._filter_thread: QThread | None = None
        self._filter_worker: MapFiltersWorker | None = None
        self._pdf_thread: QThread | None = None
        self._pdf_worker: PdfExportWorker | None = None
        self._pdf_for_print = False

        self._build_ui()
        self._load_settings()

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.splitter = splitter
        root.addWidget(splitter)

        left_panel = QWidget()
        self.left_panel = left_panel
        left_panel.setMinimumWidth(310)
        left_panel.setMaximumWidth(410)
        left_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.MinimumExpanding)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        header_box = QGroupBox("Intestazione")
        header_layout = QVBoxLayout(header_box)

        self.operator_edit = QLineEdit()
        self.operator_edit.setPlaceholderText("Nome e cognome")
        self.department_edit = QLineEdit()
        self.department_edit.setPlaceholderText("Reparto")
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd/MM/yyyy")
        self.date_edit.setDate(QDate.currentDate())
        self.order_number_edit = QLineEdit()
        self.order_number_edit.setPlaceholderText("Numero commessa")

        # I campi non devono comprimersi quando la scheda viene nascosta e mostrata
        # nuovamente dentro QTabWidget. Il pannello sinistro diventa scorrevole se
        # l'altezza disponibile non e sufficiente.
        for field in (
            self.operator_edit,
            self.department_edit,
            self.date_edit,
            self.order_number_edit,
        ):
            field.setMinimumHeight(28)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        header_layout.addWidget(QLabel("Collaudatore:"))
        header_layout.addWidget(self.operator_edit)
        header_layout.addWidget(QLabel("Reparto:"))
        header_layout.addWidget(self.department_edit)
        header_layout.addWidget(QLabel("Data:"))
        date_row = QHBoxLayout()
        date_row.addWidget(self.date_edit, 1)
        today_btn = QPushButton("Today")
        today_btn.setMaximumWidth(80)
        today_btn.clicked.connect(self.set_today)
        date_row.addWidget(today_btn)
        header_layout.addLayout(date_row)
        header_layout.addWidget(QLabel("Numero Commessa:"))
        header_layout.addWidget(self.order_number_edit)
        header_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.header_box = header_box
        left_layout.addWidget(header_box)

        map_box = QGroupBox("Estrazione")
        map_layout = QVBoxLayout(map_box)

        map_count_row = QHBoxLayout()
        self.map_count_spin = QSpinBox()
        self.map_count_spin.setMinimum(0)
        self.map_count_spin.setMaximum(999)
        self.map_count_spin.setValue(3)
        self.map_count_spin.setMinimumHeight(28)
        self.map_count_spin.setMinimumWidth(72)
        map_count_row.addWidget(QLabel("Segnalazioni MAP:"))
        map_count_row.addWidget(self.map_count_spin)
        map_count_row.addStretch(1)
        map_layout.addLayout(map_count_row)

        mode_row = QHBoxLayout()
        self.sampling_mode_combo = QComboBox()
        self.sampling_mode_combo.addItem("Casuale classica", SAMPLING_MODE_RANDOM)
        self.sampling_mode_combo.addItem("Mista basata sul rischio (§17)", SAMPLING_MODE_RISK_MIXED)
        self.sampling_mode_combo.currentIndexChanged.connect(self._on_sampling_mode_changed)
        self.btn_sampling_config = QPushButton("Criteri & Seed...")
        self.btn_sampling_config.setToolTip("Configura quote critiche/ricorrenti/recenti/casuali e seed audit.")
        self.btn_sampling_config.clicked.connect(self._open_sampling_config_dialog)
        mode_row.addWidget(self.sampling_mode_combo, 1)
        mode_row.addWidget(self.btn_sampling_config)
        map_layout.addWidget(QLabel("Modalità campionamento MAP:"))
        map_layout.addLayout(mode_row)

        self.map_filter_combo = QComboBox()
        self.map_filter_combo.setEditable(True)
        self.map_filter_combo.addItems(available_map_filters())
        self.map_filter_combo.setCurrentText("Tutti")
        map_layout.addWidget(QLabel("Prefisso Commercial code MAP:"))
        map_layout.addWidget(self.map_filter_combo)

        self.map_period_combo = QComboBox()
        self.map_period_combo.addItem("1 mese", 1)
        self.map_period_combo.addItem("3 mesi", 3)
        self.map_period_combo.addItem("6 mesi", 6)
        self.map_period_combo.addItem("1 anno", 12)
        self.map_period_combo.addItem("Nessun limite", 0)
        self.map_period_combo.setCurrentIndex(self.map_period_combo.findData(12))
        self.map_period_combo.setToolTip(
            "Considera solo i MAP compresi tra la data di collaudo e il periodo precedente selezionato. "
            "'Nessun limite' disattiva il vincolo temporale."
        )
        map_layout.addWidget(QLabel("Periodo MAP rispetto alla data di collaudo:"))
        map_layout.addWidget(self.map_period_combo)

        self.map_file_edit = QLineEdit()
        self.map_file_edit.setReadOnly(True)
        self.map_file_edit.setPlaceholderText("File MAP interno")
        map_file_row = QHBoxLayout()
        map_file_row.addWidget(self.map_file_edit, 1)
        browse_map_btn = QPushButton("Sfoglia...")
        browse_map_btn.clicked.connect(self.browse_map_file)
        map_file_row.addWidget(browse_map_btn)
        map_layout.addWidget(QLabel("File MAP riepilogativo:"))
        map_layout.addLayout(map_file_row)

        self.preview_btn = QPushButton("Estrai / Aggiorna anteprima")
        self.preview_btn.setObjectName("checklistPrimaryButton")
        self.preview_btn.clicked.connect(self.refresh_preview)
        map_layout.addWidget(self.preview_btn)

        self.sampling_audit_label = QLabel("Modalità campionamento: Casuale classica")
        self.sampling_audit_label.setWordWrap(True)
        map_layout.addWidget(self.sampling_audit_label)

        map_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.map_box = map_box
        left_layout.addWidget(map_box)

        analyzer_box = QGroupBox("Controlli Analyzer e Procedure")
        analyzer_layout = QVBoxLayout(analyzer_box)
        self.external_count_label = QLabel("Nessun controllo importato.")
        self.external_count_label.setWordWrap(True)
        analyzer_layout.addWidget(self.external_count_label)
        analyzer_buttons = QHBoxLayout()
        import_analyzer_btn = QPushButton("Importa...")
        import_analyzer_btn.setToolTip("Importa controlli creati con Analyzer da Excel, CSV o JSON.")
        import_analyzer_btn.clicked.connect(self.import_analyzer_controls)
        clear_analyzer_btn = QPushButton("Svuota")
        clear_analyzer_btn.clicked.connect(self.clear_external_controls)
        analyzer_buttons.addWidget(import_analyzer_btn, 1)
        analyzer_buttons.addWidget(clear_analyzer_btn)
        analyzer_layout.addLayout(analyzer_buttons)

        tech_buttons = QHBoxLayout()
        self.btn_procedures = QPushButton("Procedure tecniche...")
        self.btn_procedures.setToolTip("Gestisci e consulta le procedure tecniche Breton approvate (DOCX, PDF, TXT, MD, HTML).")
        self.btn_procedures.clicked.connect(self._open_procedure_library_dialog)
        self.btn_control_detail = QPushButton("Dettaglio 5W+1H / Valida...")
        self.btn_control_detail.setToolTip("Ispeziona 5W+1H, tolleranze, procedure e valida il controllo selezionato.")
        self.btn_control_detail.clicked.connect(self._inspect_selected_control)
        tech_buttons.addWidget(self.btn_procedures, 1)
        tech_buttons.addWidget(self.btn_control_detail, 1)
        analyzer_layout.addLayout(tech_buttons)

        analyzer_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.analyzer_box = analyzer_box
        left_layout.addWidget(analyzer_box)

        left_layout.addStretch(1)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        self.summary_label = QLabel("Nessuna anteprima generata. Completa i dati e seleziona «Estrai / Aggiorna anteprima».")
        self.summary_label.setObjectName("checklistSummary")
        self.summary_label.setWordWrap(True)
        right_layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["N.", "Tipo", "Ticket", "Controllo", "Pass", "No pass", "Note"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setWordWrap(True)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked | QAbstractItemView.EditKeyPressed)
        self.setStyleSheet(CHECKLIST_TABLE_QSS)

        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(36)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        self.table.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
        right_layout.addWidget(self.table, 1)

        left_scroll = QScrollArea()
        self.left_scroll = left_scroll
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setMinimumWidth(320)
        left_scroll.setMaximumWidth(430)
        left_scroll.setWidget(left_panel)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([350, 930])

        self._fit_table_columns()

        # La Checklist viene incorporata nella finestra principale della Suite.
        # Una seconda menu bar interna verrebbe visualizzata dentro la scheda
        # (in basso o in posizione anomala). I relativi comandi sono quindi
        # gestiti dalla barra superiore di SuiteMainWindow.
        self.menuBar().hide()

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty

    @staticmethod
    def _safe_int(value: object, default: int) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    def _apply_map_filter_options(self, options: list[str]) -> None:
        current = self.map_filter_combo.currentText().strip() or "Tutti"
        self.map_filter_combo.blockSignals(True)
        try:
            self.map_filter_combo.clear()
            self.map_filter_combo.addItems(options)
            self.map_filter_combo.setCurrentText(current)
        finally:
            self.map_filter_combo.blockSignals(False)
        old_completer = getattr(self, "_map_filter_completer", None)
        completer = QCompleter(options, self.map_filter_combo)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._map_filter_completer = completer
        self.map_filter_combo.setCompleter(completer)
        if old_completer is not None:
            old_completer.deleteLater()

    def _refresh_map_filter_options(self, path: Path | None = None, *, async_load: bool = False) -> None:
        if path is None or not path.exists():
            self._apply_map_filter_options(available_map_filters(None))
            return
        if async_load:
            self._apply_map_filter_options(available_map_filters(None))
            self._start_map_filter_refresh(path)
            return
        self._apply_map_filter_options(available_map_filters(path))

    def _start_map_filter_refresh(self, path: Path) -> None:
        if self._filter_thread is not None and self._filter_thread.isRunning():
            return
        worker = MapFiltersWorker(path)
        thread = QThread()
        worker.moveToThread(thread)
        worker.finished.connect(self._on_map_filters_loaded)
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_map_filter_thread_finished)
        self._filter_thread = thread
        self._filter_worker = worker
        thread.start()

    def _on_map_filters_loaded(self, options: object) -> None:
        self._apply_map_filter_options(list(options))

    def _on_map_filter_thread_finished(self) -> None:
        thread = self._filter_thread
        self._filter_thread = None
        self._filter_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def _apply_sampling_config(self, cfg: RiskSamplingConfig) -> None:
        self.sampling_config = RiskSamplingConfig(
            mode=cfg.mode if cfg.mode in {SAMPLING_MODE_RANDOM, SAMPLING_MODE_RISK_MIXED} else SAMPLING_MODE_RANDOM,
            total_target_count=self.map_count_spin.value(),
            critical_quota=max(0, int(cfg.critical_quota)),
            recurrent_quota=max(0, int(cfg.recurrent_quota)),
            recent_quota=max(0, int(cfg.recent_quota)),
            random_quota=max(0, int(cfg.random_quota)),
            recent_days=max(1, int(cfg.recent_days)),
            random_seed=int(cfg.random_seed) if cfg.random_seed else None,
            include_mandatory_safety=bool(cfg.include_mandatory_safety),
        )
        self.sampling_mode_combo.blockSignals(True)
        try:
            idx = self.sampling_mode_combo.findData(self.sampling_config.mode)
            self.sampling_mode_combo.setCurrentIndex(max(0, idx))
        finally:
            self.sampling_mode_combo.blockSignals(False)
        if self.last_sampling_audit is None:
            mode_label = (
                "Mista basata sul rischio (§17)"
                if self.sampling_config.mode == SAMPLING_MODE_RISK_MIXED
                else "Casuale classica"
            )
            self.sampling_audit_label.setText(f"Modalità campionamento: {mode_label}")

    def _on_sampling_mode_changed(self) -> None:
        self.sampling_config.mode = str(self.sampling_mode_combo.currentData() or SAMPLING_MODE_RANDOM)
        self._save_settings()
        if self.last_sampling_audit is None:
            self._apply_sampling_config(self.sampling_config)

    def _open_sampling_config_dialog(self) -> None:
        self.sampling_config.mode = str(self.sampling_mode_combo.currentData() or SAMPLING_MODE_RANDOM)
        self.sampling_config.total_target_count = self.map_count_spin.value()
        dlg = SamplingConfigDialog(self.sampling_config, self)
        if dlg.exec():
            self._apply_sampling_config(dlg.result_config)
            self._save_settings()

    def _open_procedure_library_dialog(self) -> None:
        dlg = ProcedureLibraryDialog(self.procedure_library.path, self)
        dlg.exec()
        self.procedure_library.load()

    def _load_settings(self) -> None:
        # Mantiene solo le preferenze di estrazione.
        # L'intestazione deve essere sempre pulita a ogni nuovo avvio.
        self.map_count_spin.setValue(self._safe_int(self.settings.value("map_count", 3), 3))
        self.map_filter_combo.setCurrentText(str(self.settings.value("map_filter", "Tutti")))
        saved_period = self._safe_int(self.settings.value("map_period_months", 12), 12)
        period_index = self.map_period_combo.findData(saved_period)
        self.map_period_combo.setCurrentIndex(period_index if period_index >= 0 else self.map_period_combo.findData(12))
        self.map_file_edit.setText(str(self.settings.value("map_file_path", "")))
        raw_sampling = str(self.settings.value("map_sampling_config", "") or "").strip()
        if raw_sampling:
            try:
                parsed = json.loads(raw_sampling)
                if isinstance(parsed, dict):
                    self._apply_sampling_config(
                        RiskSamplingConfig(
                            mode=str(parsed.get("mode", SAMPLING_MODE_RANDOM)),
                            total_target_count=self.map_count_spin.value(),
                            critical_quota=self._safe_int(parsed.get("critical_quota", 1), 1),
                            recurrent_quota=self._safe_int(parsed.get("recurrent_quota", 1), 1),
                            recent_quota=self._safe_int(parsed.get("recent_quota", 1), 1),
                            random_quota=self._safe_int(parsed.get("random_quota", 1), 1),
                            recent_days=self._safe_int(parsed.get("recent_days", 30), 30),
                            random_seed=parsed.get("random_seed"),
                            include_mandatory_safety=bool(parsed.get("include_mandatory_safety", True)),
                        )
                    )
            except Exception:
                self._apply_sampling_config(RiskSamplingConfig())
        configured_map_path = Path(self.map_file_edit.text().strip()) if self.map_file_edit.text().strip() else get_default_map_xlsx_path()
        self._refresh_map_filter_options(configured_map_path, async_load=True)
        # Rimuove eventuali chiavi di configurazione obsolete da QSettings.
        for legacy_key in ("map_source", "jarvis_token", "jarvis_cache_path"):
            self.settings.remove(legacy_key)
        self.operator_edit.clear()
        self.department_edit.clear()
        self.order_number_edit.clear()
        self.date_edit.setDate(QDate.currentDate())

    def _save_settings(self) -> None:
        # I dati di intestazione vengono salvati solo nei file lavoro, non nelle preferenze.
        self.settings.setValue("map_count", self.map_count_spin.value())
        self.settings.setValue("map_filter", self.map_filter_combo.currentText().strip() or "Tutti")
        self.settings.setValue("map_period_months", self._selected_map_period_months())
        self.settings.setValue("map_file_path", self.map_file_edit.text().strip())
        self.sampling_config.mode = str(self.sampling_mode_combo.currentData() or SAMPLING_MODE_RANDOM)
        self.sampling_config.total_target_count = self.map_count_spin.value()
        self.settings.setValue("map_sampling_config", json.dumps(asdict(self.sampling_config), ensure_ascii=False))

    def set_today(self) -> None:
        self.date_edit.setDate(QDate.currentDate())

    def _header_info(self) -> dict[str, str]:
        return {
            "collaudatore": self.operator_edit.text().strip(),
            "reparto": self.department_edit.text().strip(),
            "data": self.date_edit.date().toString("dd/MM/yyyy"),
            "numero_commessa": self.order_number_edit.text().strip(),
        }

    def _selected_map_filter(self) -> str:
        text = self.map_filter_combo.currentText().strip()
        if not text or text.casefold() == "tutti":
            return ""
        return text

    def _selected_map_period_months(self) -> int:
        value = self.map_period_combo.currentData()
        try:
            months = int(value)
        except (TypeError, ValueError):
            months = 12
        # 0 = nessun vincolo temporale.
        return months if months in {0, 1, 3, 6, 12} else 12

    def _collaudo_reference_date(self) -> date:
        selected = self.date_edit.date()
        return date(selected.year(), selected.month(), selected.day())

    def _map_period_label(self) -> str:
        return self.map_period_combo.currentText().strip() or "1 anno"

    def _map_period_description(self) -> str:
        if self._selected_map_period_months() == 0:
            return "nessun vincolo temporale"
        return f"{self._map_period_label()} fino al {self.date_edit.date().toString('dd/MM/yyyy')}"

    def _selected_map_path(self) -> Path:
        path_text = self.map_file_edit.text().strip()
        if path_text:
            return Path(path_text)
        return get_default_map_xlsx_path()

    def browse_map_file(self) -> None:
        start_dir = str(self._downloads_dir())
        current = self.map_file_edit.text().strip()
        if current and Path(current).exists():
            start_dir = str(Path(current).parent)
        path, _ = QFileDialog.getOpenFileName(self, "Scegli file MAP riepilogativo", start_dir, "Excel (*.xlsx)")
        if not path:
            return
        self.map_file_edit.setText(path)
        self._refresh_map_filter_options(Path(path), async_load=True)
        self._save_settings()

    @staticmethod
    def _control_key(text: str) -> str:
        return re.sub(r"\W+", "", str(text).casefold())

    def _update_external_label(self) -> None:
        count = len(self.external_items)
        self.external_count_label.setText(
            f"{count} controllo/i Analyzer pronti per la checklist." if count else "Nessun controllo importato."
        )

    def import_analyzer_controls(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Importa controlli Analyzer",
            str(self._downloads_dir()),
            "Controlli (*.xlsx *.xlsm *.csv *.json)",
        )
        if not path:
            return
        try:
            controls = import_controls(path)
            if not controls:
                raise ValueError("Il file non contiene controlli validi.")
            added = self.add_external_controls(controls, replace=False)
            QMessageBox.information(
                self,
                "Importazione completata",
                f"Controlli letti: {len(controls)}\nNuovi controlli aggiunti: {added}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Errore importazione", str(exc))

    @staticmethod
    def _item_from_record(record: ChecklistRecord) -> ChecklistItem:
        return ChecklistItem(
            text=record.text,
            source=record.source,
            kind=record.kind,
            ticket_number=record.ticket_number,
            ticket_url=record.ticket_url,
            structured=record.structured,
            risk_bucket=record.risk_bucket,
            validation_status=record.validation_status,
            origin_kind=record.origin_kind,
        )

    def add_external_controls(self, controls: list[ExternalControl], *, replace: bool = False) -> int:
        existing = [] if replace else list(self.external_items)
        seen = {self._control_key(item.text) for item in existing}
        added = 0
        for control in controls:
            origin_text = str(control.original).strip()
            fallback_text = str(control.control).strip()
            text = origin_text or fallback_text
            key = self._control_key(text)
            if not text or not key or key in seen:
                continue
            structured_dict = dict(control.structured) if isinstance(control.structured, dict) and control.structured else {}
            if not structured_dict:
                built = build_structured_control(
                    origin_anomaly=text,
                    title=fallback_text or text,
                    machine_config=str(control.machine or ""),
                    occurrences=max(1, int(control.occurrences or 1)),
                    tickets=[control.ticket] if str(control.ticket).strip() else (),
                    procedure_library=self.procedure_library if self.procedure_library.sections else None,
                )
                structured_dict = built.to_dict()
            existing.append(
                ChecklistItem(
                    text=text,
                    source=control.source_label(),
                    kind="ANALYZER",
                    ticket_number=str(control.ticket).strip(),
                    ticket_url="",
                    structured=structured_dict,
                    risk_bucket="Analyzer",
                    validation_status=str(structured_dict.get("validation_status", "") or ""),
                    origin_kind=str(structured_dict.get("origin_kind", ORIGIN_AI_GENERATED) or ORIGIN_AI_GENERATED),
                )
            )
            seen.add(key)
            added += 1
        self.external_items = existing
        self._update_external_label()
        if added:
            self._set_dirty(True)

        if self.current_items:
            previous = self._collect_records()
            records = [record for record in previous if record.kind != "ANALYZER"]
            analyzer_records = [
                ChecklistRecord(
                    item.text,
                    item.source,
                    item.kind,
                    ticket_number=item.ticket_number,
                    ticket_url=item.ticket_url,
                    structured=item.structured,
                    risk_bucket=item.risk_bucket,
                    validation_status=item.validation_status,
                    origin_kind=item.origin_kind,
                )
                for item in self.external_items
            ]
            analyzer_records = self._records_with_saved_state(analyzer_records, previous)
            self._replace_table_section("ANALYZER", analyzer_records, records)
            self.summary_label.setText(
                f"Checklist aggiornata con {len(self.external_items)} controlli importati da Analyzer. "
                "I risultati Pass/No pass già compilati sugli altri controlli sono stati mantenuti."
            )
        return added

    def clear_external_controls(self) -> None:
        if not self.external_items:
            return
        self.external_items = []
        self._update_external_label()
        self._set_dirty(True)
        if self.current_items:
            records = [record for record in self._collect_records() if record.kind != "ANALYZER"]
            self._replace_table_section("ANALYZER", [], records)
            self.summary_label.setText("Controlli Analyzer rimossi dalla checklist corrente.")

    def _start_map_load(self, path: Path, map_filter: str) -> None:
        if self._map_load_thread is not None and self._map_load_thread.isRunning():
            return
        self.preview_btn.setEnabled(False)
        self.summary_label.setText("Caricamento e filtro del file MAP in corso...")
        thread = QThread()
        worker = MapLoadWorker(
            path,
            map_filter,
            reference_date=self._collaudo_reference_date(),
            months_back=self._selected_map_period_months() or None,
        )
        worker.moveToThread(thread)
        worker.finished.connect(self._on_map_load_finished)
        worker.failed.connect(self._on_map_load_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_map_load_thread_finished)
        self._map_load_thread = thread
        self._map_load_worker = worker
        thread.start()

    def _on_map_load_finished(self, result: object) -> None:
        self.preview_btn.setEnabled(True)
        if isinstance(result, tuple) and len(result) == 2:
            candidates, stats = result
            self._map_candidates = list(candidates)
            self._map_population_stats = stats if isinstance(stats, MapPopulationStats) else None
            self.refresh_preview(_loaded_map_pool=[c.item for c in self._map_candidates])
            return
        items = list(result) if isinstance(result, (list, tuple)) else []
        self._map_candidates = [MapPoolCandidate(item=i) for i in items]
        self._map_population_stats = MapPopulationStats(eligible_pool_size=len(items))
        self.refresh_preview(_loaded_map_pool=items)

    def _on_map_load_failed(self, message: str) -> None:
        self.preview_btn.setEnabled(True)
        QMessageBox.critical(self, "Errore lettura MAP", message)

    def _on_map_load_thread_finished(self) -> None:
        thread = self._map_load_thread
        self._map_load_thread = None
        self._map_load_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def refresh_preview(self, *, _loaded_map_pool: list[ChecklistItem] | None = None) -> None:
        try:
            self._save_settings()
            warnings: list[str] = []

            map_filter = self._selected_map_filter()
            mode = str(self.sampling_mode_combo.currentData() or SAMPLING_MODE_RANDOM)
            self.sampling_config.mode = mode
            self.sampling_config.total_target_count = self.map_count_spin.value()

            self.map_pool = []
            map_items: list[ChecklistItem] = []
            safety_items: list[ChecklistItem] = []

            need_map_file = self.map_count_spin.value() > 0 or mode == SAMPLING_MODE_RISK_MIXED
            if need_map_file:
                map_path = self._selected_map_path()
                if _loaded_map_pool is None and map_path.exists():
                    self._start_map_load(map_path, map_filter)
                    return

                if not map_path.exists():
                    self._map_candidates = []
                    self._map_population_stats = None
                    if self.map_count_spin.value() > 0:
                        warnings.append(
                            "Il file MAP interno non è presente. La lista è stata creata senza controlli MAP; "
                            "seleziona un file MAP esterno con Sfoglia per abilitarne l'estrazione."
                        )
                else:
                    pool_items = list(_loaded_map_pool or [])
                    self.map_pool = pool_items
                    if not self._map_candidates and pool_items:
                        self._map_candidates = [MapPoolCandidate(item=i) for i in pool_items]

            self.procedure_library.load()
            filters_meta = {
                "commercial_code": map_filter or "Tutti",
                "period": self._map_period_description(),
            }
            if self._map_candidates or mode == SAMPLING_MODE_RISK_MIXED:
                safety_items, map_items, audit = select_checklist_controls(
                    self._map_candidates,
                    self.sampling_config,
                    population_stats=self._map_population_stats,
                    filters_meta=filters_meta,
                    reference_date=self._collaudo_reference_date(),
                    machine_config=map_filter or self.order_number_edit.text().strip(),
                    external_controls=self.external_items,
                    procedure_library=self.procedure_library if self.procedure_library.sections else None,
                )
                warnings.extend(audit.warnings)
                self.last_sampling_audit = audit
                self.sampling_audit_label.setText(audit.summary_line())
            else:
                self.last_sampling_audit = None
                self.sampling_audit_label.setText("Modalità campionamento: Casuale classica")

            used_keys = {self._control_key(item.text) for item in (safety_items + map_items)}
            external_items = [item for item in self.external_items if self._control_key(item.text) not in used_keys]
            old_records = self._collect_records() if self.current_items else []
            safety_records = self._records_with_saved_state(safety_items, old_records)
            map_records = self._records_with_saved_state(map_items, old_records)
            analyzer_records = self._records_with_saved_state(external_items, old_records)
            all_records = safety_records + map_records + analyzer_records
            self.current_project_path = None
            if self.current_items:
                self._replace_table_section("SICUREZZA", safety_records, map_records + analyzer_records)
                self._replace_table_section("MAP", map_records, safety_records + analyzer_records)
                self._replace_table_section("ANALYZER", analyzer_records, safety_records + map_records)
            else:
                self._apply_records_to_table(all_records)
            self._set_dirty(bool(all_records))

            safety_count = sum(1 for item in self.current_items if item.kind == "SICUREZZA")
            map_count = sum(1 for item in self.current_items if item.kind == "MAP")
            analyzer_count = sum(1 for item in self.current_items if item.kind == "ANALYZER")
            safety_part = f"{safety_count} Sicurezza obbligatori + " if safety_count else ""
            msg = (
                f"Anteprima: {safety_part}{map_count} segnalazioni MAP + "
                f"{analyzer_count} controlli Analyzer = {len(self.current_items)} controlli totali. "
                f"Pool MAP Commercial code '{map_filter or 'Tutti'}': {len(self.map_pool)}. "
                f"Periodo: {self._map_period_description()}."
            )
            if self.last_sampling_audit is not None:
                msg += f"  Seed: {self.last_sampling_audit.seed}."
            if warnings:
                msg += "  Avvisi: " + " | ".join(warnings)

            try:
                autosave_path = self._autosave_work()
                if autosave_path:
                    msg += f"  Autosalvataggio: {autosave_path.name}."
            except Exception as exc:
                msg += f"  Avviso autosalvataggio: {exc}"
            self.summary_label.setText(msg)
        except Exception as exc:
            QMessageBox.critical(self, "Errore", str(exc))

    def _readonly_item(self, value: str, align: Qt.AlignmentFlag | Qt.Alignment = Qt.AlignLeft) -> QTableWidgetItem:
        item = QTableWidgetItem(value)
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setTextAlignment(align)
        return item

    def _check_item(self) -> QTableWidgetItem:
        item = QTableWidgetItem("")
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setTextAlignment(Qt.AlignCenter)
        font = QFont()
        font.setBold(True)
        font.setPointSize(12)
        item.setFont(font)
        item.setForeground(QColor("#111111"))
        item.setData(Qt.UserRole, False)
        return item

    def _section_item(self, title: str, count: int) -> QTableWidgetItem:
        item = QTableWidgetItem(f"{title} ({count})")
        item.setFlags(Qt.ItemIsEnabled)
        item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        font = QFont()
        font.setBold(True)
        item.setFont(font)
        item.setBackground(QColor("#e7e6e6"))
        item.setForeground(QColor("#222222"))
        return item

    def _row_background_for_kind(self, kind: str) -> QColor:
        if kind == "SICUREZZA":
            return QColor("#fef2f2")
        if kind == "MAP":
            return QColor("#fff8ed")
        if kind == "ANALYZER":
            return QColor("#eef7ff")
        return QColor("#ffffff")

    def _apply_row_background(self, row: int, kind: str) -> None:
        background = self._row_background_for_kind(kind)
        for col in range(self.table.columnCount()):
            table_item = self.table.item(row, col)
            if table_item is not None:
                table_item.setBackground(background)

    def _add_section_row(self, row: int, title: str, count: int) -> None:
        self.table.setSpan(row, 0, 1, self.table.columnCount())
        self.table.setItem(row, 0, self._section_item(title, count))
        self.table.setRowHeight(row, 28)
        self.table_row_to_item_index.append(None)

    @staticmethod
    def _record_key(record: ChecklistRecord | ChecklistItem) -> tuple[str, str, str]:
        return (
            str(record.kind).casefold(),
            ChecklistWindow._control_key(record.text),
            str(record.ticket_number).strip(),
        )

    def _records_with_saved_state(
        self, items: Sequence[ChecklistItem | ChecklistRecord], previous: list[ChecklistRecord]
    ) -> list[ChecklistRecord]:
        previous_by_key = {self._record_key(record): record for record in previous}
        records: list[ChecklistRecord] = []
        for item in items:
            saved = previous_by_key.get(self._record_key(item))
            records.append(
                ChecklistRecord(
                    item.text,
                    item.source,
                    item.kind,
                    result=saved.result if saved else getattr(item, "result", ""),
                    note=saved.note if saved else getattr(item, "note", ""),
                    ticket_number=item.ticket_number,
                    ticket_url=item.ticket_url,
                    structured=item.structured if item.structured else (saved.structured if saved else None),
                    risk_bucket=item.risk_bucket or (saved.risk_bucket if saved else ""),
                    validation_status=item.validation_status or (saved.validation_status if saved else ""),
                    origin_kind=item.origin_kind or (saved.origin_kind if saved else ""),
                )
            )
        return records

    def _section_title(self, kind: str) -> str:
        return {
            "SICUREZZA": "CONTROLLI OBBLIGATORI DI SICUREZZA",
            "MAP": "SEGNALAZIONI MAP",
            "ANALYZER": "CONTROLLI IMPORTATI DA ANALYZER",
        }.get(kind, kind)

    def _section_rows(self, kind: str) -> tuple[int, int] | None:
        title = self._section_title(kind)
        start = None
        for row in range(self.table.rowCount()):
            item = self.table.item(row, COL_N)
            if item is not None and item.text().split(" (")[0] == title:
                start = row
                break
        if start is None:
            return None
        end = start + 1
        while end < self.table.rowCount():
            item = self.table.item(end, COL_N)
            if item is not None and item.text().split(" (")[0] in _SECTION_TITLES:
                break
            end += 1
        return start, end

    def _write_data_row(self, row: int, item: ChecklistItem, display_number: int, record: ChecklistRecord | None = None) -> None:
        self.table.setItem(row, COL_N, self._readonly_item(str(display_number), Qt.AlignCenter))
        self.table.setItem(row, COL_KIND, self._readonly_item(item.kind, Qt.AlignCenter))
        ticket_cell = self._readonly_item(item.ticket_number, Qt.AlignCenter)
        ticket_url = item.ticket_url.strip() or build_ticket_url(item.ticket_number)
        if ticket_url:
            font = ticket_cell.font()
            font.setUnderline(True)
            ticket_cell.setFont(font)
            ticket_cell.setForeground(QColor("#0563c1"))
            ticket_cell.setToolTip("Clic per aprire il ticket")
            ticket_cell.setData(Qt.UserRole + 1, ticket_url)
        self.table.setItem(row, COL_TICKET, ticket_cell)
        text_cell = self._readonly_item(item.text)
        tooltip_parts = []
        if item.risk_bucket:
            tooltip_parts.append(f"Selezione: {item.risk_bucket}")
        if item.validation_status:
            tooltip_parts.append(f"Stato: {item.validation_status}")
        if item.origin_kind:
            tooltip_parts.append(f"Origine: {item.origin_kind}")
        if tooltip_parts:
            text_cell.setToolTip(" | ".join(tooltip_parts) + " — Doppio clic per dettaglio 5W+1H")
        self.table.setItem(row, COL_TEXT, text_cell)
        self.table.setItem(row, COL_PASS, self._check_item())
        self.table.setItem(row, COL_NOPASS, self._check_item())
        note_item = QTableWidgetItem(record.note if record else "")
        note_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        self.table.setItem(row, COL_NOTE, note_item)
        self._apply_row_background(row, item.kind)
        if record:
            if record.result == "Pass":
                self._set_result_cell(row, COL_PASS, True)
            elif record.result == "No pass":
                self._set_result_cell(row, COL_NOPASS, True)

    def _refresh_table_mapping(self) -> None:
        self.table_row_to_item_index = []
        display_number = 1
        for row in range(self.table.rowCount()):
            section = self.table.item(row, COL_N)
            if section is not None and section.text().split(" (")[0] in _SECTION_TITLES:
                self.table_row_to_item_index.append(None)
                continue
            kind_item = self.table.item(row, COL_KIND)
            if kind_item is None:
                self.table_row_to_item_index.append(None)
                continue
            kind = kind_item.text()
            candidates = [
                idx for idx, item in enumerate(self.current_items)
                if item.kind == kind and idx not in self.table_row_to_item_index
            ]
            candidates.sort(key=lambda idx: ticket_desc_sort_key(self.current_items[idx].ticket_number), reverse=True)
            idx = candidates[0] if candidates else None
            self.table_row_to_item_index.append(idx)
            if idx is not None:
                self.table.item(row, COL_N).setText(str(display_number))
                display_number += 1

    def _replace_table_section(
        self, kind: str, records: list[ChecklistRecord], other_records: list[ChecklistRecord]
    ) -> None:
        """Replace only one visual section, preserving widgets in all other sections."""
        ordered_records = records
        items = [self._item_from_record(r) for r in ordered_records]
        self.current_items = [self._item_from_record(r) for r in (other_records + records)]
        self.table.blockSignals(True)
        try:
            section = self._section_rows(kind)
            if section is None:
                if not items:
                    return
                insert_at = self.table.rowCount()
                group_order = ("SICUREZZA", "MAP", "ANALYZER")
                kind_position = group_order.index(kind)
                for candidate_kind in group_order[kind_position + 1:]:
                    found = self._section_rows(candidate_kind)
                    if found:
                        insert_at = found[0]
                        break
                self.table.insertRow(insert_at)
                self.table.setSpan(insert_at, 0, 1, self.table.columnCount())
                self.table.setItem(insert_at, 0, self._section_item(self._section_title(kind), len(items)))
                section = (insert_at, insert_at + 1)
            start, end = section
            old_data_count = end - start - 1
            new_data_count = len(items)
            for row in range(start + old_data_count, start + new_data_count, -1):
                self.table.removeRow(row)
            for _ in range(new_data_count - old_data_count):
                self.table.insertRow(end)
            if not items:
                self.table.removeRow(start)
            else:
                self.table.item(start, 0).setText(f"{self._section_title(kind)} ({len(items)})")
                sorted_pairs = list(enumerate(ordered_records))
                sorted_pairs.sort(key=lambda pair: ticket_desc_sort_key(pair[1].ticket_number), reverse=True)
                for offset, (index, record) in enumerate(sorted_pairs, start=1):
                    self._write_data_row(start + offset, items[index], 0, record)
            self._refresh_table_mapping()
        finally:
            self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._fit_table_columns()
        self._update_checklist_summary()

    def _populate_table(self, items: list[ChecklistItem]) -> None:
        self.table.blockSignals(True)
        try:
            self.table.clearSpans()
            self.table_row_to_item_index = []

            groups = [
                ("SICUREZZA", "CONTROLLI OBBLIGATORI DI SICUREZZA"),
                ("MAP", "SEGNALAZIONI MAP"),
                ("ANALYZER", "CONTROLLI IMPORTATI DA ANALYZER"),
            ]
            grouped_indices: list[tuple[str, str, list[int]]] = []
            for kind, title in groups:
                indices = [idx for idx, item in enumerate(items) if item.kind == kind]
                # Visualizza prima i ticket piu recenti. L'ordinamento viene applicato
                # alla sola vista: gli indici continuano a puntare agli elementi originali,
                # quindi esiti e note restano associati alla riga corretta.
                indices.sort(key=lambda idx: ticket_desc_sort_key(items[idx].ticket_number), reverse=True)
                if indices:
                    grouped_indices.append((kind, title, indices))

            total_rows = sum(len(indices) + 1 for _, _, indices in grouped_indices)
            self.table.setRowCount(total_rows)

            row = 0
            display_number = 1
            for _kind, title, indices in grouped_indices:
                self._add_section_row(row, title, len(indices))
                row += 1
                for item_index in indices:
                    item = items[item_index]
                    self.table_row_to_item_index.append(item_index)
                    self._write_data_row(row, item, display_number, None)
                    row += 1
                    display_number += 1
        finally:
            self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._fit_table_columns()
        self._update_checklist_summary()

    def _apply_records_to_table(self, records: list[ChecklistRecord]) -> None:
        self.current_items = [self._item_from_record(record) for record in records]
        self._populate_table(self.current_items)
        self.table.blockSignals(True)
        try:
            for row, item_index in enumerate(self.table_row_to_item_index):
                if item_index is None:
                    continue
                record = records[item_index]
                if record.result == "Pass":
                    self._set_result_cell(row, COL_PASS, True)
                    self._set_result_cell(row, COL_NOPASS, False)
                elif record.result == "No pass":
                    self._set_result_cell(row, COL_PASS, False)
                    self._set_result_cell(row, COL_NOPASS, True)
                note_item = self.table.item(row, COL_NOTE)
                if note_item is not None:
                    note_item.setText(record.note)
        finally:
            self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._fit_table_columns()
        self._update_checklist_summary()

    def _fit_table_columns(self) -> None:
        if not hasattr(self, "table"):
            return
        viewport_width = max(self.table.viewport().width(), 820)
        self.table.resizeColumnsToContents()

        self.table.setColumnWidth(COL_N, max(44, min(62, self.table.columnWidth(COL_N) + 8)))
        self.table.setColumnWidth(COL_KIND, max(62, min(86, self.table.columnWidth(COL_KIND) + 8)))
        self.table.setColumnWidth(COL_TICKET, max(72, min(105, self.table.columnWidth(COL_TICKET) + 8)))
        self.table.setColumnWidth(COL_PASS, max(58, min(70, self.table.columnWidth(COL_PASS) + 8)))
        self.table.setColumnWidth(COL_NOPASS, max(76, min(92, self.table.columnWidth(COL_NOPASS) + 8)))

        static_width = (
            self.table.columnWidth(COL_N)
            + self.table.columnWidth(COL_KIND)
            + self.table.columnWidth(COL_TICKET)
            + self.table.columnWidth(COL_PASS)
            + self.table.columnWidth(COL_NOPASS)
            + 30
        )
        available = max(520, viewport_width - static_width)
        note_content_width = self.table.columnWidth(COL_NOTE)
        note_width = max(170, min(340, note_content_width + 28, int(available * 0.32)))
        control_width = max(390, available - note_width)
        self.table.setColumnWidth(COL_TEXT, control_width)
        self.table.setColumnWidth(COL_NOTE, note_width)

    def refresh_layout(self) -> None:
        """Ripristina le dimensioni minime dopo ogni riapertura della scheda."""
        for field in (
            self.operator_edit,
            self.department_edit,
            self.date_edit,
            self.order_number_edit,
            self.map_filter_combo,
            self.map_period_combo,
            self.map_file_edit,
        ):
            field.setMinimumHeight(28)
            field.updateGeometry()

        for box in (self.header_box, self.map_box, self.analyzer_box):
            box.updateGeometry()

        self.left_panel.updateGeometry()
        self.left_scroll.updateGeometry()
        sizes = self.splitter.sizes()
        if not sizes or sizes[0] < 320:
            total = max(sum(sizes), self.width() - 24) if sizes else max(self.width() - 24, 1000)
            self.splitter.setSizes([350, max(650, total - 350)])
        self._fit_table_columns()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self.refresh_layout)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_table_columns()

    def _set_result_cell(self, row: int, column: int, checked: bool) -> None:
        cell = self.table.item(row, column)
        if cell is None:
            return
        cell.setData(Qt.UserRole, checked)
        cell.setText("X" if checked else "")
        if checked and column == COL_PASS:
            cell.setBackground(QColor("#d9f2e3"))
            cell.setForeground(QColor("#176b3a"))
        elif checked and column == COL_NOPASS:
            cell.setBackground(QColor("#fde2e0"))
            cell.setForeground(QColor("#a12622"))
        else:
            kind = self.table.item(row, COL_KIND)
            background = self._row_background_for_kind(kind.text()) if kind else QColor("#ffffff")
            cell.setBackground(background)
            cell.setForeground(QColor("#111111"))

    def _is_result_cell_checked(self, row: int, column: int) -> bool:
        cell = self.table.item(row, column)
        if cell is None:
            return False
        return bool(cell.data(Qt.UserRole))

    def _on_table_cell_clicked(self, row: int, column: int) -> None:
        if column == COL_TICKET:
            # Il numero ticket e un collegamento operativo: un singolo clic apre il ticket.
            self._open_ticket_row(row, show_warning=False)
            return
        if column not in (COL_PASS, COL_NOPASS):
            return
        if row >= len(self.table_row_to_item_index) or self.table_row_to_item_index[row] is None:
            return

        currently_checked = self._is_result_cell_checked(row, column)
        other_col = COL_NOPASS if column == COL_PASS else COL_PASS

        self.table.blockSignals(True)
        try:
            self._set_result_cell(row, column, not currently_checked)
            if not currently_checked:
                self._set_result_cell(row, other_col, False)
        finally:
            self.table.blockSignals(False)
        self._set_dirty(True)
        self._update_checklist_summary()

    def _on_table_cell_double_clicked(self, row: int, column: int) -> None:
        if column in (COL_NOTE, COL_PASS, COL_NOPASS, COL_TICKET):
            return
        if 0 <= row < len(self.table_row_to_item_index) and self.table_row_to_item_index[row] is not None:
            self._inspect_control_row(row)

    def _inspect_selected_control(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.table_row_to_item_index) or self.table_row_to_item_index[row] is None:
            QMessageBox.information(
                self,
                "Dettaglio controllo",
                "Seleziona prima una riga controllo nella checklist.",
            )
            return
        self._inspect_control_row(row)

    def _inspect_control_row(self, row: int) -> None:
        item_index = self.table_row_to_item_index[row]
        if item_index is None or item_index >= len(self.current_items):
            return
        item = self.current_items[item_index]
        self.procedure_library.load()
        if isinstance(item.structured, dict) and item.structured:
            ctrl = StructuredControl.from_dict(item.structured)
        else:
            ctrl = build_structured_control(
                origin_anomaly=item.text,
                machine_config=self._selected_map_filter() or self.order_number_edit.text().strip(),
                category="Sicurezza" if item.kind == "SICUREZZA" else "",
                tickets=[item.ticket_number] if item.ticket_number else (),
                procedure_library=self.procedure_library if self.procedure_library.sections else None,
            )

        dlg = StructuredControlDialog(
            ctrl,
            default_operator=self.operator_edit.text().strip(),
            editable=True,
            parent=self,
        )
        if not dlg.exec():
            return

        updated = dlg.result_control
        updated_dict = updated.to_dict()
        new_text = (
            updated.compact_text()
            if item.kind == "SICUREZZA"
            else (updated.origin_anomaly.strip() or item.text)
        )
        new_item = ChecklistItem(
            text=new_text,
            source=item.source,
            kind=item.kind,
            ticket_number=", ".join(updated.map_tickets) if updated.map_tickets else item.ticket_number,
            ticket_url=item.ticket_url,
            structured=updated_dict,
            risk_bucket=item.risk_bucket,
            validation_status=updated.validation_status,
            origin_kind=updated.origin_kind,
        )
        self.current_items[item_index] = new_item
        if item.kind == "ANALYZER":
            target_key = self._control_key(item.text)
            self.external_items = [
                new_item if self._control_key(ext.text) == target_key else ext
                for ext in self.external_items
            ]

        self.table.blockSignals(True)
        try:
            text_cell = self.table.item(row, COL_TEXT)
            if text_cell is not None:
                text_cell.setText(new_item.text)
                tooltip_parts = []
                if new_item.risk_bucket:
                    tooltip_parts.append(f"Selezione: {new_item.risk_bucket}")
                if new_item.validation_status:
                    tooltip_parts.append(f"Stato: {new_item.validation_status}")
                if new_item.origin_kind:
                    tooltip_parts.append(f"Origine: {new_item.origin_kind}")
                if tooltip_parts:
                    text_cell.setToolTip(" | ".join(tooltip_parts) + " — Doppio clic per dettaglio 5W+1H")
        finally:
            self.table.blockSignals(False)
        self.table.resizeRowsToContents()
        self._set_dirty(True)
        self._update_checklist_summary()

    def _update_checklist_summary(self) -> None:
        totals = {"SICUREZZA": 0, "MAP": 0, "ANALYZER": 0}
        passed = failed = 0
        for row in range(self.table.rowCount()):
            kind_cell = self.table.item(row, COL_KIND)
            if kind_cell is None:
                continue
            kind = kind_cell.text()
            totals[kind] = totals.get(kind, 0) + 1
            passed += int(self._is_result_cell_checked(row, COL_PASS))
            failed += int(self._is_result_cell_checked(row, COL_NOPASS))
        total = sum(totals.values())
        pending = total - passed - failed
        if not total:
            self.summary_label.setText("Nessuna anteprima generata. Completa i dati e seleziona «Estrai / Aggiorna anteprima».")
            return
        parts = [f"{total} controlli"]
        if totals.get("SICUREZZA", 0):
            parts.append(f"{totals['SICUREZZA']} Sicurezza")
        parts.extend([
            f"{totals['MAP']} MAP",
            f"{totals['ANALYZER']} Analyzer",
            f"{passed} Pass",
            f"{failed} No pass",
            f"{pending} da verificare",
        ])
        self.summary_label.setText("  ·  ".join(parts))

    def _ticket_url_for_row(self, row: int) -> str:
        # The link belongs to the visible cell, not to the row's position in
        # current_items: section refreshes can reorder/rebuild rows independently.
        ticket_cell = self.table.item(row, COL_TICKET) if row >= 0 else None
        if ticket_cell is not None:
            cell_url = str(ticket_cell.data(Qt.UserRole + 1) or "").strip()
            if cell_url:
                return cell_url
            cell_number = ticket_cell.text().strip()
            if cell_number:
                return build_ticket_url(cell_number)
        if row < 0 or row >= len(self.table_row_to_item_index):
            return ""
        item_index = self.table_row_to_item_index[row]
        if item_index is None or item_index >= len(self.current_items):
            return ""
        item = self.current_items[item_index]
        return item.ticket_url.strip() or build_ticket_url(item.ticket_number)

    def _open_ticket_row(self, row: int, *, show_warning: bool = True) -> bool:
        url = self._ticket_url_for_row(row)
        if not url:
            if show_warning:
                QMessageBox.warning(
                    self,
                    "Ticket MAP",
                    "La riga selezionata non contiene un numero ticket valido.",
                )
            return False
        qurl = QUrl(url)
        if qurl.scheme().lower() not in {"http", "https"}:
            QMessageBox.warning(
                self,
                "Ticket MAP",
                f"Collegamento non consentito per motivi di sicurezza:\n{url}",
            )
            return False
        if not QDesktopServices.openUrl(qurl):
            QMessageBox.critical(self, "Ticket MAP", f"Impossibile aprire il collegamento:\n{url}")
            return False
        return True

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item is not None and item.column() == COL_NOTE:
            self._set_dirty(True)

    def _ensure_preview(self) -> bool:
        if not self.current_items:
            self.refresh_preview()
        return bool(self.current_items)

    def _collect_records(self) -> list[ChecklistRecord]:
        records: list[ChecklistRecord] = []
        for row, item_index in enumerate(self.table_row_to_item_index):
            if item_index is None:
                continue
            item = self.current_items[item_index]
            pass_item = self.table.item(row, COL_PASS)
            nopass_item = self.table.item(row, COL_NOPASS)
            note_item = self.table.item(row, COL_NOTE)
            result = ""
            if pass_item and bool(pass_item.data(Qt.UserRole)):
                result = "Pass"
            elif nopass_item and bool(nopass_item.data(Qt.UserRole)):
                result = "No pass"
            note = note_item.text().strip() if note_item else ""
            records.append(
                ChecklistRecord(
                    item.text,
                    item.source,
                    item.kind,
                    result=result,
                    note=note,
                    ticket_number=item.ticket_number,
                    ticket_url=item.ticket_url,
                    structured=item.structured,
                    risk_bucket=item.risk_bucket,
                    validation_status=item.validation_status,
                    origin_kind=item.origin_kind,
                )
            )
        return records

    def _downloads_dir(self) -> Path:
        location = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if location:
            return Path(location)
        fallback = Path.home() / "Downloads"
        return fallback if fallback.exists() else Path.home()

    def _safe_stem(self, value: str, fallback: str = "collaudo") -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", value.strip())
        cleaned = cleaned.strip("_")
        return cleaned or fallback

    def _default_export_name(self, suffix: str) -> str:
        stem = self._safe_stem(self.order_number_edit.text(), "collaudo")
        return f"checklist_{stem}.{suffix}"

    def _default_project_name(self) -> str:
        stem = self._safe_stem(self.order_number_edit.text(), "collaudo")
        return f"checklist_lavoro_{stem}.rcl.json"

    def _default_export_path(self, suffix: str) -> str:
        return str(self._downloads_dir() / self._default_export_name(suffix))

    def _default_project_path(self) -> str:
        return str(self._downloads_dir() / self._default_project_name())

    def _open_pdf(self, pdf_path: str | Path) -> None:
        path = Path(pdf_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"File PDF non trovato: {path}")
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            raise RuntimeError("Impossibile aprire il PDF con il programma predefinito.")

    def _persistent_print_path(self) -> Path:
        target = Path(self._default_export_path("pdf"))
        if not target.exists():
            return target
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return target.with_name(f"{target.stem}_{timestamp}{target.suffix}")

    def save_pdf(self) -> None:
        if not self._ensure_preview():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Salva check list PDF finale", self._default_export_path("pdf"), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        self._start_pdf_export(Path(path), for_print=False)

    def print_pdf(self) -> None:
        if not self._ensure_preview():
            return
        self._start_pdf_export(self._persistent_print_path(), for_print=True)

    def _start_pdf_export(self, target: Path, *, for_print: bool) -> None:
        if self._pdf_thread is not None:
            QMessageBox.information(self, "Esportazione PDF", "Una generazione PDF è già in corso, attendere il completamento.")
            return
        # I dati della tabella si leggono qui (thread GUI); il worker riceve solo copie.
        audit_payload = self.last_sampling_audit.to_dict() if self.last_sampling_audit is not None else None
        seed_val = self.last_sampling_audit.seed if self.last_sampling_audit is not None else None
        worker = PdfExportWorker(
            self._collect_records(),
            target,
            dict(self._header_info()),
            sampling_audit=audit_payload,
            seed=seed_val,
        )
        thread = QThread()
        worker.moveToThread(thread)
        # Slot legati a self (thread GUI): Qt usa una connessione accodata, mai lambda nel thread worker.
        worker.finished.connect(self._on_pdf_export_finished)
        worker.failed.connect(self._on_pdf_export_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_pdf_thread_finished)
        self._pdf_thread = thread
        self._pdf_worker = worker
        self._pdf_for_print = for_print
        self.summary_label.setText("Generazione PDF in corso...")
        QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        thread.start()

    def _on_pdf_thread_finished(self) -> None:
        QApplication.restoreOverrideCursor()
        thread = self._pdf_thread
        self._pdf_thread = None
        self._pdf_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def _on_pdf_export_finished(self, pdf_path: str) -> None:
        self.summary_label.setText(f"PDF creato: {pdf_path}")
        try:
            self._open_pdf(pdf_path)
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Errore apertura PDF",
                f"Il PDF è stato creato ma non è stato possibile aprirlo.\n\nFile: {pdf_path}\nDettaglio: {exc}",
            )
            return
        if self._pdf_for_print:
            QMessageBox.information(
                self,
                "PDF pronto per la stampa",
                "Il PDF è stato salvato nella cartella Download e aperto normalmente.\n"
                "Il lettore resterà aperto: usa il comando Stampa del lettore PDF (ad esempio Ctrl+P).\n\n"
                f"File:\n{pdf_path}",
            )
        else:
            QMessageBox.information(
                self,
                "Esportazione completata",
                f"File creato e aperto con il lettore PDF predefinito:\n{pdf_path}",
            )

    def _on_pdf_export_failed(self, message: str) -> None:
        self.summary_label.setText("Generazione PDF non riuscita.")
        title = "Errore apertura PDF" if self._pdf_for_print else "Errore esportazione PDF"
        QMessageBox.critical(self, title, f"Non sono riuscito a creare il PDF.\n\nDettaglio: {message}")

    def wait_for_background_tasks(self, timeout_ms: int = 5000) -> None:
        """Attende i thread ancora attivi prima della chiusura dell'applicazione."""
        for thread in (self._pdf_thread, self._map_load_thread, self._filter_thread):
            if thread is not None and not thread.isFinished():
                thread.quit()
                thread.wait(timeout_ms)

    def _project_payload(self) -> dict[str, Any]:
        serialized_items: list[dict[str, Any]] = []
        for record in self._collect_records():
            entry: dict[str, Any] = {
                "text": record.text,
                "source": record.source,
                "kind": record.kind,
                "ticket_number": record.ticket_number,
                "ticket_url": record.ticket_url,
                "result": record.result,
                "pass": record.result == "Pass",
                "nopass": record.result == "No pass",
                "note": record.note,
            }
            if record.structured:
                entry["structured"] = dict(record.structured)
            if record.risk_bucket:
                entry["risk_bucket"] = record.risk_bucket
            if record.validation_status:
                entry["validation_status"] = record.validation_status
            if record.origin_kind:
                entry["origin_kind"] = record.origin_kind
            serialized_items.append(entry)

        payload: dict[str, Any] = {
            "version": PROJECT_VERSION,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "header": self._header_info(),
            "map_count": self.map_count_spin.value(),
            "map_filter": self.map_filter_combo.currentText().strip() or "Tutti",
            "map_period_months": self._selected_map_period_months(),
            "map_file_path": self.map_file_edit.text().strip(),
            "sampling_config": asdict(self.sampling_config),
            "items": serialized_items,
        }
        if self.last_sampling_audit is not None:
            payload["sampling_audit"] = self.last_sampling_audit.to_dict()
        return payload

    def _autosave_dir(self) -> Path:
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        base = Path(location) if location else (Path.home() / ".collaudo_suite")
        return base / "autosave"

    def _autosave_project_path(self) -> Path:
        stem = self._safe_stem(self.order_number_edit.text(), "collaudo")
        return self._autosave_dir() / f"checklist_autosave_{stem}.rcl.json"

    def _write_project_payload(self, target: Path) -> Path:
        """Write project data atomically to reduce corruption risk."""
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(
            json.dumps(self._project_payload(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(target)
        return target

    def _autosave_work(self) -> Path | None:
        if not self.current_items:
            return None
        target = self._write_project_payload(self._autosave_project_path())
        self.last_autosave_path = target
        return target

    def autosave_on_exit(self) -> Path | None:
        """Persist the latest checklist state without changing manual-save path."""
        try:
            return self._autosave_work()
        except Exception as exc:
            print(f"Errore autosalvataggio in uscita: {exc}", file=sys.stderr)
            return None

    def closeEvent(self, event) -> None:
        self.autosave_on_exit()
        self._save_settings()
        self.wait_for_background_tasks()
        event.accept()

    @staticmethod
    def _ensure_project_extension(path: str) -> str:
        if path.lower().endswith((".rcl.json", ".json")):
            return path
        return path + ".rcl.json"

    def _save_work_to(self, target: Path, *, show_confirmation: bool) -> bool:
        try:
            saved_path = self._write_project_payload(target)
            self.current_project_path = saved_path
            self._set_dirty(False)
            self.summary_label.setText(f"Lavoro salvato: {saved_path}")
            if show_confirmation:
                QMessageBox.information(self, "Lavoro salvato", f"File creato:\n{saved_path}")
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Errore salvataggio lavoro", str(exc))
            return False

    def save_work(self) -> None:
        """Salva sul file corrente; al primo salvataggio richiede il nome."""
        if not self._ensure_preview():
            return
        if self.current_project_path is None:
            self.save_work_as()
            return
        self._save_work_to(self.current_project_path, show_confirmation=False)

    def save_work_as(self) -> None:
        """Richiede sempre un nuovo nome e lo imposta come file corrente."""
        if not self._ensure_preview():
            return
        start_path = str(self.current_project_path) if self.current_project_path else self._default_project_path()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Salva lavoro con nome",
            start_path,
            "Lavoro checklist (*.rcl.json);;JSON (*.json)",
        )
        if not path:
            return
        target = Path(self._ensure_project_extension(path))
        self._save_work_to(target, show_confirmation=True)

    def load_work(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Apri lavoro", str(self._downloads_dir()), "Lavoro checklist (*.rcl.json *.json)")
        if not path:
            return
        try:
            source = Path(path)
            data = json.loads(source.read_text(encoding="utf-8"))
            header = data.get("header", {}) if isinstance(data, dict) else {}
            self.operator_edit.setText(str(header.get("collaudatore", "")))
            self.department_edit.setText(str(header.get("reparto", "")))
            date_value = str(header.get("data", ""))
            parsed_date = QDate.fromString(date_value, "dd/MM/yyyy")
            if parsed_date.isValid():
                self.date_edit.setDate(parsed_date)
            self.order_number_edit.setText(str(header.get("numero_commessa", header.get("tipo_macchina", ""))))
            self.map_count_spin.setValue(int(data.get("map_count", self.map_count_spin.value())))
            self.map_filter_combo.setCurrentText(str(data.get("map_filter", self.map_filter_combo.currentText() or "Tutti")))
            saved_period = int(data.get("map_period_months", self._selected_map_period_months()))
            period_index = self.map_period_combo.findData(saved_period)
            if period_index >= 0:
                self.map_period_combo.setCurrentIndex(period_index)
            self.map_file_edit.setText(str(data.get("map_file_path", "")))

            raw_sc = data.get("sampling_config")
            if isinstance(raw_sc, dict):
                self._apply_sampling_config(
                    RiskSamplingConfig(
                        mode=str(raw_sc.get("mode", SAMPLING_MODE_RANDOM)),
                        total_target_count=self.map_count_spin.value(),
                        critical_quota=self._safe_int(raw_sc.get("critical_quota", 1), 1),
                        recurrent_quota=self._safe_int(raw_sc.get("recurrent_quota", 1), 1),
                        recent_quota=self._safe_int(raw_sc.get("recent_quota", 1), 1),
                        random_quota=self._safe_int(raw_sc.get("random_quota", 1), 1),
                        recent_days=self._safe_int(raw_sc.get("recent_days", 30), 30),
                        random_seed=raw_sc.get("random_seed"),
                        include_mandatory_safety=bool(raw_sc.get("include_mandatory_safety", True)),
                    )
                )

            raw_audit = data.get("sampling_audit")
            if isinstance(raw_audit, dict) and raw_audit:
                self.last_sampling_audit = SamplingAudit(
                    mode=str(raw_audit.get("mode", SAMPLING_MODE_RANDOM)),
                    seed=self._safe_int(raw_audit.get("seed", 0), 0),
                    dataset_version=str(raw_audit.get("dataset_version", "N/D")),
                    filters=dict(raw_audit.get("filters") or {}),
                    population=dict(raw_audit.get("population") or {}),
                    warnings=list(raw_audit.get("warnings") or []),
                )
                self.sampling_audit_label.setText(self.last_sampling_audit.summary_line())
            else:
                self.last_sampling_audit = None

            records: list[ChecklistRecord] = []
            for raw in data.get("items", []):
                if not isinstance(raw, dict):
                    continue
                text = str(raw.get("text", "")).strip()
                if not text:
                    continue
                kind = str(raw.get("kind", "MAP")).strip() or "MAP"
                if kind not in {"SICUREZZA", "MAP", "ANALYZER"}:
                    continue
                source_label = str(raw.get("source", ""))
                ticket_number = str(raw.get("ticket_number", raw.get("ticket", "")))
                ticket_url = str(raw.get("ticket_url", ""))
                result = str(raw.get("result", ""))
                if not result:
                    if bool(raw.get("pass", False)):
                        result = "Pass"
                    elif bool(raw.get("nopass", False)):
                        result = "No pass"
                if result not in {"", "Pass", "No pass"}:
                    result = ""
                note = str(raw.get("note", ""))
                raw_structured = raw.get("structured")
                structured_map = raw_structured if isinstance(raw_structured, dict) else None
                if kind in {"ANALYZER", "MAP"} and structured_map:
                    origin_txt = str(structured_map.get("origin_anomaly", "") or "").strip()
                    if origin_txt:
                        text = origin_txt
                records.append(
                    ChecklistRecord(
                        text,
                        source_label,
                        kind,
                        result=result,
                        note=note,
                        ticket_number=ticket_number,
                        ticket_url=ticket_url,
                        structured=structured_map,
                        risk_bucket=str(raw.get("risk_bucket", "") or ""),
                        validation_status=str(raw.get("validation_status", "") or ""),
                        origin_kind=str(raw.get("origin_kind", "") or ""),
                    )
                )
            if not records:
                raise ValueError("Il file lavoro non contiene controlli validi.")

            self.external_items = [
                self._item_from_record(record)
                for record in records if record.kind == "ANALYZER"
            ]
            self._update_external_label()
            self._save_settings()
            self.current_project_path = source
            self._apply_records_to_table(records)
            self._set_dirty(False)
            safety_count = sum(1 for r in records if r.kind == "SICUREZZA")
            map_count = sum(1 for r in records if r.kind == "MAP")
            analyzer_count = sum(1 for r in records if r.kind == "ANALYZER")
            safety_part = f"{safety_count} Sicurezza + " if safety_count else ""
            self.summary_label.setText(
                f"Lavoro caricato: {safety_part}{map_count} segnalazioni MAP + "
                f"{analyzer_count} controlli Analyzer = {len(records)} controlli totali. File: {source}"
            )
        except Exception as exc:
            QMessageBox.critical(self, "Errore apertura lavoro", str(exc))

    def show_internal_info(self) -> None:
        try:
            map_path = self._selected_map_path()
            text = (
                f"File segnalazioni MAP in uso:\n{map_path}\n\n"
                "Le segnalazioni MAP sono filtrate sul Commercial code e sul periodo scelti in GUI, "
                "poi estratte in modalità Casuale classica oppure Mista basata sul rischio (§17) "
                "con tracciamento di seed, versione dataset e popolazione.\n"
                "Il numero presente nella colonna Ticket/Numero Ticket viene importato e mostrato nella colonna Ticket.\n\n"
            )
        except Exception:
            text = "File interni non disponibili."
        QMessageBox.information(self, "Info file interni", text)
