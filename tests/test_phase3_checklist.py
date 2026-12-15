"""Test di regressione per Fase 3 (§15, §16, §17) — Checklist, Procedure e Controlli Strutturati.

Autore: Enrico Martini
Versione iniziale: 0.0.1
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from collaudo_suite.checklist.core import ChecklistItem, ChecklistRecord, export_pdf
from collaudo_suite.checklist.procedures import (
    TechnicalProcedureLibrary,
    parse_procedure_document,
)
from collaudo_suite.checklist.sampling import (
    MANDATORY_SAFETY_DEFINITIONS,
    SAMPLING_MODE_RANDOM,
    SAMPLING_MODE_RISK_MIXED,
    MapPoolCandidate,
    MapPopulationStats,
    RiskSamplingConfig,
    select_checklist_controls,
)
from collaudo_suite.checklist.structured_controls import (
    CONFLICT_TECH_DATA_LABEL,
    MISSING_TECH_DATA_LABEL,
    ORIGIN_AI_GENERATED,
    ORIGIN_APPROVED_PROCEDURE,
    ORIGIN_OPERATOR_VALIDATED,
    VALIDATION_OPERATOR_OK,
    StructuredControl,
    build_structured_control,
)
from collaudo_suite.control_exchange import (
    ExternalControl,
    export_controls_json,
    export_controls_xlsx,
    import_controls,
)


def test_structured_control_complete_fields_without_invented_data() -> None:
    """§15: senza procedura approvata, nessuna tolleranza inventata e niente solo 'Verificare '."""
    ctrl = build_structured_control(
        origin_anomaly="Asse X: perdita olio su centralina idraulica in lavoro",
        machine_config="NC300 / Testa 5 assi",
        technical_codes="EV12",
        occurrences=4,
        involved_orders=2,
        tickets=["1024", "1098"],
        symptom="Perdita olio",
        failure_mode="Tenuta raccordo allentata",
        operating_condition="Ciclo di prova pressione",
        corrective_action="Sostituzione o-ring",
    )

    assert ctrl.control_id.startswith("CTRL-")
    assert not ctrl.title.lower().startswith("verificare ")
    assert ctrl.component == "Asse X"
    assert ctrl.machine_config == "NC300 / Testa 5 assi"
    assert "4 occorrenze" in ctrl.anomaly_frequency
    assert "2 commesse" in ctrl.anomaly_frequency
    assert ctrl.map_tickets == ["1024", "1098"]
    assert ctrl.what_check
    assert ctrl.why_check
    assert ctrl.who_role
    assert ctrl.when_phase
    assert "EV12" in ctrl.where_location
    # Senza fonti approvate deve segnalare esplicitamente dato non disponibile
    assert ctrl.tolerance == MISSING_TECH_DATA_LABEL
    assert ctrl.how_method == MISSING_TECH_DATA_LABEL
    assert ctrl.instrumentation == MISSING_TECH_DATA_LABEL
    assert ctrl.unit_of_measure == MISSING_TECH_DATA_LABEL
    assert ctrl.reference_procedure == MISSING_TECH_DATA_LABEL
    assert ctrl.reference_revision == MISSING_TECH_DATA_LABEL
    assert ctrl.origin_kind == ORIGIN_AI_GENERATED


def test_structured_control_hazard_guardrail_and_operator_validation() -> None:
    """§15: guardrail su contesto pericoloso e separazione da validazione operatore."""
    ctrl = build_structured_control(
        origin_anomaly="Esclusione sicurezza ripari mobili con quadro elettrico 400V aperto",
        category="Sicurezza",
        corrective_action="Escludere interblocco e avviare mandrino in rotazione",
        llm_only=True,
    )
    assert ctrl.safety_warning
    assert "Escludere interblocco" not in ctrl.what_check
    assert ctrl.origin_kind == ORIGIN_AI_GENERATED

    ctrl.mark_operator_validated("Enrico Martini", "Verificato con schema sicurezza rev. 3")
    assert ctrl.origin_kind == ORIGIN_OPERATOR_VALIDATED
    assert ctrl.validation_status == VALIDATION_OPERATOR_OK
    assert ctrl.validated_by == "Enrico Martini"
    assert ctrl.validated_at


def test_procedure_library_imports_all_supported_formats(tmp_path: Path) -> None:
    """§16: importazione locale multi-formato DOCX, PDF, TXT, Markdown, HTML."""
    from docx import Document
    from reportlab.pdfgen import canvas

    txt_path = tmp_path / "proc_idraulica_rev2.txt"
    txt_path.write_text(
        "1. Verifica tenuta centralina\n"
        "Famiglia: NC300\n"
        "Modello: NC300 EVO\n"
        "Componente: Impianto idraulico\n"
        "Fase: Collaudo idraulico\n"
        "Tipologia: Funzionale\n"
        "Metodo: Pressurizzare circuito e verificare assenza trafilamenti ai raccordi.\n"
        "Tolleranza: 120 +/- 5 bar\n"
        "Unità di misura: bar\n"
        "Strumentazione: Manometro digitale tarato 0-250 bar\n",
        encoding="utf-8",
    )

    md_path = tmp_path / "proc_assi_rev4.md"
    md_path.write_text(
        "# Controllo gioco Asse X\n"
        "Famiglia: GENYA\n"
        "Modello: GENYA 1200\n"
        "Configurazione: 5 assi\n"
        "Componente: Asse X\n"
        "Fase: Collaudo geometrico\n"
        "Tipologia: Geometrico\n"
        "Metodo: Eseguire inversione passo su comparatore centesimale.\n"
        "Tolleranza: <= 0.015 mm\n"
        "Unità di misura: mm\n",
        encoding="utf-8",
    )

    html_path = tmp_path / "proc_mandrino_rev1.html"
    html_path.write_text(
        "<html><body><h1>Verifica elettromandrino</h1>"
        "<p>Componente: Elettromandrino / Mandrino</p>"
        "<p>Metodo: Rilevare vibrazioni in regime stazionario.</p>"
        "<p>Tolleranza: <= 1.5 mm/s RMS</p>"
        "</body></html>",
        encoding="utf-8",
    )

    docx_path = tmp_path / "proc_pneumatica_rev3.docx"
    doc = Document()
    doc.add_heading("Verifica impianto pneumatico", level=1)
    doc.add_paragraph("Famiglia: NC300")
    doc.add_paragraph("Componente: Impianto pneumatico")
    doc.add_paragraph("Metodo: Verificare pressione linea principale e stabilità regolatore.")
    doc.add_paragraph("Tolleranza: 6.0 +/- 0.2 bar")
    doc.save(str(docx_path))

    pdf_path = tmp_path / "proc_sicurezza_rev5.pdf"
    c = canvas.Canvas(str(pdf_path))
    c.drawString(40, 780, "1. Verifica funghi arresto emergenza")
    c.drawString(40, 760, "Componente: Circuito di emergenza e sicurezze")
    c.drawString(40, 740, "Metodo: Azionare fungo e verificare taglio potenza categoria 0.")
    c.drawString(40, 720, "Tolleranza: Arresto immediato <= 0.5 s")
    c.save()

    lib = TechnicalProcedureLibrary(tmp_path / "lib.json")
    for p in (txt_path, md_path, html_path, docx_path, pdf_path):
        imported = lib.import_document(p, approved=True)
        assert imported, f"Nessuna sezione importata da {p.name}"

    assert len(lib.sections) >= 5
    formats = {s.doc_format for s in lib.sections}
    assert formats == {"txt", "markdown", "html", "docx", "pdf"}

    # Verifica associazione filtri metadati (§16)
    res_x = lib.search_sections(query="gioco inversione", machine_family="GENYA", component="Asse X", approved_only=True)
    assert res_x and res_x[0].doc_name == md_path.name
    assert res_x[0].doc_revision == "4"
    assert "rev. 4" in res_x[0].citation()

    res_pdf = lib.search_sections(query="emergenza fungo", approved_only=True)
    assert any(s.doc_format == "pdf" for s in res_pdf)


def test_procedure_approved_only_and_conflict_detection(tmp_path: Path) -> None:
    """§16: solo procedure approvate in risoluzione e rilevamento conflitti senza scelta arbitraria."""
    lib = TechnicalProcedureLibrary(tmp_path / "lib.json")
    draft = tmp_path / "bozza_asse_y_rev1.txt"
    draft.write_text(
        "1. Controllo Asse Y\n"
        "Componente: Asse Y\n"
        "Metodo: Metodo bozza non approvato.\n"
        "Tolleranza: +/- 0.50 mm\n",
        encoding="utf-8",
    )
    lib.import_document(draft, approved=False)

    ctrl_unapproved = build_structured_control(
        origin_anomaly="Asse Y fuori tolleranza geometrica",
        procedure_library=lib,
    )
    assert ctrl_unapproved.tolerance == MISSING_TECH_DATA_LABEL
    assert ctrl_unapproved.reference_procedure == MISSING_TECH_DATA_LABEL

    app1 = tmp_path / "spec_a_rev1.txt"
    app1.write_text(
        "1. Taratura Asse Y\n"
        "Componente: Asse Y\n"
        "Metodo: Misura laser su tutta la corsa Asse Y.\n"
        "Tolleranza: <= 0.010 mm\n",
        encoding="utf-8",
    )
    lib.import_document(app1, approved=True)

    ctrl_approved = build_structured_control(
        origin_anomaly="Asse Y fuori tolleranza geometrica",
        procedure_library=lib,
    )
    assert ctrl_approved.tolerance == "<= 0.010 mm"
    assert ctrl_approved.reference_procedure == app1.name
    assert ctrl_approved.reference_revision == "1"
    assert ctrl_approved.origin_kind == ORIGIN_APPROVED_PROCEDURE

    # Seconda procedura approvata con tolleranza discordante
    app2 = tmp_path / "spec_b_rev2.txt"
    app2.write_text(
        "1. Taratura Asse Y alternativa\n"
        "Componente: Asse Y\n"
        "Metodo: Misura laser su tutta la corsa Asse Y.\n"
        "Tolleranza: <= 0.025 mm\n",
        encoding="utf-8",
    )
    lib.import_document(app2, approved=True)

    ctrl_conflict = build_structured_control(
        origin_anomaly="Asse Y fuori tolleranza geometrica",
        procedure_library=lib,
    )
    assert ctrl_conflict.conflicts
    assert ctrl_conflict.tolerance == CONFLICT_TECH_DATA_LABEL
    assert len(ctrl_conflict.procedure_citations) >= 2


def test_risk_mixed_sampling_mandatory_safety_llm_guard_and_audit(tmp_path: Path) -> None:
    """§17: sicurezza obbligatoria mai campionata, no gravità definitiva solo LLM, audit seed/popolazione e PDF."""
    today = date(2026, 12, 10)
    candidates = [
        MapPoolCandidate(
            item=ChecklistItem("Fungo emergenza non ripristina blocco", "map.xlsx", "MAP", ticket_number="9001"),
            ticket_date=today - timedelta(days=40),
            commercial_code="NC300",
            occurrences_hint=1,
            is_critical_rule=True,
            llm_only_severity=False,
        ),
        MapPoolCandidate(
            item=ChecklistItem("Perdita aria su ventose tavola", "map.xlsx", "MAP", ticket_number="9002"),
            ticket_date=today - timedelta(days=90),
            commercial_code="NC300",
            occurrences_hint=5,
            is_critical_rule=False,
            llm_only_severity=False,
        ),
        MapPoolCandidate(
            item=ChecklistItem("Allarme encoder asse Z recente", "map.xlsx", "MAP", ticket_number="9003"),
            ticket_date=today - timedelta(days=5),
            commercial_code="NC300",
            occurrences_hint=1,
            is_critical_rule=False,
            llm_only_severity=False,
        ),
        MapPoolCandidate(
            item=ChecklistItem("Segnalazione minore carter solo LLM", "map.xlsx", "MAP", ticket_number="9004"),
            ticket_date=today - timedelta(days=120),
            commercial_code="NC300",
            occurrences_hint=1,
            # Anche se is_critical_rule=True, llm_only_severity=True non deve consentire selezione critica automatica
            is_critical_rule=True,
            llm_only_severity=True,
        ),
    ]
    stats = MapPopulationStats(
        dataset_version="map.xlsx@abc12345 (1024B)",
        total_rows_read=10,
        rejected_status_count=2,
        out_of_period_count=1,
        filter_mismatch_count=3,
        eligible_pool_size=len(candidates),
    )

    cfg = RiskSamplingConfig(
        mode=SAMPLING_MODE_RISK_MIXED,
        total_target_count=3,
        critical_quota=1,
        recurrent_quota=1,
        recent_quota=1,
        random_quota=0,
        recent_days=30,
        random_seed=42,
        include_mandatory_safety=True,
    )
    safety_items, map_items, audit = select_checklist_controls(
        candidates,
        cfg,
        population_stats=stats,
        filters_meta={"commercial_code": "NC300", "period": "1 anno"},
        reference_date=today,
        machine_config="NC300",
    )

    # Tutti i controlli obbligatori di sicurezza presenti (non soggetti a campionamento)
    assert len(safety_items) == len(MANDATORY_SAFETY_DEFINITIONS)
    assert all(i.kind == "SICUREZZA" for i in safety_items)
    # Anche i target MAP = 0 non esclude i controlli obbligatori di sicurezza
    safety_zero, map_zero, _ = select_checklist_controls(
        candidates,
        RiskSamplingConfig(mode=SAMPLING_MODE_RISK_MIXED, total_target_count=0, random_seed=42),
        population_stats=stats,
        reference_date=today,
    )
    assert len(safety_zero) == len(MANDATORY_SAFETY_DEFINITIONS)
    assert map_zero == []

    # Bucket critico, ricorrente e recente selezionati correttamente; item llm_only_severity non entra come critico
    by_ticket = {i.ticket_number: i for i in map_items}
    assert by_ticket["9001"].risk_bucket == "Critico (Sicurezza)"
    assert by_ticket["9002"].risk_bucket == "Ricorrente"
    assert by_ticket["9003"].risk_bucket == "Recente"
    assert "9004" not in by_ticket or by_ticket["9004"].risk_bucket != "Critico (Sicurezza)"

    assert audit.seed == 42
    assert audit.dataset_version == "map.xlsx@abc12345 (1024B)"
    assert audit.population["mandatory_included"] == len(MANDATORY_SAFETY_DEFINITIONS)

    # Modalità classica preserva retrocompatibilità (nessuna sezione sicurezza forzata)
    s_rand, m_rand, audit_rand = select_checklist_controls(
        candidates,
        RiskSamplingConfig(mode=SAMPLING_MODE_RANDOM, total_target_count=2, random_seed=7),
        population_stats=stats,
        reference_date=today,
    )
    assert s_rand == []
    assert len(m_rand) == 2
    assert audit_rand.mode == SAMPLING_MODE_RANDOM

    # Export PDF con audit e dati strutturati
    pdf_out = tmp_path / "checklist_audit.pdf"
    records = [ChecklistRecord(i.text, i.source, i.kind, ticket_number=i.ticket_number, structured=i.structured, risk_bucket=i.risk_bucket, validation_status=i.validation_status, origin_kind=i.origin_kind) for i in (safety_items + map_items)]
    export_pdf(
        records,
        pdf_out,
        header_info={"collaudatore": "Enrico Martini", "reparto": "Collaudo", "data": "10/12/2026", "numero_commessa": "C-100"},
        seed=audit.seed,
        sampling_audit=audit.to_dict(),
    )
    assert pdf_out.is_file()
    assert pdf_out.stat().st_size > 1500

    sections = parse_procedure_document(pdf_out, approved=True)
    assert sections
    full_pdf_text = "\n".join(f"{s.section_title}\n{s.body_text}" for s in sections)
    assert "Controllo funghi" in full_pdf_text or "emergenza" in full_pdf_text
    assert "Fungo emergenza non ripristina blocco" in full_pdf_text
    assert "[CTRL-" not in full_pdf_text
    assert "Origine selezione:" not in full_pdf_text
    assert "HOW:" not in full_pdf_text


def test_control_exchange_preserves_structured_payload_roundtrip(tmp_path: Path) -> None:
    """§15: i controlli strutturati da Analyzer sopravvivono a XLSX e JSON exchange."""
    ctrl = build_structured_control(
        origin_anomaly="Vibrazione eccessiva mandrino HSK63",
        machine_config="NC300",
        occurrences=3,
        tickets=["501"],
    )
    ext = ExternalControl(
        control=ctrl.compact_text(),
        original=ctrl.origin_anomaly,
        occurrences=3,
        ticket="501",
        machine="NC300",
        structured=ctrl.to_dict(),
    )
    xlsx_path = tmp_path / "controlli.xlsx"
    export_controls_xlsx([ext], xlsx_path)
    reloaded = import_controls(xlsx_path)
    assert len(reloaded) == 1
    assert reloaded[0].structured.get("control_id") == ctrl.control_id
    assert reloaded[0].structured.get("what_check") == ctrl.what_check

    json_path = tmp_path / "controlli.json"
    export_controls_json([ext], json_path)
    reloaded_json = import_controls(json_path)
    assert len(reloaded_json) == 1
    assert reloaded_json[0].structured.get("control_id") == ctrl.control_id
    assert reloaded_json[0].structured.get("what_check") == ctrl.what_check


def test_checklist_window_phase3_workflow_and_project_roundtrip(tmp_path: Path) -> None:
    """§15-17 GUI: ChecklistWindow con modalità rischio, controlli sicurezza, dettaglio 5W+1H e save/load."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QDialog

    from collaudo_suite.checklist.app import ChecklistWindow

    app = QApplication.instance() or QApplication([])
    ini = str(tmp_path / "checklist_phase3.ini")
    with mock.patch(
        "collaudo_suite.checklist.app.QSettings",
        side_effect=lambda *_a, **_kw: QSettings(ini, QSettings.Format.IniFormat),
    ), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path)}):
        win = ChecklistWindow()
        try:
            idx_risk = win.sampling_mode_combo.findData(SAMPLING_MODE_RISK_MIXED)
            assert idx_risk >= 0
            win.sampling_mode_combo.setCurrentIndex(idx_risk)
            win.sampling_config.random_seed = 12345
            win.map_count_spin.setValue(1)
            fake_item = ChecklistItem("Perdita aria su valvola", "fake.xlsx", "MAP", ticket_number="888")
            win._map_candidates = [MapPoolCandidate(item=fake_item, occurrences_hint=2)]
            win._map_population_stats = MapPopulationStats(dataset_version="fake.xlsx@111", eligible_pool_size=1)

            fake_map = tmp_path / "fake_map.xlsx"
            fake_map.write_bytes(b"placeholder")
            win.map_file_edit.setText(str(fake_map))
            win.refresh_preview(_loaded_map_pool=[fake_item])

            kinds = {i.kind for i in win.current_items}
            assert "SICUREZZA" in kinds
            assert "MAP" in kinds
            assert win.last_sampling_audit is not None
            assert win.last_sampling_audit.seed == 12345

            # Verifica ispezione e validazione operatore tramite dialogo mockato
            first_data_row = next(r for r, i in enumerate(win.table_row_to_item_index) if i is not None)
            win.table.selectRow(first_data_row)
            first_idx = win.table_row_to_item_index[first_data_row]
            assert first_idx is not None
            sample_ctrl = StructuredControl.from_dict(win.current_items[first_idx].structured or {})
            sample_ctrl.mark_operator_validated("Enrico Martini")

            with mock.patch("collaudo_suite.checklist.app.StructuredControlDialog") as dlg_cls:
                dlg_inst = dlg_cls.return_value
                dlg_inst.exec.return_value = QDialog.DialogCode.Accepted
                dlg_inst.result_control = sample_ctrl
                win._inspect_selected_control()

            assert win.current_items[first_idx].origin_kind == ORIGIN_OPERATOR_VALIDATED
            map_items_in_win = [i for i in win.current_items if i.kind == "MAP"]
            assert map_items_in_win
            assert all(i.text == "Perdita aria su valvola" for i in map_items_in_win)

            # Salvataggio & ricaricamento .rcl.json
            project_path = tmp_path / "phase3_work.rcl.json"
            assert win._save_work_to(project_path, show_confirmation=False)
            saved_data = json.loads(project_path.read_text(encoding="utf-8"))
            assert saved_data["sampling_audit"]["seed"] == 12345

            with mock.patch("collaudo_suite.checklist.app.QFileDialog.getOpenFileName", return_value=(str(project_path), "")):
                win.load_work()
            assert any(i.kind == "SICUREZZA" for i in win.current_items)
            assert any(i.origin_kind == ORIGIN_OPERATOR_VALIDATED for i in win.current_items)
        finally:
            win.close()
            win.wait_for_background_tasks(1000)
            win.deleteLater()
            app.processEvents()


