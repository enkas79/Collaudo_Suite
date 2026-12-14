"""Dialoghi PySide6 per controlli strutturati (§15), procedure tecniche (§16) e criteri campionamento MAP (§17).

Autore: Enrico Martini
Versione iniziale: 0.0.1
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .procedures import SUPPORTED_PROCEDURE_EXTENSIONS, ProcedureSection, TechnicalProcedureLibrary
from .sampling import SAMPLING_MODE_RANDOM, SAMPLING_MODE_RISK_MIXED, RiskSamplingConfig
from .structured_controls import (
    ORIGIN_OPERATOR_VALIDATED,
    StructuredControl,
)


class ProcedureImportWorker(QObject):
    """Analizza e importa documenti tecnici fuori dal main thread GUI (§16)."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        library_path: Path,
        doc_path: Path,
        *,
        approved: bool,
        metadata_overrides: dict[str, str],
    ) -> None:
        super().__init__()
        self.library_path = library_path
        self.doc_path = doc_path
        self.approved = approved
        self.metadata_overrides = metadata_overrides

    def run(self) -> None:
        try:
            lib = TechnicalProcedureLibrary(self.library_path)
            imported = lib.import_document(
                self.doc_path,
                approved=self.approved,
                metadata_overrides=self.metadata_overrides,
            )
            self.finished.emit(imported)
        except Exception as exc:
            self.failed.emit(str(exc))


