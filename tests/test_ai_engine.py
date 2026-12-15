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
    assert val["confidenza"] == 0.88
    assert val["decision"] == "REJECTED"

    bad = validate_pair_payload(extract_json_object("non json {rotto"))
    assert bad["valid_json"] is False
    assert bad["relazione"] == "informazioni_insufficienti"
    assert bad["accorpare"] is False
    assert bad["decision"] == "REVIEW_REQUIRED"

    anom = validate_anomaly_payload(None, "Soffietto danneggiato")
    assert anom["valid_json"] is False
    assert anom["sintomo"] == "Soffietto danneggiato"
    assert anom["decision"] == "REVIEW_REQUIRED"

    incomplete = validate_cluster_payload({"coerente": True, "descrizione_sintetica": "Soffietto a cielo"}, "fallback")
    assert incomplete["valid_json"] is False
    assert incomplete["coerente"] is False
    assert incomplete["decision"] == "REVIEW_REQUIRED"

    clust = validate_cluster_payload(
        {
            "coerente": True,
            "descrizione_sintetica": "Soffietto a cielo",
            "componenti_coinvolti": "Soffietto",
            "sintesi_sintomo": "Urto",
            "intervento_tipico": "Applicare gomma",
            "note_validazione": "OK",
        },
        "fallback",
    )
    assert clust["valid_json"] is True
    assert clust["coerente"] is True
    assert clust["decision"] == "ACCEPTED"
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
                    "confidenza": 0.92,
                    "descrizione_comune": "",
                    "motivazione": "Mancanza ordine != registrazione incompleta",
                    "valid_json": True,
                    "decision": "REJECTED",
                }
            return {
                "relazione": "equivalente",
                "accorpare": True,
                "confidenza": 0.90,
                "descrizione_comune": "Urti soffietto a cielo",
                "motivazione": "Stesso sintomo e componente",
                "valid_json": True,
                "decision": "ACCEPTED",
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
                "decision": "ACCEPTED",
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
                "confidenza": 0.91,
                "valid_json": True,
                "decision": "ACCEPTED",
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


def test_writable_models_root_fallback_for_readonly_program_files(tmp_path, monkeypatch):
    import sys

    from collaudo_suite.analyzer.ai_engine import config as cfg_mod

    cfg = load_ai_config()
    readonly_exe = tmp_path / "ProgramFiles" / "CollaudoSuite" / "CollaudoSuite.exe"
    readonly_exe.parent.mkdir(parents=True, exist_ok=True)
    readonly_exe.write_bytes(b"")
    appdata = tmp_path / "AppData"

    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(readonly_exe), raising=False)

    orig_writable = cfg_mod._is_dir_writable

    def fake_writable(path: Path) -> bool:
        if "ProgramFiles" in str(path):
            return False
        return orig_writable(path)

    monkeypatch.setattr(cfg_mod, "_is_dir_writable", fake_writable)

    install_dir = cfg.resolve_llm_install_dir("qwen3_4b_int4")
    assert str(appdata) in str(install_dir)
    assert install_dir.name == "Qwen3-4B-int4-ov"

    # Quando i file sono installati in AppData, resolve_llm_dir trova la directory pronta.
    install_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml"):
        (install_dir / fname).write_bytes(b"ok")
    assert cfg.resolve_llm_dir("qwen3_4b_int4") == install_dir
    assert cfg.is_llm_dir_ready("qwen3_4b_int4", install_dir)