def test_load_enriched_map_pool_from_xlsx_with_dates_status_and_occurrences(tmp_path: Path) -> None:
    """§17: lettura reale file MAP XLSX con esclusione rifiutati, frequenza ricorrente e criticità."""
    from openpyxl import Workbook

    from collaudo_suite.checklist.sampling import load_enriched_map_pool

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["Ticket Number", "Commercial code", "Title", "Status", "Last Modify"])
    ws.append(["1001", "NC300-01", "Perdita aria valvola tavola", "Open", date(2026, 11, 15)])
    ws.append(["1002", "NC300-02", "Perdita aria valvola tavola", "Open", date(2026, 12, 1)])
    ws.append(["1003", "NC300-03", "Fungo emergenza non ripristina blocco", "Open", date(2026, 10, 20)])
    ws.append(["1004", "NC300-04", "Ticket rifiutato non valido", "Rifiutato", date(2026, 12, 2)])
    ws.append(["1005", "GENYA-01", "Altra famiglia macchina", "Open", date(2026, 12, 2)])
    xlsx_path = tmp_path / "map_sample.xlsx"
    wb.save(xlsx_path)

    candidates, stats = load_enriched_map_pool(
        xlsx_path,
        "NC300",
        reference_date=date(2026, 12, 10),
        months_back=12,
    )
    assert stats.total_rows_read == 5
    assert stats.rejected_status_count == 1
    assert stats.filter_mismatch_count == 1
    assert stats.eligible_pool_size == 3
    assert stats.dataset_version.startswith("map_sample.xlsx@")

    by_ticket = {c.item.ticket_number: c for c in candidates}
    assert by_ticket["1001"].occurrences_hint == 2
    assert by_ticket["1002"].occurrences_hint == 2
    assert by_ticket["1003"].is_critical_rule is True
    assert "1004" not in by_ticket
    assert "1005" not in by_ticket


