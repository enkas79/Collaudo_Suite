"""Orchestratore AI ibrido (Motore 1 Embedding + Dizionario Breton + Motore 2 LLM OpenVINO)."""
from __future__ import annotations

import hashlib
import os
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import psutil

from ..memory import key
from ..semantic import SEMANTIC_WEIGHT, TEXT_WEIGHT, compatible, score
from .cache_manager import AICacheManager
from .config import AIConfig, AIMode
from .dictionary_manager import BretonDictionaryManager
from .embedding_engine import EmbeddingRunInfo, UnifiedEmbeddingEngine
from .hardware_detector import HardwareDetector, HardwareSnapshot
from .llm_engine import LocalLLMEngine
from .model_installer import ensure_embedding_installed, ensure_llm_installed


@dataclass(slots=True)
class HybridClusteringResult:
    refined_groups: list[tuple[int, list[tuple[int, float]]]]
    normalized_texts: list[str]
    vectors: np.ndarray
    embedding_info: EmbeddingRunInfo
    pair_evaluations: dict[tuple[int, int], dict[str, Any]] = field(default_factory=dict)
    cluster_validations: dict[int, dict[str, Any]] = field(default_factory=dict)
    anomaly_extractions: dict[int, dict[str, Any]] = field(default_factory=dict)
    executive_summary: str = ""
    llm_active: bool = False
    llm_device_used: str = "N/D"
    llm_calls: int = 0
    peak_ram_mb: float = 0.0
    elapsed_sec: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cache_stats: dict[str, int] = field(default_factory=dict)