def test_ensure_llm_installed_downloads_when_missing_and_skips_when_ready(tmp_path, monkeypatch):
    import pytest

    from collaudo_suite.analyzer.ai_engine import model_installer

    cfg = load_ai_config()
    cfg.models_dir = str(tmp_path / "models")

    calls: list[tuple[str, str]] = []

    def fake_snapshot_download(*, repo_id, local_dir, **_kw):
        calls.append((repo_id, local_dir))
        dest = Path(local_dir)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "openvino_model.xml").write_text("<net/>", encoding="utf-8")
        (dest / "openvino_model.bin").write_bytes(b"weights")
        (dest / "openvino_tokenizer.xml").write_text("<tok/>", encoding="utf-8")
        return local_dir

    monkeypatch.setattr(model_installer, "_import_hf_hub", lambda: (fake_snapshot_download, None))

    res1 = model_installer.ensure_llm_installed(cfg, "qwen3_4b_int4")
    assert res1.downloaded is True
    assert res1.ready is True
    assert res1.target_dir == Path(cfg.models_dir) / "llm" / "Qwen3-4B-int4-ov"
    assert len(calls) == 1

    # Secondo giro: modello già presente, nessun download ripetuto.
    res2 = model_installer.ensure_llm_installed(cfg, "qwen3_4b_int4")
    assert res2.downloaded is False
    assert res2.ready is True
    assert len(calls) == 1

    # Download incompleto -> errore esplicito.
    (res1.target_dir / "openvino_tokenizer.xml").unlink()
    monkeypatch.setattr(
        model_installer,
        "_import_hf_hub",
        lambda: (lambda **_kw: str(res1.target_dir), None),
    )
    with pytest.raises(RuntimeError, match="incompleta"):
        model_installer.ensure_llm_installed(cfg, "qwen3_4b_int4")


def test_hybrid_engine_auto_downloads_missing_llm_and_handles_offline(tmp_path, monkeypatch):
    from collaudo_suite.analyzer.ai_engine import embedding_engine, hybrid_engine
    from collaudo_suite.analyzer.ai_engine.embedding_engine import EmbeddingRunInfo
    from collaudo_suite.analyzer.ai_engine.model_installer import ModelInstallResult

    class ReadyStubEmbedding:
        def __init__(self, config, **_kw):
            self.spec = config.get_embedding_spec()
            self.model_dir = config.resolve_embedding_dir(self.spec.id)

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

    class AutoDownloadLLMEngine:
        def __init__(self, config, **_kw):
            self.spec = config.get_llm_spec()
            self.model_dir = config.resolve_llm_dir(self.spec.id)
            self.device_used = "CPU"
            self.warnings = []
            self.calls_count = 0

        def model_ready(self):
            ok = (self.model_dir / "openvino_model.xml").is_file()
            return (True, "OK") if ok else (False, "Assente")

        def evaluate_pair(self, *_a, **_kw):
            self.calls_count += 1
            return {
                "relazione": "equivalente",
                "accorpare": True,
                "confidenza": 0.95,
                "descrizione_comune": "Test",
                "motivazione": "OK",
                "valid_json": True,
                "decision": "ACCEPTED",
            }

        def validate_cluster(self, rep, *_a, **_kw):
            self.calls_count += 1
            return {
                "coerente": True,
                "descrizione_sintetica": rep,
                "componenti_coinvolti": "",
                "sintesi_sintomo": "",
                "intervento_tipico": "",
                "note_validazione": "",
                "valid_json": True,
                "decision": "ACCEPTED",
            }

        def summarize_report(self, *_a, **_kw):
            self.calls_count += 1
            return "Sintesi ok"

        def release(self):
            pass

    monkeypatch.setattr(hybrid_engine, "UnifiedEmbeddingEngine", ReadyStubEmbedding)
    monkeypatch.setattr(embedding_engine, "UnifiedEmbeddingEngine", ReadyStubEmbedding)
    monkeypatch.setattr(hybrid_engine, "LocalLLMEngine", AutoDownloadLLMEngine)

    cfg = load_ai_config()
    cfg.models_dir = str(tmp_path / "models_auto")
    cfg.auto_download_models = True
    dm = BretonDictionaryManager()

    def fake_install_llm(config, model_id=None, **_kw):
        dest = config.resolve_llm_install_dir(model_id)
        dest.mkdir(parents=True, exist_ok=True)
        for fname in ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml"):
            (dest / fname).write_bytes(b"ok")
        return ModelInstallResult(
            kind="llm",
            model_id=model_id or config.llm_model,
            display_name="Stub LLM",
            target_dir=dest,
            downloaded=True,
            ready=True,
        )

    monkeypatch.setattr(hybrid_engine, "ensure_llm_installed", fake_install_llm)

    engine = hybrid_engine.HybridAIEngine(cfg, dm, cache=AICacheManager(tmp_path / "cache.sqlite3", enabled=True))
    res = engine.run_hybrid_clustering(["Perdita olio mandrino", "Perdita olio mandrino"], threshold=72, min_occurrences=2)
    assert res.llm_active is True
    assert res.llm_calls >= 1

    # Se il PC è offline e il download fallisce, degrada senza crashare.
    cfg_offline = load_ai_config()
    cfg_offline.models_dir = str(tmp_path / "models_offline")
    cfg_offline.auto_download_models = True

    def fail_install(*_a, **_kw):
        raise OSError("Nessuna connessione")

    monkeypatch.setattr(hybrid_engine, "ensure_llm_installed", fail_install)
    engine_off = hybrid_engine.HybridAIEngine(
        cfg_offline,
        dm,
        cache=AICacheManager(tmp_path / "cache2.sqlite3", enabled=True),
    )
    res_off = engine_off.run_hybrid_clustering(["Perdita olio mandrino", "Perdita olio mandrino"], threshold=72, min_occurrences=2)
    assert res_off.llm_active is False
    assert any("download automatico fallito" in w for w in res_off.warnings)