def test_dialogs_procedure_structured_and_sampling_config(tmp_path: Path) -> None:
    """§15-§17 GUI: verifica ProcedureLibraryDialog, StructuredControlDialog e SamplingConfigDialog."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from collaudo_suite.checklist.dialogs import (
        ProcedureLibraryDialog,
        SamplingConfigDialog,
        StructuredControlDialog,
    )

    app = QApplication.instance() or QApplication([])

    proc_file = tmp_path / "proc_valvola_rev7.txt"
    proc_file.write_text(
        "1. Controllo elettrovalvola linea principale\n"
        "Componente: Impianto pneumatico\n"
        "Metodo: Verificare tenuta e commutazione a 6 bar.\n"
        "Tolleranza: 6.0 +/- 0.2 bar\n",
        encoding="utf-8",
    )

    lib_path = tmp_path / "proc_lib.json"
    proc_dlg = ProcedureLibraryDialog(library_path=lib_path)
    try:
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        with mock.patch("collaudo_suite.checklist.dialogs.QFileDialog.getOpenFileName", return_value=(str(proc_file), "")), \
                mock.patch("collaudo_suite.checklist.dialogs.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes), \
                mock.patch("collaudo_suite.checklist.dialogs.QMessageBox.information"):
            proc_dlg._import_document_dialog()
            assert proc_dlg._import_thread is not None
            proc_dlg._import_thread.finished.connect(loop.quit)
            timer.start(10000)
            try:
                loop.exec()
            finally:
                timer.stop()
            app.processEvents()
        assert proc_dlg.table.rowCount() >= 1
    finally:
        proc_dlg.close()
        proc_dlg.deleteLater()

    ctrl = build_structured_control(origin_anomaly="Perdita aria su elettrovalvola", machine_config="NC300")
    ctrl_dlg = StructuredControlDialog(ctrl, default_operator="Enrico Martini", editable=True)
    try:
        ctrl_dlg.edits["tolerance"].setText("6.0 bar")  # type: ignore[union-attr]
        ctrl_dlg._accept_as_validated()
        assert ctrl_dlg.result_control.origin_kind == ORIGIN_OPERATOR_VALIDATED
        assert ctrl_dlg.result_control.tolerance == "6.0 bar"
    finally:
        ctrl_dlg.close()
        ctrl_dlg.deleteLater()

    samp_dlg = SamplingConfigDialog(RiskSamplingConfig())
    try:
        idx = samp_dlg.combo_mode.findData(SAMPLING_MODE_RISK_MIXED)
        samp_dlg.combo_mode.setCurrentIndex(idx)
        samp_dlg.spin_critical.setValue(2)
        samp_dlg.spin_seed.setValue(99)
        samp_dlg._accept()
        assert samp_dlg.result_config.mode == SAMPLING_MODE_RISK_MIXED
        assert samp_dlg.result_config.critical_quota == 2
        assert samp_dlg.result_config.random_seed == 99
    finally:
        samp_dlg.close()
        samp_dlg.deleteLater()
        app.processEvents()


def test_analyzer_populate_controls_builds_and_exports_structured_controls(tmp_path: Path) -> None:
    """§15: AnalyzerWindow costruisce controlli strutturati 5W+1H per ogni gruppo senza alterare le 8 colonne."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from collaudo_suite.analyzer.app import AnalyzerWindow
    from collaudo_suite.analyzer.models import AnalysisReport

    QApplication.instance() or QApplication([])
    ini = str(tmp_path / "analyzer_phase3.ini")
    with mock.patch(
        "collaudo_suite.analyzer.app.QSettings",
        side_effect=lambda *_a, **_kw: QSettings(ini, QSettings.Format.IniFormat),
    ), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path)}):
        analyzer = AnalyzerWindow()
        try:
            report = AnalysisReport(
                mode="no_keywords",
                summary=[{
                    "CONCETTO PRINCIPALE DEL GRUPPO": "Perdita olio su centralina asse X",
                    "CONCETTO BREVE": "Perdita olio centralina",
                    "NUMERO DI OCCORRENZE": 3,
                    "COMMESSE_COINVOLTE": 2,
                    "DATA PIU RECENTE": "2026-12-01",
                    "RESPONSABILE": "Collaudo Meccanico",
                    "CATEGORIA": "Idraulica",
                    "CODICI_TECNICI": "EV10",
                    "SINTOMO": "Perdita olio",
                    "MODALITA_GUASTO": "Trafilamento raccordo",
                }],
            )
            analyzer._populate_controls_table(report)
            assert analyzer.controls_table.columnCount() == 8
            assert analyzer.controls_table.rowCount() == 1
            selected = analyzer.selected_controls()
            assert len(selected) == 1
            assert selected[0].control == "Perdita olio su centralina asse X"
            assert selected[0].structured
            assert selected[0].structured["component"] == "Asse X"
            assert selected[0].structured["tolerance"] == MISSING_TECH_DATA_LABEL
            assert "Controllare stato" not in selected[0].control
        finally:
            analyzer.close()
            analyzer.wait_for_background_tasks(1000)
            analyzer.deleteLater()

