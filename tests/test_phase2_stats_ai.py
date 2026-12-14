"""Test completi Fase 2 (§10–§14): statistiche commesse, raggruppamento semantico, cache, RAM e benchmark."""
from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np
from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.ai_engine.benchmark import (
    _load_breton_evidence_texts,
    build_independent_validation_dataset,
    run_benchmark_suite,
)
from collaudo_suite.analyzer.ai_engine.cache_manager import (
    NORMALIZATION_RULES_VERSION,
    AICacheManager,
    compute_model_fingerprint,
)
from collaudo_suite.analyzer.ai_engine.config import load_ai_config
from collaudo_suite.analyzer.ai_engine.dictionary_manager import BretonDictionaryManager
from collaudo_suite.analyzer.ai_engine.embedding_engine import EmbeddingRunInfo, UnifiedEmbeddingEngine
from collaudo_suite.analyzer.ai_engine.hardware_detector import HardwareSnapshot
from collaudo_suite.analyzer.ai_engine.hybrid_engine import HybridAIEngine
from collaudo_suite.analyzer.ai_engine.prompts import (
    DECISION_ACCEPTED,
    DECISION_REVIEW_REQUIRED,
    PROMPT_VERSION,
    validate_anomaly_payload,
)
from collaudo_suite.analyzer.ai_engine.technical_classifier import HybridTechnicalClassifier
from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.classification import ClassificationRules
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import cluster as semantic_cluster
from collaudo_suite.analyzer.semantic import compatible