class HybridAIEngine:
    """Coordina embedding pre-selezione e ragionamento LLM solo sui casi necessari."""

    def __init__(
        self,
        config: AIConfig,
        dictionary: BretonDictionaryManager,
        *,
        custom_embedding_dir: str = "",
        custom_llm_dir: str = "",
        detector: HardwareDetector | None = None,
        cache: AICacheManager | None = None,
        log: Callable[[str], None] = lambda _m: None,
        progress: Callable[[int], None] = lambda _p: None,
        status: Callable[[str], None] = lambda _s: None,
        check_stop: Callable[[], None] = lambda: None,
    ) -> None:
        self.config = config
        self.dictionary = dictionary
        self.custom_embedding_dir = custom_embedding_dir
        self.custom_llm_dir = custom_llm_dir
        self.detector = detector or HardwareDetector()
        self.cache = cache or AICacheManager(enabled=config.enable_cache)
        self.log = log
        self.progress = progress
        self.status = status
        self.check_stop = check_stop
        self._process = psutil.Process(os.getpid())
        self._peak_ram_mb = 0.0
        self._peak_ram_mb = self._current_ram_mb()

    def _current_ram_mb(self) -> float:
        try:
            rss = self._process.memory_info().rss / (1024 * 1024)
            if rss > self._peak_ram_mb:
                self._peak_ram_mb = rss
            return round(rss, 1)
        except Exception:
            return round(self._peak_ram_mb, 1)

    def _sample_peak_ram(self) -> float:
        self._current_ram_mb()
        return round(self._peak_ram_mb, 1)

    def run_hybrid_clustering(
        self,
        originals: list[str],
        *,
        threshold: float,
        min_occurrences: int,
        decisions: dict[tuple[str, str], int] | None = None,
        concepts: dict[str, int] | None = None,
        snapshot: HardwareSnapshot | None = None,
    ) -> HybridClusteringResult:
        t0 = time.perf_counter()
        warnings: list[str] = []
        decisions = decisions or {}
        concepts = concepts or {}

        self.status("Normalizzazione tecnica con dizionario Breton...")
        norm_results = [self.dictionary.normalize(orig) for orig in originals]
        normalized_texts = [res.normalized_text for res in norm_results]
        self._sample_peak_ram()

        snap = snapshot or self.detector.detect(run_microbenchmark=False)
        warnings.extend(snap.warnings)

        # Motore 1: embedding + cache persistente
        self.status(f"Caricamento embedding ({self.config.embedding_model})...")
        emb_engine = UnifiedEmbeddingEngine(
            self.config,
            custom_model_dir=self.custom_embedding_dir,
            cache=self.cache,
            detector=self.detector,
            snapshot=snap,
            dictionary_sha256=self.dictionary.combined_sha256,
        )
        ok_emb, _msg_emb = emb_engine.model_ready()
        if not ok_emb and self.config.auto_download_models:
            emb_install = ensure_embedding_installed(
                self.config,
                emb_engine.spec.id,
                custom_dir=self.custom_embedding_dir,
                log=self.log,
                status=self.status,
                progress=lambda p: self.progress(10 + min(15, int(p * 0.15))),
                check_stop=self.check_stop,
            )
            emb_engine.model_dir = emb_install.target_dir

        self.status("Calcolo/recupero embedding semantici...")
        vectors, emb_info = emb_engine.encode(
            normalized_texts,
            is_query=False,
            check_stop=self.check_stop,
            update_progress=lambda n: self.progress(25 + min(30, int(n / max(len(originals), 1) * 30))),
        )
        warnings.extend(emb_info.warnings or [])
        self._sample_peak_ram()
        self.log(
            f"Motore 1 ({emb_info.display_name}) su {emb_info.device_used}: "
            f"{emb_info.dimensions}D | cache hit {emb_info.cache_hits}/{emb_info.cache_hits + emb_info.cache_misses} | "
            f"{emb_info.elapsed_sec:.2f}s | RAM {self._sample_peak_ram():.0f} MB\n"
        )

        # Deduplica solo descrizioni identiche case/whitespace
        by_key: dict[str, list[int]] = defaultdict(list)
        for idx, orig in enumerate(originals):
            by_key[key(orig)].append(idx)
        keys_list = sorted(by_key)
        rows = [by_key[k] for k in keys_list]
        if not keys_list:
            return HybridClusteringResult(
                refined_groups=[],
                normalized_texts=normalized_texts,
                vectors=vectors,
                embedding_info=emb_info,
                peak_ram_mb=self._sample_peak_ram(),
                elapsed_sec=round(time.perf_counter() - t0, 3),
                warnings=warnings,
                cache_stats=self.cache.stats(),
            )

        n = len(keys_list)
        norm_u = [normalized_texts[r[0]] for r in rows]
        orig_u = [originals[r[0]] for r in rows]
        vecs_u = vectors[[r[0] for r in rows]]
        weights = [len(r) for r in rows]
        key_index = {k: i for i, k in enumerate(keys_list)}

        # Preparazione Motore 2 LLM (solo se modalità != VELOCE e llm_enabled)
        mode = (self.config.active_mode or AIMode.IBRIDA.value).upper()
        llm_engine: LocalLLMEngine | None = None
        llm_active = False
        if self.config.llm_enabled and mode in {AIMode.IBRIDA.value, AIMode.APPROFONDITA.value}:
            self.status(f"Verifica Motore 2 LLM ({self.config.llm_model})...")
            cand_llm = LocalLLMEngine(
                self.config,
                custom_model_dir=self.custom_llm_dir,
                cache=self.cache,
                detector=self.detector,
                snapshot=snap,
                dictionary_sha256=self.dictionary.combined_sha256,
            )
            ok_llm, msg_llm = cand_llm.model_ready()
            if not ok_llm and self.config.auto_download_models:
                self.log(
                    f"Motore 2 LLM ({cand_llm.spec.display_name}) assente in {cand_llm.model_dir}: "
                    "avvio download/attesa completamento...\n"
                )
                try:
                    llm_install = ensure_llm_installed(
                        self.config,
                        cand_llm.spec.id,
                        custom_dir=self.custom_llm_dir,
                        log=self.log,
                        status=self.status,
                        progress=lambda p: self.progress(50 + min(10, int(p * 0.10))),
                        check_stop=self.check_stop,
                    )
                    cand_llm.model_dir = llm_install.target_dir
                    ok_llm, msg_llm = cand_llm.model_ready()
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    msg_llm = f"{msg_llm} (download automatico fallito: {exc})"
            if ok_llm:
                llm_engine = cand_llm
                llm_active = True
            else:
                warn_llm = f"LLM locale non disponibile ({msg_llm}); proseguo con Embedding + Dizionario Breton."
                warnings.append(warn_llm)
                self.log("AVVISO AI: " + warn_llm + "\n")

        # Shortlist coppie tramite cosine matrix vettorizzata a blocchi (no LLM O(N^2))
        pair_evaluations: dict[tuple[int, int], dict[str, Any]] = {}
        borderline_pairs: list[tuple[int, int, float]] = []
        low_band = max(25.0, float(threshold) - float(self.config.uncertainty_margin_low))
        high_band = min(98.0, float(threshold) + float(self.config.uncertainty_margin_high))

        def deterministic_pair_score(i: int, j: int, cos_val: float) -> float:
            if not compatible(keys_list[i], keys_list[j]) or not compatible(norm_u[i], norm_u[j]):
                return -1.0
            if self.dictionary.check_technical_conflict(orig_u[i], orig_u[j]) is not None:
                return -1.0
            decision = decisions.get(tuple(sorted((keys_list[i], keys_list[j]))), 0)
            ca, cb = concepts.get(keys_list[i]), concepts.get(keys_list[j])
            if decision == -1 or (ca is not None and cb is not None and ca != cb):
                return -1.0
            if decision == 1 or (ca is not None and ca == cb):
                return 100.0
            return score(norm_u[i], norm_u[j], cos_val)

        # Individua coppie ambigue o ad alto punteggio per verifica mirata LLM
        self.status("Pre-selezione coppie candidate...")
        cos_mat = vecs_u @ vecs_u.T
        for i in range(n):
            self.check_stop()
            # Pre-filtro rapido via upper bound: max lexical = 20
            cand_js = np.flatnonzero(
                SEMANTIC_WEIGHT * np.clip(cos_mat[i, i + 1 :], 0.0, 1.0) * 100.0 + TEXT_WEIGHT * 100.0 + 1e-5 >= low_band
            )
            for offset in cand_js.tolist():
                j = i + 1 + offset
                sc = deterministic_pair_score(i, j, float(cos_mat[i, j]))
                if sc < 0:
                    continue
                if low_band <= sc <= high_band or (mode == AIMode.APPROFONDITA.value and sc >= low_band):
                    borderline_pairs.append((i, j, sc))

        # Ordina per vicinanza alla soglia (le più incerte prima), rispetta cap configurato in IBRIDA
        borderline_pairs.sort(key=lambda item: abs(item[2] - threshold))
        max_pairs = (
            len(borderline_pairs)
            if mode == AIMode.APPROFONDITA.value
            else min(len(borderline_pairs), self.config.max_llm_pairs_hybrid)
        )

        llm_load_attempted = {"done": False}

        def _ensure_llm_loaded() -> bool:
            nonlocal llm_active
            if llm_engine is None:
                return False
            if llm_load_attempted["done"]:
                return llm_active
            llm_load_attempted["done"] = True
            load_fn = getattr(llm_engine, "load", None)
            if callable(load_fn):
                self.status(f"Caricamento modello LLM ({llm_engine.spec.display_name})...")
                self.log(
                    f"Motore 2 LLM ({llm_engine.spec.display_name}): caricamento OpenVINO in corso "
                    "(può richiedere 15-60s al primo avvio)...\n"
                )
                t_load = time.perf_counter()
                try:
                    load_fn()
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    warn_load = f"Caricamento LLM fallito ({exc}); proseguo con Embedding + Dizionario Breton."
                    warnings.append(warn_load)
                    self.log("AVVISO AI: " + warn_load + "\n")
                    llm_active = False
                    return False
                self.log(
                    f"Motore 2 LLM caricato su {llm_engine.device_used} in {time.perf_counter() - t_load:.1f}s.\n"
                )
            return llm_active

        if llm_engine is not None and max_pairs > 0 and _ensure_llm_loaded():
            self.status(f"Validazione LLM su {max_pairs} coppie ambigue...")
            self.log(f"Motore 2 LLM ({llm_engine.spec.display_name}): valuto {max_pairs} coppie candidate/confine.\n")
            for idx_p, (i, j, sc) in enumerate(borderline_pairs[:max_pairs]):
                self.check_stop()
                self.status(f"Validazione LLM coppia {idx_p + 1}/{max_pairs}...")
                ctx = self.dictionary.retrieve_relevant_context(f"{orig_u[i]} {orig_u[j]}", limit=6)
                try:
                    verdict = llm_engine.evaluate_pair(
                        orig_u[i],
                        norm_u[i],
                        orig_u[j],
                        norm_u[j],
                        ctx,
                        sc,
                        check_stop=self.check_stop,
                    )
                    pair_evaluations[(i, j)] = verdict
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    warnings.append(f"Errore valutazione coppia LLM ({i},{j}): {exc}")
                if (idx_p + 1) % 10 == 0 or (idx_p + 1) == max_pairs:
                    self.log(f"  Valutate {idx_p + 1}/{max_pairs} coppie con LLM.\n")
                self.progress(60 + min(15, int((idx_p + 1) / max(max_pairs, 1) * 15)))

        # Costruzione funzione score effettiva combinata (Embedding + Breton + Memoria + Verdetti LLM)
        def effective(i: int, j: int, cos_val: float) -> float:
            base = deterministic_pair_score(i, j, cos_val)
            if base < 0:
                return -1.0
            a, b = (i, j) if i < j else (j, i)
            verdict = pair_evaluations.get((a, b))
            if verdict and verdict.get("valid_json"):
                rel = verdict["relazione"]
                conf = float(verdict.get("confidenza", 0.0))
                if rel in {"correlata_differente", "non_correlata"} and conf >= self.config.classification_threshold:
                    return -1.0
                if rel == "equivalente" and verdict.get("accorpare") and conf >= self.config.classification_threshold:
                    return max(base, float(threshold) + 2.0, conf)
            return base

        # Clustering complete-link coerente (preserva logica deterministica senza transitive closure cieca)
        confirmed: dict[int, set[int]] = defaultdict(set)
        for (a_txt, b_txt), dec in decisions.items():
            if dec == 1 and a_txt in key_index and b_txt in key_index:
                ia, ib = key_index[a_txt], key_index[b_txt]
                confirmed[ia].add(ib)
                confirmed[ib].add(ia)

        groups: dict[int, list[int]] = {}
        owner: dict[int, int] = {}

        def singleton(idx_u: int) -> int:
            if idx_u not in owner:
                owner[idx_u] = idx_u
                groups[idx_u] = [idx_u]
            return owner[idx_u]

        for i in range(n):
            self.check_stop()
            if i in owner:
                continue
            if groups:
                cosines = cos_mat[i]
                cand_roots = set(
                    np.flatnonzero(
                        SEMANTIC_WEIGHT * np.clip(cosines, 0.0, 1.0) * 100.0 + TEXT_WEIGHT * 100.0 + 1e-5 >= low_band
                    ).tolist()
                )
                cand_roots.update(confirmed.get(i, ()))
                best_root: int | None = None
                best_score = -1.0
                for root, members_u in groups.items():
                    if not all(m in cand_roots for m in members_u):
                        continue
                    scores = [effective(i, m, float(cosines[m])) for m in members_u]
                    if min(scores) >= threshold and min(scores) > best_score:
                        best_root = root
                        best_score = min(scores)
                if best_root is not None:
                    groups[best_root].append(i)
                    owner[i] = best_root
            singleton(i)

        refined: list[tuple[int, list[tuple[int, float]]]] = []
        for members_u in groups.values():
            self.check_stop()
            if sum(weights[m] for m in members_u) < min_occurrences:
                continue
            sample = members_u[:200]

            def medoid_score(cand_i: int, s: list[int] = sample) -> float:
                return sum(weights[j] * (100.0 if j == cand_i else effective(cand_i, j, float(cos_mat[cand_i, j]))) for j in s)

            rep_u = max(sample, key=medoid_score)
            members_rows: list[tuple[int, float]] = []
            for m in members_u:
                sc_rep = 100.0 if m == rep_u else effective(rep_u, m, float(cos_mat[rep_u, m]))
                for row_idx in rows[m]:
                    members_rows.append((row_idx, sc_rep))
            refined.append((rows[rep_u][0], sorted(members_rows)))
        refined.sort(key=lambda g: (-len(g[1]), key(originals[g[0]])))

        # Motore 2: validazione cluster, estrazioni e sintesi esecutiva
        cluster_validations: dict[int, dict[str, Any]] = {}
        anomaly_extractions: dict[int, dict[str, Any]] = {}
        executive_summary = ""

        if llm_engine is not None and refined and _ensure_llm_loaded():
            max_clusters = (
                len(refined)
                if mode == AIMode.APPROFONDITA.value
                else min(len(refined), self.config.max_llm_clusters_hybrid)
            )
            self.status(f"Validazione LLM di {max_clusters} gruppi e sintesi tecnica...")
            self.log(f"Motore 2 LLM ({llm_engine.spec.display_name}): valido {max_clusters} gruppi individuati...\n")
            top_for_summary: list[dict[str, Any]] = []
            for grp_num, (rep_idx, grp_members) in enumerate(refined[:max_clusters], start=1):
                self.check_stop()
                self.status(f"Validazione LLM gruppo {grp_num}/{max_clusters}...")
                member_origs = [originals[r_i] for r_i, _ in grp_members]
                ctx = self.dictionary.retrieve_relevant_context(originals[rep_idx], limit=6)
                try:
                    val = llm_engine.validate_cluster(
                        originals[rep_idx],
                        member_origs,
                        ctx,
                        check_stop=self.check_stop,
                    )
                    cluster_validations[grp_num] = val
                    if mode == AIMode.APPROFONDITA.value:
                        ext = llm_engine.analyze_anomaly(
                            originals[rep_idx],
                            normalized_texts[rep_idx],
                            ctx,
                            check_stop=self.check_stop,
                        )
                        anomaly_extractions[rep_idx] = ext
                    top_for_summary.append(
                        {
                            "gruppo": grp_num,
                            "concetto": val.get("descrizione_sintetica") or originals[rep_idx],
                            "occorrenze": len(grp_members),
                            "componenti": val.get("componenti_coinvolti", ""),
                        }
                    )
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    warnings.append(f"Errore validazione LLM gruppo {grp_num}: {exc}")
                if grp_num % 5 == 0 or grp_num == max_clusters:
                    self.log(f"  Validati {grp_num}/{max_clusters} gruppi con LLM.\n")
                self.progress(75 + min(20, int(grp_num / max(max_clusters, 1) * 20)))

            if top_for_summary:
                self.status("Generazione sintesi esecutiva LLM...")
                try:
                    executive_summary = llm_engine.summarize_report(top_for_summary, check_stop=self.check_stop)
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    warnings.append(f"Sintesi esecutiva LLM non disponibile: {exc}")

        llm_device_used = llm_engine.device_used if llm_engine else "N/D"
        llm_calls = llm_engine.calls_count if llm_engine else 0
        if llm_engine is not None:
            warnings.extend(llm_engine.warnings)
            llm_engine.release()

        peak_ram = self._sample_peak_ram()
        elapsed = round(time.perf_counter() - t0, 3)

        return HybridClusteringResult(
            refined_groups=refined,
            normalized_texts=normalized_texts,
            vectors=vectors,
            embedding_info=emb_info,
            pair_evaluations=pair_evaluations,
            cluster_validations=cluster_validations,
            anomaly_extractions=anomaly_extractions,
            executive_summary=executive_summary,
            llm_active=llm_active,
            llm_device_used=llm_device_used,
            llm_calls=llm_calls,
            peak_ram_mb=peak_ram,
            elapsed_sec=elapsed,
            warnings=list(dict.fromkeys(warnings)),
            cache_stats=self.cache.stats(),
        )


def dictionary_signature(dictionary: BretonDictionaryManager) -> str:
    return hashlib.sha256(dictionary.combined_sha256.encode()).hexdigest()[:12]
