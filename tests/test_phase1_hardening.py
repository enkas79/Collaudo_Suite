"""Test di regressione completi per la Fase 1 (§4–§9) di Collaudo Suite."""
from __future__ import annotations

import csv
import time
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.ai_engine.cache_manager import AICacheManager
from collaudo_suite.analyzer.ai_engine.config import load_ai_config
from collaudo_suite.analyzer.ai_engine.dictionary_manager import BretonDictionaryManager
from collaudo_suite.analyzer.ai_engine.llm_engine import LocalLLMEngine
from collaudo_suite.analyzer.ai_engine.prompts import (
    DECISION_ACCEPTED,
    DECISION_REJECTED,
    DECISION_REVIEW_REQUIRED,
    confidence_to_percent,
    extract_json_object,
    validate_anomaly_payload,
    validate_cluster_payload,
    validate_pair_payload,
)
from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.excel_utils import IntentionalFormula, sanitize_spreadsheet_value
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.memory import AssociationMemory, pair
from collaudo_suite.analyzer.models import AnalysisParams, AnalysisReport
from collaudo_suite.control_exchange import ExternalControl, export_controls_xlsx


def _make_xlsx(path: Path, rows: list[tuple[object, object, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Punti Aperti"
    for r_idx, (desc, dt, owner) in enumerate(rows, start=14):
        ws.cell(r_idx, 2, desc)
        if dt is not None:
            ws.cell(r_idx, 5, dt)
        if owner is not None:
            ws.cell(r_idx, 10, owner)
    wb.save(path)


# ---------------------------------------------------------------------------
# §4. Validazione rigorosa delle risposte LLM
# ---------------------------------------------------------------------------

def test_prompts_reject_malformed_boolean_strings_nan_infinity_missing_extra_and_prose():
    # Testo estraneo al JSON non deve essere accettato con estrazione euristica {...}
    assert extract_json_object('Ecco la risposta: {"coerente": true} fine') is None
    assert extract_json_object("") is None
    assert extract_json_object("{}") is None
    assert extract_json_object('{"confidenza": NaN}') is None
    assert extract_json_object('{"confidenza": Infinity}') is None
    assert extract_json_object('{"confidenza": -Infinity}') is None

    # Stringhe booleane ("true"/"false") devono essere rifiutate, mai convertite in bool
    bad_str_bool = validate_pair_payload(
        {
            "relazione": "equivalente",
            "accorpare": "false",
            "confidenza": 0.9,
            "descrizione_comune": "X",
            "motivazione": "Y",
        }
    )
    assert bad_str_bool["valid_json"] is False
    assert bad_str_bool["accorpare"] is False
    assert bad_str_bool["decision"] == DECISION_REVIEW_REQUIRED

    bad_cluster_bool = validate_cluster_payload(
        {
            "coerente": "false",
            "descrizione_sintetica": "X",
            "componenti_coinvolti": "",
            "sintesi_sintomo": "",
            "intervento_tipico": "",
            "note_validazione": "",
        },
        "fallback",
    )
    assert bad_cluster_bool["valid_json"] is False
    assert bad_cluster_bool["coerente"] is False
    assert bad_cluster_bool["decision"] == DECISION_REVIEW_REQUIRED

    # Campi obbligatori mancanti o campi extra non previsti
    missing_pair = validate_pair_payload({"relazione": "equivalente", "accorpare": True})
    assert missing_pair["valid_json"] is False
    assert missing_pair["decision"] == DECISION_REVIEW_REQUIRED

    extra_pair = validate_pair_payload(
        {
            "relazione": "equivalente",
            "accorpare": True,
            "confidenza": 0.9,
            "descrizione_comune": "X",
            "motivazione": "Y",
            "extra_inatteso": 123,
        }
    )
    assert extra_pair["valid_json"] is False
    assert extra_pair["decision"] == DECISION_REVIEW_REQUIRED

    # Tipi non previsti o confidenza fuori scala / bool / string / NaN
    bad_conf = validate_anomaly_payload(
        {
            "componente": "Mandrino",
            "asse": "Z",
            "codice_allarme": "",
            "sintomo": "Perdita",
            "causa_ipotetica": "",
            "intervento_correttivo": "",
            "descrizione_sintetica": "Perdita mandrino",
            "categoria_tecnica": "Meccanica",
            "confidenza": float("nan"),
        },
        "Perdita",
    )
    assert bad_conf["valid_json"] is False
    assert bad_conf["decision"] == DECISION_REVIEW_REQUIRED

    bad_type = validate_pair_payload(
        {
            "relazione": 123,
            "accorpare": True,
            "confidenza": 0.5,
            "descrizione_comune": "X",
            "motivazione": "Y",
        }
    )
    assert bad_type["valid_json"] is False
    assert bad_type["decision"] == DECISION_REVIEW_REQUIRED

    # Scala confidenza [0, 1] e conversione UI percentuale
    ok_pair = validate_pair_payload(
        {
            "relazione": "equivalente",
            "accorpare": True,
            "confidenza": 0.875,
            "descrizione_comune": "Perdita olio mandrino",
            "motivazione": "Identico problema",
        }
    )
    assert ok_pair["valid_json"] is True
    assert ok_pair["decision"] == DECISION_ACCEPTED
    assert ok_pair["confidenza"] == 0.875
    assert confidence_to_percent(ok_pair["confidenza"]) == 87.5

    # Risposta esplicita non coerente -> DECISION_REJECTED
    rejected_cluster = validate_cluster_payload(
        {
            "coerente": False,
            "descrizione_sintetica": "Misto",
            "componenti_coinvolti": "X",
            "sintesi_sintomo": "Y",
            "intervento_tipico": "Z",
            "note_validazione": "Anomalie non compatibili",
        },
        "fallback",
    )
    assert rejected_cluster["valid_json"] is True
    assert rejected_cluster["coerente"] is False
    assert rejected_cluster["decision"] == DECISION_REJECTED


def test_llm_engine_timeout_and_runtime_error_produce_review_required_and_no_cache(tmp_path):
    cfg = load_ai_config()
    cfg.llm_timeout_sec = 0.5
    cache = AICacheManager(tmp_path / "llm_cache.sqlite3", enabled=True)
    engine = LocalLLMEngine(cfg, cache=cache, dictionary_sha256="dtest")

    # Simula modello caricato che va in errore / timeout durante generazione
    def raise_timeout(_prompt, *, max_new_tokens, check_stop):
        raise TimeoutError("Timeout LLM dopo 0.5s")

    engine._generate_raw = raise_timeout  # type: ignore[method-assign]
    engine._pipeline = object()

    pair_res = engine.evaluate_pair("A", "a", "B", "b", {}, 80.0)
    assert pair_res["valid_json"] is False
    assert pair_res["accorpare"] is False
    assert pair_res["decision"] == DECISION_REVIEW_REQUIRED

    clust_res = engine.validate_cluster("Rep A", ["Rep A", "Rep B"], {})
    assert clust_res["valid_json"] is False
    assert clust_res["coerente"] is False
    assert clust_res["decision"] == DECISION_REVIEW_REQUIRED

    anom_res = engine.analyze_anomaly("Orig", "orig", {})
    assert anom_res["valid_json"] is False
    assert anom_res["decision"] == DECISION_REVIEW_REQUIRED

    # Gli errori non devono finire nella cache LLM
    assert cache.stats()["cached_llm"] == 0

    # Verifica interruzione streamer su scadenza deadline in _generate_raw
    class FakePipe:
        def generate(self, _prompt, _gen_cfg, streamer=None):
            # Margine ampio rispetto al floor di 0.05s in _generate_raw (timer Windows ~15.6ms)
            time.sleep(0.15)
            assert streamer is not None
            assert streamer("tok") == 1  # StreamingStatus.STOP per deadline scaduta
            return "tok"

    cfg.llm_timeout_sec = 0.01
    engine._pipeline = FakePipe()
    engine._generate_raw = LocalLLMEngine._generate_raw.__get__(engine, LocalLLMEngine)
    with pytest.raises(TimeoutError, match="Timeout generazione LLM"):
        engine._generate_raw("prompt", max_new_tokens=16, check_stop=lambda: None)


# ---------------------------------------------------------------------------
# §5. Gestione dei gruppi incoerenti + §6 Precedenza memoria + anti-transitività
# ---------------------------------------------------------------------------

def test_incoherent_group_excluded_from_validated_and_routed_to_review(tmp_path, monkeypatch):
    from collaudo_suite.analyzer.ai_engine import embedding_engine, hybrid_engine
    from collaudo_suite.analyzer.ai_engine.embedding_engine import EmbeddingRunInfo

    class StubEmb:
        def __init__(self, config, **_kw):
            self.spec = config.get_embedding_spec()

        def model_ready(self):
            return True, "OK"

        def encode(self, texts, **_kw):
            return np.ones((len(texts), 3), dtype=np.float32), EmbeddingRunInfo(
                model_id=self.spec.id,
                display_name=self.spec.display_name,
                backend="openvino_genai",
                device_used="CPU",
                dimensions=3,
                license=self.spec.license,
                calibrated_threshold=self.spec.calibrated_threshold,
            )

    class IncoherentLLM:
        def __init__(self, config, **_kw):
            self.spec = config.get_llm_spec()
            self.device_used = "CPU"
            self.warnings = []
            self.calls_count = 0

        def model_ready(self):
            return True, "OK"

        def evaluate_pair(self, *_a, **_kw):
            self.calls_count += 1
            return {
                "relazione": "equivalente",
                "accorpare": True,
                "confidenza": 0.85,
                "descrizione_comune": "Anomalie eterogenee",
                "motivazione": "Stessa zona",
                "valid_json": True,
                "decision": DECISION_ACCEPTED,
            }

        def validate_cluster(self, _rep, _members, _ctx, **_kw):
            self.calls_count += 1
            return {
                "coerente": False,
                "descrizione_sintetica": "Gruppo eterogeneo",
                "componenti_coinvolti": "Soffietto / Pompa",
                "sintesi_sintomo": "Misto",
                "intervento_tipico": "Separare",
                "note_validazione": "Componenti differenti accorpati indebitamente",
                "valid_json": True,
                "decision": DECISION_REJECTED,
            }

        def summarize_report(self, *_a, **_kw):
            return ""

        def release(self):
            pass

    monkeypatch.setattr(hybrid_engine, "UnifiedEmbeddingEngine", StubEmb)
    monkeypatch.setattr(embedding_engine, "UnifiedEmbeddingEngine", StubEmb)
    monkeypatch.setattr(hybrid_engine, "LocalLLMEngine", IncoherentLLM)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    f = tmp_path / "f.xlsx"
    _make_xlsx(
        f,
        [
            ("Soffietto laterale danneggiato in apertura", "2026-10-01", "Mario"),
            ("Soffietto laterale urto chiusura trave", "2026-10-02", "Mario"),
        ],
    )
    mem_db = tmp_path / "mem.sqlite3"
    params = AnalysisParams(
        files=[str(f)],
        period_months=0,
        algorithm="ibrido",
        ai_mode="IBRIDA",
        threshold=70,
        min_occurrences=2,
        memory_path=str(mem_db),
        use_memory=True,
    )
    report = ExcelAnalyzer().run(params)
    assert report.summary == []
    assert report.detail == []
    assert len(report.review_groups) == 1
    assert len(report.review_group_members) == 2
    rev = report.review_groups[0]
    assert rev["STATO_VALIDAZIONE"] == DECISION_REJECTED
    assert "Componenti differenti" in rev["MOTIVAZIONE"]
    assert rev["ANOMALIE_INCOMPATIBILI"]
    assert rev["PROPOSTA_SUDDIVISIONE"]
    # Le proposte automatiche NON devono alterare la memoria validata
    assert AssociationMemory(str(mem_db)).load() == {}


def test_memory_hierarchy_and_anti_transitivity_in_hybrid_engine(tmp_path, monkeypatch):
    from collaudo_suite.analyzer.ai_engine import embedding_engine, hybrid_engine
    from collaudo_suite.analyzer.ai_engine.embedding_engine import EmbeddingRunInfo

    class HighSimEmb:
        def __init__(self, config, **_kw):
            self.spec = config.get_embedding_spec()

        def model_ready(self):
            return True, "OK"

        def encode(self, texts, **_kw):
            return np.ones((len(texts), 3), dtype=np.float32), EmbeddingRunInfo(
                model_id=self.spec.id,
                display_name=self.spec.display_name,
                backend="openvino_genai",
                device_used="CPU",
                dimensions=3,
                license=self.spec.license,
                calibrated_threshold=self.spec.calibrated_threshold,
            )

    class AdverseLLM:
        def __init__(self, config, **_kw):
            self.spec = config.get_llm_spec()
            self.device_used = "CPU"
            self.warnings = []
            self.calls_count = 0

        def model_ready(self):
            return True, "OK"

        def evaluate_pair(self, *_a, **_kw):
            self.calls_count += 1
            # Anche se LLM dice non_correlata, la memoria confermata (con compatibilità tecnica) prevale
            return {
                "relazione": "non_correlata",
                "accorpare": False,
                "confidenza": 0.99,
                "descrizione_comune": "",
                "motivazione": "Diverso per LLM",
                "valid_json": True,
                "decision": DECISION_REJECTED,
            }

        def validate_cluster(self, rep, *_a, **_kw):
            self.calls_count += 1
            return {
                "coerente": True,
                "descrizione_sintetica": rep,
                "componenti_coinvolti": "",
                "sintesi_sintomo": "",
                "intervento_tipico": "",
                "note_validazione": "OK",
                "valid_json": True,
                "decision": DECISION_ACCEPTED,
            }

        def summarize_report(self, *_a, **_kw):
            return ""

        def release(self):
            pass

    monkeypatch.setattr(hybrid_engine, "UnifiedEmbeddingEngine", HighSimEmb)
    monkeypatch.setattr(embedding_engine, "UnifiedEmbeddingEngine", HighSimEmb)
    monkeypatch.setattr(hybrid_engine, "LocalLLMEngine", AdverseLLM)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    # A = "Perdita olio mandrino superiore", B = "Trasudamento olio testa mandrino" -> confermate in memoria
    # C = "Perdita olio mandrino inferiore" -> rifiutata con A (A != C), quindi anti-transitività: (A,B,C) MAI insieme!
    a = "Perdita olio mandrino superiore"
    b = "Trasudamento olio testa mandrino"
    c = "Perdita olio mandrino inferiore"
    decisions = {
        pair(a, b): 1,
        pair(a, c): -1,
    }
    engine = hybrid_engine.HybridAIEngine(
        load_ai_config(),
        BretonDictionaryManager(),
        cache=AICacheManager(tmp_path / "c.sqlite3", enabled=False),
    )
    res = engine.run_hybrid_clustering(
        [a, b, c],
        threshold=75,
        min_occurrences=2,
        decisions=decisions,
    )
    grouped_sets = [sorted(r_i for r_i, _ in grp) for _rep, grp in res.refined_groups]
    assert [0, 1] in grouped_sets
    assert all(2 not in g for g in grouped_sets if 0 in g)

    # Verifica conflitto memoria vs vincolo tecnico registrato in memory_conflicts
    tx = "Porta cabina aperta"
    ty = "Porta cabina chiusa"
    res_conflict = engine.run_hybrid_clustering(
        [tx, ty],
        threshold=75,
        min_occurrences=2,
        decisions={pair(tx, ty): 1},
    )
    assert res_conflict.refined_groups == []
    assert any(mc["TIPO_CONFLITTO"] == "Memoria vs Vincolo Tecnico" for mc in res_conflict.memory_conflicts)


# ---------------------------------------------------------------------------
# §7. Conservazione anomalie isolate + §8 Filtro temporale + §9 Formula security
# ---------------------------------------------------------------------------

def test_isolated_critical_unclassified_and_temporal_conservation_and_exports(tmp_path):
    today = date.today()
    serial_ok = (today - timedelta(days=3) - date(1899, 12, 30)).days
    future_iso = (today + timedelta(days=30)).isoformat()
    old_iso = (today - timedelta(days=800)).isoformat()

    p = tmp_path / "dati.xlsx"
    _make_xlsx(
        p,
        [
            ("Perdita olio pompa circuito idraulico", today.strftime("%d/%m/%Y"), "Mario"),
            ("Perdita olio sulla pompa idraulica", serial_ok, "Mario"),
            ("Emergenza blocco sicurezza riparo", today.isoformat(), "Luigi"),  # isolata + critica
            ("Anomalia codice sconosciuto xyz999", today.isoformat(), "Anna"),  # isolata + non classificata
            ("Record senza data da isolare", None, "Anna"),
            ("Record data corrotta", "99/99/2026", "Anna"),
            ("Record data numerica ambigua", "12345", "Anna"),
            ("Record data futura", future_iso, "Anna"),
            ("Record troppo vecchio", old_iso, "Anna"),
        ],
    )

    params = AnalysisParams(
        files=[str(p)],
        algorithm="combinato",
        threshold=45,
        min_occurrences=2,
        period_months=12,
        stemming=False,
    )
    report = ExcelAnalyzer().run(params)

    # 4 righe valide nel periodo (2 raggruppate, 2 isolate)
    assert report.metadata["records_read"] == 4
    assert len(report.detail) == 2
    assert len(report.isolated_records) == 2
    assert report.metadata["accounted_eligible_rows"] == 4
    assert len(report.critical_records) == 1
    assert "PRIORITA PROPOSTA" not in report.critical_records[0]
    assert len(report.unclassified_records) == 1

    # 5 righe escluse dal periodo (3 senza data verificata + 1 futura + 1 fuori periodo)
    assert len(report.unverified_date_records) == 3
    assert len(report.excluded_records) == 5
    reasons = {r["MOTIVO_ESCLUSIONE"] for r in report.excluded_records}
    assert {"Data mancante", "Data non interpretabile", "Data futura", "Fuori periodo"} <= reasons

    # Export completo XLSX / CSV / TXT / DOCX / PDF
    xlsx_out = tmp_path / "full.xlsx"
    export_report(report, str(xlsx_out), "Excel (*.xlsx)")
    wb = load_workbook(xlsx_out, read_only=True)
    for expected_sheet in (
        "Sintesi",
        "Dettaglio",
        "Anomalie isolate",
        "Anomalie critiche",
        "Non classificate",
        "Anomalie senza data verificata",
        "Record esclusi",
        "Metadati",
    ):
        assert expected_sheet in wb.sheetnames
    assert "Da riesaminare" not in wb.sheetnames
    wb.close()

    csv_files = export_report(report, str(tmp_path / "full.csv"), "CSV (*.csv)")
    assert any(f.endswith("_isolate.csv") for f in csv_files)
    assert any(f.endswith("_senza_data_verificata.csv") for f in csv_files)
    assert any(f.endswith("_esclusi.csv") for f in csv_files)

    docx_files = export_report(report, str(tmp_path / "full.docx"), "Word (*.docx)")
    assert Path(docx_files[0]).is_file()

    pdf_files = export_report(report, str(tmp_path / "full.pdf"), "PDF (*.pdf)")
    assert Path(pdf_files[0]).read_bytes().startswith(b"%PDF")

    # Con period_months=0 le righe senza data verificata vengono incluse ma tracciate in Anomalie senza data verificata
    params_no_limit = AnalysisParams(
        files=[str(p)],
        algorithm="combinato",
        threshold=45,
        min_occurrences=2,
        period_months=0,
        stemming=False,
    )
    report_all = ExcelAnalyzer().run(params_no_limit)
    assert report_all.metadata["records_read"] == 9
    assert len(report_all.unverified_date_records) == 3
    assert all(r["INCLUSA_IN_ANALISI"] == "Si" for r in report_all.unverified_date_records)


def test_formula_injection_sanitized_in_xlsx_csv_and_control_exchange(tmp_path):
    assert sanitize_spreadsheet_value("=CMD|'/C calc'!A0") == "'=CMD|'/C calc'!A0"
    assert sanitize_spreadsheet_value("+SUM(A1:A2)") == "'+SUM(A1:A2)"
    assert sanitize_spreadsheet_value("-2+3") == "'-2+3"
    assert sanitize_spreadsheet_value("@SUM(1,2)") == "'@SUM(1,2)"
    assert sanitize_spreadsheet_value("\t=1+1") == "'\t=1+1"
    assert sanitize_spreadsheet_value("  =1+1") == "'  =1+1"
    # Numeri legittimi e formule intenzionali restano preservati
    assert sanitize_spreadsheet_value(-42) == -42
    assert sanitize_spreadsheet_value(12.5) == 12.5
    assert sanitize_spreadsheet_value(IntentionalFormula("=SUM(B2:B10)")) == "=SUM(B2:B10)"

    rep = AnalysisReport(
        mode="no_keywords",
        summary=[
            {
                "ID_GRUPPO": 1,
                "CONCETTO PRINCIPALE DEL GRUPPO": "=CMD|'/C calc'!A0",
                "CONCETTO BREVE": "+1+1",
                "NUMERO DI OCCORRENZE": 2,
                "DATA PIU RECENTE": "2026-10-10",
                "RESPONSABILE": "@evil",
                "INCIDENZA FILE (%)": 50.0,
            }
        ],
        detail=[
            {
                "ID_GRUPPO": 1,
                "FILE": "f.xlsx",
                "PERCORSO_FILE": "f.xlsx",
                "FOGLIO": "Punti Aperti",
                "RIGA": 14,
                "CELLA": "B14",
                "TESTO_ORIGINALE": "-HYPERLINK(\"http://evil\")",
                "DATA": "2026-10-10",
                "RESPONSABILE": "\t=1+1",
                "SCORE_VS_RAPPRESENTANTE": 98.5,
            }
        ],
        metadata={"groups": 1, "rows_grouped": 1, "records_read": 2},
    )

    xlsx_path = tmp_path / "safe.xlsx"
    export_report(rep, str(xlsx_path), "Excel (*.xlsx)")
    wb = load_workbook(xlsx_path, data_only=False)
    ws_s = wb["Sintesi"]
    # Nessuna cella deve avere tipo formula ('f') e il testo importato deve essere neutralizzato
    for row in ws_s.iter_rows(min_row=2):
        for cell in row:
            assert cell.data_type != "f"
    assert ws_s["B2"].value == "'=CMD|'/C calc'!A0"
    assert ws_s["C2"].value == "'+1+1"
    assert ws_s["D2"].value == 2
    assert ws_s["F2"].value == "'@evil"
    wb.close()

    csv_paths = export_report(rep, str(tmp_path / "safe.csv"), "CSV (*.csv)")
    with open(csv_paths[0], encoding="utf-8-sig", newline="") as handle:
        rows_csv = list(csv.DictReader(handle))
    assert rows_csv[0]["CONCETTO PRINCIPALE DEL GRUPPO"] == "'=CMD|'/C calc'!A0"
    assert rows_csv[0]["RESPONSABILE"] == "'@evil"
    with open(csv_paths[1], encoding="utf-8-sig", newline="") as handle:
        detail_csv = list(csv.DictReader(handle))
    assert detail_csv[0]["TESTO_ORIGINALE"] == "'-HYPERLINK(\"http://evil\")"
    assert detail_csv[0]["RESPONSABILE"] == "'\t=1+1"

    # Sanitizzazione anche in control_exchange XLSX (inclusi =, @, -, +, tab)
    ctrls = [ExternalControl(control="=1+1", original="@test", machine="-M1", category="+Sicurezza", ticket="\t99")]
    c_xlsx = export_controls_xlsx(ctrls, tmp_path / "controls.xlsx")
    wb_c = load_workbook(c_xlsx, data_only=False)
    ws_c = wb_c["Controlli"]
    assert ws_c["A2"].value == "'=1+1"
    assert ws_c["A2"].data_type != "f"
    assert ws_c["B2"].value == "'@test"
    assert ws_c["C2"].value == "'-M1"
    assert ws_c["D2"].value == "'+Sicurezza"
    assert ws_c["E2"].value == "'\t99"
    wb_c.close()


# ---------------------------------------------------------------------------
# §5 / §7 / §8 GUI: Revisione gruppi e record + separazione manuale
# ---------------------------------------------------------------------------

def test_gui_review_records_panel_and_manual_separation(tmp_path):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtWidgets import QApplication

    from collaudo_suite.analyzer.app import AnalyzerWindow

    _app = QApplication.instance() or QApplication([])
    ini_path = str(tmp_path / "gui_phase1.ini")
    mem_path = str(tmp_path / "gui_mem.sqlite3")

    with mock.patch(
        "collaudo_suite.analyzer.app.QSettings",
        side_effect=lambda *_a, **_kw: QSettings(ini_path, QSettings.Format.IniFormat),
    ):
        win = AnalyzerWindow()
        try:
            # I contratti storici test_gui devono restare invariati
            assert not hasattr(win, "review_table")
            tab_titles = [win.tabs.tabText(i) for i in range(win.tabs.count())]
            assert "Da riesaminare" not in tab_titles
            assert "Revisione gruppi e record" in tab_titles

            win.review_records_panel.memory_path = mem_path
            rep = AnalysisReport(
                mode="no_keywords",
                summary=[],
                detail=[],
                review_groups=[
                    {
                        "ID_GRUPPO_REVISIONE": "REV-1",
                        "STATO_VALIDAZIONE": "REJECTED",
                        "CONCETTO PROPOSTO": "Gruppo misto",
                        "NUMERO DI OCCORRENZE": 2,
                        "MOTIVAZIONE": "Componenti diversi",
                        "ANOMALIE_INCOMPATIBILI": "'A' <-> 'B'",
                        "PROPOSTA_SUDDIVISIONE": "A // B",
                    }
                ],
                review_group_members=[
                    {
                        "ID_GRUPPO_REVISIONE": "REV-1",
                        "FILE": "a.xlsx",
                        "FOGLIO": "Punti Aperti",
                        "CELLA": "B14",
                        "TESTO_ORIGINALE": "Anomalia X mandrino",
                        "DATA": "2026-10-01",
                        "SCORE_VS_RAPPRESENTANTE": 100.0,
                    },
                    {
                        "ID_GRUPPO_REVISIONE": "REV-1",
                        "FILE": "b.xlsx",
                        "FOGLIO": "Punti Aperti",
                        "CELLA": "B15",
                        "TESTO_ORIGINALE": "Anomalia Y soffietto",
                        "DATA": "2026-10-02",
                        "SCORE_VS_RAPPRESENTANTE": 71.0,
                    },
                ],
                isolated_records=[{"FILE": "a.xlsx", "FOGLIO": "Punti Aperti", "CELLA": "B16", "TESTO_ORIGINALE": "Isolata", "DATA": "2026-10-01", "STATO_DATA": "VERIFICATA", "CATEGORIA PROPOSTA": "Meccanica", "MOTIVO_ISOLAMENTO": "Occorrenze < 2"}],
                memory_conflicts=[{"TIPO_CONFLITTO": "Memoria vs Vincolo Tecnico", "DESCRIZIONE A": "Porta aperta", "DESCRIZIONE B": "Porta chiusa", "DETTAGLIO": "Stato opposto"}],
                metadata={"groups": 0, "rows_grouped": 0},
            )
            win.on_finished(rep)
            assert win.btn_export.isEnabled()
            assert win.review_records_panel.incoherent_groups_table.rowCount() == 1
            assert win.review_records_panel.incoherent_members_table.rowCount() == 2
            assert win.review_records_panel.isolated_table.rowCount() == 1
            assert win.review_records_panel.conflicts_table.rowCount() == 1
            assert win.review_records_panel.conflicts_table.item(0, 0).text() == "Memoria vs Vincolo Tecnico"

            # Spunta il secondo membro e separa esplicitamente dal primo in memoria
            win.review_records_panel.incoherent_members_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
            saved = win.review_records_panel.separate_selected_members(skip_confirmation=True)
            assert saved == 1
            saved_mem = AssociationMemory(mem_path).load()
            assert saved_mem[pair("Anomalia X mandrino", "Anomalia Y soffietto")] == -1
        finally:
            win.wait_for_background_tasks(1000)
            win.close()
            win.deleteLater()
            _app.processEvents()
