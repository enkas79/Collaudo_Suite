"""Test unitari e di integrazione per il sottosistema AI ibrido OpenVINO."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from openpyxl import Workbook

from collaudo_suite.analyzer.ai_engine.benchmark import (
    _compute_metrics,
    load_breton_ground_truth_dataset,
    run_benchmark_suite,
)
from collaudo_suite.analyzer.ai_engine.cache_manager import AICacheManager
from collaudo_suite.analyzer.ai_engine.config import AIMode, load_ai_config, save_ai_config
from collaudo_suite.analyzer.ai_engine.dictionary_manager import BretonDictionaryManager
from collaudo_suite.analyzer.ai_engine.hardware_detector import (
    DeviceInfo,
    HardwareDetector,
    HardwareSnapshot,
)
from collaudo_suite.analyzer.ai_engine.prompts import (
    extract_json_object,
    validate_anomaly_payload,
    validate_cluster_payload,
    validate_pair_payload,
)
from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.models import AnalysisParams


def test_ai_config_roundtrip_and_licenses(tmp_path):
    cfg = load_ai_config()
    assert cfg.active_mode == AIMode.IBRIDA.value
    assert set(cfg.embedding_models) >= {
        "minilm_onnx",
        "qwen3_embedding_0_6b",
        "multilingual_e5_base",
        "bge_m3",
    }
    assert set(cfg.llm_models) >= {"qwen3_4b_int4", "qwen3_5_4b_int4", "qwen3_8b_int4"}
    for emb in cfg.embedding_models.values():
        assert emb.license in {"Apache-2.0", "MIT"}
    for llm in cfg.llm_models.values():
        assert llm.license in {"Apache-2.0", "MIT"}

    cfg_path = tmp_path / "custom_ai.json"
    cfg.active_mode = AIMode.APPROFONDITA.value
    cfg.device = "GPU"
    cfg.threads = 6
    save_ai_config(cfg, cfg_path)
    reloaded = load_ai_config(cfg_path)
    assert reloaded.active_mode == AIMode.APPROFONDITA.value
    assert reloaded.device == "GPU"
    assert reloaded.threads == 6


def test_hardware_detector_and_fallback_to_cpu():
    detector = HardwareDetector()
    snap = detector.detect(run_microbenchmark=False)
    assert any(d.name == "CPU" for d in snap.devices)

    synthetic_snap = HardwareSnapshot(
        openvino_available=True,
        openvino_version="2026.5.0",
        total_ram_gb=16.0,
        available_ram_gb=8.0,
        cpu_count_logical=12,
        devices=[
            DeviceInfo(name="CPU", full_name="Intel Core Ultra 5 225U", available=True, benchmark_ms=0.25),
            DeviceInfo(name="GPU", full_name="Intel Graphics", available=True, benchmark_ms=0.19),
            DeviceInfo(name="NPU", full_name="Intel AI Boost", available=True, benchmark_ms=1.10),
        ],
        recommended_embedding_device="GPU",
        recommended_llm_device="GPU",
    )

    # Qwen3.5 non supportato su NPU -> fallback automatico verso GPU/CPU
    dev, notes = detector.resolve_device_for_model(
        "NPU", supported_devices=["CPU", "GPU"], snapshot=synthetic_snap, fallback_to_cpu=True
    )
    assert dev in {"GPU", "CPU"}
    assert notes

    # Dispositivo inesistente -> fallback su CPU
    dev_cpu, notes_cpu = detector.resolve_device_for_model(
        "XPU", supported_devices=["CPU", "GPU"], snapshot=synthetic_snap, fallback_to_cpu=True
    )
    assert dev_cpu == "CPU"
    assert notes_cpu


def test_breton_dictionary_context_safety_and_retrieval():
    dm = BretonDictionaryManager()
    assert dm.csv_dict.total_rows == 156
    assert len(dm.term_rules) >= 80
    assert len(dm.concept_rules) >= 50
    assert len(dm.evidences) >= 40

    # Preserva il testo originale separato da quello normalizzato
    res = dm.normalize("Frigo centralina elettrica con sfw da aggiornare e spegnimento ausigliari")
    assert res.original_text.startswith("Frigo centralina")
    assert "software" in res.normalized_text
    assert "ausiliari" in res.normalized_text
    assert "climatizzatore quadro elettrico" in res.normalized_text

    # Non altera l'inglese generico "all the axes"
    res_eng = dm.normalize("Check all the axes speed")
    assert "allarme" not in res_eng.normalized_text

    # Regole di sicurezza: mai accorpare stati opposti o licenze mancanti vs registrazione
    assert dm.check_technical_conflict("Porte aperte in JOG", "Porte chiuse in JOG") is not None
    assert dm.check_technical_conflict("Stato ON ausiliari", "Stato OFF ausiliari") is not None
    assert (
        dm.check_technical_conflict(
            "Mancano licenze software Siemens",
            "Da completare registrazione delle licenze",
        )
        is not None
    )

    # Recupero dinamico limitato e mirato per il prompt LLM
    ctx = dm.retrieve_relevant_context("Soffietto a cielo sbatte verso le porte", limit=4)
    assert len(ctx["relevant_terms"]) <= 4
    assert ctx["candidate_concepts"]


def test_cache_manager_invalidation_and_persistence(tmp_path):
    db = tmp_path / "ai_cache.sqlite3"
    cache = AICacheManager(db, enabled=True)
    v1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)

    k1 = cache.make_embedding_key("perdita olio", model_id="m1", dictionary_sha256="d1")
    k2_model = cache.make_embedding_key("perdita olio", model_id="m2", dictionary_sha256="d1")
    k3_dict = cache.make_embedding_key("perdita olio", model_id="m1", dictionary_sha256="d2")
    assert k1 != k2_model
    assert k1 != k3_dict

    cache.put_embeddings_batch([(k1, "m1", v1)])
    found = cache.get_embeddings_batch([k1, k2_model], expected_dim=3)
    assert k1 in found
    assert np.allclose(found[k1], v1)
    assert k2_model not in found

    lk1 = cache.make_llm_key("pair", {"a": "x", "b": "y"}, model_id="qwen3", dictionary_sha256="d1", prompt_version="1.0")
    cache.put_llm(lk1, model_id="qwen3", task_type="pair", payload={"relazione": "equivalente", "accorpare": True})
    assert cache.get_llm(lk1)["relazione"] == "equivalente"
    stats = cache.stats()
    assert stats["cached_embeddings"] == 1
    assert stats["cached_llm"] == 1


def test_prompt_json_extraction_and_validation_guards():
    raw = '<think>ragionamento interno</think>\n```json\n{"relazione": "correlata_differente", "accorpare": true, "confidenza": 88, "descrizione_comune": "X", "motivazione": "Diverso"}\n```'
    parsed = extract_json_object(raw)
    val = validate_pair_payload(parsed)
    assert val["valid_json"] is True
    assert val["relazione"] == "correlata_differente"
    # Anche se LLM avesse scritto accorpare=true, la guardia lo forza False se relazione != equivalente
    assert val["accorpare"] is False

    bad = validate_pair_payload(extract_json_object("non json {rotto"))
    assert bad["valid_json"] is False
    assert bad["relazione"] == "informazioni_insufficienti"
    assert bad["accorpare"] is False

    anom = validate_anomaly_payload(None, "Soffietto danneggiato")
    assert anom["valid_json"] is False
    assert anom["sintomo"] == "Soffietto danneggiato"

    clust = validate_cluster_payload({"coerente": True, "descrizione_sintetica": "Soffietto a cielo"}, "fallback")
    assert clust["valid_json"] is True
    assert clust["descrizione_sintetica"] == "Soffietto a cielo"


def _make_workbook(path: Path, rows: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Punti Aperti"
    for r_idx, (desc, owner) in enumerate(rows, start=14):
        ws.cell(r_idx, 2, desc)
        ws.cell(r_idx, 10, owner)
    wb.save(path)


def test_hybrid_analyzer_end_to_end_with_stubs(tmp_path, monkeypatch):
    from collaudo_suite.analyzer.ai_engine import embedding_engine, hybrid_engine

    class StubEmbeddingEngine:
        def __init__(self, config, **_kw):
            self.spec = config.get_embedding_spec()

        def model_ready(self):
            return True, "OK"

        def encode(self, texts, is_query=False, check_stop=lambda: None, update_progress=lambda _n: None):
            vecs = []
            for t in texts:
                tl = t.lower()
                if "soffietto" in tl or "cielo" in tl:
                    vecs.append([1.0, 0.0, 0.0])
                elif "licenz" in tl:
                    vecs.append([0.0, 1.0, 0.0])
                else:
                    vecs.append([0.0, 0.0, 1.0])
            update_progress(len(texts))
            from collaudo_suite.analyzer.ai_engine.embedding_engine import EmbeddingRunInfo

            return np.array(vecs, dtype=np.float32), EmbeddingRunInfo(
                model_id=self.spec.id,
                display_name=self.spec.display_name,
                backend="openvino_genai",
                device_used="GPU",
                dimensions=3,
                license=self.spec.license,
                calibrated_threshold=self.spec.calibrated_threshold,
            )

    class StubLLMEngine:
        def __init__(self, config, **_kw):
            self.spec = config.get_llm_spec()
            self.device_used = "GPU"
            self.warnings = []
            self.calls_count = 0

        def model_ready(self):
            return True, "OK"

        def evaluate_pair(self, text_a, norm_a, text_b, norm_b, ctx, sc, **_kw):
            self.calls_count += 1
            if "mancano" in text_a.lower() and "registr" in text_b.lower():
                return {
                    "relazione": "correlata_differente",
                    "accorpare": False,
                    "confidenza": 92.0,
                    "descrizione_comune": "",
                    "motivazione": "Mancanza ordine != registrazione incompleta",
                    "valid_json": True,
                }
            return {
                "relazione": "equivalente",
                "accorpare": True,
                "confidenza": 90.0,
                "descrizione_comune": "Urti soffietto a cielo",
                "motivazione": "Stesso sintomo e componente",
                "valid_json": True,
            }

        def validate_cluster(self, rep, members, ctx, **_kw):
            self.calls_count += 1
            return {
                "coerente": True,
                "descrizione_sintetica": "Urti e sbattimenti soffietto a cielo",
                "componenti_coinvolti": "Soffietto a cielo",
                "sintesi_sintomo": "Contatto e urti trave",
                "intervento_tipico": "Applicare gomma paracolpi e regolare decelerazione",
                "note_validazione": "Gruppo coerente verificato",
                "valid_json": True,
            }

        def analyze_anomaly(self, orig, norm, ctx, **_kw):
            self.calls_count += 1
            return {
                "componente": "Soffietto a cielo",
                "asse": "Trave",
                "codice_allarme": "",
                "sintomo": "Urto in chiusura",
                "causa_ipotetica": "Inerzia eccessiva",
                "intervento_correttivo": "Applicare gomma",
                "descrizione_sintetica": "Urti soffietto a cielo",
                "categoria_tecnica": "Meccanica",
                "confidenza": 91.0,
                "valid_json": True,
            }

        def summarize_report(self, top_groups, **_kw):
            self.calls_count += 1
            return "- Principale criticita: urti soffietto a cielo rilevati su entrambe le commesse."

        def release(self):
            pass

    monkeypatch.setattr(hybrid_engine, "UnifiedEmbeddingEngine", StubEmbeddingEngine)
    monkeypatch.setattr(embedding_engine, "UnifiedEmbeddingEngine", StubEmbeddingEngine)
    monkeypatch.setattr(hybrid_engine, "LocalLLMEngine", StubLLMEngine)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    f1 = tmp_path / "f1.xlsx"
    f2 = tmp_path / "f2.xlsx"
    _make_workbook(
        f1,
        [
            ("CIELO SBATTE : applicare gomma", "Mario Rossi"),
            ("Mancano licenze software Siemens", "Luigi Bianchi"),
        ],
    )
    _make_workbook(
        f2,
        [
            ("Soffietto a cielo urti verso le porte", "Mario Rossi"),
            ("Da completare la registrazione delle licenze sfw", "Anna Verdi"),
        ],
    )

    params = AnalysisParams(
        files=[str(f1), str(f2)],
        period_months=0,
        algorithm="ibrido",
        ai_mode="APPROFONDITA",
        embedding_model="qwen3_embedding_0_6b",
        llm_model="qwen3_4b_int4",
        llm_enabled=True,
        ai_device="AUTO",
        min_occurrences=2,
        threshold=72,
        use_memory=False,
    )
    report = ExcelAnalyzer().run(params)
    assert report.metadata["algorithm"] == "ibrido"
    assert report.metadata["llm_active"] is True
    assert report.metadata["ai_device_used"] == "GPU"
    assert len(report.summary) == 1
    assert report.summary[0]["CONCETTO PRINCIPALE DEL GRUPPO"] == "Urti e sbattimenti soffietto a cielo"
    assert report.summary[0]["RESPONSABILE"] == "Mario Rossi"
    assert "ai_executive_summary" in report.metadata
    # I due testi originali restano intatti nel dettaglio
    assert {row["TESTO_ORIGINALE"] for row in report.detail} == {
        "CIELO SBATTE : applicare gomma",
        "Soffietto a cielo urti verso le porte",
    }

    pdf_full = tmp_path / "full.pdf"
    export_report(report, str(pdf_full), "PDF (*.pdf)")
    assert pdf_full.read_bytes().startswith(b"%PDF")

    pdf_ess = tmp_path / "ess.pdf"
    export_report(report, str(pdf_ess), "PDF essenziale (*.pdf)")
    assert pdf_ess.read_bytes().startswith(b"%PDF")


def test_benchmark_dataset_and_metrics_calculation(tmp_path, monkeypatch):
    anomalies, gt = load_breton_ground_truth_dataset()
    assert len(anomalies) >= 20
    assert len(gt) == 10

    m = _compute_metrics(
        engine_name="Test",
        embedding_model="Dummy",
        llm_model="Off",
        device="CPU",
        predictions=[p.expected_equivalent for p in gt],
        ground_truth=[p.expected_equivalent for p in gt],
        total_time_sec=0.5,
        num_anomalies=len(anomalies),
        peak_ram_mb=120.0,
        warnings=[],
    )
    assert m.precision == 1.0
    assert m.recall == 1.0
    assert m.f1 == 1.0

    # Esegue suite benchmark reale senza pesi scaricati (non crasha, marca modelli non disponibili con motivazione reale)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    report = run_benchmark_suite()
    assert "hardware" in report
    assert len(report["results"]) >= 4
