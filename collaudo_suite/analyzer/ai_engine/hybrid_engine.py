"""Orchestratore AI ibrido (Motore 1 Embedding + Dizionario Breton + Motore 2 LLM OpenVINO)."""
from __future__ import annotations

import gc
import hashlib
import os
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import chain, combinations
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
from .prompts import (
    DECISION_ACCEPTED,
    DECISION_REJECTED,
    DECISION_REVIEW_REQUIRED,
    build_error_cluster_result,
    build_error_pair_result,
)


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
    cache_stats: dict[str, Any] = field(default_factory=dict)
    memory_conflicts: list[dict[str, Any]] = field(default_factory=list)
    group_diagnostics: dict[int, dict[str, Any]] = field(default_factory=dict)
    performance_report: dict[str, Any] = field(default_factory=dict)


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
        self.cache = cache or AICacheManager(enabled=config.enable_cache, max_mb=config.cache_max_mb)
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

    @staticmethod
    def _norm_conf(raw: Any) -> float:
        try:
            val = float(raw or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if val > 1.0:
            val = val / 100.0
        return max(0.0, min(1.0, val))

    @staticmethod
    def _propose_group_split(
        member_origs: list[str],
        member_scores: dict[tuple[int, int], float],
        incompatible_idx_pairs: set[tuple[int, int]],
        split_threshold: float,
    ) -> list[list[str]]:
        """Calcola una proposta automatica di suddivisione senza alterare la memoria validata."""
        unique_texts = list(dict.fromkeys(member_origs))
        m_len = len(unique_texts)
        if m_len <= 1:
            return [unique_texts] if unique_texts else []

        sub_groups: list[list[int]] = []
        for idx in range(m_len):
            placed = False
            for grp in sub_groups:
                ok = True
                for other in grp:
                    pair_k = (idx, other) if idx < other else (other, idx)
                    if pair_k in incompatible_idx_pairs:
                        ok = False
                        break
                    sc = member_scores.get(pair_k, -1.0)
                    if sc < split_threshold:
                        ok = False
                        break
                if ok:
                    grp.append(idx)
                    placed = True
                    break
            if not placed:
                sub_groups.append([idx])

        return [[unique_texts[i] for i in grp] for grp in sub_groups]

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
        memory_conflicts: list[dict[str, Any]] = []
        seen_conflicts: set[tuple[str, str, str]] = set()

        def _record_conflict(kind: str, text_a: str, text_b: str, detail: str) -> None:
            a_norm, b_norm = sorted((text_a, text_b))
            sig = (kind, a_norm, b_norm)
            if sig in seen_conflicts:
                return
            seen_conflicts.add(sig)
            memory_conflicts.append(
                {
                    "TIPO_CONFLITTO": kind,
                    "DESCRIZIONE A": text_a,
                    "DESCRIZIONE B": text_b,
                    "DETTAGLIO": detail,
                }
            )

        self.status("Normalizzazione tecnica con dizionario Breton...")
        t_norm_start = time.perf_counter()
        norm_results = [self.dictionary.normalize(orig) for orig in originals]
        normalized_texts = [res.normalized_text for res in norm_results]
        t_norm_sec = round(time.perf_counter() - t_norm_start, 3)
        self._sample_peak_ram()

        snap = snapshot or self.detector.detect(run_microbenchmark=False)
        warnings.extend(snap.warnings)

        # Motore 1: embedding + cache persistente
        self.status(f"Caricamento embedding ({self.config.embedding_model})...")
        t_embed_start = time.perf_counter()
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
        t_embed_sec = round(time.perf_counter() - t_embed_start, 3)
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
            elapsed_empty = round(time.perf_counter() - t0, 3)
            return HybridClusteringResult(
                refined_groups=[],
                normalized_texts=normalized_texts,
                vectors=vectors,
                embedding_info=emb_info,
                peak_ram_mb=self._sample_peak_ram(),
                elapsed_sec=elapsed_empty,
                warnings=warnings,
                cache_stats=self.cache.stats(),
                performance_report={
                    "t_norm_sec": t_norm_sec,
                    "t_embed_sec": t_embed_sec,
                    "t_cluster_sec": 0.0,
                    "t_llm_sec": 0.0,
                    "elapsed_sec": elapsed_empty,
                    "peak_ram_mb": self._sample_peak_ram(),
                    "ram_budget_gb": float(self.config.max_ram_gb),
                    "effective_batch_size": getattr(emb_info, "effective_batch_size", self.config.batch_size),
                    "nxn_matrix_avoided": True,
                    "unique_texts_count": 0,
                    "total_records_count": len(originals),
                    "borderline_pairs_count": 0,
                    "llm_calls": 0,
                },
            )

        t_cluster_start = time.perf_counter()
        n = len(keys_list)
        norm_u = [normalized_texts[r[0]] for r in rows]
        orig_u = [originals[r[0]] for r in rows]
        vecs_u = vectors[[r[0] for r in rows]]
        weights = [len(r) for r in rows]
        key_index = {k: i for i, k in enumerate(keys_list)}
        cls_threshold_01 = max(0.0, min(1.0, float(self.config.classification_threshold) / 100.0))

        def cos_pair(u: int, v: int) -> float:
            return float(np.dot(vecs_u[u], vecs_u[v]))

        # Preparazione Motore 2 LLM (solo se modalità != VELOCE e llm_enabled)
        mode = (self.config.active_mode or AIMode.IBRIDA.value).upper()
        llm_engine: LocalLLMEngine | None = None
        llm_active = False
        t_llm_accum = 0.0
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

        # Gerarchia decisionale (§6):
        # 1. Vincoli tecnici -> 2. Decisioni manuali -> 3. Concetti validati
        # -> 4. Dizionario Breton -> 5. Similarità lessicale -> 6. Embedding -> 7. LLM
        pair_evaluations: dict[tuple[int, int], dict[str, Any]] = {}
        borderline_pairs: list[tuple[int, int, float]] = []
        low_band = max(25.0, float(threshold) - float(self.config.uncertainty_margin_low))
        high_band = min(98.0, float(threshold) + float(self.config.uncertainty_margin_high))

        def technical_conflict_reason(i: int, j: int) -> str | None:
            if not compatible(keys_list[i], keys_list[j]) or not compatible(norm_u[i], norm_u[j]):
                return "Incompatibilita numerica, negazione, asse o dominio"
            return self.dictionary.check_technical_conflict(orig_u[i], orig_u[j])

        def is_manually_decided(i: int, j: int) -> tuple[bool, int]:
            decision = decisions.get(tuple(sorted((keys_list[i], keys_list[j]))), 0)
            ca, cb = concepts.get(keys_list[i]), concepts.get(keys_list[j])
            if decision == -1:
                if ca is not None and ca == cb:
                    _record_conflict(
                        "Memoria vs Concetto",
                        orig_u[i],
                        orig_u[j],
                        "Coppia rifiutata manualmente ma appartenente allo stesso concetto validato.",
                    )
                return True, -1
            if decision == 1:
                return True, 1
            if ca is not None and cb is not None:
                return True, (1 if ca == cb else -1)
            return False, 0

        def deterministic_pair_score(i: int, j: int, cos_val: float) -> float:
            # Livello 1: Vincoli tecnici ed incompatibilità esplicite
            tech_reason = technical_conflict_reason(i, j)
            decided, mem_val = is_manually_decided(i, j)
            if tech_reason is not None:
                if decided and mem_val == 1:
                    _record_conflict(
                        "Memoria vs Vincolo Tecnico",
                        orig_u[i],
                        orig_u[j],
                        f"Associazione confermata in memoria ma bloccata da vincolo tecnico: {tech_reason}.",
                    )
                return -1.0
            # Livello 2 & 3: Decisioni manuali e concetti validati
            if decided:
                return 100.0 if mem_val == 1 else -1.0
            # Livelli 4, 5, 6: Dizionario Breton + Lessicale + Embedding
            return score(norm_u[i], norm_u[j], cos_val)

        # Individua coppie NON già decise da memoria/vincoli per verifica mirata LLM (Livello 7)
        # Scansione a blocchi di righe per evitare l'allocazione di una matrice NxN.
        self.status("Pre-selezione coppie candidate...")
        block_size = 256
        for start in range(0, n, block_size):
            self.check_stop()
            end = min(start + block_size, n)
            if start + 1 >= n:
                continue
            block_cos = vecs_u[start:end] @ vecs_u[start + 1 :].T
            for local_r, i in enumerate(range(start, end)):
                self.check_stop()
                col_offset = (i + 1) - (start + 1)
                row_slice = block_cos[local_r, col_offset:]
                if row_slice.size == 0:
                    continue
                cand_js = np.flatnonzero(
                    SEMANTIC_WEIGHT * np.clip(row_slice, 0.0, 1.0) * 100.0 + TEXT_WEIGHT * 100.0 + 1e-5 >= low_band
                )
                for offset in cand_js.tolist():
                    j = i + 1 + offset
                    decided, _ = is_manually_decided(i, j)
                    sc = deterministic_pair_score(i, j, float(row_slice[offset]))
                    if sc < 0 or decided:
                        # Non inviare a LLM coppie bloccate da vincoli tecnici o già validate manualmente
                        continue
                    if low_band <= sc <= high_band or (mode == AIMode.APPROFONDITA.value and sc >= low_band):
                        borderline_pairs.append((i, j, sc))

        borderline_pairs.sort(key=lambda item: abs(item[2] - threshold))
        max_pairs = (
            len(borderline_pairs)
            if mode == AIMode.APPROFONDITA.value
            else min(len(borderline_pairs), self.config.max_llm_pairs_hybrid)
        )

        llm_load_attempted = {"done": False}

        def _ensure_llm_loaded() -> bool:
            nonlocal llm_active, t_llm_accum
            if llm_engine is None:
                return False
            if llm_load_attempted["done"]:
                return llm_active
            llm_load_attempted["done"] = True
            load_fn = getattr(llm_engine, "load", None)
            if callable(load_fn):
                # Verifica budget RAM configurato prima di caricare il modello LLM in memoria
                budget_mb = max(2.0, float(self.config.max_ram_gb)) * 1024.0
                rss_mb = self._current_ram_mb()
                est_llm_mb = float(getattr(llm_engine.spec, "estimated_ram_mb", 0) or 0)
                avail_mb = psutil.virtual_memory().available / (1024 * 1024)
                min_sys_avail = min(900.0, max(250.0, est_llm_mb * 0.35)) if est_llm_mb > 0 else 250.0
                if (est_llm_mb > 0 and (rss_mb + est_llm_mb) > budget_mb * 1.05) or avail_mb < min_sys_avail:
                    gc.collect()
                    warn_budget = (
                        f"Budget RAM superato per caricamento LLM ({llm_engine.spec.display_name}: "
                        f"RSS {rss_mb:.0f} MB + stima {est_llm_mb:.0f} MB vs limite {budget_mb:.0f} MB, "
                        f"libera {avail_mb:.0f} MB); fallback controllato su Embedding + Dizionario Breton."
                    )
                    warnings.append(warn_budget)
                    self.log("AVVISO AI: " + warn_budget + "\n")
                    llm_active = False
                    return False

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
                    t_llm_accum += time.perf_counter() - t_load
                    return False
                dt_load = time.perf_counter() - t_load
                t_llm_accum += dt_load
                self.log(
                    f"Motore 2 LLM caricato su {llm_engine.device_used} in {dt_load:.1f}s.\n"
                )
            return llm_active

        if llm_engine is not None and max_pairs > 0 and _ensure_llm_loaded():
            t_llm_pairs = time.perf_counter()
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
                    err_reason = f"Errore valutazione coppia LLM ({i},{j}): {exc}"
                    warnings.append(err_reason)
                    pair_evaluations[(i, j)] = build_error_pair_result(err_reason)
                if (idx_p + 1) % 10 == 0 or (idx_p + 1) == max_pairs:
                    self.log(f"  Valutate {idx_p + 1}/{max_pairs} coppie con LLM.\n")
                self.progress(60 + min(15, int((idx_p + 1) / max(max_pairs, 1) * 15)))
            t_llm_accum += time.perf_counter() - t_llm_pairs

        # Funzione score effettiva con precedenza ferrea: Vincoli -> Memoria/Concetti -> Embedding/Breton -> LLM
        def effective(i: int, j: int, cos_val: float) -> float:
            base = deterministic_pair_score(i, j, cos_val)
            if base < 0:
                return -1.0
            decided, mem_val = is_manually_decided(i, j)
            a, b = (i, j) if i < j else (j, i)
            verdict = pair_evaluations.get((a, b))

            if decided:
                # Memoria confermata prevale sempre su valutazioni probabilistiche AI (salvo conflitto tecnico già bloccato sopra)
                if verdict and verdict.get("valid_json") and verdict.get("relazione") in {"correlata_differente", "non_correlata"}:
                    _record_conflict(
                        "Memoria vs AI",
                        orig_u[i],
                        orig_u[j],
                        f"Conferma manuale mantenuta nonostante valutazione AI ({verdict.get('relazione')}).",
                    )
                return 100.0 if mem_val == 1 else -1.0

            if verdict and verdict.get("valid_json"):
                rel = str(verdict.get("relazione", "")).strip().lower()
                conf_01 = self._norm_conf(verdict.get("confidenza", 0.0))
                if rel in {"correlata_differente", "non_correlata"} and conf_01 >= cls_threshold_01:
                    return -1.0
                if rel == "equivalente" and verdict.get("accorpare") and conf_01 >= cls_threshold_01:
                    return max(base, float(threshold) + 2.0, conf_01 * 100.0)
            return base

        # Seeding prioritario di concetti validati e coppie confermate (NO chiusura transitiva cieca)
        confirmed: dict[int, set[int]] = defaultdict(set)
        for (a_txt, b_txt), dec in decisions.items():
            if dec == 1 and a_txt in key_index and b_txt in key_index:
                ia, ib = key_index[a_txt], key_index[b_txt]
                confirmed[ia].add(ib)
                confirmed[ib].add(ia)

        concept_members: dict[int, list[int]] = defaultdict(list)
        for i, k in enumerate(keys_list):
            if k in concepts:
                concept_members[concepts[k]].append(i)

        same_normalized: dict[str, set[int]] = defaultdict(set)
        for i, nt in enumerate(norm_u):
            same_normalized[nt].add(i)

        groups: dict[int, list[int]] = {}
        owner: dict[int, int] = {}

        def singleton(idx_u: int) -> int:
            if idx_u not in owner:
                owner[idx_u] = idx_u
                groups[idx_u] = [idx_u]
            return owner[idx_u]

        named_pairs = (p for members in concept_members.values() for p in combinations(members, 2))
        legacy_pairs = ((i, j) for i in sorted(confirmed) for j in sorted(confirmed[i]) if i < j)
        for i, j in chain(named_pairs, legacy_pairs):
            self.check_stop()
            root_a = owner.get(i)
            root_b = owner.get(j)
            if root_a is not None and root_a == root_b:
                continue
            group_a = groups[root_a] if root_a is not None else [i]
            group_b = groups[root_b] if root_b is not None else [j]
            cross_ok = True
            fail_pair: tuple[int, int, float] | None = None
            for u in group_a:
                self.check_stop()
                for v in group_b:
                    val = effective(u, v, cos_pair(u, v))
                    if val < threshold:
                        cross_ok = False
                        fail_pair = (u, v, val)
                        break
                if not cross_ok:
                    break
            if cross_ok:
                a_root, b_root = singleton(i), singleton(j)
                for v in groups[b_root]:
                    owner[v] = a_root
                groups[a_root].extend(groups.pop(b_root))
            elif fail_pair is not None:
                u, v, _ = fail_pair
                _record_conflict(
                    "Incompatibilita transitiva",
                    orig_u[u],
                    orig_u[v],
                    f"Raggruppamento completo impedito tra '{orig_u[i]}' e '{orig_u[j]}' per incompatibilita tra membri del gruppo.",
                )

        for i in range(n):
            self.check_stop()
            if i in owner:
                continue
            if groups:
                cosines = vecs_u @ vecs_u[i]
                cand_roots = set(
                    np.flatnonzero(
                        SEMANTIC_WEIGHT * np.clip(cosines, 0.0, 1.0) * 100.0 + TEXT_WEIGHT * 100.0 + 1e-5 >= low_band
                    ).tolist()
                )
                cand_roots.update(confirmed.get(i, ()))
                if keys_list[i] in concepts:
                    cand_roots.update(concept_members.get(concepts[keys_list[i]], ()))
                cand_roots.update(same_normalized[norm_u[i]])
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

        # Mappa chiave -> indice unico per analisi interna incompatibilità
        row_to_u: dict[int, int] = {}
        for u_idx, r_list in enumerate(rows):
            for r_i in r_list:
                row_to_u[r_i] = u_idx

        refined: list[tuple[int, list[tuple[int, float]]]] = []
        refined_u_members: list[list[int]] = []
        for members_u in groups.values():
            self.check_stop()
            if sum(weights[m] for m in members_u) < min_occurrences:
                continue
            sample = members_u[:200]

            def medoid_score(cand_i: int, s: list[int] = sample) -> float:
                return sum(weights[j] * (100.0 if j == cand_i else effective(cand_i, j, cos_pair(cand_i, j))) for j in s)

            rep_u = max(sample, key=medoid_score)
            members_rows: list[tuple[int, float]] = []
            for m in members_u:
                sc_rep = 100.0 if m == rep_u else effective(rep_u, m, cos_pair(rep_u, m))
                for row_idx in rows[m]:
                    members_rows.append((row_idx, sc_rep))
            refined.append((rows[rep_u][0], sorted(members_rows)))
            refined_u_members.append(list(members_u))

        paired_refined = sorted(
            zip(refined, refined_u_members, strict=True),
            key=lambda item: (-len(item[0][1]), key(originals[item[0][0]])),
        )
        refined = [item[0] for item in paired_refined]
        refined_u_members = [item[1] for item in paired_refined]

        # Motore 2: validazione cluster, estrazioni, diagnostica incoerenza e sintesi esecutiva
        cluster_validations: dict[int, dict[str, Any]] = {}
        anomaly_extractions: dict[int, dict[str, Any]] = {}
        group_diagnostics: dict[int, dict[str, Any]] = {}
        executive_summary = ""

        if llm_engine is not None and refined and _ensure_llm_loaded():
            t_llm_clusters = time.perf_counter()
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
                except Exception as exc:
                    if exc.__class__.__name__ == "AnalysisCancelled":
                        raise
                    reason = f"Errore validazione LLM gruppo {grp_num}: {exc}"
                    warnings.append(reason)
                    val = build_error_cluster_result(originals[rep_idx], reason)

                cluster_validations[grp_num] = val
                if mode == AIMode.APPROFONDITA.value:
                    try:
                        ext = llm_engine.analyze_anomaly(
                            originals[rep_idx],
                            normalized_texts[rep_idx],
                            ctx,
                            check_stop=self.check_stop,
                        )
                        anomaly_extractions[rep_idx] = ext
                    except Exception as exc:
                        if exc.__class__.__name__ == "AnalysisCancelled":
                            raise
                        warnings.append(f"Errore estrazione anomalia gruppo {grp_num}: {exc}")

                val_dec = val.get("decision")
                if val_dec is None and val.get("valid_json") is True:
                    val_dec = DECISION_ACCEPTED if val.get("coerente") is True else DECISION_REVIEW_REQUIRED
                if val.get("coerente") is True and val_dec == DECISION_ACCEPTED:
                    top_for_summary.append(
                        {
                            "gruppo": grp_num,
                            "concetto": val.get("descrizione_sintetica") or originals[rep_idx],
                            "occorrenze": len(grp_members),
                            "componenti": val.get("componenti_coinvolti", ""),
                        }
                    )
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
            t_llm_accum += time.perf_counter() - t_llm_clusters

        # Diagnostica coerenza e proposte automatiche di suddivisione per ogni gruppo (§5)
        for grp_num, ((rep_idx, grp_members), _members_u) in enumerate(zip(refined, refined_u_members, strict=True), start=1):
            val = cluster_validations.get(grp_num)
            unique_texts = list(dict.fromkeys(originals[r_i] for r_i, _ in grp_members))
            unique_u_indices = [row_to_u[next(r_i for r_i, _ in grp_members if originals[r_i] == txt)] for txt in unique_texts]

            pair_scores: dict[tuple[int, int], float] = {}
            incompat_idx_pairs: set[tuple[int, int]] = set()
            incompatible_descriptions: list[str] = []

            for a_pos in range(len(unique_u_indices)):
                for b_pos in range(a_pos + 1, len(unique_u_indices)):
                    u_a = unique_u_indices[a_pos]
                    u_b = unique_u_indices[b_pos]
                    sc_ab = effective(u_a, u_b, cos_pair(u_a, u_b))
                    pair_scores[(a_pos, b_pos)] = sc_ab
                    pair_key = (u_a, u_b) if u_a < u_b else (u_b, u_a)
                    pv = pair_evaluations.get(pair_key)
                    pv_rejected = bool(pv and pv.get("decision") in {DECISION_REJECTED, DECISION_REVIEW_REQUIRED})
                    if pv_rejected or sc_ab < float(threshold) + 4.0:
                        incompat_idx_pairs.add((a_pos, b_pos))
                        reason_tag = (
                            pv.get("motivazione") or pv.get("decision")
                            if pv_rejected and pv
                            else f"score={sc_ab:.1f}"
                        )
                        incompatible_descriptions.append(
                            f"'{unique_texts[a_pos]}' <-> '{unique_texts[b_pos]}' ({reason_tag})"
                        )

            has_pair_review = any(
                (pair_evaluations.get((min(u_a, u_b), max(u_a, u_b)), {}) or {}).get("decision") == DECISION_REVIEW_REQUIRED
                for u_a, u_b in combinations(unique_u_indices, 2)
            )

            is_incoherent = False
            status_val = DECISION_ACCEPTED
            motivation_parts: list[str] = []

            if val is not None:
                val_dec = val.get("decision")
                if val_dec is None and val.get("valid_json") is True:
                    val_dec = DECISION_ACCEPTED if val.get("coerente") is True else DECISION_REVIEW_REQUIRED
                if val.get("coerente") is not True or val_dec != DECISION_ACCEPTED:
                    is_incoherent = True
                    status_val = str(val_dec or DECISION_REVIEW_REQUIRED)
                    note_txt = str(val.get("note_validazione") or val.get("error_reason") or "").strip()
                    if note_txt:
                        motivation_parts.append(note_txt)
                    elif val.get("coerente") is False:
                        motivation_parts.append("Gruppo dichiarato incoerente dalla validazione LLM.")
            elif has_pair_review:
                is_incoherent = True
                status_val = DECISION_REVIEW_REQUIRED
                motivation_parts.append("Almeno una coppia del gruppo richiede revisione (output LLM non conclusivo).")

            split_proposals: list[list[str]] = []
            if is_incoherent:
                if not incompat_idx_pairs and len(unique_texts) > 1:
                    # Identifica le coppie a score più basso come candidate alla separazione
                    lowest = sorted(pair_scores.items(), key=lambda it: it[1])
                    for (a_pos, b_pos), sc_val in lowest[: max(1, len(unique_texts) // 2)]:
                        incompat_idx_pairs.add((a_pos, b_pos))
                        incompatible_descriptions.append(
                            f"'{unique_texts[a_pos]}' <-> '{unique_texts[b_pos]}' (score={sc_val:.1f})"
                        )
                split_proposals = self._propose_group_split(
                    unique_texts,
                    pair_scores,
                    incompat_idx_pairs,
                    split_threshold=max(float(threshold) + 8.0, 82.0),
                )

            group_diagnostics[grp_num] = {
                "coherent": not is_incoherent,
                "validation_status": status_val,
                "motivation": " | ".join(motivation_parts) if motivation_parts else "Coerente",
                "incompatible_pairs": incompatible_descriptions[:10],
                "split_proposal_groups": split_proposals,
                "split_summary": (
                    " // ".join(" | ".join(sub) for sub in split_proposals)
                    if len(split_proposals) > 1
                    else ("; ".join(unique_texts) if split_proposals else "")
                ),
                "representative_text": originals[rep_idx],
            }

        llm_device_used = llm_engine.device_used if llm_engine else "N/D"
        llm_calls = llm_engine.calls_count if llm_engine else 0
        if llm_engine is not None:
            warnings.extend(llm_engine.warnings)
            llm_engine.release()
            gc.collect()

        t_llm_sec = round(t_llm_accum, 3)
        t_cluster_sec = max(0.0, round((time.perf_counter() - t_cluster_start) - t_llm_accum, 3))
        peak_ram = self._sample_peak_ram()
        elapsed = round(time.perf_counter() - t0, 3)
        cache_stats = self.cache.stats()
        perf_report = {
            "t_norm_sec": t_norm_sec,
            "t_embed_sec": t_embed_sec,
            "t_cluster_sec": t_cluster_sec,
            "t_llm_sec": t_llm_sec,
            "elapsed_sec": elapsed,
            "peak_ram_mb": peak_ram,
            "ram_budget_gb": float(self.config.max_ram_gb),
            "effective_batch_size": getattr(emb_info, "effective_batch_size", self.config.batch_size),
            "nxn_matrix_avoided": True,
            "unique_texts_count": n,
            "total_records_count": len(originals),
            "borderline_pairs_count": len(borderline_pairs),
            "llm_calls": llm_calls,
            "cache_stats": cache_stats,
        }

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
            cache_stats=cache_stats,
            memory_conflicts=memory_conflicts,
            group_diagnostics=group_diagnostics,
            performance_report=perf_report,
        )


def dictionary_signature(dictionary: BretonDictionaryManager) -> str:
    return hashlib.sha256(dictionary.combined_sha256.encode()).hexdigest()[:12]