def _make_journal_xlsx(
    path: Path,
    rows: list[tuple[object, object, object]],
    *,
    header_meta: dict[str, str] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Punti Aperti"
    if header_meta:
        if "order" in header_meta:
            ws.cell(2, 1, "Commessa:")
            ws.cell(2, 2, header_meta["order"])
        if "config" in header_meta:
            ws.cell(3, 1, "Configurazione macchina:")
            ws.cell(3, 2, header_meta["config"])
    for r_idx, (desc, dt, owner) in enumerate(rows, start=14):
        ws.cell(r_idx, 2, desc)
        if dt is not None:
            ws.cell(r_idx, 5, dt)
        if owner is not None:
            ws.cell(r_idx, 10, owner)
    wb.save(path)


def _norm_vecs(n: int, dim: int = 8, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    mat = rng.normal(size=(n, dim)).astype(np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    return mat / np.maximum(norms, 1e-12)


# ---------------------------------------------------------------------------
# §10. Correttezza degli indicatori statistici e gestione commesse/file
# ---------------------------------------------------------------------------

def test_order_statistics_duplicates_revisions_zero_anomalies_and_recidive(tmp_path: Path):
    today = date.today()
    # 1) File originale commessa CM-1001 (HAWX) con 2 anomalie uguali (recidiva sulla stessa commessa)
    f1 = tmp_path / "Giornale_CM-1001_HAWX_Rev1.xlsx"
    _make_journal_xlsx(
        f1,
        [
            ("Perdita olio mandrino superiore", today, "Rossi"),
            ("Perdita olio mandrino superiore", today - timedelta(days=1), "Rossi"),
        ],
    )
    # 2) Duplicato esatto byte-for-byte di f1 -> deve essere scartato via SHA-256
    f1_dup = tmp_path / "Giornale_CM-1001_HAWX_duplicato.xlsx"
    shutil.copy2(f1, f1_dup)

    # 3) Copia/revisione della stessa commessa CM-1001 ma configurazione divergente (RAPIDA)
    f2_rev = tmp_path / "Copia di Giornale_CM-1001_RAPIDA_Rev2.xlsx"
    _make_journal_xlsx(
        f2_rev,
        [("Perdita olio mandrino superiore", today, "Bianchi")],
    )

    # 4) Seconda commessa valida CM-1002 con ZERO anomalie (intestazione presente) -> conta nel denominatore commesse!
    f3_zero = tmp_path / "Giornale_CM-1002_GENYA.xlsx"
    _make_journal_xlsx(f3_zero, [], header_meta={"order": "CM-1002", "config": "GENYA"})

    params = AnalysisParams(
        files=[str(f1), str(f1_dup), str(f2_rev), str(f3_zero)],
        algorithm="combinato",
        period_months=12,
        threshold=75,
        min_occurrences=2,
        use_memory=False,
    )
    report = ExcelAnalyzer().run(params)

    assert report.metadata["files_imported_count"] == 4
    assert report.metadata["duplicate_files_discarded"] == 1
    assert report.metadata["files_discarded_count"] == 1
    assert report.metadata["files_analyzed_count"] == 3
    # Commesse univoche identificate: CM-1001 e CM-1002 -> denominatore = 2
    assert report.metadata["unique_orders_count"] == 2
    assert report.metadata["valid_orders_count"] == 2
    assert report.metadata["orders_with_anomalies_count"] == 1
    assert report.metadata["incidence_denominator_value"] == 2
    assert report.metadata["total_anomalies_count"] == 3

    # Warning su duplicato, copie/revisioni e configurazione macchina divergente su CM-1001
    warn_joined = " | ".join(report.warnings).casefold()
    assert "duplicato" in warn_joined
    assert "copia" in warn_joined or "revision" in warn_joined
    assert "configurazioni" in warn_joined

    assert len(report.summary) == 1
    row = report.summary[0]
    assert row["NUMERO DI OCCORRENZE"] == 3
    assert row["COMMESSE COINVOLTE"] == 1
    assert row["RECIDIVE COMMESSA"] == 2  # 3 occorrenze su 1 commessa => 2 recidive
    assert row["DENOMINATORE INCIDENZA"] == "1/2 commesse"
    assert row["INCIDENZA COMMESSE (%)"] == 50.0

    # Verifica sheet "Commesse" e "Audit file e commesse" nell'export Excel completo
    out_xlsx = tmp_path / "report_commesse.xlsx"
    saved = export_report(report, str(out_xlsx), "Excel (*.xlsx)")
    wb = load_workbook(saved[0])
    assert "Commesse" in wb.sheetnames
    assert "Audit file e commesse" in wb.sheetnames


def test_unidentifiable_orders_yield_nd_incidence_kpi(tmp_path: Path):
    today = date.today()
    # File distinti senza commessa né nel nome né nell'intestazione
    fa = tmp_path / "note_collaudo_alpha.xlsx"
    fb = tmp_path / "note_collaudo_beta.xlsx"
    _make_journal_xlsx(fa, [("Sensore sportello difettoso", today, "Neri")])
    _make_journal_xlsx(fb, [("Sensore sportello difettoso", today, "Verdi")])

    params = AnalysisParams(
        files=[str(fa), str(fb)],
        algorithm="combinato",
        period_months=12,
        threshold=75,
        min_occurrences=2,
        use_memory=False,
    )
    report = ExcelAnalyzer().run(params)

    assert report.metadata["files_analyzed_count"] == 2
    assert report.metadata["valid_orders_count"] == 0
    assert report.metadata["unidentified_orders_count"] == 2
    assert report.metadata["incidence_denominator_value"] == "N/D"
    assert len(report.summary) == 1
    assert report.summary[0]["INCIDENZA COMMESSE (%)"] == "N/D"
    assert report.summary[0]["DENOMINATORE INCIDENZA"] == "N/D (commesse non identificabili)"


# ---------------------------------------------------------------------------
# §11. Raggruppamento semantico, incompatibilità industriali e schema esteso
# ---------------------------------------------------------------------------

def test_semantic_and_dictionary_block_all_section11_incompatibilities():
    dictionary = BretonDictionaryManager()
    incompatible_pairs = [
        ("Asse X fuori tolleranza", "Asse Y fuori tolleranza"),
        ("Sensore alto non funziona", "Sensore basso non funziona"),
        ("Pressione troppo alta", "Pressione troppo bassa"),
        ("Mandrino non si avvia", "Mandrino non si arresta"),
        ("Asse Z non sale", "Asse Z non scende"),
        ("Perdita acqua", "Perdita olio"),
        ("Gioco eccessivo", "Assenza di gioco"),
        ("Mancato intervento della protezione", "Intervento intempestivo della protezione"),
        ("Porte cabina aperte durante ciclo", "Porte cabina chiuse non rilevate"),
        ("Pompa refrigerante sempre ON", "Pompa refrigerante rimane OFF"),
        ("Licenze software mancanti", "Registrazione licenze da completare"),
    ]
    for a, b in incompatible_pairs:
        reason = dictionary.check_technical_conflict(a, b)
        assert reason is not None, f"Conflitto atteso ma non rilevato tra: {a!r} vs {b!r}"

    # Coppie nei guard semantici diretti
    for a, b in incompatible_pairs[:-1]:
        assert compatible(a, b) is False, f"compatible() doveva restituire False per: {a!r} vs {b!r}"

    # Coppie compatibili valide non devono subire falsi blocchi
    compatible_pairs = [
        ("guasto a", "guasto b"),
        ("perdita olio", "lubrificante fuoriesce"),
        ("ciello sbatte sul bordo", "soffietto a cielo urti bordo"),
        ("Perdita olio mandrino superiore", "Trasudamento olio testa mandrino superiore"),
    ]
    for a, b in compatible_pairs:
        assert compatible(a, b) is True, f"compatible() non doveva bloccare: {a!r} vs {b!r}"
        assert dictionary.check_technical_conflict(a, b) is None


def test_prompts_and_classifier_distinguish_failure_mode_condition_and_confirmed_cause():
    assert PROMPT_VERSION == "1.3.0"

    # Retrocompatibilità: payload storico con 9 chiavi
    legacy_payload = {
        "componente": "Mandrino",
        "asse": "Z",
        "codice_allarme": "",
        "sintomo": "Perdita olio",
        "causa_ipotetica": "Guarnizione usurata",
        "intervento_correttivo": "Sostituire tenuta",
        "descrizione_sintetica": "Perdita olio mandrino Z",
        "categoria_tecnica": "Meccanica",
        "confidenza": 0.85,
    }
    res_legacy = validate_anomaly_payload(legacy_payload, "Perdita olio mandrino Z")
    assert res_legacy["valid_json"] is True
    assert res_legacy["decision"] == DECISION_ACCEPTED
    assert res_legacy["modalita_guasto"] == ""

    # Payload esteso a 12 chiavi (§11)
    extended_payload = {
        **legacy_payload,
        "modalita_guasto": "Trafilamento tenuta",
        "condizione_operativa": "Rotazione a 12000 rpm",
        "causa_confermata": "OR tenuta inciso in montaggio",
    }
    res_ext = validate_anomaly_payload(extended_payload, "Perdita olio mandrino Z")
    assert res_ext["valid_json"] is True
    assert res_ext["modalita_guasto"] == "Trafilamento tenuta"
    assert res_ext["condizione_operativa"] == "Rotazione a 12000 rpm"
    assert res_ext["causa_confermata"] == "OR tenuta inciso in montaggio"

    # Tipo errato sui campi opzionali o chiave sconosciuta -> REVIEW_REQUIRED
    bad_ext = validate_anomaly_payload({**extended_payload, "modalita_guasto": ["lista"]}, "Perdita olio mandrino Z")
    assert bad_ext["valid_json"] is False
    assert bad_ext["decision"] == DECISION_REVIEW_REQUIRED

    unknown_ext = validate_anomaly_payload({**extended_payload, "campo_inventato": "x"}, "Perdita olio mandrino Z")
    assert unknown_ext["valid_json"] is False
    assert unknown_ext["decision"] == DECISION_REVIEW_REQUIRED

    # Propagazione in HybridTechnicalClassifier
    dictionary = BretonDictionaryManager()
    classifier = HybridTechnicalClassifier(ClassificationRules(), dictionary, classification_threshold=0.7)
    rec_cls = classifier.classify_record(
        "Perdita olio mandrino Z",
        "perdita olio mandrino asse z",
        llm_info=res_ext,
    )
    assert rec_cls["MODALITA_GUASTO_AI"] == "Trafilamento tenuta"
    assert rec_cls["CONDIZIONE_OPERATIVA_AI"] == "Rotazione a 12000 rpm"
    assert rec_cls["CAUSA_CONFERMATA_AI"] == "OR tenuta inciso in montaggio"
    grp_cls = classifier.aggregate_group([rec_cls])
    assert grp_cls["MODALITA_GUASTO_AI"] == "Trafilamento tenuta"


# ---------------------------------------------------------------------------
# §12. Ottimizzazione cache AI (fingerprint, LRU, migrazione, recovery, UI)
# ---------------------------------------------------------------------------

def test_cache_fingerprints_keys_migration_lru_selective_clear_and_corruption_recovery(tmp_path: Path):
    # 1) Fingerprint sensibile a modifica file locali
    model_dir = tmp_path / "ov_model"
    model_dir.mkdir()
    (model_dir / "openvino_model.xml").write_text("<net>v1</net>", encoding="utf-8")
    (model_dir / "tokenizer.json").write_text('{"v":1}', encoding="utf-8")
    fp1 = compute_model_fingerprint(model_dir, "openvino")
    (model_dir / "openvino_model.xml").write_text("<net>v2_modified</net>", encoding="utf-8")
    fp2 = compute_model_fingerprint(model_dir, "openvino")
    assert fp1 != fp2

    # 2) Chiavi cache includono fingerprint, normalization_version e inference_params
    k_emb1 = AICacheManager.make_embedding_key(
        "perdita olio",
        model_id="qwen3_embedding_0_6b",
        dictionary_sha256="abc",
        model_fingerprint=fp1,
        inference_params={"max_length": 256, "pooling": "LAST_TOKEN"},
        normalization_version=NORMALIZATION_RULES_VERSION,
    )
    k_emb2 = AICacheManager.make_embedding_key(
        "perdita olio",
        model_id="qwen3_embedding_0_6b",
        dictionary_sha256="abc",
        model_fingerprint=fp2,
        inference_params={"max_length": 256, "pooling": "LAST_TOKEN"},
        normalization_version=NORMALIZATION_RULES_VERSION,
    )
    k_emb3 = AICacheManager.make_embedding_key(
        "perdita olio",
        model_id="qwen3_embedding_0_6b",
        dictionary_sha256="abc",
        model_fingerprint=fp1,
        inference_params={"max_length": 512, "pooling": "LAST_TOKEN"},
        normalization_version=NORMALIZATION_RULES_VERSION,
    )
    assert len({k_emb1, k_emb2, k_emb3}) == 3

    # 3) Migrazione schema legacy (senza colonna last_accessed_at)
    db_mig = tmp_path / "legacy_cache.sqlite3"
    with closing(sqlite3.connect(str(db_mig))) as conn, conn:
        conn.executescript(
            """
                CREATE TABLE embeddings_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE llm_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
        )
        conn.execute(
            "INSERT INTO embeddings_cache VALUES (?, ?, ?, ?, ?)",
            ("old_k", "m1", 4, np.ones(4, dtype=np.float32).tobytes(), "2025-01-01T00:00:00+00:00"),
        )
    migrated = AICacheManager(db_mig)
    assert migrated.stats()["cached_embeddings"] == 1
    got = migrated.get_embeddings_batch(["old_k"], expected_dim=4)
    assert "old_k" in got

    # 4) LRU eviction rispetta accessi recenti e riduce dimensione DB
    db_lru = tmp_path / "lru_cache.sqlite3"
    cache_lru = AICacheManager(db_lru, max_mb=10.0)
    vec_big = np.ones(1024, dtype=np.float32)  # ~4 KB per vettore
    cache_lru.put_embeddings_batch([(f"k_{idx}", "m_a" if idx < 20 else "m_b", vec_big) for idx in range(40)])
    with closing(sqlite3.connect(str(db_lru))) as conn, conn:
        # Marca k_1..k_39 come vecchi e k_0 come appena consultato (LRU deve preservare k_0)
        conn.execute("UPDATE embeddings_cache SET last_accessed_at = '2020-01-01T00:00:00+00:00'")
        conn.execute("UPDATE embeddings_cache SET last_accessed_at = '2099-01-01T00:00:00+00:00' WHERE cache_key = 'k_0'")
    evicted = cache_lru.enforce_size_limit(max_mb=0.06)
    assert evicted > 0
    assert cache_lru.db_size_bytes() <= int(0.06 * 1024 * 1024) + 8192
    assert "k_0" in cache_lru.get_embeddings_batch(["k_0"], expected_dim=1024)

    # 5) Pulizia selettiva (embeddings vs llm vs older_than_days) + preservazione associations.sqlite3
    assoc_sibling = tmp_path / "associations.sqlite3"
    assoc_sibling.write_text("USER_MEMORY_MUST_STAY", encoding="utf-8")
    db_sel = tmp_path / "ai_cache.sqlite3"
    sel_cache = AICacheManager(db_sel, max_mb=10.0)
    sel_cache.put_embeddings_batch([("e1", "m1", np.ones(4, dtype=np.float32))])
    sel_cache.put_llm("l1", model_id="llm1", task_type="pair", payload={"ok": True})
    old_ts = (datetime.now(UTC) - timedelta(days=45)).isoformat(timespec="seconds")
    with closing(sqlite3.connect(str(db_sel))) as conn, conn:
        conn.execute("UPDATE llm_cache SET created_at = ? WHERE cache_key = 'l1'", (old_ts,))
    assert sel_cache.clear(scope="llm", older_than_days=30) == 1
    assert sel_cache.stats()["cached_llm"] == 0
    assert sel_cache.stats()["cached_embeddings"] == 1
    assert sel_cache.clear(scope="embeddings") == 1
    assert sel_cache.stats()["cached_embeddings"] == 0

    # 6) Recovery automatico da SQLite corrotto senza toccare associations.sqlite3
    db_sel.write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 10)
    recovered = AICacheManager(db_sel)
    assert recovered.cache_errors >= 1
    assert recovered.stats()["cached_embeddings"] == 0
    assert assoc_sibling.read_text(encoding="utf-8") == "USER_MEMORY_MUST_STAY"


# ---------------------------------------------------------------------------
# §13. Prestazioni, scalabilità (no NxN) e gestione budget RAM
# ---------------------------------------------------------------------------

def test_hybrid_avoids_nxn_keeps_clustering_parity_and_enforces_ram_budget(tmp_path: Path):
    dictionary = BretonDictionaryManager()
    cfg = load_ai_config()
    cfg.enable_cache = False
    cfg.llm_enabled = False
    cfg.auto_download_models = False

    # Costruisce corpus sintetico con 40 testi su 10 gruppi
    base_texts = [
        "Perdita olio mandrino superiore",
        "Trasudamento olio mandrino superiore",
        "Asse X fuori tolleranza geometrica",
        "Errore squadratura asse X fuori tolleranza",
        "Asse Y fuori tolleranza geometrica",
        "Ventosa banco sinistro non tiene vuoto",
        "Perdita vuoto ventosa banco sinistro",
        "Finecorsa porta cabina difettoso",
    ]
    originals = base_texts * 4  # 32 righe, 8 uniche
    norms = [dictionary.normalize_text(t) for t in originals]
    # Costruisce vettori deterministici dove le coppie simili hanno coseno alto
    rng = np.random.default_rng(7)
    base_v = np.eye(8, dtype=np.float32)
    base_v[1] = base_v[0] * 0.96 + rng.normal(scale=0.05, size=8).astype(np.float32)
    base_v[3] = base_v[2] * 0.96 + rng.normal(scale=0.05, size=8).astype(np.float32)
    base_v[6] = base_v[5] * 0.96 + rng.normal(scale=0.05, size=8).astype(np.float32)
    base_v = base_v / np.maximum(np.linalg.norm(base_v, axis=1, keepdims=True), 1e-12)
    vecs = np.tile(base_v, (4, 1)).astype(np.float32)

    snap = HardwareSnapshot(
        openvino_available=False,
        openvino_version="test",
        total_ram_gb=16.0,
        available_ram_gb=8.0,
        cpu_count_logical=4,
    )

    def _fake_encode(self_eng, texts, **_kw):
        return vecs[: len(texts)], EmbeddingRunInfo(
            model_id=self_eng.spec.id,
            display_name=self_eng.spec.display_name,
            backend=self_eng.spec.backend,
            device_used="CPU",
            dimensions=vecs.shape[1],
            license="Apache-2.0",
            calibrated_threshold=75,
            effective_batch_size=self_eng.effective_batch_size(),
            warnings=[],
        )

    with (
        mock.patch.object(UnifiedEmbeddingEngine, "model_ready", return_value=(True, "OK")),
        mock.patch.object(UnifiedEmbeddingEngine, "encode", new=_fake_encode),
    ):
        hyb = HybridAIEngine(
            cfg,
            dictionary,
            cache=AICacheManager(tmp_path / "c1.sqlite3", enabled=False),
        )
        res = hyb.run_hybrid_clustering(
            originals,
            threshold=75,
            min_occurrences=2,
            snapshot=snap,
        )

    assert res.performance_report["nxn_matrix_avoided"] is True
    assert "t_norm_sec" in res.performance_report
    assert "t_embed_sec" in res.performance_report
    assert "t_cluster_sec" in res.performance_report

    # Parità con semantic_cluster classico su cluster accettati
    classic_cls, _, _ = semantic_cluster(norms, vecs, 75, minimum=2, originals=originals)
    hyb_sets = {frozenset(originals[i] for i, _ in members) for _, members in res.refined_groups}
    cls_sets = {frozenset(originals[i] for i, _ in members) for _, members in classic_cls}
    assert hyb_sets == cls_sets

    # Batch size adattivo si riduce sotto RAM bassa simulata
    cfg_tight = load_ai_config()
    cfg_tight.batch_size = 16
    cfg_tight.max_ram_gb = 2.5
    eng_tight = UnifiedEmbeddingEngine(cfg_tight)
    low_vmem = mock.MagicMock(available=400 * 1024 * 1024)
    with mock.patch("collaudo_suite.analyzer.ai_engine.embedding_engine.psutil.virtual_memory", return_value=low_vmem):
        assert eng_tight.effective_batch_size() <= 2
        assert eng_tight.warnings

    # Budget RAM blocca il caricamento LLM in fallback controllato senza crash
    cfg_llm = load_ai_config()
    cfg_llm.enable_cache = False
    cfg_llm.llm_enabled = True
    cfg_llm.auto_download_models = False
    cfg_llm.max_ram_gb = 2.0  # inferiore al fabbisogno LLM (~3500 MB)

    with (
        mock.patch.object(UnifiedEmbeddingEngine, "model_ready", return_value=(True, "OK")),
        mock.patch.object(UnifiedEmbeddingEngine, "encode", new=_fake_encode),
        mock.patch("collaudo_suite.analyzer.ai_engine.hybrid_engine.LocalLLMEngine.model_ready", return_value=(True, "OK")),
        mock.patch("collaudo_suite.analyzer.ai_engine.hybrid_engine.LocalLLMEngine.load") as mock_llm_load,
    ):
        hyb_budget = HybridAIEngine(
            cfg_llm,
            dictionary,
            cache=AICacheManager(tmp_path / "c2.sqlite3", enabled=False),
        )
        res_budget = hyb_budget.run_hybrid_clustering(
            originals[:8],
            threshold=75,
            min_occurrences=1,
            snapshot=snap,
        )
    mock_llm_load.assert_not_called()
    assert res_budget.llm_active is False
    assert any("Budget RAM superato" in w for w in res_budget.warnings)


# ---------------------------------------------------------------------------
# §14. Benchmark comparativo e dataset indipendente >= 500 coppie
# ---------------------------------------------------------------------------

def test_independent_benchmark_dataset_disjoint_balanced_and_comparative_suite(tmp_path: Path):
    anomalies, pairs, cluster_labels = build_independent_validation_dataset()
    assert len(pairs) >= 500
    assert len(anomalies) == len(cluster_labels)

    pos_count = sum(1 for p in pairs if p.expected_equivalent)
    neg_count = sum(1 for p in pairs if not p.expected_equivalent)
    assert pos_count >= 200
    assert neg_count >= 250

    breton_evidences = _load_breton_evidence_texts()
    for txt in anomalies:
        norm_txt = " ".join(txt.casefold().split())
        assert norm_txt not in breton_evidences, f"Testo benchmark non disgiunto da Breton seed: {txt!r}"

    cfg = load_ai_config()
    cfg.llm_enabled = False
    cfg.auto_download_models = False

    # Mock veloce per verificare l'orchestrazione completa Classico + Embedding + Ibrido offline
    with (
        mock.patch("collaudo_suite.analyzer.ai_engine.embedding_engine.UnifiedEmbeddingEngine.model_ready", return_value=(False, "Offline test")),
        mock.patch("collaudo_suite.analyzer.ai_engine.llm_engine.LocalLLMEngine.model_ready", return_value=(False, "Offline test")),
    ):
        report = run_benchmark_suite(cfg, use_cache=False, dataset="independent")

    assert report["dataset"] == "independent"
    assert report["dataset_origin"] == "synthetic_test"
    assert report["ground_truth_pairs"] == len(pairs)
    engines = {r["engine_name"]: r for r in report["results"]}
    assert "Classico:combinato" in engines
    assert engines["Classico:combinato"]["available"] is True
    assert engines["Classico:combinato"]["dataset_origin"] == "synthetic_test"
    assert 0.0 <= engines["Classico:combinato"]["cluster_accuracy"] <= 1.0
    assert engines["Classico:combinato"]["llm_calls"] == 0
    assert any(name.startswith("Embedding:") for name in engines)
    assert any(name.startswith("Ibrido:") for name in engines)


def test_gui_cache_status_and_clear_controls():
    from PySide6.QtWidgets import QMessageBox

    from collaudo_suite.analyzer.app import AnalyzerWindow

    win = AnalyzerWindow()
    try:
        assert hasattr(win, "lbl_cache_status")
        assert hasattr(win, "btn_clear_cache")
        assert "Cache AI:" in win.lbl_cache_status.text()

        with mock.patch("collaudo_suite.analyzer.app.QDialog.exec", return_value=0), mock.patch.object(
            QMessageBox, "information"
        ):
            win.clear_ai_cache_dialog()
    finally:
        win.wait_for_background_tasks(1000)
        win.close()
