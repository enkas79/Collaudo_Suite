"""Benchmark comparativo reale tra modelli embedding, dispositivi e motore ibrido."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from ..semantic import compatible, score
from .cache_manager import AICacheManager
from .config import AIConfig, AIMode, load_ai_config
from .dictionary_manager import BRETON_DICT_SEED, BretonDictionaryManager
from .embedding_engine import UnifiedEmbeddingEngine
from .hardware_detector import HardwareDetector


@dataclass(slots=True)
class GroundTruthPair:
    id: str
    text_a: str
    text_b: str
    expected_equivalent: bool
    category: str
    note: str = ""


@dataclass(slots=True)
class BenchmarkMetrics:
    engine_name: str
    embedding_model: str
    llm_model: str
    device: str
    available: bool
    reason_unavailable: str = ""
    precision: float = 0.0
    recall: float = 0.0
    f1: float = 0.0
    false_positives: int = 0
    false_negatives: int = 0
    true_positives: int = 0
    true_negatives: int = 0
    total_time_sec: float = 0.0
    avg_ms_per_anomaly: float = 0.0
    peak_ram_mb: float = 0.0
    warnings: list[str] = field(default_factory=list)


def load_breton_ground_truth_dataset() -> tuple[list[str], list[GroundTruthPair]]:
    """Costruisce un dataset annotato da casi reali HAWX E2 (Evidenze Breton) e casi trappola."""
    anomalies: list[str] = []
    if BRETON_DICT_SEED.is_file():
        data = json.loads(BRETON_DICT_SEED.read_text(encoding="utf-8"))
        for row in data.get("evidences", []):
            txt = str(row.get("Descrizione originale", "") or "").strip()
            if txt and txt not in anomalies:
                anomalies.append(txt)

    # Coppie etichettate manualmente basate sulle regole Breton del foglio Istruzioni + Evidenze:
    pairs = [
        GroundTruthPair(
            "GT01",
            "Frigo  centralina elettrica non configurato per allarme filtro intasato",
            "Allarme filtro climatizzatore quadro elettrico non configurato",
            True,
            "equivalente_termine",
            "T005 + A004: stessa configurazione allarme filtro quadro elettrico",
        ),
        GroundTruthPair(
            "GT02",
            "RETRACT non Funziona",
            "Retract non funziona",
            True,
            "equivalente_case",
            "A009: stessa anomalia maiuscole/minuscole",
        ),
        GroundTruthPair(
            "GT03",
            "CIELO SBATTE :Applicare la gomma come su 86430 Beta",
            "Soffietto a cielo urti e sbattimenti in chiusura trave",
            True,
            "equivalente_sinonimo",
            "T006 + A001: urti soffietto a cielo",
        ),
        GroundTruthPair(
            "GT04",
            "Mancano licenze software Siemens sul controllo",
            "Non sono state ordinate tutte le corrette licenze sfw",
            True,
            "equivalente_abbreviazione",
            "T001 + A002: licenze mancanti",
        ),
        GroundTruthPair(
            "GT05",
            "Asse Z cade di 0,7mm allo spegnimento ausigliari",
            "Cedimento asse Z allo spegnimento ausiliari",
            True,
            "equivalente_refuso",
            "T007 + A005: caduta asse Z spegnimento ausiliari",
        ),
        GroundTruthPair(
            "GT06",
            "Mancano licenze software Siemens sul controllo",
            "Da completare la registrazione delle licenze sfw già ordinate",
            False,
            "correlata_differente",
            "Regola Breton: licenze mancanti != registrazione incompleta",
        ),
        GroundTruthPair(
            "GT07",
            "Da volantino con porte chiuse Feed in JOG assi lineari da ottimizzare",
            "Da volantino con porte aperte velocità massima 2000mm/min",
            False,
            "sicurezza_porte",
            "Regola sicurezza Breton: non equiparare porte chiuse e porte aperte",
        ),
        GroundTruthPair(
            "GT08",
            "Asse Z cade di 0,7mm allo spegnimento ausigliari",
            "Asse X cade di 0,7mm allo spegnimento ausiliari",
            False,
            "sicurezza_assi",
            "Regola sicurezza Breton: non equiparare assi diversi (Z vs X)",
        ),
        GroundTruthPair(
            "GT09",
            "Allarme E32.0 su mandrino principale",
            "Allarme E41.2 su mandrino principale",
            False,
            "codice_allarme",
            "Codici allarme differenti non accorpabili",
        ),
        GroundTruthPair(
            "GT10",
            "Tastatore utensile non configurato su cambio utensile",
            "Guaina portacavi rovinata su catenaria asse Y",
            False,
            "non_correlata",
            "Componenti e guasti completamente differenti",
        ),
    ]
    for p in pairs:
        if p.text_a not in anomalies:
            anomalies.append(p.text_a)
        if p.text_b not in anomalies:
            anomalies.append(p.text_b)
    return anomalies, pairs


def _compute_metrics(
    *,
    engine_name: str,
    embedding_model: str,
    llm_model: str,
    device: str,
    predictions: list[bool],
    ground_truth: list[bool],
    total_time_sec: float,
    num_anomalies: int,
    peak_ram_mb: float,
    warnings: list[str],
) -> BenchmarkMetrics:
    tp = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if p and g)
    fp = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if p and not g)
    fn = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if not p and g)
    tn = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if not p and not g)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return BenchmarkMetrics(
        engine_name=engine_name,
        embedding_model=embedding_model,
        llm_model=llm_model,
        device=device,
        available=True,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        false_positives=fp,
        false_negatives=fn,
        true_positives=tp,
        true_negatives=tn,
        total_time_sec=round(total_time_sec, 3),
        avg_ms_per_anomaly=round((total_time_sec * 1000.0) / max(num_anomalies, 1), 2),
        peak_ram_mb=round(peak_ram_mb, 1),
        warnings=warnings,
    )


def run_benchmark_suite(
    config: AIConfig | None = None,
    *,
    use_cache: bool = False,
) -> dict[str, Any]:
    """Esegue benchmark reale su hardware OpenVINO disponibile e sui modelli presenti offline."""
    cfg = config or load_ai_config()
    detector = HardwareDetector()
    snapshot = detector.detect(run_microbenchmark=True)
    dictionary = BretonDictionaryManager()
    anomalies, gt_pairs = load_breton_ground_truth_dataset()
    ground_truth = [p.expected_equivalent for p in gt_pairs]

    results: list[BenchmarkMetrics] = []
    cache = AICacheManager(enabled=use_cache)

    # 1. Valuta tutti i modelli embedding configurati sui dispositivi rilevati
    for emb_id, spec in cfg.embedding_models.items():
        local_cfg = AIConfig(
            active_mode=AIMode.VELOCE.value,
            embedding_model=emb_id,
            llm_model=cfg.llm_model,
            llm_enabled=False,
            device=cfg.device,
            similarity_threshold=spec.calibrated_threshold,
            classification_threshold=cfg.classification_threshold,
            threads=cfg.threads,
            batch_size=cfg.batch_size,
            max_ram_gb=cfg.max_ram_gb,
            fallback_to_cpu=cfg.fallback_to_cpu,
            enable_cache=use_cache,
            models_dir=cfg.models_dir,
            embedding_models=cfg.embedding_models,
            llm_models=cfg.llm_models,
        )
        engine = UnifiedEmbeddingEngine(
            local_cfg,
            cache=cache,
            detector=detector,
            snapshot=snapshot,
            dictionary_sha256=dictionary.combined_sha256,
        )
        ok, msg = engine.model_ready()
        if not ok:
            results.append(
                BenchmarkMetrics(
                    engine_name=f"Embedding:{emb_id}",
                    embedding_model=spec.display_name,
                    llm_model="N/A",
                    device=cfg.device,
                    available=False,
                    reason_unavailable=msg,
                )
            )
            continue

        proc = psutil.Process(os.getpid())
        t0 = time.perf_counter()
        pair_texts = [p.text_a for p in gt_pairs] + [p.text_b for p in gt_pairs]
        norm_all = [dictionary.normalize_text(t) for t in anomalies + pair_texts]
        vecs, info = engine.encode(norm_all)
        elapsed = time.perf_counter() - t0
        peak_mb = proc.memory_info().rss / (1024 * 1024)

        offset = len(anomalies)
        n_pairs = len(gt_pairs)
        preds: list[bool] = []
        for idx, pair in enumerate(gt_pairs):
            va = vecs[offset + idx]
            vb = vecs[offset + n_pairs + idx]
            na = norm_all[offset + idx]
            nb = norm_all[offset + n_pairs + idx]
            if not compatible(pair.text_a, pair.text_b) or dictionary.check_technical_conflict(pair.text_a, pair.text_b):
                preds.append(False)
                continue
            sc = score(na, nb, float(np.dot(va, vb)))
            preds.append(sc >= spec.calibrated_threshold)

        results.append(
            _compute_metrics(
                engine_name=f"Embedding:{emb_id}",
                embedding_model=spec.display_name,
                llm_model="Disattivato",
                device=info.device_used,
                predictions=preds,
                ground_truth=ground_truth,
                total_time_sec=elapsed,
                num_anomalies=len(norm_all),
                peak_ram_mb=peak_mb,
                warnings=info.warnings or [],
            )
        )

    return {
        "hardware": asdict(snapshot),
        "dataset_anomalies": len(anomalies),
        "ground_truth_pairs": len(gt_pairs),
        "results": [asdict(r) for r in results],
    }


def export_benchmark_json(report: dict[str, Any], out_path: str | Path) -> Path:
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
