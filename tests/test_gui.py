import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEventLoop, QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QStyledItemDelegate
except ImportError:  # PySide6 (o le librerie grafiche di sistema) non disponibili
    QApplication = None
    QSettings = None

if QApplication is not None:
    from collaudo_suite.main import SuiteMainWindow
    from collaudo_suite.pdf_viewer import GuidePdfDialog, guide_pdf_path


@unittest.skipIf(QApplication is None, "PySide6 non disponibile")
class SuiteGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._settings_tmp = Path(tempfile.mkdtemp(prefix="collaudo_gui_settings_"))
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(cls._settings_tmp))
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(cls._settings_tmp))
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls):
        if cls.app is not None:
            cls.app.processEvents()
        shutil.rmtree(cls._settings_tmp, ignore_errors=True)

    def setUp(self):
        # Nessuna chiamata di rete durante i test.
        patcher = mock.patch.object(SuiteMainWindow, "_check_for_updates")
        patcher.start()
        self.addCleanup(patcher.stop)
        model_patcher = mock.patch.object(SuiteMainWindow, "_ensure_ai_models_on_startup")
        model_patcher.start()
        self.addCleanup(model_patcher.stop)
        self.window = SuiteMainWindow()
        self.addCleanup(self._cleanup_window)

    def _cleanup_window(self) -> None:
        self.window.checklist._dirty = False
        self.window.close()
        self.window.checklist.wait_for_background_tasks(3000)
        self.window.analyzer.wait_for_background_tasks(3000)
        self.window.deleteLater()
        self.app.processEvents()

    def _menu_titles(self, title: str) -> list[str]:
        for action in self.window.menuBar().actions():
            if action.text().replace("&", "") == title:
                return [a.text() for a in action.menu().actions() if not a.isSeparator()]
        self.fail(f"Menu {title!r} assente")

    def test_help_menu_has_guide_updates_and_about(self):
        entries = self._menu_titles("Aiuto")
        self.assertIn("Guida", entries)
        self.assertIn("Controlla aggiornamenti", entries)
        self.assertTrue(any(entry.startswith("Informazioni su") for entry in entries))

    def test_source_configuration_moved_to_tools(self):
        from PySide6.QtWidgets import QDialog
        entries = self._menu_titles("Strumenti")
        self.assertIn("Origine dati e foglio Excel...", entries)
        self.assertIn("Regole di classificazione...", entries)
        a = self.window.analyzer
        self.assertIs(a.txt_start.window(), a.source_dialog)
        self.assertIs(a.txt_sheet.window(), a.source_dialog)
        before = a.txt_start.text()
        def cancel():
            a.txt_start.setText("99")
            return QDialog.DialogCode.Rejected
        with mock.patch.object(a.source_dialog, "exec", side_effect=cancel):
            a.show_source_settings()
        self.assertEqual(a.txt_start.text(), before)

    def test_controls_table_has_no_priority_column_and_no_review_tab(self):
        a = self.window.analyzer
        self.assertFalse(hasattr(a, "review_table"))
        self.assertEqual(a.controls_table.columnCount(), 8)
        headers = [a.controls_table.horizontalHeaderItem(i).text() for i in range(a.controls_table.columnCount())]
        self.assertNotIn("Priorita proposta", headers)
        self.assertNotIn("Da riesaminare", [a.tabs.tabText(i) for i in range(a.tabs.count())])

    def test_file_menu_mirrors_toolbar_commands(self):
        entries = self._menu_titles("File")
        for command in ("Esporta PDF", "Stampa PDF", "Salva lavoro", "Apri lavoro", "Esci"):
            self.assertIn(command, entries)

    def test_about_dialog_shows_version_and_author(self):
        with mock.patch("collaudo_suite.main.QMessageBox.about") as about:
            self.window.show_about()
        text = about.call_args.args[2]
        self.assertIn("Versione", text)
        self.assertIn("Autore", text)

    def test_about_dialog_shows_author_name(self):
        with mock.patch("collaudo_suite.main.QMessageBox.about") as about:
            self.window.show_about()
        self.assertIn("Enrico Martini", about.call_args.args[2])

    def test_app_icon_is_bundled_and_valid(self):
        from PySide6.QtGui import QIcon

        from collaudo_suite.app_info import app_icon_path

        self.assertTrue(app_icon_path().is_file())
        self.assertTrue(app_icon_path().with_suffix(".ico").is_file())
        self.assertFalse(QIcon(str(app_icon_path())).isNull())

    def test_guide_pdf_is_bundled_and_loads(self):
        self.assertTrue(guide_pdf_path().is_file())
        dialog = GuidePdfDialog(self.window)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.document.close)
        self.assertGreater(dialog.document.pageCount(), 0)

    def test_sidebar_combo_popups_use_styled_delegate(self):
        # Regressione: con il delegate "menu" di Fusion le opzioni erano bianche su fondo chiaro.
        for combo in (self.window.analyzer.combo_period, self.window.analyzer.combo_algo):
            self.assertIsInstance(combo.itemDelegate(), QStyledItemDelegate)

    def test_spinbox_arrow_assets_exist_and_are_valid(self):
        from PySide6.QtGui import QPixmap

        from collaudo_suite.styles import _asset_url

        for asset_name in ("spin_up.png", "spin_down.png"):
            path = Path(_asset_url(asset_name))
            self.assertTrue(path.is_file(), f"Asset mancante: {path}")
            self.assertFalse(QPixmap(str(path)).isNull(), f"Asset non valido: {path}")

    def test_all_spinboxes_have_visible_up_down_buttons_and_step(self):
        from PySide6.QtWidgets import QStyle, QStyleOptionSpinBox

        self.window.show()
        self.window.tabs.setCurrentIndex(1)
        self.app.processEvents()

        analyzer_spins = (
            self.window.analyzer.spin_keyword_threshold,
            self.window.analyzer.spin_thresh,
            self.window.analyzer.spin_occ,
            self.window.analyzer.spin_exhaustive,
            self.window.analyzer.spin_bucket,
        )
        for spin in analyzer_spins:
            opt = QStyleOptionSpinBox()
            spin.initStyleOption(opt)
            up_rect = spin.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox, opt, QStyle.SubControl.SC_SpinBoxUp, spin
            )
            down_rect = spin.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox, opt, QStyle.SubControl.SC_SpinBoxDown, spin
            )
            self.assertGreaterEqual(up_rect.width(), 14)
            self.assertGreaterEqual(up_rect.height(), 10)
            self.assertGreaterEqual(down_rect.width(), 14)
            self.assertGreaterEqual(down_rect.height(), 10)
            self.assertGreater(spin.lineEdit().width(), 30)

            before = spin.value()
            spin.stepUp()
            self.assertEqual(spin.value(), before + spin.singleStep())
            spin.stepDown()
            self.assertEqual(spin.value(), before)

        self.window.tabs.setCurrentIndex(2)
        self.app.processEvents()
        checklist_spin = self.window.checklist.map_count_spin
        opt = QStyleOptionSpinBox()
        checklist_spin.initStyleOption(opt)
        up_rect = checklist_spin.style().subControlRect(
            QStyle.ComplexControl.CC_SpinBox, opt, QStyle.SubControl.SC_SpinBoxUp, checklist_spin
        )
        down_rect = checklist_spin.style().subControlRect(
            QStyle.ComplexControl.CC_SpinBox, opt, QStyle.SubControl.SC_SpinBoxDown, checklist_spin
        )
        self.assertGreaterEqual(up_rect.width(), 12)
        self.assertGreaterEqual(up_rect.height(), 10)
        self.assertGreaterEqual(down_rect.width(), 12)
        self.assertGreaterEqual(down_rect.height(), 10)

    def test_pdf_export_runs_in_background_thread(self):
        checklist = self.window.checklist
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "checklist.pdf"
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            opened: list[str] = []
            with mock.patch.object(checklist, "_open_pdf", side_effect=lambda path: opened.append(str(path))), \
                    mock.patch("collaudo_suite.checklist.app.QMessageBox") as box:
                checklist._start_pdf_export(target, for_print=False)
                self.assertIsNotNone(checklist._pdf_thread)
                if not checklist._pdf_thread.isFinished():
                    checklist._pdf_thread.finished.connect(loop.quit)
                    timer.start(20000)
                    try:
                        loop.exec()
                    finally:
                        timer.stop()
                self.app.processEvents()

            box.critical.assert_not_called()
            self.assertTrue(target.exists())
            self.assertEqual(opened, [str(target)])
            self.assertIsNone(checklist._pdf_thread)

    def test_load_work_ignores_legacy_map_source_key(self):
        import json

        checklist = self.window.checklist
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "legacy.rcl.json"
            payload = {
                "header": {"collaudatore": "Mario", "reparto": "Collaudo", "data": "02/12/2026", "numero_commessa": "NC300"},
                "map_count": 3,
                "map_filter": "NC300",
                "map_period_months": 12,
                "map_file_path": "",
                "map_source": "jarvis",
                "items": [
                    {"text": "Verifica pressione", "kind": "ANALYZER", "source": "Analyzer", "result": "Pass", "note": "OK"},
                ],
            }
            project.write_text(json.dumps(payload), encoding="utf-8")
            with mock.patch("collaudo_suite.checklist.app.QFileDialog.getOpenFileName", return_value=(str(project), "")), \
                    mock.patch("collaudo_suite.checklist.app.QMessageBox.critical") as critical:
                checklist.load_work()

            critical.assert_not_called()
            self.assertEqual(checklist.current_project_path, project)
            self.assertEqual(checklist.operator_edit.text(), "Mario")
            self.assertEqual(len(checklist.external_items), 1)
            self.assertFalse(checklist._dirty)

    def test_dirty_tracking_and_save_roundtrip_and_autosave_dir(self):
        from collaudo_suite.checklist.app import COL_NOTE, COL_PASS
        from collaudo_suite.control_exchange import ExternalControl

        checklist = self.window.checklist
        autosave_path = checklist._autosave_project_path()
        self.assertNotIn("downloads", str(autosave_path).lower())
        self.assertEqual(autosave_path.parent.name, "autosave")

        checklist.add_external_controls([
            ExternalControl(control="Verificare finecorsa", original="Finecorsa", ticket="500")
        ])
        checklist.refresh_preview(_loaded_map_pool=[])
        self.assertTrue(checklist._dirty)

        # Trova riga dato (salta riga intestazione sezione)
        data_row = next(idx for idx, item_idx in enumerate(checklist.table_row_to_item_index) if item_idx is not None)
        checklist._on_table_cell_clicked(data_row, COL_PASS)
        self.assertTrue(checklist._is_result_cell_checked(data_row, COL_PASS))

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "saved_work.rcl.json"
            self.assertTrue(checklist._save_work_to(target, show_confirmation=False))
            self.assertFalse(checklist._dirty)

            note_item = checklist.table.item(data_row, COL_NOTE)
            note_item.setText("Controllo ok")
            self.assertTrue(checklist._dirty)

    def test_semantic_default_and_profile_switch(self):
        from PySide6.QtCore import QSettings

        from collaudo_suite.analyzer.app import AnalyzerWindow
        with tempfile.TemporaryDirectory() as tmp:
            ini = str(Path(tmp) / "settings.ini")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), mock.patch(
                "collaudo_suite.analyzer.app.QSettings",
                side_effect=lambda *_a, **_kw: QSettings(ini, QSettings.Format.IniFormat),
            ):
                window = AnalyzerWindow()
                try:
                    assert window.combo_algo.currentData() == "semantico"
                    assert window.combo_algo.count() == 3
                    assert window.combo_profile.currentData() == "bilanciato"
                    assert window.spin_thresh.value() == 75
                    assert window.chk_memory.isChecked()
                    assert "153" in window.lbl_dictionary.text()
                    assert window.txt_dictionary.text() == ""
                    assert window.ai_config_widget.isHidden()

                    window.combo_algo.setCurrentIndex(window.combo_algo.findData("ibrido"))
                    assert not window.ai_config_widget.isHidden()
                    assert window.combo_ai_mode.currentData() == "IBRIDA"
                    assert window.combo_ai_device.currentData() == "AUTO"
                    assert window.chk_llm_enabled.isChecked()

                    window.combo_algo.setCurrentIndex(window.combo_algo.findData("combinato"))
                    assert window.spin_thresh.value() == 55
                    assert window.ai_config_widget.isHidden()
                    window._save_settings()
                    window.settings.sync()
                    another = AnalyzerWindow()
                    try:
                        assert another.combo_algo.currentData() == "combinato"
                    finally:
                        another.close()
                finally:
                    window.close()

    def test_ai_hybrid_controls_persistence_and_params(self):
        from PySide6.QtCore import QSettings

        from collaudo_suite.analyzer.app import AnalyzerWindow
        with tempfile.TemporaryDirectory() as tmp:
            ini = str(Path(tmp) / "ai_settings.ini")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}), mock.patch(
                "collaudo_suite.analyzer.app.QSettings",
                side_effect=lambda *_a, **_kw: QSettings(ini, QSettings.Format.IniFormat),
            ):
                window = AnalyzerWindow()
                try:
                    window.combo_algo.setCurrentIndex(window.combo_algo.findData("ibrido"))
                    window.combo_ai_mode.setCurrentIndex(window.combo_ai_mode.findData("APPROFONDITA"))
                    window.combo_embedding_model.setCurrentIndex(window.combo_embedding_model.findData("bge_m3"))
                    window.combo_llm_model.setCurrentIndex(window.combo_llm_model.findData("qwen3_5_4b_int4"))
                    window.combo_ai_device.setCurrentIndex(window.combo_ai_device.findData("GPU"))
                    window.chk_llm_enabled.setChecked(False)
                    window.spin_ai_threads.setValue(6)
                    window.spin_ai_class_thresh.setValue(82)
                    params = window._collect_params()
                    assert params.algorithm == "ibrido"
                    assert params.ai_mode == "APPROFONDITA"
                    assert params.embedding_model == "bge_m3"
                    assert params.llm_model == "qwen3_5_4b_int4"
                    assert params.ai_device == "GPU"
                    assert params.llm_enabled is False
                    assert params.ai_threads == 6
                    assert params.ai_class_threshold == 82
                    assert "RAM app:" in window.lbl_ram.text()
                    window._save_settings()
                    window.settings.sync()

                    reloaded = AnalyzerWindow()
                    try:
                        assert reloaded.combo_algo.currentData() == "ibrido"
                        assert reloaded.combo_ai_mode.currentData() == "APPROFONDITA"
                        assert reloaded.combo_embedding_model.currentData() == "bge_m3"
                        assert reloaded.combo_llm_model.currentData() == "qwen3_5_4b_int4"
                        assert reloaded.combo_ai_device.currentData() == "GPU"
                        assert not reloaded.chk_llm_enabled.isChecked()
                        assert reloaded.spin_ai_threads.value() == 6
                        assert reloaded.spin_ai_class_thresh.value() == 82
                    finally:
                        reloaded.close()
                finally:
                    window.close()

    def test_memory_panel_pair_confirmation_and_revocation(self):
        from PySide6.QtCore import QItemSelectionModel
        from PySide6.QtWidgets import QMessageBox

        from collaudo_suite.analyzer.memory import AssociationMemory, pair
        from collaudo_suite.analyzer.memory_ui import MemoryPanel
        from collaudo_suite.analyzer.models import AnalysisReport
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            panel = MemoryPanel()
            try:
                panel.set_report(AnalysisReport(mode="no_keywords", review_rows=[
                    {"group": 1, "text": "Perdita olio", "file": "a.xlsx", "sheet": "Punti Aperti", "cell": "B14"},
                    {"group": None, "text": "Lubrificante fuoriesce", "file": "b.xlsx", "sheet": "Punti Aperti", "cell": "B15"},
                ]))
                sel = panel.source.selectionModel()
                flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
                sel.select(panel.source.model().index(0, 0), flags)
                sel.select(panel.source.model().index(1, 0), flags)
                assert panel.confirm_btn.isEnabled()
                with mock.patch("collaudo_suite.analyzer.memory_ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                    panel._save_pair(1)
                    assert AssociationMemory().load() == {pair("Perdita olio", "Lubrificante fuoriesce"): 1}
                    panel.saved.selectRow(0)
                    panel._revoke()
                    assert not AssociationMemory().load()
            finally:
                panel.close()

    def test_analyzer_settings_persistence_and_control_suggestions(self):
        from PySide6.QtCore import QSettings

        from collaudo_suite.analyzer.app import AnalyzerWindow
        from collaudo_suite.analyzer.models import AnalysisReport

        self.assertEqual(AnalyzerWindow._suggest_control("- 1) Sensore pressione olio"), "Verificare: sensore pressione olio")
        self.assertEqual(AnalyzerWindow._suggest_control("• verificare pressostato"), "Verificare pressostato")

        with tempfile.TemporaryDirectory() as tmp:
            ini_path = str(Path(tmp) / "analyzer_settings.ini")
            with mock.patch(
                "collaudo_suite.analyzer.app.QSettings",
                side_effect=lambda *_args, **_kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                analyzer = AnalyzerWindow()
                self.addCleanup(analyzer.deleteLater)
                self.addCleanup(analyzer.close)
                self.assertEqual(analyzer.txt_owner.text(), "J")
                analyzer.txt_start.setText("20")
                analyzer.txt_owner.setText("K")
                analyzer.spin_thresh.setValue(80)
                analyzer._save_settings()
                analyzer.settings.sync()

                reloaded = AnalyzerWindow()
                self.addCleanup(reloaded.deleteLater)
                self.addCleanup(reloaded.close)
                self.assertEqual(reloaded.txt_start.text(), "20")
                self.assertEqual(reloaded.txt_owner.text(), "K")
                self.assertEqual(reloaded.spin_thresh.value(), 80)
                self.assertEqual(reloaded._collect_params().owner_col, "K")

                report = AnalysisReport(
                    mode="no_keywords",
                    summary=[{
                        "CONCETTO PRINCIPALE DEL GRUPPO": "Allarme E32.0 pressione",
                        "CONCETTO BREVE": "Allarme E32.0",
                        "NUMERO DI OCCORRENZE": 4,
                        "DATA PIU RECENTE": "2026-07-10",
                        "CODICI_TECNICI": "E32.0",
                    }],
                )
                reloaded._populate_controls_table(report)
                self.assertEqual(reloaded.controls_table.rowCount(), 1)
                self.assertEqual(reloaded.controls_table.item(0, 6).text(), "E32.0")

    def test_export_report_applies_essential_mode_by_default(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QDialog

        from collaudo_suite.analyzer.app import AnalyzerWindow
        from collaudo_suite.analyzer.models import AnalysisReport

        with tempfile.TemporaryDirectory() as tmp:
            ini_path = str(Path(tmp) / "export_mode.ini")
            with mock.patch(
                "collaudo_suite.analyzer.app.QSettings",
                side_effect=lambda *_args, **_kwargs: QSettings(ini_path, QSettings.Format.IniFormat),
            ):
                analyzer = AnalyzerWindow()
                self.addCleanup(analyzer.deleteLater)
                self.addCleanup(analyzer.close)
                analyzer.analysis_report = AnalysisReport(
                    mode="no_keywords",
                    summary=[{
                        "CONCETTO PRINCIPALE DEL GRUPPO": "Perdita olio",
                        "NUMERO DI OCCORRENZE": 2,
                        "DATA PIU RECENTE": "2026-07-10",
                        "RESPONSABILE": "Mario Rossi",
                    }],
                    metadata={"groups": 1},
                )

                # Con scelta annullata il salvataggio file non viene aperto.
                with mock.patch("collaudo_suite.analyzer.app.QDialog.exec", return_value=QDialog.DialogCode.Rejected), \
                        mock.patch("collaudo_suite.analyzer.app.QFileDialog.getSaveFileName") as save_dlg:
                    analyzer.export_analysis_report()
                save_dlg.assert_not_called()

                # Di default Esporta report usa la vista essenziale a 4 colonne su qualsiasi formato scelto.
                captured: list[tuple[AnalysisReport, str, str]] = []
                out_xlsx = str(Path(tmp) / "out.xlsx")
                with mock.patch("collaudo_suite.analyzer.app.QDialog.exec", return_value=QDialog.DialogCode.Accepted), \
                        mock.patch(
                            "collaudo_suite.analyzer.app.QFileDialog.getSaveFileName",
                            return_value=(out_xlsx, "Excel essenziale (*.xlsx)"),
                        ) as save_dlg, \
                        mock.patch.object(
                            analyzer,
                            "_start_report_export",
                            side_effect=lambda rep, p, f: captured.append((rep, p, f)),
                        ):
                    analyzer.export_analysis_report()

                assert "Excel essenziale (*.xlsx)" in save_dlg.call_args.args[3]
                assert "PDF essenziale (*.pdf)" in save_dlg.call_args.args[3]
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0][0].metadata.get("export_mode"), "essential")
                self.assertNotIn("export_mode", analyzer.analysis_report.metadata)

    def test_ensure_models_background_downloads_missing_llm(self):
        from collaudo_suite.analyzer.ai_engine.model_installer import ModelInstallResult

        analyzer = self.window.analyzer
        with tempfile.TemporaryDirectory() as tmp:
            target_llm = Path(tmp) / "Qwen3-4B-int4-ov"

            def fake_ensure(cfg, **_kw):
                target_llm.mkdir(parents=True, exist_ok=True)
                for fname in ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml"):
                    (target_llm / fname).write_bytes(b"ok")
                return [
                    ModelInstallResult(
                        kind="llm",
                        model_id=cfg.llm_model,
                        display_name="Qwen3 4B INT4",
                        target_dir=target_llm,
                        downloaded=True,
                        ready=True,
                    )
                ]

            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)

            with mock.patch(
                "collaudo_suite.analyzer.app.missing_ai_models",
                return_value=[("llm", "qwen3_4b_int4", target_llm)],
            ), mock.patch(
                "collaudo_suite.analyzer.app.ensure_configured_ai_models",
                side_effect=fake_ensure,
            ):
                analyzer.ensure_models_background(silent=True)
                self.assertIsNotNone(analyzer._model_worker)
                analyzer._model_worker.finished.connect(loop.quit)
                timer.start(10000)
                try:
                    loop.exec()
                finally:
                    timer.stop()
                self.app.processEvents()

            self.assertIsNone(analyzer._model_worker)
            self.assertTrue(analyzer.btn_download_ai.isEnabled())
            self.assertEqual(analyzer.lbl_status.text(), "Modelli AI pronti.")


if __name__ == "__main__":
    unittest.main()