def test_model_installer_tqdm_handles_disabled_progress_and_cancellation():
    import pytest

    from collaudo_suite.analyzer.ai_engine import model_installer

    progress_vals: list[int] = []
    status_vals: list[str] = []
    tqdm_cls = model_installer._make_tqdm_class(
        label="TestModel",
        check_stop=lambda: None,
        progress=progress_vals.append,
        status=status_vals.append,
    )
    bar = tqdm_cls(total=100, disable=True)
    bar.update(50)
    bar.close()

    stopped = {"flag": True}

    def raise_stop():
        if stopped["flag"]:
            raise InterruptedError("stop")

    tqdm_stop = model_installer._make_tqdm_class(
        label="StopModel",
        check_stop=raise_stop,
        progress=lambda _p: None,
        status=lambda _s: None,
    )
    bar_stop = tqdm_stop(total=100)
    with pytest.raises(InterruptedError):
        bar_stop.update(10)
    bar_stop.close()


def test_model_installer_lock_wait_is_cancellable_and_reports_status(tmp_path):
    import threading

    import pytest

    from collaudo_suite.analyzer.ai_engine import model_installer

    lock = threading.Lock()
    lock.acquire()
    logs: list[str] = []
    statuses: list[str] = []
    checks = {"n": 0}

    def stop_after_two_polls():
        checks["n"] += 1
        if checks["n"] >= 3:
            raise InterruptedError("cancelled")

    try:
        with (
            pytest.raises(InterruptedError),
            model_installer._acquire_lock_cancellable(
                lock,
                label="Qwen3 Test",
                target=tmp_path,
                check_stop=stop_after_two_polls,
                log=logs.append,
                status=statuses.append,
            ),
        ):
            pass
    finally:
        lock.release()

    assert any("già avviato in background" in s for s in statuses)
    assert any("già in corso in background" in m for m in logs)


def test_is_dir_writable_single_probe_on_permission_error(tmp_path, monkeypatch):
    import os

    from collaudo_suite.analyzer.ai_engine.config import _is_dir_writable

    target = tmp_path / "readonly_dir"
    target.mkdir()

    calls = {"n": 0}

    def deny_open(*_args, **_kwargs):
        calls["n"] += 1
        raise PermissionError(13, "Access denied")

    monkeypatch.setattr(os, "open", deny_open)
    assert _is_dir_writable(target) is False
    assert calls["n"] == 1


