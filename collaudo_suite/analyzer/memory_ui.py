"""Explicit review of original anomaly pairs, including ungrouped records."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .memory import AssociationMemory, key, pair
from .semantic import compatible


class MemoryPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.report = None
        self.busy = False
        self.memory = None
        self._concept_cache = {}
        layout = QVBoxLayout(self)
        info = QLabel("Seleziona una o piu descrizioni (Ctrl/Shift + clic) e crea un concetto con nome oppure aggiungile a uno esistente. "
                      "Puoi ancora confermare/rifiutare singole coppie. I suggerimenti ONNX non sono approvazioni: "
                      "riesegui l'analisi per applicare le decisioni.")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filtra descrizioni, gruppi o fonti...")
        self.filter.textChanged.connect(self._filter_rows)
        layout.addWidget(self.filter)
        splitter = QSplitter(Qt.Orientation.Vertical)
        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        self.source = self._table(["Gruppo", "Descrizione originale", "Prima fonte", "Occ.", "Concetto validato", "Concetto suggerito"], multi=True)
        self.source.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.source.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.source.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.source.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.source.itemSelectionChanged.connect(self._update_buttons)
        top_layout.addWidget(self.source, 1)
        concept_buttons = QHBoxLayout()
        self.new_btn = QPushButton("Crea concetto")
        self.add_btn = QPushButton("Aggiungi a concetto esistente")
        self.manage_btn = QPushButton("Gestisci concetti")
        self.new_btn.clicked.connect(lambda: self._assign(True))
        self.add_btn.clicked.connect(lambda: self._assign(False))
        self.manage_btn.clicked.connect(self._manage)
        for b in (self.new_btn, self.add_btn, self.manage_btn): concept_buttons.addWidget(b)
        top_layout.addLayout(concept_buttons)
        buttons = QHBoxLayout()
        self.confirm_btn = QPushButton("Conferma associazione")
        self.reject_btn = QPushButton("Separa / non associare")
        self.confirm_btn.clicked.connect(lambda: self._save_pair(1))
        self.reject_btn.clicked.connect(lambda: self._save_pair(-1))
        buttons.addWidget(self.confirm_btn)
        buttons.addWidget(self.reject_btn)
        buttons.addStretch(1)
        top_layout.addLayout(buttons)
        splitter.addWidget(top)
        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel("Memoria locale")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bottom_layout.addWidget(self.status)
        self.saved = self._table(["Descrizione A", "Descrizione B", "Decisione", "Esito ultima analisi"], multi=False)
        self.saved.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.saved.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.saved.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.saved.itemSelectionChanged.connect(self._update_buttons)
        bottom_layout.addWidget(self.saved, 1)
        bottom_buttons = QHBoxLayout()
        self.revoke_btn = QPushButton("Revoca decisione selezionata")
        self.revoke_btn.clicked.connect(self._revoke)
        self.refresh_btn = QPushButton("Aggiorna memoria")
        self.refresh_btn.clicked.connect(lambda: self.refresh())
        bottom_buttons.addWidget(self.revoke_btn)
        bottom_buttons.addWidget(self.refresh_btn)
        bottom_buttons.addStretch(1)
        bottom_layout.addLayout(bottom_buttons)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self.refresh()

    @staticmethod
    def _table(headers, multi):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi else QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(48)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.setWordWrap(True)
        return table

    @staticmethod
    def _item(value):
        item = QTableWidgetItem(str(value))
        item.setToolTip(str(value))
        return item

    def set_busy(self, busy):
        self.busy = busy
        self.source.setEnabled(not busy)
        self.saved.setEnabled(not busy)
        self.refresh_btn.setEnabled(not busy)
        self._update_buttons()

    def set_report(self, report):
        self.report = report
        records = {}
        for row in (report.review_rows if report else []):
            k = key(row['text'])
            if k not in records:
                records[k] = [row, 0]
            records[k][1] += 1
        data = sorted(records.values(), key=lambda entry: (entry[0]['group'] is None, entry[0]['group'] or 0, key(entry[0]['text'])))
        self.source.clearSelection()
        self.source.setRowCount(len(data))
        for i, (row, count) in enumerate(data):
            group = str(row['group']) if row['group'] is not None else 'Non raggruppata'
            source = f"{row['file']} | {row['sheet']} | {row['cell']}"
            for col, value in enumerate((group, row['text'], source, count, row.get("concept", ""), row.get("suggestion", ""))):
                self.source.setItem(i, col, self._item(value))
        self._filter_rows(self.filter.text())
        self.refresh()

    def _filter_rows(self, text):
        self.source.clearSelection()
        query = text.casefold().strip()
        for i in range(self.source.rowCount()):
            content = ' '.join(self.source.item(i, c).text() for c in range(self.source.columnCount()) if self.source.item(i,c) is not None).casefold()
            self.source.setRowHidden(i, query not in content)
        self._update_buttons()

    @staticmethod
    def _selected(table):
        return sorted(i.row() for i in table.selectionModel().selectedRows())

    def _update_buttons(self):
        if not hasattr(self, 'revoke_btn'):
            return
        available = self.memory is not None and not self.busy
        two = available and len(self._selected(self.source)) == 2
        any_selected = available and len(self._selected(self.source)) >= 1
        self.new_btn.setEnabled(bool(any_selected))
        self.add_btn.setEnabled(bool(any_selected and self._concept_cache))
        self.manage_btn.setEnabled(bool(available))
        self.confirm_btn.setEnabled(bool(two))
        self.reject_btn.setEnabled(bool(two))
        self.revoke_btn.setEnabled(available and len(self._selected(self.saved)) == 1)

    def refresh(self, message=''):
        try:
            self.memory = AssociationMemory()
            decisions = self.memory.load()
            self._concept_cache = self.memory.concepts()
            member_names = {key(t): c['name'] for c in self._concept_cache.values() for t in c['members']}
            for i in range(self.source.rowCount()):
                name = member_names.get(key(self.source.item(i,1).text()), '')
                self.source.setItem(i,4,self._item(name))
                if name: self.source.setItem(i,5,self._item(''))
        except Exception as exc:
            self.memory = None
            self._concept_cache = {}
            self.saved.setRowCount(0)
            self.status.setText(f"Memoria non disponibile: {exc}")
            self._update_buttons()
            return
        outcomes = {pair(r['DESCRIZIONE A'], r['DESCRIZIONE B']): (r['DECISIONE'], r['ESITO'])
                    for r in (self.report.memory_rows if self.report else [])}
        self.saved.clearSelection()
        self.saved.setRowCount(len(decisions))
        for i, ((a,b), decision) in enumerate(sorted(decisions.items())):
            label = 'Confermata' if decision == 1 else 'Rifiutata'
            prior = outcomes.get((a,b))
            outcome = prior[1] if prior and prior[0] == label else 'Non valutata'
            for col, value in enumerate((a,b,label,outcome)):
                self.saved.setItem(i, col, self._item(value))
        positive = sum(v == 1 for v in decisions.values())
        self.status.setText(f"Memoria locale: {positive} confermate, {len(decisions)-positive} rifiutate. "
                            f"{len(self._concept_cache)} concetti nominati | Database: {self.memory.path}" + (f"\n{message}" if message else ''))
        self._update_buttons()

    def _save_pair(self, decision):
        rows = self._selected(self.source)
        if self.busy or self.memory is None or len(rows) != 2:
            return
        a, b = [self.source.item(i,1).text() for i in rows]
        if decision == 1 and not compatible(a,b):
            QMessageBox.warning(self, "Incompatibilita tecnica", "Le descrizioni sono incompatibili con i vincoli tecnici. Non possono essere confermate insieme.")
            return
        label = 'Confermare' if decision == 1 else 'Rifiutare'
        if QMessageBox.question(self, "Validazione associazione", f"{label} questa coppia?\n\nA: {a}\n\nB: {b}\n\nEventuale decisione precedente sara sostituita.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.memory.save(a,b,decision)
        except Exception as exc:
            QMessageBox.critical(self, "Errore memoria", str(exc))
            return
        self.refresh('Decisione salvata. Rieseguire l\'analisi ONNX per applicarla; il report corrente rimane invariato.')

    def _revoke(self):
        rows = self._selected(self.saved)
        if self.busy or self.memory is None or len(rows) != 1:
            return
        a,b = [self.saved.item(rows[0],col).text() for col in (0,1)]
        if QMessageBox.question(self, 'Revoca decisione', f'Eliminare la decisione salvata?\n\nA: {a}\nB: {b}',
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.memory.save(a,b,0)
        except Exception as exc:
            QMessageBox.critical(self, 'Errore memoria', str(exc))
            return
        self.refresh('Decisione revocata. Rieseguire l\'analisi.')

    def _assign(self, create):
        if self.busy or self.memory is None: return
        texts = [self.source.item(i,1).text() for i in self._selected(self.source)]
        if not texts: return
        try:
            if create:
                name, ok = QInputDialog.getText(self, 'Nuovo concetto', f'Nome per le {len(texts)} descrizioni selezionate:')
                if not ok: return
                self.memory.assign_concept(texts, name=name)
            else:
                concepts = self.memory.concepts()
                if not concepts: return
                names = {c['name']: i for i,c in concepts.items()}
                name, ok = QInputDialog.getItem(self, 'Concetto esistente', f'Aggiungere {len(texts)} descrizioni a:', list(names), 0, False)
                if not ok: return
                self.memory.assign_concept(texts, concept_id=names[name])
        except Exception as exc:
            QMessageBox.warning(self, 'Memoria concetti', str(exc)); return
        self.refresh("Concetto aggiornato. Rieseguire l'analisi ONNX per applicare la modifica.")

    def _manage(self):
        if self.memory is None or self.busy:
            return
        dialog = ConceptDialog(self.memory, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        self.refresh("Rieseguire l'analisi ONNX per applicare le modifiche.")


class ConceptDialog(QDialog):
    def __init__(self, memory, parent=None):
        super().__init__(parent)
        self.memory = memory
        self.setWindowTitle('Gestione concetti validati')
        self.resize(820, 530)
        layout = QVBoxLayout(self)
        info = QLabel('Seleziona un concetto per vedere le descrizioni. Ctrl/Shift + clic per selezionarne piu di uno e unirli esplicitamente. Le decisioni a coppie restano nella scheda principale.')
        info.setWordWrap(True); layout.addWidget(info)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.concepts = QListWidget(); self.members = QListWidget()
        for w in (self.concepts, self.members):
            w.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            w.setWordWrap(True); split.addWidget(w)
        split.setStretchFactor(1,2); layout.addWidget(split,1)
        self.concepts.itemSelectionChanged.connect(self.show_members)
        row = QHBoxLayout()
        for title, action in [('Rinomina',self.rename),('Rimuovi descrizioni',self.remove),('Unisci concetti',self.merge),('Elimina concetto',self.delete),('Chiudi',self.accept)]:
            btn=QPushButton(title); btn.clicked.connect(action); row.addWidget(btn)
        layout.addLayout(row); self.reload()

    def ids(self):
        return [i.data(Qt.ItemDataRole.UserRole) for i in self.concepts.selectedItems()]

    def reload(self):
        self.data = self.memory.concepts(); self.concepts.clear(); self.members.clear()
        for i,c in self.data.items():
            item=QListWidgetItem(f"{c['name']} ({len(c['members'])})")
            item.setData(Qt.ItemDataRole.UserRole,i); self.concepts.addItem(item)

    def show_members(self):
        self.members.clear(); ids=self.ids()
        if len(ids)==1:
            for text in self.data[ids[0]]['members']:
                item=QListWidgetItem(text); item.setToolTip(text); self.members.addItem(item)

    def action(self, fn):
        try: fn(); self.reload()
        except Exception as exc: QMessageBox.warning(self,'Gestione concetti',str(exc))

    def rename(self):
        ids=self.ids()
        if len(ids)!=1: return
        name,ok=QInputDialog.getText(self,'Rinomina concetto','Nuovo nome:',text=self.data[ids[0]]['name'])
        if ok: self.action(lambda: self.memory.rename_concept(ids[0],name))

    def remove(self):
        ids=self.ids(); texts=[i.text() for i in self.members.selectedItems()]
        if len(ids)!=1 or not texts: return
        if QMessageBox.question(self,'Rimuovi descrizioni',f'Rimuovere {len(texts)} descrizioni dal concetto?') == QMessageBox.StandardButton.Yes:
            self.action(lambda: self.memory.remove_members(ids[0],texts))

    def delete(self):
        ids=self.ids()
        if len(ids)!=1: return
        if QMessageBox.question(self,'Elimina concetto',f"Eliminare {self.data[ids[0]]['name']} e le sue associazioni? Le decisioni a coppie rimangono.") == QMessageBox.StandardButton.Yes:
            self.action(lambda: self.memory.delete_concept(ids[0]))

    def merge(self):
        ids=self.ids()
        if len(ids)<2: return
        choices={self.data[i]['name']:i for i in ids}
        name,ok=QInputDialog.getItem(self,'Unisci concetti','Quale nome mantenere?',list(choices),0,False)
        if ok and QMessageBox.question(self,'Unisci concetti',f'Unire {len(ids)} concetti in {name}?') == QMessageBox.StandardButton.Yes:
            self.action(lambda: self.memory.merge_concepts(choices[name],ids))
