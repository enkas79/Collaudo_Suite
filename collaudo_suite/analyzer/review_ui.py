"""Pannello GUI per revisione gruppi incoerenti, anomalie isolate, senza data verificata, record esclusi e conflitti."""
from __future__ import annotations

from itertools import combinations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .memory import AssociationMemory


class ReviewRecordsPanel(QWidget):
    """Espone in GUI i gruppi da riesaminare (§5), record isolati/critici/non classificati (§7), date/esclusioni (§8) e conflitti (§6)."""

    memory_updated = Signal()

    def __init__(self, parent=None, *, memory_path: str = "") -> None:
        super().__init__(parent)
        self.report = None
        self.busy = False
        self.memory_path = memory_path
        self._review_members_by_id: dict[str, list[dict[str, object]]] = {}

        layout = QVBoxLayout(self)
        self.lbl_summary = QLabel("Esegui un'analisi per visualizzare gruppi da riesaminare, anomalie isolate ed esclusioni.")
        self.lbl_summary.setWordWrap(True)
        layout.addWidget(self.lbl_summary)

        self.sub_tabs = QTabWidget()
        layout.addWidget(self.sub_tabs, 1)

        # Sub-tab 1: Gruppi da riesaminare (§5)
        rev_tab = QWidget()
        rev_layout = QVBoxLayout(rev_tab)
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.incoherent_groups_table = self._make_table(
            ["ID", "Stato", "Concetto proposto", "Occ.", "Motivazione", "Anomalie incompatibili", "Proposta suddivisione"]
        )
        self.incoherent_groups_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.incoherent_groups_table.itemSelectionChanged.connect(self._on_review_group_selected)
        splitter.addWidget(self.incoherent_groups_table)

        members_box = QWidget()
        members_layout = QVBoxLayout(members_box)
        members_layout.setContentsMargins(0, 0, 0, 0)
        members_layout.addWidget(
            QLabel(
                "Membri del gruppo selezionato — spunta le descrizioni da separare e clicca 'Separa membri selezionati in memoria':"
            )
        )
        self.incoherent_members_table = self._make_table(
            ["Separa", "ID", "Descrizione originale", "File / Foglio / Cella", "Data", "Score"]
        )
        self.incoherent_members_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.incoherent_members_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.incoherent_members_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        members_layout.addWidget(self.incoherent_members_table, 1)

        rev_buttons = QHBoxLayout()
        self.btn_select_all_rev = QPushButton("Seleziona tutti")
        self.btn_deselect_all_rev = QPushButton("Deseleziona tutti")
        self.btn_separate_members = QPushButton("Separa membri selezionati in memoria")
        self.btn_select_all_rev.clicked.connect(lambda: self._set_all_review_checked(True))
        self.btn_deselect_all_rev.clicked.connect(lambda: self._set_all_review_checked(False))
        self.btn_separate_members.clicked.connect(self.separate_selected_members)
        rev_buttons.addWidget(self.btn_select_all_rev)
        rev_buttons.addWidget(self.btn_deselect_all_rev)
        rev_buttons.addStretch(1)
        rev_buttons.addWidget(self.btn_separate_members)
        members_layout.addLayout(rev_buttons)

        splitter.addWidget(members_box)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 2)
        rev_layout.addWidget(splitter, 1)
        self.sub_tabs.addTab(rev_tab, "Gruppi da riesaminare (0)")

        # Sub-tab 2: Anomalie isolate (§7)
        self.isolated_table = self._make_table(
            ["File", "Foglio", "Cella", "Descrizione originale", "Data", "Stato data", "Categoria proposta", "Motivo isolamento"]
        )
        self.sub_tabs.addTab(self.isolated_table, "Anomalie isolate (0)")

        # Sub-tab 3: Anomalie critiche (§7)
        self.critical_table = self._make_table(
            ["Origine", "File", "Cella", "Descrizione originale", "Data", "Responsabile", "Categoria proposta"]
        )
        self.sub_tabs.addTab(self.critical_table, "Critiche / Sicurezza (0)")

        # Sub-tab 4: Non classificate (§7)
        self.unclassified_table = self._make_table(
            ["Origine", "File", "Cella", "Descrizione originale", "Data", "Responsabile", "Codici tecnici"]
        )
        self.sub_tabs.addTab(self.unclassified_table, "Non classificate (0)")

        # Sub-tab 5: Senza data verificata (§8)
        self.unverified_dates_table = self._make_table(
            ["Inclusa", "File", "Foglio", "Cella", "Descrizione originale", "Data grezza", "Motivo"]
        )
        self.sub_tabs.addTab(self.unverified_dates_table, "Senza data verificata (0)")

        # Sub-tab 6: Record esclusi (§7 & §8)
        self.excluded_table = self._make_table(
            ["File", "Foglio", "Cella", "Descrizione originale", "Data grezza", "Motivo esclusione"]
        )
        self.sub_tabs.addTab(self.excluded_table, "Record esclusi (0)")

        # Sub-tab 7: Conflitti memoria / regole (§6)
        self.conflicts_table = self._make_table(
            ["Tipo", "Descrizione A", "Descrizione B", "Dettaglio"]
        )
        self.sub_tabs.addTab(self.conflicts_table, "Conflitti memoria (0)")

        # Sub-tab 8: Commesse e audit file (§10)
        orders_tab = QWidget()
        orders_layout = QVBoxLayout(orders_tab)
        orders_splitter = QSplitter(Qt.Orientation.Vertical)
        self.orders_summary_table = self._make_table(
            ["Commessa", "Stato", "File", "Revisioni", "Configurazione", "Anomalie", "Gruppi", "Recidive", "Elenco file"]
        )
        self.file_audit_table = self._make_table(
            ["File", "Stato", "Commessa", "Rev.", "Configurazione", "Incluse", "Escluse", "Note"]
        )
        orders_splitter.addWidget(self.orders_summary_table)
        orders_splitter.addWidget(self.file_audit_table)
        orders_layout.addWidget(orders_splitter, 1)
        self.sub_tabs.addTab(orders_tab, "Commesse e audit file (0)")

        self._update_action_state()

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setWordWrap(True)
        hdr = table.horizontalHeader()
        for col_idx, name in enumerate(headers):
            if name in {
                "Descrizione originale",
                "Motivazione",
                "Anomalie incompatibili",
                "Proposta suddivisione",
                "Dettaglio",
                "Descrizione A",
                "Descrizione B",
                "Motivo esclusione",
                "Motivo isolamento",
                "Elenco file",
                "Note",
            }:
                hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.Stretch)
            else:
                hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.ResizeToContents)
        return table

    @staticmethod
    def _item(value: object) -> QTableWidgetItem:
        text = str(value if value is not None else "")
        item = QTableWidgetItem(text)
        item.setToolTip(text)
        return item

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self._update_action_state()

    def _update_action_state(self) -> None:
        has_members = self.incoherent_members_table.rowCount() > 0
        enabled = (not self.busy) and has_members
        self.btn_select_all_rev.setEnabled(enabled)
        self.btn_deselect_all_rev.setEnabled(enabled)
        self.btn_separate_members.setEnabled(enabled)

    def set_report(self, report) -> None:
        self.report = report
        self._review_members_by_id = {}
        self.incoherent_groups_table.setRowCount(0)
        self.incoherent_members_table.setRowCount(0)

        if report is None:
            self.lbl_summary.setText("Analisi in corso o report non disponibile.")
            for tbl in (
                self.isolated_table,
                self.critical_table,
                self.unclassified_table,
                self.unverified_dates_table,
                self.excluded_table,
                self.conflicts_table,
                self.orders_summary_table,
                self.file_audit_table,
            ):
                tbl.setRowCount(0)
            self._update_tab_counts()
            self._update_action_state()
            return

        for m in report.review_group_members:
            rev_id = str(m.get("ID_GRUPPO_REVISIONE", ""))
            self._review_members_by_id.setdefault(rev_id, []).append(m)

        rev_groups = list(report.review_groups)
        self.incoherent_groups_table.setRowCount(len(rev_groups))
        for r_idx, row in enumerate(rev_groups):
            vals = (
                row.get("ID_GRUPPO_REVISIONE", ""),
                row.get("STATO_VALIDAZIONE", ""),
                row.get("CONCETTO PROPOSTO", ""),
                row.get("NUMERO DI OCCORRENZE", ""),
                row.get("MOTIVAZIONE", ""),
                row.get("ANOMALIE_INCOMPATIBILI", ""),
                row.get("PROPOSTA_SUDDIVISIONE", ""),
            )
            for c_idx, val in enumerate(vals):
                self.incoherent_groups_table.setItem(r_idx, c_idx, self._item(val))
        if rev_groups:
            self.incoherent_groups_table.selectRow(0)

        self._fill_table(
            self.isolated_table,
            report.isolated_records,
            ["FILE", "FOGLIO", "CELLA", "TESTO_ORIGINALE", "DATA", "STATO_DATA", "CATEGORIA PROPOSTA", "MOTIVO_ISOLAMENTO"],
        )
        self._fill_table(
            self.critical_table,
            report.critical_records,
            ["ORIGINE_SEZIONE", "FILE", "CELLA", "TESTO_ORIGINALE", "DATA", "RESPONSABILE", "CATEGORIA PROPOSTA"],
        )
        self._fill_table(
            self.unclassified_table,
            report.unclassified_records,
            ["ORIGINE_SEZIONE", "FILE", "CELLA", "TESTO_ORIGINALE", "DATA", "RESPONSABILE", "CODICI_TECNICI"],
        )
        self._fill_table(
            self.unverified_dates_table,
            report.unverified_date_records,
            ["INCLUSA_IN_ANALISI", "FILE", "FOGLIO", "CELLA", "TESTO_ORIGINALE", "DATA_GREZZA", "MOTIVO"],
        )
        self._fill_table(
            self.excluded_table,
            report.excluded_records,
            ["FILE", "FOGLIO", "CELLA", "TESTO_ORIGINALE", "DATA_GREZZA", "MOTIVO_ESCLUSIONE"],
        )
        self._fill_table(
            self.conflicts_table,
            report.memory_conflicts,
            ["TIPO_CONFLITTO", "DESCRIZIONE A", "DESCRIZIONE B", "DETTAGLIO"],
        )
        self._fill_table(
            self.orders_summary_table,
            getattr(report, "order_summary", []) or [],
            [
                "COMMESSA",
                "STATO_COMMESSA",
                "FILE_ASSOCIATI",
                "REVISIONI",
                "CONFIGURAZIONE_MACCHINA",
                "ANOMALIE_TOTALI",
                "GRUPPI_DISTINTI",
                "RECIDIVE_SU_COMMESSA",
                "ELENCO_FILE",
            ],
        )
        self._fill_table(
            self.file_audit_table,
            getattr(report, "file_audit", []) or [],
            [
                "FILE",
                "STATO",
                "COMMESSA",
                "REVISIONE",
                "CONFIGURAZIONE_MACCHINA",
                "ANOMALIE_INCLUSE",
                "ANOMALIE_ESCLUSE",
                "NOTE",
            ],
        )

        self._update_tab_counts()
        meta = report.metadata or {}
        files_info = (
            f"{meta.get('files_analyzed_count', 0)}/{meta.get('files_imported_count', meta.get('files_count', 0))}"
        )
        denom_info = meta.get("incidence_denominator_value", "N/D")
        self.lbl_summary.setText(
            f"File analizzati/importati: {files_info} | Denominatore commesse: {denom_info} | "
            f"Righe raggruppate: {len(report.detail)} | Gruppi da riesaminare: {len(rev_groups)} | "
            f"Anomalie isolate: {len(report.isolated_records)} | Critiche (Sicurezza): {len(report.critical_records)} | "
            f"Non classificate: {len(report.unclassified_records)} | Senza data verificata: {len(report.unverified_date_records)} | "
            f"Record esclusi: {len(report.excluded_records)} | Conflitti memoria: {len(report.memory_conflicts)}"
        )
        self._update_action_state()

    def _fill_table(self, table: QTableWidget, rows: list[dict[str, object]], keys: list[str]) -> None:
        table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            for c_idx, key_name in enumerate(keys):
                table.setItem(r_idx, c_idx, self._item(row.get(key_name, "")))
        table.resizeRowsToContents()

    def _update_tab_counts(self) -> None:
        titles = [
            f"Gruppi da riesaminare ({self.incoherent_groups_table.rowCount()})",
            f"Anomalie isolate ({self.isolated_table.rowCount()})",
            f"Critiche / Sicurezza ({self.critical_table.rowCount()})",
            f"Non classificate ({self.unclassified_table.rowCount()})",
            f"Senza data verificata ({self.unverified_dates_table.rowCount()})",
            f"Record esclusi ({self.excluded_table.rowCount()})",
            f"Conflitti memoria ({self.conflicts_table.rowCount()})",
            f"Commesse e audit file ({self.orders_summary_table.rowCount()}/{self.file_audit_table.rowCount()})",
        ]
        for idx, text in enumerate(titles):
            self.sub_tabs.setTabText(idx, text)

    def _on_review_group_selected(self) -> None:
        selected = self.incoherent_groups_table.selectionModel().selectedRows()
        if not selected:
            self.incoherent_members_table.setRowCount(0)
            self._update_action_state()
            return
        row_idx = selected[0].row()
        rev_id_item = self.incoherent_groups_table.item(row_idx, 0)
        rev_id = rev_id_item.text() if rev_id_item else ""
        members = self._review_members_by_id.get(rev_id, [])
        self.incoherent_members_table.setRowCount(len(members))
        for i, m in enumerate(members):
            chk = QTableWidgetItem("")
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.incoherent_members_table.setItem(i, 0, chk)
            self.incoherent_members_table.setItem(i, 1, self._item(m.get("ID_GRUPPO_REVISIONE", "")))
            self.incoherent_members_table.setItem(i, 2, self._item(m.get("TESTO_ORIGINALE", "")))
            src = f"{m.get('FILE', '')} | {m.get('FOGLIO', '')} | {m.get('CELLA', '')}"
            self.incoherent_members_table.setItem(i, 3, self._item(src))
            self.incoherent_members_table.setItem(i, 4, self._item(m.get("DATA", "N/D")))
            self.incoherent_members_table.setItem(i, 5, self._item(m.get("SCORE_VS_RAPPRESENTANTE", "")))
        self.incoherent_members_table.resizeRowsToContents()
        self._update_action_state()

    def _set_all_review_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row_idx in range(self.incoherent_members_table.rowCount()):
            item = self.incoherent_members_table.item(row_idx, 0)
            if item is not None:
                item.setCheckState(state)

    def separate_selected_members(self, *, skip_confirmation: bool = False) -> int:
        """Salva in memoria le separazioni esplicite (-1) scelte dall'operatore.

        Se sono spuntati alcuni membri e altri no, separa ciascun membro spuntato da quelli
        non spuntati. Se sono spuntati >= 2 membri (e nessuno escluso), separa tra loro i membri spuntati.
        """
        checked_texts: list[str] = []
        unchecked_texts: list[str] = []
        for row_idx in range(self.incoherent_members_table.rowCount()):
            chk = self.incoherent_members_table.item(row_idx, 0)
            txt_item = self.incoherent_members_table.item(row_idx, 2)
            txt = txt_item.text().strip() if txt_item else ""
            if not txt:
                continue
            if chk is not None and chk.checkState() == Qt.CheckState.Checked:
                checked_texts.append(txt)
            else:
                unchecked_texts.append(txt)

        checked_unique = list(dict.fromkeys(checked_texts))
        unchecked_unique = [t for t in dict.fromkeys(unchecked_texts) if t not in set(checked_unique)]

        pairs_to_reject: list[tuple[str, str]] = []
        if checked_unique and unchecked_unique:
            for a in checked_unique:
                for b in unchecked_unique:
                    pairs_to_reject.append((a, b))
        elif len(checked_unique) >= 2:
            pairs_to_reject = list(combinations(checked_unique, 2))
        else:
            QMessageBox.information(
                self,
                "Selezione insufficiente",
                "Seleziona almeno un membro da separare dai restanti, oppure almeno due membri distinti da separare.",
            )
            return 0

        if not skip_confirmation:
            answer = QMessageBox.question(
                self,
                "Conferma separazione manuale",
                f"Salvare {len(pairs_to_reject)} separazioni esplicite (-1) nella memoria associazioni?\n"
                "Alla prossima analisi queste descrizioni non verranno piu accorpate.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return 0

        mem = AssociationMemory(self.memory_path or None)
        saved_count = 0
        for a, b in pairs_to_reject:
            mem.save(a, b, -1)
            saved_count += 1
        self.memory_updated.emit()
        if not skip_confirmation:
            QMessageBox.information(
                self,
                "Separazione salvata",
                f"{saved_count} coppie salvate come separate nella memoria locale. Riesegui l'analisi per applicarle.",
            )
        return saved_count