class StructuredControlDialog(QDialog):
    """Ispezione, modifica e validazione operatore di un controllo strutturato (§15, §16)."""

    def __init__(
        self,
        control: StructuredControl,
        *,
        default_operator: str = "",
        editable: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Dettaglio controllo strutturato — {control.control_id or 'Nuovo'}")
        self.resize(840, 720)
        self.setMinimumSize(680, 560)
        self._control = StructuredControl.from_dict(control.to_dict())
        self._default_operator = default_operator.strip()
        self._editable = editable
        self._build_ui()

    @property
    def result_control(self) -> StructuredControl:
        return self._control

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        banner = QLabel(
            f"ID: {self._control.control_id}  |  Origine: {self._control.origin_kind}  |  "
            f"Stato: {self._control.validation_status}"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet("font-weight: 700; padding: 6px 8px; background: #eef4f8; border: 1px solid #cbd5e1; border-radius: 4px;")
        root.addWidget(banner)

        if self._control.safety_warning:
            warn_lbl = QLabel(self._control.safety_warning)
            warn_lbl.setWordWrap(True)
            warn_lbl.setStyleSheet("color: #7f1d1d; background: #fee2e2; border: 1px solid #fca5a5; padding: 8px; border-radius: 4px; font-weight: 600;")
            root.addWidget(warn_lbl)

        if self._control.conflicts:
            conf_lbl = QLabel("CONFLITTI TRA FONTI TECNICHE:\n- " + "\n- ".join(self._control.conflicts))
            conf_lbl.setWordWrap(True)
            conf_lbl.setStyleSheet("color: #78350f; background: #fef3c7; border: 1px solid #fcd34d; padding: 8px; border-radius: 4px;")
            root.addWidget(conf_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        form_host = QWidget()
        form = QFormLayout(form_host)
        form.setSpacing(6)

        self.edits: dict[str, QLineEdit | QTextEdit] = {}
        line_specs = [
            ("title", "Titolo:", self._control.title),
            ("machine_config", "Macchina e configurazione:", self._control.machine_config),
            ("component", "Componente:", self._control.component),
            ("origin_anomaly", "Anomalia di origine:", self._control.origin_anomaly),
            ("who_role", "WHO – Responsabile:", self._control.who_role),
            ("when_phase", "WHEN – Fase di esecuzione:", self._control.when_phase),
            ("where_location", "WHERE – Posizione / componente:", self._control.where_location),
            ("test_conditions", "Condizioni di prova:", self._control.test_conditions),
            ("instrumentation", "Strumentazione:", self._control.instrumentation),
            ("unit_of_measure", "Unità di misura:", self._control.unit_of_measure),
            ("tolerance", "Tolleranza:", self._control.tolerance),
            ("acceptance_criteria", "Criterio di accettazione:", self._control.acceptance_criteria),
            ("required_evidence", "Evidenza richiesta:", self._control.required_evidence),
            ("reference_procedure", "Procedura tecnica di rif.:", self._control.reference_procedure),
            ("reference_revision", "Revisione doc. rif.:", self._control.reference_revision),
            ("map_tickets", "Ticket MAP associati:", ", ".join(self._control.map_tickets)),
            ("anomaly_frequency", "Frequenza anomalia:", self._control.anomaly_frequency),
            ("criticality", "Criticità:", self._control.criticality),
        ]
        multiline_specs = [
            ("what_check", "WHAT – Cosa verificare:", self._control.what_check),
            ("why_check", "WHY – Perché eseguire il controllo:", self._control.why_check),
            ("how_method", "HOW – Modalità di verifica:", self._control.how_method),
            ("validation_notes", "Note validazione operatore:", self._control.validation_notes),
        ]

        for key, label, val in line_specs:
            ed = QLineEdit(str(val or ""))
            ed.setReadOnly(not self._editable)
            self.edits[key] = ed
            form.addRow(label, ed)

        for key, label, val in multiline_specs:
            te = QTextEdit(str(val or ""))
            te.setFixedHeight(64)
            te.setReadOnly(not self._editable)
            self.edits[key] = te
            form.addRow(label, te)

        scroll.setWidget(form_host)
        root.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        if self._editable:
            btn_validate = QPushButton("Valida e salva come controllo operatore")
            btn_validate.clicked.connect(self._accept_as_validated)
            buttons.addWidget(btn_validate)
            btn_save = QPushButton("Salva modifiche")
            btn_save.clicked.connect(self._accept_changes)
            buttons.addWidget(btn_save)
        btn_close = QPushButton("Chiudi" if not self._editable else "Annulla")
        btn_close.clicked.connect(self.reject)
        buttons.addWidget(btn_close)
        root.addLayout(buttons)

    def _apply_edits(self) -> None:
        for key, widget in self.edits.items():
            val = widget.toPlainText().strip() if isinstance(widget, QTextEdit) else widget.text().strip()
            if key == "map_tickets":
                self._control.map_tickets = [t.strip() for t in val.split(",") if t.strip()]
            else:
                setattr(self._control, key, val)

    def _accept_changes(self) -> None:
        self._apply_edits()
        self.accept()

    def _accept_as_validated(self) -> None:
        self._apply_edits()
        self._control.mark_operator_validated(self._default_operator or "Operatore")
        self._control.origin_kind = ORIGIN_OPERATOR_VALIDATED
        self.accept()


class ProcedureLibraryDialog(QDialog):
    """Consultazione e gestione locale delle procedure tecniche Breton (§16)."""

    def __init__(self, library_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Procedure tecniche Breton — Consultazione locale")
        self.resize(1060, 700)
        self.setMinimumSize(840, 560)
        self.library = TechnicalProcedureLibrary(library_path)
        self._visible_sections: list[ProcedureSection] = []
        self._import_thread: QThread | None = None
        self._import_worker: ProcedureImportWorker | None = None
        self._build_ui()
        self._reload_table()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        info = QLabel(
            "Archivio locale procedure tecniche approvate (DOCX, PDF, TXT, Markdown, HTML). "
            "Solo le fonti marcate 'Approvata' vengono usate per proporre metodi e tolleranze."
        )
        info.setWordWrap(True)
        root.addWidget(info)

        filter_row = QHBoxLayout()
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Cerca per componente, metodo, tolleranza o parola chiave...")
        self.txt_search.textChanged.connect(self._reload_table)
        self.txt_family_filter = QLineEdit()
        self.txt_family_filter.setPlaceholderText("Famiglia / Modello...")
        self.txt_family_filter.textChanged.connect(self._reload_table)
        self.chk_approved_only = QCheckBox("Solo approvate")
        self.chk_approved_only.toggled.connect(self._reload_table)
        filter_row.addWidget(QLabel("Filtro:"))
        filter_row.addWidget(self.txt_search, 2)
        filter_row.addWidget(self.txt_family_filter, 1)
        filter_row.addWidget(self.chk_approved_only)
        root.addLayout(filter_row)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "Documento", "Rev.", "Sezione", "Famiglia / Modello", "Componente",
            "Fase", "Tolleranza", "Approvata",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.table)

        detail_box = QGroupBox("Anteprima sezione e metadati tecnici")
        detail_layout = QVBoxLayout(detail_box)
        self.lbl_citation = QLabel("Seleziona una sezione per visualizzare il dettaglio.")
        self.lbl_citation.setWordWrap(True)
        self.lbl_citation.setStyleSheet("font-weight: 700;")
        detail_layout.addWidget(self.lbl_citation)
        self.txt_preview = QTextEdit()
        self.txt_preview.setReadOnly(True)
        detail_layout.addWidget(self.txt_preview, 1)
        splitter.addWidget(detail_box)
        splitter.setSizes([380, 220])
        root.addWidget(splitter, 1)

        actions = QHBoxLayout()
        self.btn_import = QPushButton("Importa documento...")
        self.btn_import.clicked.connect(self._import_document_dialog)
        self.btn_toggle_approved = QPushButton("Approva / Revoca doc.")
        self.btn_toggle_approved.clicked.connect(self._toggle_selected_approved)
        self.btn_remove = QPushButton("Rimuovi doc.")
        self.btn_remove.clicked.connect(self._remove_selected_document)
        self.lbl_status = QLabel("")
        actions.addWidget(self.btn_import)
        actions.addWidget(self.btn_toggle_approved)
        actions.addWidget(self.btn_remove)
        actions.addWidget(self.lbl_status, 1)
        btn_close = QPushButton("Chiudi")
        btn_close.clicked.connect(self.accept)
        actions.addWidget(btn_close)
        root.addLayout(actions)

    def _reload_table(self) -> None:
        self.library.load()
        q = self.txt_search.text().strip()
        fam_or_mod = self.txt_family_filter.text().strip()
        sections = self.library.search_sections(
            query=q,
            approved_only=self.chk_approved_only.isChecked(),
        )
        if fam_or_mod:
            low = fam_or_mod.casefold()
            sections = [
                s for s in sections
                if low in s.machine_family.casefold() or low in s.machine_model.casefold() or low in s.configuration.casefold()
            ]
        self._visible_sections = sections
        self.table.setRowCount(len(sections))
        for row_idx, sec in enumerate(sections):
            fam_mod = " / ".join(p for p in (sec.machine_family, sec.machine_model, sec.configuration) if p) or "-"
            vals = [
                sec.doc_name,
                sec.doc_revision or "N/D",
                sec.section_title,
                fam_mod,
                sec.component or "-",
                sec.test_phase or "-",
                sec.tolerance_text or "-",
                "Sì" if sec.approved else "No (bozza)",
            ]
            for col_idx, val in enumerate(vals):
                self.table.setItem(row_idx, col_idx, QTableWidgetItem(val))
        self.table.resizeColumnsToContents()
        self.lbl_status.setText(f"{len(sections)} sezioni visualizzate (totale archivio: {len(self.library.sections)}).")

    def _selected_section(self) -> ProcedureSection | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._visible_sections):
            return self._visible_sections[row]
        return None

    def _on_selection_changed(self) -> None:
        sec = self._selected_section()
        if sec is None:
            self.lbl_citation.setText("Seleziona una sezione per visualizzare il dettaglio.")
            self.txt_preview.clear()
            return
        self.lbl_citation.setText(
            f"Fonte: {sec.citation()} | Tipo: {sec.control_type or '-'} | "
            f"Stato: {'Approvata' if sec.approved else 'Non approvata'}"
        )
        details = [
            f"Famiglia / Modello / Config.: {sec.machine_family or '-'} / {sec.machine_model or '-'} / {sec.configuration or '-'}",
            f"Componente: {sec.component or '-'} | Fase: {sec.test_phase or '-'}",
            f"Metodo (HOW): {sec.method_text or '-'}",
            f"Tolleranza: {sec.tolerance_text or '-'} ({sec.unit_of_measure or '-'})",
            f"Criterio accettazione: {sec.acceptance_criteria or '-'}",
            f"Strumentazione: {sec.instrumentation or '-'}",
            "",
            sec.body_text,
        ]
        self.txt_preview.setPlainText("\n".join(details))

    def _import_document_dialog(self) -> None:
        if self._import_thread is not None and self._import_thread.isRunning():
            return
        exts = " ".join(f"*{ext}" for ext in SUPPORTED_PROCEDURE_EXTENSIONS)
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Importa procedura tecnica Breton",
            "",
            f"Documenti tecnici ({exts})",
        )
        if not path_str:
            return
        answer = QMessageBox.question(
            self,
            "Stato approvazione documento",
            f"Il documento '{Path(path_str).name}' è una procedura tecnica approvata ufficiale?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        approved = answer == QMessageBox.StandardButton.Yes
        self.btn_import.setEnabled(False)
        self.lbl_status.setText("Indicizzazione documento tecnico in corso...")

        thread = QThread()
        worker = ProcedureImportWorker(
            self.library.path,
            Path(path_str),
            approved=approved,
            metadata_overrides={},
        )
        worker.moveToThread(thread)
        worker.finished.connect(self._on_import_finished)
        worker.failed.connect(self._on_import_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_import_thread_finished)
        self._import_thread = thread
        self._import_worker = worker
        thread.start()

    def _on_import_finished(self, imported: object) -> None:
        self.btn_import.setEnabled(True)
        count = len(imported) if isinstance(imported, list) else 0
        self._reload_table()
        QMessageBox.information(self, "Procedura importata", f"Importate {count} sezioni nell'archivio locale.")

    def _on_import_failed(self, message: str) -> None:
        self.btn_import.setEnabled(True)
        self.lbl_status.setText("Importazione non riuscita.")
        QMessageBox.critical(self, "Errore importazione procedura", message)

    def _on_import_thread_finished(self) -> None:
        thread = self._import_thread
        self._import_thread = None
        self._import_worker = None
        if thread is not None:
            thread.wait(2000)
            thread.deleteLater()

    def _toggle_selected_approved(self) -> None:
        sec = self._selected_section()
        if sec is None:
            return
        self.library.set_document_approved(sec.doc_path or sec.doc_name, not sec.approved)
        self._reload_table()

    def _remove_selected_document(self) -> None:
        sec = self._selected_section()
        if sec is None:
            return
        self.library.remove_document(sec.doc_path or sec.doc_name)
        self._reload_table()

    def closeEvent(self, event) -> None:
        if self._import_thread is not None and not self._import_thread.isFinished():
            self._import_thread.quit()
            self._import_thread.wait(2000)
        super().closeEvent(event)


class SamplingConfigDialog(QDialog):
    """Configurazione criteri di campionamento MAP basato sul rischio (§17)."""

    def __init__(self, config: RiskSamplingConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Criteri campionamento MAP e tracciabilità")
        self.setMinimumWidth(460)
        self._config = RiskSamplingConfig(
            mode=config.mode,
            total_target_count=config.total_target_count,
            critical_quota=config.critical_quota,
            recurrent_quota=config.recurrent_quota,
            recent_quota=config.recent_quota,
            random_quota=config.random_quota,
            recent_days=config.recent_days,
            random_seed=config.random_seed,
            include_mandatory_safety=config.include_mandatory_safety,
        )
        self._build_ui()

    @property
    def result_config(self) -> RiskSamplingConfig:
        return self._config

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.combo_mode = QComboBox()
        self.combo_mode.addItem("Casuale classica", SAMPLING_MODE_RANDOM)
        self.combo_mode.addItem("Mista basata sul rischio (§17)", SAMPLING_MODE_RISK_MIXED)
        idx = self.combo_mode.findData(self._config.mode)
        self.combo_mode.setCurrentIndex(max(0, idx))
        form.addRow("Modalità selezione:", self.combo_mode)

        self.chk_mandatory = QCheckBox("Includi sempre controlli obbligatori di sicurezza (non campionabili)")
        self.chk_mandatory.setChecked(self._config.include_mandatory_safety)
        form.addRow("", self.chk_mandatory)

        self.spin_critical = QSpinBox()
        self.spin_critical.setRange(0, 100)
        self.spin_critical.setValue(self._config.critical_quota)
        form.addRow("Quota anomalie critiche (regole):", self.spin_critical)

        self.spin_recurrent = QSpinBox()
        self.spin_recurrent.setRange(0, 100)
        self.spin_recurrent.setValue(self._config.recurrent_quota)
        form.addRow("Quota anomalie ricorrenti:", self.spin_recurrent)

        self.spin_recent = QSpinBox()
        self.spin_recent.setRange(0, 100)
        self.spin_recent.setValue(self._config.recent_quota)
        form.addRow("Quota anomalie recenti:", self.spin_recent)

        self.spin_random = QSpinBox()
        self.spin_random.setRange(0, 100)
        self.spin_random.setValue(self._config.random_quota)
        form.addRow("Quota controlli casuali:", self.spin_random)

        self.spin_recent_days = QSpinBox()
        self.spin_recent_days.setRange(1, 3650)
        self.spin_recent_days.setValue(self._config.recent_days)
        form.addRow("Finestra 'recenti' (giorni):", self.spin_recent_days)

        self.spin_seed = QSpinBox()
        self.spin_seed.setRange(0, 2_147_483_647)
        self.spin_seed.setSpecialValueText("Automatico (tracciato)")
        self.spin_seed.setValue(int(self._config.random_seed or 0))
        form.addRow("Seed casuale (0 = auto):", self.spin_seed)

        layout.addLayout(form)

        note = QLabel(
            "I controlli obbligatori di sicurezza vengono sempre aggiunti integralmente "
            "e la gravità definitiva non viene mai assegnata solo tramite valutazione LLM."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok = QPushButton("Applica")
        ok.clicked.connect(self._accept)
        cancel = QPushButton("Annulla")
        cancel.clicked.connect(self.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        layout.addLayout(btns)

    def _accept(self) -> None:
        seed_val = self.spin_seed.value()
        self._config = RiskSamplingConfig(
            mode=str(self.combo_mode.currentData() or SAMPLING_MODE_RANDOM),
            total_target_count=self._config.total_target_count,
            critical_quota=self.spin_critical.value(),
            recurrent_quota=self.spin_recurrent.value(),
            recent_quota=self.spin_recent.value(),
            random_quota=self.spin_random.value(),
            recent_days=self.spin_recent_days.value(),
            random_seed=seed_val if seed_val > 0 else None,
            include_mandatory_safety=self.chk_mandatory.isChecked(),
        )
        self.accept()
