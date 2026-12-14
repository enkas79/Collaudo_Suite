from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from statistics import mean

import numpy as np

from .data_loader import ExcelDataLoader
from .excel_utils import cell_to_indices, col_to_index, index_to_col
from .models import AnalysisParams, AnalysisReport, RowRecord
from .similarity import (
    UnionFind,
    calculate_similarity,
    candidate_pairs,
    compatible_for_comparison,
    count_candidate_pairs,
    partial_score,
)
from .text_utils import TextNormalizer, numerically_compatible, short_label


class AnalysisCancelled(Exception):
    pass


LogFn = Callable[[str], None]
ProgressFn = Callable[[int], None]
StatusFn = Callable[[str], None]
StopFn = Callable[[], bool]


def _noop_log(_: str) -> None:
    return None


def _noop_progress(_: int) -> None:
    return None


def _noop_status(_: str) -> None:
    return None


def _never_stop() -> bool:
    return False


class ExcelAnalyzer:
    def __init__(
        self,
        log: LogFn = _noop_log,
        progress: ProgressFn = _noop_progress,
        status: StatusFn = _noop_status,
        stop_requested: StopFn = _never_stop,
    ):
        self.log = log
        self.progress = progress
        self.status = status
        self.stop_requested = stop_requested
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def _check_stop(self) -> None:
        if self.stop_requested():
            raise AnalysisCancelled("Analisi interrotta dall'utente.")

    def _warn(self, message: str) -> None:
        self.warnings.append(message)
        self.log("AVVISO: " + message + "\n")

    def run(self, params: AnalysisParams) -> AnalysisReport:
        self.warnings = []
        self.errors = []
        self.progress(0)
        self.status("Validazione parametri...")

        start_row_idx, start_col_idx = cell_to_indices(params.start_cell)
        target_col_idx = col_to_index(params.target_col)
        date_col_idx = col_to_index(params.date_col) if params.date_col.strip() else -1
        owner_col_idx = col_to_index(params.owner_col) if params.owner_col.strip() else -1

        if start_col_idx >= 0 and start_col_idx != target_col_idx:
            self._warn(
                "La colonna della cella start e diversa dalla colonna analisi: uso solo la riga "
                f"{start_row_idx + 1}. Colonna analisi effettiva: {index_to_col(target_col_idx)}."
            )

        if not params.files:
            raise ValueError("Seleziona almeno un file Excel.")
        if params.algorithm not in {"semantico", "ibrido", "combinato", "fuzzy", "jaccard"}:
            raise ValueError("Motore di analisi non riconosciuto.")
        if not (0 <= params.threshold <= 100):
            raise ValueError("La soglia deve essere compresa tra 0 e 100.")
        if params.min_occurrences < 1:
            raise ValueError("Min occorrenze deve essere almeno 1.")
        if params.owner_min_row < 1:
            raise ValueError("La riga minima responsabile deve essere almeno 1.")

        is_vector_engine = params.algorithm in {"semantico", "ibrido"}
        normalizer = TextNormalizer(
            stemming=params.stemming if not is_vector_engine else False,
            use_nltk=not is_vector_engine,
        )
        if normalizer.warning:
            self._warn(normalizer.warning)

        metadata = self._build_metadata(params, target_col_idx, date_col_idx, start_row_idx, owner_col_idx)
        self.log("Parametri analisi:\n")
        for key, value in metadata.items():
            self.log(f"  - {key}: {value}\n")
        self.log("\n")

        loader = ExcelDataLoader(
            params=params,
            normalizer=normalizer,
            target_col_idx=target_col_idx,
            date_col_idx=date_col_idx,
            start_row_idx=start_row_idx,
            log=self.log,
            progress=self.progress,
            status=self.status,
            stop_requested=self.stop_requested,
            owner_col_idx=owner_col_idx,
            owner_min_row=params.owner_min_row,
        )
        records, loader_warnings = loader.collect_records()
        self.warnings.extend(loader_warnings)
        self._check_stop()

        self._unverified_date_records = list(getattr(loader, "unverified_date_records", []))
        self._excluded_records = list(getattr(loader, "excluded_records", []))
        self._exclusion_counts = dict(getattr(loader, "exclusion_counts", {}))
        self._file_audit = list(getattr(loader, "file_audit", []))
        self._file_stats = dict(getattr(loader, "file_stats", {}))
        valid_orders_count = int(self._file_stats.get("valid_orders_count", 0) or 0)
        metadata.update(
            files_imported_count=int(self._file_stats.get("files_imported_count", len(params.files))),
            files_analyzed_count=int(self._file_stats.get("files_analyzed_count", 0)),
            files_discarded_count=int(self._file_stats.get("files_discarded_count", 0)),
            duplicate_files_discarded=int(self._file_stats.get("duplicate_files_discarded", 0)),
            unique_orders_count=int(self._file_stats.get("unique_orders_count", 0)),
            valid_orders_count=valid_orders_count,
            unidentified_orders_count=int(self._file_stats.get("unidentified_orders_count", 0)),
            orders_with_anomalies_count=int(self._file_stats.get("orders_with_anomalies_count", 0)),
            total_anomalies_count=int(self._file_stats.get("total_anomalies_count", len(records))),
            machine_configurations=", ".join(self._file_stats.get("machine_configurations", [])) or "N/D",
            incidence_denominator_type=(
                "Commesse univoche identificate"
                if valid_orders_count > 0
                else "N/D (nessuna commessa identificabile)"
            ),
            incidence_denominator_value=valid_orders_count if valid_orders_count > 0 else "N/D",
            excluded_records_count=len(self._excluded_records),
            unverified_date_count=len(self._unverified_date_records),
            excluded_missing_date_col=self._exclusion_counts.get("missing_date_col", 0),
            excluded_missing_date=self._exclusion_counts.get("missing_date", 0),
            excluded_invalid_date=self._exclusion_counts.get("invalid_date", 0),
            excluded_future_date=self._exclusion_counts.get("future_date", 0),
            excluded_out_of_period=self._exclusion_counts.get("out_of_period", 0),
        )

        self._concepts = {}
        self._concept_names = {}
        self._concept_suggestions = {}
        self._decisions = {}
        self._group_assignments = {}
        self._review_assignments = {}
        self._hybrid_result = None
        self._breton_dictionary = None

        if params.algorithm == "semantico":
            from .memory import AssociationMemory
            from .semantic import (
                MODEL_ID,
                LocalEncoder,
                TechnicalDictionary,
                default_model_dir,
            )
            if len(records) > 20000:
                raise ValueError("Modalita semantica: massimo 20.000 righe per analisi.")
            dictionary = TechnicalDictionary(params.dictionary_path)
            memory_enabled = bool(params.use_memory and not params.keyword.strip())
            metadata.update(embedding_model=MODEL_ID, dictionary=str(dictionary.path),
                            dictionary_sha256=dictionary.sha256, dictionary_active_rules=len(dictionary.aliases),
                            dictionary_total_rows=dictionary.total_rows, dictionary_inactive_rows=dictionary.inactive_rows,
                            model_directory=params.model_dir or default_model_dir(),
                            semantic_weights="80% cosine / 20% fuzzy", semantic_threads=2,
                            memory_enabled=memory_enabled, memory_scope="descrizioni originali; coppie e concetti validati, case/whitespace",
                            pair_count_basis="descrizioni originali distinte (case/whitespace)")
            self.log(f"Dizionario: {dictionary.path} | {len(dictionary.aliases)} regole attive, {dictionary.inactive_rows} inattive.\n")
            if memory_enabled:
                memory = AssociationMemory(params.memory_path or None)
                from .memory import key
                self._decisions = memory.load()
                saved_concepts = memory.concepts()
                self._concept_names = {i: c['name'] for i,c in saved_concepts.items()}
                self._concepts = {key(t): i for i,c in saved_concepts.items() for t in c['members']}
                metadata.update(concepts_count=len(saved_concepts), concept_members_count=len(self._concepts),
                    concepts_sha256=hashlib.sha256(json.dumps(saved_concepts, ensure_ascii=False, sort_keys=True).encode()).hexdigest())
                snapshot = json.dumps(sorted((a,b,d) for (a,b),d in self._decisions.items()), ensure_ascii=False)
                metadata.update(memory_path=str(memory.path),
                                memory_snapshot_sha256=hashlib.sha256(snapshot.encode('utf-8')).hexdigest(),
                                memory_confirmed=sum(v == 1 for v in self._decisions.values()),
                                memory_rejected=sum(v == -1 for v in self._decisions.values()))
                self.log(f"Memoria: {metadata['memory_confirmed']} confermate, {metadata['memory_rejected']} rifiutate.\n")
            if records:
                self.status("Caricamento modello semantico CPU...")
                encoder = LocalEncoder(params.model_dir)
                metadata.update(tokenizer_sha256=encoder.tokenizer_sha256,
                                model_sha256=getattr(encoder, 'model_sha256', 'test/non disponibile'))
                self._semantic_texts = [dictionary.normalize(r.original_text) for r in records]
                metadata["dictionary_rows_changed"] = sum(
                    t != dictionary.clean(r.original_text) for r, t in zip(records, self._semantic_texts, strict=True)
                )
                self.log(f"Dizionario: {metadata['dictionary_rows_changed']} righe modificate dalla normalizzazione tecnica.\n")
                self.status("Calcolo embedding...")
                self._semantic_keyword = dictionary.normalize(params.keyword)
                self._semantic_vectors = encoder.encode(self._semantic_texts + ([self._semantic_keyword] if params.keyword.strip() else []),
                                                         self._check_stop, lambda n: self.progress(35 + min(25, int(n / max(len(records), 1) * 25))))
                if self._concepts and not params.keyword.strip():
                    self._suggest_concepts(encoder, dictionary, records, params.threshold)
                del encoder

        elif params.algorithm == "ibrido":
            from .ai_engine.cache_manager import AICacheManager
            from .ai_engine.config import load_ai_config
            from .ai_engine.dictionary_manager import BretonDictionaryManager
            from .ai_engine.embedding_engine import UnifiedEmbeddingEngine
            from .ai_engine.hybrid_engine import HybridAIEngine
            from .memory import AssociationMemory

            if len(records) > 20000:
                raise ValueError("Modalita AI ibrida: massimo 20.000 righe per analisi.")

            ai_cfg = load_ai_config()
            ai_cfg.active_mode = (params.ai_mode or ai_cfg.active_mode).upper()
            ai_cfg.embedding_model = params.embedding_model or ai_cfg.embedding_model
            ai_cfg.llm_model = params.llm_model or ai_cfg.llm_model
            ai_cfg.llm_enabled = bool(params.llm_enabled)
            ai_cfg.device = (params.ai_device or ai_cfg.device).upper()
            ai_cfg.threads = max(1, int(params.ai_threads or ai_cfg.threads))
            ai_cfg.similarity_threshold = params.threshold
            ai_cfg.classification_threshold = int(params.ai_class_threshold)
            ai_cfg.enable_cache = bool(params.ai_use_cache)

            breton_dict = BretonDictionaryManager(params.dictionary_path)
            self._breton_dictionary = breton_dict
            memory_enabled = bool(params.use_memory and not params.keyword.strip())
            metadata.update(
                ai_mode=ai_cfg.active_mode,
                embedding_model=ai_cfg.get_embedding_spec().display_name,
                embedding_license=ai_cfg.get_embedding_spec().license,
                llm_model=ai_cfg.get_llm_spec().display_name if ai_cfg.llm_enabled else "Disattivato",
                llm_license=ai_cfg.get_llm_spec().license if ai_cfg.llm_enabled else "N/A",
                ai_device_requested=ai_cfg.device,
                ai_threads=ai_cfg.threads,
                dictionary=str(breton_dict.csv_dict.path),
                dictionary_breton=str(breton_dict.breton_path),
                dictionary_sha256=breton_dict.combined_sha256,
                dictionary_active_rules=len(breton_dict.csv_dict.aliases) + len(breton_dict.term_rules),
                dictionary_total_rows=breton_dict.csv_dict.total_rows,
                dictionary_inactive_rows=breton_dict.csv_dict.inactive_rows,
                memory_enabled=memory_enabled,
            )
            self.log(
                f"Dizionario integrato: CSV ({len(breton_dict.csv_dict.aliases)} regole) + "
                f"Breton ({len(breton_dict.term_rules)} regole termini, {len(breton_dict.concept_rules)} proposte).\n"
            )
            if memory_enabled:
                memory = AssociationMemory(params.memory_path or None)
                from .memory import key
                self._decisions = memory.load()
                saved_concepts = memory.concepts()
                self._concept_names = {i: c["name"] for i, c in saved_concepts.items()}
                self._concepts = {key(t): i for i, c in saved_concepts.items() for t in c["members"]}
                metadata.update(
                    concepts_count=len(saved_concepts),
                    concept_members_count=len(self._concepts),
                    memory_path=str(memory.path),
                    memory_confirmed=sum(v == 1 for v in self._decisions.values()),
                    memory_rejected=sum(v == -1 for v in self._decisions.values()),
                )

            cache = AICacheManager(enabled=ai_cfg.enable_cache, max_mb=ai_cfg.cache_max_mb)
            if records and params.keyword.strip():
                self.status(f"Calcolo embedding ({ai_cfg.embedding_model})...")
                emb_engine = UnifiedEmbeddingEngine(
                    ai_cfg,
                    custom_model_dir=params.model_dir,
                    cache=cache,
                    dictionary_sha256=breton_dict.combined_sha256,
                )
                if not emb_engine.model_ready()[0] and ai_cfg.auto_download_models:
                    from .ai_engine.model_installer import ensure_embedding_installed

                    emb_install = ensure_embedding_installed(
                        ai_cfg,
                        ai_cfg.embedding_model,
                        custom_dir=params.model_dir,
                        log=self.log,
                        status=self.status,
                        progress=lambda p: self.progress(20 + min(10, int(p * 0.1))),
                        check_stop=self._check_stop,
                    )
                    emb_engine.model_dir = emb_install.target_dir
                self._semantic_texts = [breton_dict.normalize_text(r.original_text) for r in records]
                self._semantic_keyword = breton_dict.normalize_text(params.keyword)
                doc_vecs, emb_info = emb_engine.encode(
                    self._semantic_texts,
                    is_query=False,
                    check_stop=self._check_stop,
                    update_progress=lambda n: self.progress(30 + min(25, int(n / max(len(records), 1) * 25))),
                )
                kw_vec, _ = emb_engine.encode([self._semantic_keyword], is_query=True, check_stop=self._check_stop)
                self._semantic_vectors = np.vstack([doc_vecs, kw_vec]) if len(doc_vecs) else kw_vec
                self.warnings.extend(emb_info.warnings or [])
                metadata.update(
                    ai_device_used=emb_info.device_used,
                    embedding_dimensions=emb_info.dimensions,
                    ai_ram_budget_gb=ai_cfg.max_ram_gb,
                    ai_effective_batch_size=getattr(emb_info, "effective_batch_size", ai_cfg.batch_size),
                )
            elif records:
                hybrid_engine = HybridAIEngine(
                    ai_cfg,
                    breton_dict,
                    custom_embedding_dir=params.model_dir,
                    custom_llm_dir=params.llm_model_dir,
                    cache=cache,
                    log=self.log,
                    progress=self.progress,
                    status=self.status,
                    check_stop=self._check_stop,
                )
                hres = hybrid_engine.run_hybrid_clustering(
                    [r.original_text for r in records],
                    threshold=params.threshold,
                    min_occurrences=params.min_occurrences,
                    decisions=self._decisions,
                    concepts=self._concepts,
                )
                self._hybrid_result = hres
                self._semantic_texts = hres.normalized_texts
                self._semantic_vectors = hres.vectors
                self.warnings.extend(hres.warnings)
                perf = hres.performance_report or {}
                metadata.update(
                    ai_device_used=hres.embedding_info.device_used,
                    embedding_dimensions=hres.embedding_info.dimensions,
                    llm_active=hres.llm_active,
                    llm_device_used=hres.llm_device_used,
                    llm_calls=hres.llm_calls,
                    ai_peak_ram_mb=hres.peak_ram_mb,
                    ai_ram_budget_gb=perf.get("ram_budget_gb", ai_cfg.max_ram_gb),
                    ai_effective_batch_size=perf.get(
                        "effective_batch_size",
                        getattr(hres.embedding_info, "effective_batch_size", ai_cfg.batch_size),
                    ),
                    ai_elapsed_sec=hres.elapsed_sec,
                    ai_timing_norm_sec=perf.get("t_norm_sec", 0.0),
                    ai_timing_embed_sec=perf.get("t_embed_sec", 0.0),
                    ai_timing_cluster_sec=perf.get("t_cluster_sec", 0.0),
                    ai_timing_llm_sec=perf.get("t_llm_sec", 0.0),
                    ai_cache_hits=hres.cache_stats.get("embedding_hits", 0) + hres.cache_stats.get("llm_hits", 0),
                    ai_cache_misses=hres.cache_stats.get("embedding_misses", 0) + hres.cache_stats.get("llm_misses", 0),
                    ai_cache_size_mb=hres.cache_stats.get("db_size_mb", 0.0),
                    ai_executive_summary=hres.executive_summary,
                )
                metadata["dictionary_rows_changed"] = sum(
                    t != breton_dict.csv_dict.clean(r.original_text)
                    for r, t in zip(records, self._semantic_texts, strict=True)
                )

        if params.keyword.strip():
            report = self._run_keyword(params, records, metadata)
        else:
            report = self._run_clustering(params, records, metadata)
        from .memory import key
        report.review_rows = [
            {"group": self._group_assignments.get(i), "text": r.original_text,
             "file": r.file_name, "sheet": r.sheet, "cell": r.cell,
             "concept": self._concept_names.get(self._concepts.get(key(r.original_text)), ''),
             "suggestion": self._concept_suggestions.get(key(r.original_text), '')}
            for i, r in enumerate(records)
        ]
        if params.algorithm in {"semantico", "ibrido"} and not params.keyword.strip() and params.use_memory:
            self._record_memory_outcomes(report, records)
        if self._concepts:
            # Detect any named concept split by technical guards or legacy decisions.
            groups_by_concept = {}
            for i,r in enumerate(records):
                cid = self._concepts.get(key(r.original_text))
                if cid is not None:
                    groups_by_concept.setdefault(cid,set()).add(self._group_assignments.get(i))
            split_ids = [cid for cid, groups in groups_by_concept.items() if len(groups) > 1]
            report.metadata['concepts_split'] = len(split_ids)
            for cid in split_ids:
                report.warnings.append(f"Concetto '{self._concept_names[cid]}' non interamente raggruppato: verificare vincoli tecnici, memoria e minimo occorrenze.")
            report.metadata['concept_suggestions_count'] = len(self._concept_suggestions)
            report.concept_rows = [{"CONCETTO VALIDATO": row['concept'], "CONCETTO SUGGERITO": row['suggestion'], "DESCRIZIONE": row['text'], "FILE": row['file'], "FOGLIO": row['sheet'], "CELLA": row['cell'], "GRUPPO": row['group'] or 'N/D'} for row in report.review_rows if row['concept'] or row['suggestion']]
        self._classify_results(params, report, records)
        return report

    def _suggest_concepts(self, encoder, dictionary, records, threshold):
        """Compare unknown phrases against saved exemplars; never auto-approve."""
        from .memory import key, pair
        from .semantic import compatible, score
        exemplars = sorted(self._concepts)
        normalized = [dictionary.normalize(t) for t in exemplars]
        vec = encoder.encode(normalized, self._check_stop, lambda n: None)
        by_concept = {}
        for j,t in enumerate(exemplars):
            by_concept.setdefault(self._concepts[t], []).append(j)
        seen = set()
        for i,r in enumerate(records):
            self._check_stop()
            k = key(r.original_text)
            if k in self._concepts or k in seen: continue
            seen.add(k)
            cosine = vec @ self._semantic_vectors[i]
            best = None
            for cid, js in by_concept.items():
                # Any explicit rejection or technical conflict rules out this concept.
                if any(self._decisions.get(pair(k, exemplars[j])) == -1 or
                       not compatible(k, exemplars[j]) or
                       not compatible(self._semantic_texts[i], normalized[j]) for j in js): continue
                value = max(score(self._semantic_texts[i], normalized[j], cosine[j]) for j in js)
                if value >= threshold and (best is None or value > best[0]): best = (value,cid)
            if best: self._concept_suggestions[k] = f'{self._concept_names[best[1]]} ({best[0]:.1f}/100)'

    def _classify_results(self, params, report, records):
        from .classification import ClassificationRules

        rules = ClassificationRules(params.classification_path)
        report.metadata.update(
            classification_rules=str(rules.path),
            classification_sha256=rules.sha256,
        )
        hybrid_clf = None
        extractions = {}
        if params.algorithm == "ibrido" and self._breton_dictionary is not None:
            from .ai_engine.technical_classifier import HybridTechnicalClassifier

            hybrid_clf = HybridTechnicalClassifier(
                rules,
                self._breton_dictionary,
                classification_threshold=params.ai_class_threshold,
            )
            if self._hybrid_result is not None:
                extractions = self._hybrid_result.anomaly_extractions

        hits = {(r["PERCORSO_FILE"], r["FOGLIO"], r["CELLA"]) for r in report.detail} if params.keyword.strip() else None
        classifications = {}
        groups = {}
        review_groups_cats: dict[str, list[dict[str, object]]] = {}
        # Usa il percorso completo per distinguere file omonimi in cartelle diverse.
        for i, r in enumerate(records):
            self._check_stop()
            source = (r.file_path, r.sheet, r.cell)
            if hits is not None and source not in hits:
                continue
            norm = self._semantic_texts[i] if params.algorithm in {"semantico", "ibrido"} else r.original_text
            if hybrid_clf is not None:
                info = hybrid_clf.classify_record(r.original_text, norm, llm_info=extractions.get(i))
            else:
                info = rules.classify(r.original_text, norm)
            classifications[source] = info
            group = self._group_assignments.get(i)
            if group is not None:
                groups.setdefault(group, []).append(info)
            rev_group = self._review_assignments.get(i)
            if rev_group is not None:
                review_groups_cats.setdefault(rev_group, []).append(info)

        for row in report.detail:
            row.update(classifications.get((row["PERCORSO_FILE"], row["FOGLIO"], row["CELLA"]), {}))
        for row in report.summary:
            if hits is not None:
                row.update(classifications.get((row["PERCORSO_FILE"], row["FOGLIO"], row["CELLA"]), {}))
            elif hybrid_clf is not None:
                row.update(hybrid_clf.aggregate_group(groups.get(row["ID_GRUPPO"], [])))
            else:
                row.update(rules.aggregate(groups.get(row["ID_GRUPPO"], [])))

        for row in report.review_group_members:
            row.update(classifications.get((row["PERCORSO_FILE"], row["FOGLIO"], row["CELLA"]), {}))
        for row in report.review_groups:
            rev_id = row["ID_GRUPPO_REVISIONE"]
            if hybrid_clf is not None:
                row.update(hybrid_clf.aggregate_group(review_groups_cats.get(rev_id, [])))
            else:
                row.update(rules.aggregate(review_groups_cats.get(rev_id, [])))

        isolated: list[dict[str, object]] = []
        critical: list[dict[str, object]] = []
        unclassified: list[dict[str, object]] = []
        total_records = len(records)

        if hits is None:
            for i, r in enumerate(records):
                source = (r.file_path, r.sheet, r.cell)
                info = classifications.get(source, {"CATEGORIA PROPOSTA": "Non classificata"})
                cat = str(info.get("CATEGORIA PROPOSTA", "Non classificata") or "Non classificata")
                norm = self._semantic_texts[i] if params.algorithm in {"semantico", "ibrido"} else r.normalized_text
                if i in self._group_assignments:
                    origin = f"Raggruppata (Gruppo {self._group_assignments[i]})"
                elif i in self._review_assignments:
                    origin = f"Da riesaminare ({self._review_assignments[i]})"
                else:
                    origin = "Isolata"
                    iso_reason = (
                        f"Totale record utili ({total_records}) < minimo occorrenze ({params.min_occurrences})"
                        if total_records < params.min_occurrences
                        else f"Occorrenze nel cluster < {params.min_occurrences} o assenza di corrispondenze sopra soglia"
                    )
                    isolated.append(
                        {
                            "FILE": r.file_name,
                            "PERCORSO_FILE": r.file_path,
                            "FOGLIO": r.sheet,
                            "RIGA": r.excel_row,
                            "CELLA": r.cell,
                            "TESTO_ORIGINALE": r.original_text,
                            "TESTO_NORMALIZZATO": norm,
                            "DATA": r.date_iso or "N/D",
                            "STATO_DATA": r.date_status,
                            "RESPONSABILE": r.owner or "N/D",
                            "CATEGORIA PROPOSTA": cat,
                            "CODICI_TECNICI": ", ".join(sorted(r.technical_codes)),
                            "MOTIVO_ISOLAMENTO": iso_reason,
                        }
                    )

                base_trace = {
                    "ORIGINE_SEZIONE": origin,
                    "FILE": r.file_name,
                    "PERCORSO_FILE": r.file_path,
                    "FOGLIO": r.sheet,
                    "RIGA": r.excel_row,
                    "CELLA": r.cell,
                    "TESTO_ORIGINALE": r.original_text,
                    "DATA": r.date_iso or "N/D",
                    "RESPONSABILE": r.owner or "N/D",
                    "CATEGORIA PROPOSTA": cat,
                    "CODICI_TECNICI": ", ".join(sorted(r.technical_codes)),
                }
                if "sicurezza" in cat.casefold():
                    critical.append(dict(base_trace))
                if cat == "Non classificata":
                    unclassified.append(dict(base_trace))
        else:
            for row in report.detail:
                cat = str(row.get("CATEGORIA PROPOSTA", "Non classificata") or "Non classificata")
                base_trace = {
                    "ORIGINE_SEZIONE": "Ricerca keyword",
                    "FILE": row.get("FILE", ""),
                    "PERCORSO_FILE": row.get("PERCORSO_FILE", ""),
                    "FOGLIO": row.get("FOGLIO", ""),
                    "RIGA": row.get("RIGA", ""),
                    "CELLA": row.get("CELLA", ""),
                    "TESTO_ORIGINALE": row.get("TESTO TROVATO", ""),
                    "DATA": row.get("DATA", "N/D"),
                    "RESPONSABILE": row.get("RESPONSABILE", "N/D"),
                    "CATEGORIA PROPOSTA": cat,
                    "CODICI_TECNICI": row.get("CODICI_TECNICI", ""),
                }
                if "sicurezza" in cat.casefold():
                    critical.append(dict(base_trace))
                if cat == "Non classificata":
                    unclassified.append(dict(base_trace))

        report.isolated_records = isolated
        report.critical_records = critical
        report.unclassified_records = unclassified
        report.metadata.update(
            rows_isolated=len(isolated),
            rows_in_review_groups=len(report.review_group_members),
            rows_not_grouped=len(isolated) + len(report.review_group_members),
            review_groups_count=len(report.review_groups),
            critical_records_count=len(critical),
            unclassified_records_count=len(unclassified),
            unverified_date_count=len(report.unverified_date_records),
            excluded_records_count=len(report.excluded_records),
            memory_conflicts_count=len(report.memory_conflicts),
            accounted_eligible_rows=(
                len(report.detail) + len(report.review_group_members) + len(isolated)
                if hits is None
                else len(report.detail)
            ),
        )

    def _record_memory_outcomes(self, report, records):
        from .memory import key
        from .semantic import compatible
        indexes = {key(r.original_text): i for i, r in enumerate(records)}
        seen_conflicts = {
            (str(c.get("tipo", "")), str(c.get("testo_a", "")), str(c.get("testo_b", "")))
            for c in report.memory_conflicts
        }
        for (a, b), decision in sorted(self._decisions.items()):
            if a not in indexes or b not in indexes:
                continue
            i, j = indexes[a], indexes[b]
            group_a, group_b = self._group_assignments.get(i), self._group_assignments.get(j)
            together = group_a is not None and group_a == group_b
            if decision == -1:
                outcome = "Separati" if not together else "CONFLITTO"
            elif together:
                outcome = "Stesso gruppo"
            elif not compatible(a,b) or not compatible(self._semantic_texts[i], self._semantic_texts[j]):
                outcome = "Non uniti: incompatibilita tecnica"
            else:
                outcome = "Non uniti: coerenza gruppo o minimo occorrenze"
            report.memory_rows.append({"DESCRIZIONE A": a, "DESCRIZIONE B": b,
                                       "DECISIONE": "Confermata" if decision == 1 else "Rifiutata",
                                       "GRUPPO A": group_a or "N/D", "GRUPPO B": group_b or "N/D",
                                       "ESITO": outcome})
            if outcome in {"CONFLITTO", "Non uniti: incompatibilita tecnica"}:
                ck = ("decisione_vs_esito", a, b)
                if ck not in seen_conflicts:
                    seen_conflicts.add(ck)
                    report.memory_conflicts.append({
                        "tipo": "conflitto_memoria",
                        "testo_a": a,
                        "testo_b": b,
                        "decisione_memoria": "Confermata" if decision == 1 else "Rifiutata",
                        "dettaglio": outcome,
                    })
        unresolved = sum(r["DECISIONE"] == "Confermata" and r["ESITO"] != "Stesso gruppo" for r in report.memory_rows)
        report.metadata.update(memory_pairs_found=len(report.memory_rows), memory_confirmed_not_grouped=unresolved,
                               memory_confirmed_grouped=sum(r["ESITO"] == "Stesso gruppo" for r in report.memory_rows),
                               memory_rejections_respected=sum(r["ESITO"] == "Separati" for r in report.memory_rows),
                               memory_conflicts_count=len(report.memory_conflicts))
        if unresolved:
            message = f"{unresolved} associazioni confermate non compaiono nello stesso gruppo: controllare il foglio Memoria (vincoli tecnici, coerenza del gruppo o minimo occorrenze)."
            report.warnings.append(message)
            self.log("AVVISO: " + message + "\n")

    @staticmethod
    def _build_metadata(
        params: AnalysisParams,
        target_col_idx: int,
        date_col_idx: int,
        start_row_idx: int,
        owner_col_idx: int = -1,
    ) -> dict[str, object]:
        from .data_loader import _period_bounds

        period_start, period_end = _period_bounds(params.period_months)
        return {
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "files_count": len(params.files),
            "sheet_mode": "tutti i fogli" if params.analyze_all_sheets else params.sheet_name,
            "start_row": start_row_idx + 1,
            "target_col": index_to_col(target_col_idx),
            "date_col": index_to_col(date_col_idx) if date_col_idx >= 0 else "N/D",
            "owner_col": index_to_col(owner_col_idx) if owner_col_idx >= 0 else "N/D",
            "owner_min_row": params.owner_min_row,
            "keyword": params.keyword.strip(),
            "keyword_threshold": params.keyword_threshold,
            "period_months": params.period_months,
            "period_start": period_start.isoformat() if period_start else "nessun limite",
            "period_end": period_end.isoformat() if period_end else "nessun limite",
            "threshold": params.threshold,
            "min_occurrences": params.min_occurrences,
            "algorithm": params.algorithm,
            "stemming_requested": params.stemming,
            "exhaustive_limit": params.exhaustive_limit,
            "max_bucket_size": params.max_bucket_size,
        }

    def _run_keyword(self, params: AnalysisParams, records: list[RowRecord], metadata: dict[str, object]) -> AnalysisReport:
        keyword = params.keyword.strip().upper()
        self.status("Ricerca parola chiave...")
        self.log(f"Ricerca keyword: {keyword}\n")
        hits: list[dict[str, object]] = []
        total = max(len(records), 1)

        max_logged_hits = 200
        for idx, record in enumerate(records):
            self._check_stop()
            if params.algorithm in {"semantico", "ibrido"}:
                from .semantic import compatible
                from .semantic import score as semantic_score
                conflict = (
                    self._breton_dictionary.check_technical_conflict(record.original_text, params.keyword)
                    if self._breton_dictionary is not None
                    else None
                )
                score = (
                    semantic_score(
                        self._semantic_texts[idx],
                        self._semantic_keyword,
                        self._semantic_vectors[idx] @ self._semantic_vectors[-1],
                    )
                    if (compatible(record.original_text, params.keyword) and conflict is None)
                    else -1.0
                )
            else:
                score = partial_score(record.original_text.upper(), keyword)
            if score >= params.keyword_threshold:
                row = {
                    "FILE": record.file_name,
                    "PERCORSO_FILE": record.file_path,
                    "COMMESSA": record.order_id or "Non identificabile",
                    "CONFIGURAZIONE_MACCHINA": record.machine_config or "N/D",
                    "FOGLIO": record.sheet,
                    "RIGA": record.excel_row,
                    "CELLA": record.cell,
                    "TESTO TROVATO": record.original_text,
                    "DATA": record.date_iso or "N/D",
                    "RESPONSABILE": record.owner or "N/D",
                    "SCORE_KEYWORD": round(score, 1),
                    "CODICI_TECNICI": ", ".join(sorted(record.technical_codes)),
                }
                hits.append(row)
                if len(hits) <= max_logged_hits:
                    self.log(f"{record.file_name} | {record.sheet} | {record.cell}: {record.original_text}\n")

            if idx % 50 == 0 or idx == total - 1:
                self.progress(
                    (60 + int((idx + 1) / total * 35))
                    if params.algorithm in {"semantico", "ibrido"}
                    else (35 + int((idx + 1) / total * 60))
                )

        if len(hits) > max_logged_hits:
            self.log(f"... altre {len(hits) - max_logged_hits} corrispondenze omesse dal log testuale (presenti nel report).\n")
        self.progress(100)
        self.status("Completato.")
        if not hits:
            self.log("Nessun risultato trovato con la keyword indicata.\n")
        return AnalysisReport(
            mode="with_keywords",
            summary=hits,
            detail=[dict(r) for r in hits],
            metadata={**metadata, "records_read": len(records), "hits": len(hits)},
            warnings=self.warnings.copy(),
            errors=self.errors.copy(),
            unverified_date_records=list(self._unverified_date_records),
            excluded_records=list(self._excluded_records),
            file_audit=list(self._file_audit),
            order_summary=self._build_order_summary(records),
        )

    def _run_clustering(self, params: AnalysisParams, records: list[RowRecord], metadata: dict[str, object]) -> AnalysisReport:
        total_records = len(records)
        eligible_files = len({r.file_path for r in records})
        valid_orders_count = int(self._file_stats.get("valid_orders_count", 0) or 0)
        self.log(f"Confronto righe utili: {total_records}\n")

        refined_groups: list[tuple[int, list[tuple[int, float]]]] = []
        compared = 0
        accepted = 0

        if total_records < params.min_occurrences:
            self.log(
                f"Righe utili ({total_records}) inferiori a Min Occorrenze ({params.min_occurrences}): "
                "i record vengono conservati nelle anomalie isolate.\n"
            )
        elif params.algorithm == "semantico":
            from .semantic import cluster
            self.status("Raggruppamento semantico...")
            refined_groups, compared, accepted = cluster(self._semantic_texts, self._semantic_vectors,
                params.threshold, params.min_occurrences, self._check_stop,
                lambda n: self.progress(60 + int(n / total_records * 35)),
                decisions=self._decisions, originals=[r.original_text for r in records], concepts=self._concepts)
        elif params.algorithm == "ibrido":
            assert self._hybrid_result is not None
            refined_groups = self._hybrid_result.refined_groups
            compared = len(self._hybrid_result.pair_evaluations)
            accepted = sum(1 for v in self._hybrid_result.pair_evaluations.values() if v.get("accorpare"))
            if self._hybrid_result.executive_summary:
                self.log("\n=== SINTESI TECNICA AI ===\n" + self._hybrid_result.executive_summary + "\n\n")
        else:
            pair_total = count_candidate_pairs(records, params.exhaustive_limit, params.max_bucket_size)
            if pair_total is None:
                self.log("Dataset grande: uso confronto per bucket, non confronto completo n^2.\n")
            else:
                self.log(f"Coppie candidate stimate: {pair_total}\n")

            uf = UnionFind(total_records)

            self.status("Confronto similarita...")
            for i, j in candidate_pairs(records, params.exhaustive_limit, params.max_bucket_size):
                self._check_stop()
                r1 = records[i]
                r2 = records[j]
                if not compatible_for_comparison(r1.tokens, r2.tokens, r1.normalized_text, r2.normalized_text):
                    continue
                if not numerically_compatible(r1.original_text, r2.original_text):
                    continue

                score = calculate_similarity(
                    r1.normalized_text,
                    r2.normalized_text,
                    r1.tokens,
                    r2.tokens,
                    params.algorithm,
                )
                compared += 1
                if score >= params.threshold:
                    uf.union(i, j)
                    accepted += 1

                if compared % 500 == 0:
                    if pair_total:
                        self.progress(35 + min(55, int(compared / pair_total * 55)))
                    else:
                        # Unknown total: move slowly but keep GUI alive.
                        self.progress(min(90, 35 + compared // 5000))
                    self.status(f"Confrontate {compared} coppie, accettate {accepted}")

            self.status("Costruzione gruppi...")
            raw_groups = [idxs for idxs in uf.groups().values() if len(idxs) >= params.min_occurrences]
            for indexes in raw_groups:
                self._check_stop()
                representative_index = self._choose_medoid(indexes, records, params.algorithm)
                coherent_members = self._filter_coherent_members(
                    indexes, records, representative_index, params.algorithm, params.threshold
                )
                if len(coherent_members) >= params.min_occurrences:
                    refined_groups.append((representative_index, coherent_members))
            refined_groups.sort(key=lambda item: len(item[1]), reverse=True)

        summary: list[dict[str, object]] = []
        detail: list[dict[str, object]] = []
        review_groups: list[dict[str, object]] = []
        review_group_members: list[dict[str, object]] = []
        cluster_vals = self._hybrid_result.cluster_validations if self._hybrid_result else {}
        group_diags = self._hybrid_result.group_diagnostics if self._hybrid_result else {}
        memory_conflicts = [dict(c) for c in (self._hybrid_result.memory_conflicts if self._hybrid_result else [])]

        valid_group_number = 0
        review_group_counter = 0

        for raw_idx, (representative_index, coherent_members) in enumerate(refined_groups, start=1):
            self._check_stop()
            group_records = [records[idx] for idx, _ in coherent_members]
            representative = records[representative_index]
            latest_date = self._latest_date(group_records)
            file_count = len({r.file_path for r in group_records})
            sheet_count = len({r.sheet for r in group_records})
            technical_codes = ", ".join(sorted({code for r in group_records for code in r.technical_codes}))
            owners_summary = self._aggregate_owners(group_records)
            order_counts = Counter(r.order_id for r in group_records if r.order_identified and r.order_id)
            orders_involved = len(order_counts)
            recidive_orders = sum(cnt - 1 for cnt in order_counts.values() if cnt > 1)
            if valid_orders_count > 0:
                commesse_val: object = orders_involved
                recidive_val: object = recidive_orders
                incidenza_commesse: object = round(100 * orders_involved / valid_orders_count, 1)
                denominatore_inc = f"{orders_involved}/{valid_orders_count} commesse"
            else:
                commesse_val = "N/D"
                recidive_val = "N/D"
                incidenza_commesse = "N/D"
                denominatore_inc = "N/D (commesse non identificabili)"

            from .memory import key
            known_ids = {self._concepts[key(r.original_text)] for r in group_records if key(r.original_text) in self._concepts}
            concept_id = next(iter(known_ids)) if len(known_ids) == 1 else None
            concept_name = self._concept_names.get(concept_id, '')
            val_ai = cluster_vals.get(raw_idx, {})
            diag = group_diags.get(raw_idx, {})
            ai_synthetic = str(val_ai.get("descrizione_sintetica", "") or "").strip() if val_ai.get("valid_json") else ""

            if diag:
                is_coherent = bool(diag.get("coherent", True))
                val_status = str(diag.get("validation_status") or "ACCEPTED")
            elif val_ai:
                val_dec = val_ai.get("decision")
                if val_dec is None and val_ai.get("valid_json") is True:
                    val_dec = "ACCEPTED" if val_ai.get("coerente") is True else "REVIEW_REQUIRED"
                is_coherent = (val_ai.get("coerente") is True) and (val_dec == "ACCEPTED")
                val_status = str(val_dec or "REVIEW_REQUIRED")
            else:
                is_coherent = True
                val_status = "ACCEPTED"

            if not is_coherent:
                review_group_counter += 1
                rev_id = f"REV-{review_group_counter}"
                motivation = str(
                    diag.get("motivation")
                    or val_ai.get("note_validazione")
                    or val_ai.get("error_reason")
                    or "Gruppo dichiarato incoerente o da verificare."
                ).strip()
                incompat = "; ".join(diag.get("incompatible_pairs", [])) or "N/D"
                split_summary = str(diag.get("split_summary") or "").strip()
                split_groups = diag.get("split_proposal_groups") or []
                proposed_concept = concept_name or ai_synthetic or representative.original_text

                for idx, sc in coherent_members:
                    self._review_assignments[idx] = rev_id
                    record = records[idx]
                    review_group_members.append(
                        {
                            "ID_GRUPPO_REVISIONE": rev_id,
                            "FILE": record.file_name,
                            "PERCORSO_FILE": record.file_path,
                            "COMMESSA": record.order_id or "Non identificabile",
                            "CONFIGURAZIONE_MACCHINA": record.machine_config or "N/D",
                            "FOGLIO": record.sheet,
                            "RIGA": record.excel_row,
                            "CELLA": record.cell,
                            "TESTO_ORIGINALE": record.original_text,
                            "TESTO_NORMALIZZATO": self._semantic_texts[idx] if params.algorithm in {"semantico", "ibrido"} else record.normalized_text,
                            "DATA": record.date_iso or "N/D",
                            "RESPONSABILE": record.owner or "N/D",
                            "SCORE_VS_RAPPRESENTANTE": round(sc, 1),
                            "STATO_VALIDAZIONE": val_status,
                            "CODICI_TECNICI": ", ".join(sorted(record.technical_codes)),
                        }
                    )

                review_groups.append(
                    {
                        "ID_GRUPPO_REVISIONE": rev_id,
                        "CONCETTO PROPOSTO": proposed_concept,
                        "RAPPRESENTANTE ORIGINALE": representative.original_text,
                        "NUMERO DI OCCORRENZE": len(coherent_members),
                        "STATO_VALIDAZIONE": val_status,
                        "MOTIVAZIONE": motivation,
                        "ANOMALIE_INCOMPATIBILI": incompat,
                        "PROPOSTA_SUDDIVISIONE": split_summary or "Nessuna suddivisione proposta",
                        "PROPOSTA_SUDDIVISIONE_GRUPPI": split_groups,
                        "FILE COINVOLTI": file_count,
                        "COMMESSE COINVOLTE": commesse_val,
                        "RECIDIVE COMMESSA": recidive_val,
                        "INCIDENZA COMMESSE (%)": incidenza_commesse,
                        "DENOMINATORE INCIDENZA": denominatore_inc,
                        "DATA PIU RECENTE": latest_date or "N/D",
                        "RESPONSABILE": owners_summary,
                        "CODICI_TECNICI": technical_codes,
                    }
                )
                self._warn(
                    f"Gruppo {rev_id} escluso dai validati ({val_status}, {len(coherent_members)} occ.): {motivation}"
                )
                continue

            valid_group_number += 1
            scores_vs_rep: list[float] = []
            for idx, score in coherent_members:
                self._group_assignments[idx] = valid_group_number
                record = records[idx]
                scores_vs_rep.append(score)
                detail.append(
                    {
                        "ID_GRUPPO": valid_group_number,
                        "FILE": record.file_name,
                        "PERCORSO_FILE": record.file_path,
                        "COMMESSA": record.order_id or "Non identificabile",
                        "CONFIGURAZIONE_MACCHINA": record.machine_config or "N/D",
                        "FOGLIO": record.sheet,
                        "RIGA": record.excel_row,
                        "CELLA": record.cell,
                        "TESTO_ORIGINALE": record.original_text,
                        "TESTO_NORMALIZZATO": self._semantic_texts[idx] if params.algorithm in {"semantico", "ibrido"} else record.normalized_text,
                        "DATA": record.date_iso or "N/D",
                        "RESPONSABILE": record.owner or "N/D",
                        "SCORE_VS_RAPPRESENTANTE": round(score, 1),
                        "CODICI_TECNICI": ", ".join(sorted(record.technical_codes)),
                    }
                )
                if params.algorithm in {"semantico", "ibrido"}:
                    from .memory import pair
                    from .semantic import score as semantic_score
                    raw_score = semantic_score(self._semantic_texts[representative_index], self._semantic_texts[idx],
                                               self._semantic_vectors[representative_index] @ self._semantic_vectors[idx])
                    detail[-1]["SCORE_ALGORITMO_VS_RAPPRESENTANTE"] = round(raw_score, 1)
                    detail[-1]["ASSOCIAZIONE_VS_RAPPRESENTANTE"] = "Confermata" if self._decisions.get(pair(representative.original_text, record.original_text)) == 1 or (concept_id is not None and self._concepts.get(key(representative.original_text)) == concept_id == self._concepts.get(key(record.original_text))) else "Automatica"
                    detail[-1]["CONCETTO VALIDATO"] = self._concept_names.get(self._concepts.get(key(record.original_text)), '')
                    detail[-1]["CONCETTO SUGGERITO"] = self._concept_suggestions.get(key(record.original_text), '')

            group_label = concept_name or ai_synthetic or representative.original_text
            row = {
                "ID_GRUPPO": valid_group_number,
                "CONCETTO PRINCIPALE DEL GRUPPO": group_label,
                "CONCETTO BREVE": short_label(group_label),
                "CONCETTO VALIDATO": concept_name,
                "RAPPRESENTANTE ORIGINALE": representative.original_text,
                "NUMERO DI OCCORRENZE": len(coherent_members),
                "DATA PIU RECENTE": latest_date or "N/D",
                "RESPONSABILE": owners_summary,
                "FILE COINVOLTI": file_count,
                "INCIDENZA FILE (%)": round(100 * file_count / eligible_files, 1) if eligible_files else 0,
                "COMMESSE COINVOLTE": commesse_val,
                "RECIDIVE COMMESSA": recidive_val,
                "INCIDENZA COMMESSE (%)": incidenza_commesse,
                "DENOMINATORE INCIDENZA": denominatore_inc,
                "FOGLI COINVOLTI": sheet_count,
                "SCORE MEDIO VS RAPPRESENTANTE": round(mean(scores_vs_rep), 1) if scores_vs_rep else 0,
                "CODICI_TECNICI": technical_codes,
                "STATO_VALIDAZIONE": val_status,
            }
            if val_ai.get("valid_json"):
                row["SINTESI_LLM"] = ai_synthetic
                row["INTERVENTO_LLM"] = str(val_ai.get("intervento_tipico", "") or "").strip()
                row["NOTE_AI"] = str(val_ai.get("note_validazione", "") or "").strip()
            summary.append(row)
            self.log(
                f"GRUPPO {valid_group_number}: {row['CONCETTO PRINCIPALE DEL GRUPPO']}\n"
                f"  Occorrenze: {len(coherent_members)} | Commesse coinvolte: {commesse_val} "
                f"(recidive: {recidive_val}, incidenza: {incidenza_commesse}% su {denominatore_inc}) | "
                f"Data piu recente: {row['DATA PIU RECENTE']} | Responsabile: {owners_summary} | "
                f"Score medio: {row['SCORE MEDIO VS RAPPRESENTANTE']}\n\n"
            )

        if not summary:
            self.log("Nessun gruppo validato trovato con i parametri attuali.\n")

        order_summary = self._build_order_summary(records)
        self.progress(100)
        self.status("Completato.")
        return AnalysisReport(
            mode="no_keywords",
            summary=summary,
            detail=detail,
            metadata={
                **metadata,
                "records_read": total_records,
                "eligible_files": eligible_files,
                "rows_grouped": len(detail),
                "rows_not_grouped": total_records - len(detail),
                "pairs_compared": compared,
                "pairs_accepted": accepted,
                "groups": len(summary),
            },
            warnings=self.warnings.copy(),
            errors=self.errors.copy(),
            review_groups=review_groups,
            review_group_members=review_group_members,
            unverified_date_records=list(self._unverified_date_records),
            excluded_records=list(self._excluded_records),
            memory_conflicts=memory_conflicts,
            file_audit=list(self._file_audit),
            order_summary=order_summary,
        )

    def _build_order_summary(self, records: list[RowRecord]) -> list[dict[str, object]]:
        """Costruisce il riepilogo per commessa univoca distinguendo file, revisioni, configurazioni e recidive."""
        analyzed_entries = [row for row in self._file_audit if str(row.get("STATO", "")).startswith("Analizzato")]
        orders_info: dict[str, dict[str, object]] = {}
        for row in analyzed_entries:
            is_ident = row.get("COMMESSA_IDENTIFICATA") == "Si"
            ord_key = str(row.get("COMMESSA") or "Non identificabile") if is_ident else "Non identificabile"
            entry = orders_info.setdefault(
                ord_key,
                {
                    "identified": is_ident,
                    "files": [],
                    "revisions": set(),
                    "configs": set(),
                },
            )
            entry["files"].append(str(row.get("FILE", "")))
            rev = str(row.get("REVISIONE", "") or "Base")
            entry["revisions"].add(rev)
            cfg = str(row.get("CONFIGURAZIONE_MACCHINA", "") or "")
            if cfg and cfg != "N/D":
                entry["configs"].add(cfg)

        recs_by_order: dict[str, list[int]] = {}
        for idx, rec in enumerate(records):
            ord_key = rec.order_id if (rec.order_identified and rec.order_id) else "Non identificabile"
            recs_by_order.setdefault(ord_key, []).append(idx)

        summary_rows: list[dict[str, object]] = []
        for ord_key in sorted(orders_info, key=lambda k: (k == "Non identificabile", k)):
            info = orders_info[ord_key]
            idxs = recs_by_order.get(ord_key, [])
            grp_counts = Counter(
                self._group_assignments[i] for i in idxs if i in self._group_assignments
            )
            recidive = sum(cnt - 1 for cnt in grp_counts.values() if cnt > 1)
            if not info["identified"]:
                stato = "Commessa non identificabile"
            elif idxs:
                stato = "Con anomalie"
            else:
                stato = "Senza anomalie"
            summary_rows.append(
                {
                    "COMMESSA": ord_key,
                    "IDENTIFICATA": "Si" if info["identified"] else "No",
                    "FILE_ASSOCIATI": len(info["files"]),
                    "ELENCO_FILE": ", ".join(info["files"]),
                    "REVISIONI": ", ".join(sorted(info["revisions"])) or "Base",
                    "CONFIGURAZIONE_MACCHINA": ", ".join(sorted(info["configs"])) or "N/D",
                    "ANOMALIE_TOTALI": len(idxs),
                    "GRUPPI_DISTINTI": len(grp_counts),
                    "RECIDIVE_SU_COMMESSA": recidive,
                    "STATO_COMMESSA": stato,
                }
            )
        return summary_rows

    @staticmethod
    def _filter_coherent_members(
        indexes: list[int],
        records: list[RowRecord],
        representative_index: int,
        algorithm: str,
        threshold: float,
    ) -> list[tuple[int, float]]:
        """Mantiene i membri coerenti con il rappresentante, evitando catene spurie."""
        min_cohesion = max(20.0, threshold * 0.6)
        representative = records[representative_index]
        coherent: list[tuple[int, float]] = []
        for idx in indexes:
            if idx == representative_index:
                coherent.append((idx, 100.0))
                continue
            record = records[idx]
            if not compatible_for_comparison(
                representative.tokens,
                record.tokens,
                representative.normalized_text,
                record.normalized_text,
            ):
                continue
            if not numerically_compatible(representative.original_text, record.original_text):
                continue
            score = calculate_similarity(
                representative.normalized_text,
                record.normalized_text,
                representative.tokens,
                record.tokens,
                algorithm,
            )
            if score >= min_cohesion:
                coherent.append((idx, score))
        return coherent

    @staticmethod
    def _latest_date(records: list[RowRecord]) -> str | None:
        dates = [r.date_iso for r in records if r.date_iso]
        return max(dates) if dates else None

    @staticmethod
    def _aggregate_owners(records: list[RowRecord]) -> str:
        """Aggrega i responsabili del gruppo per frequenza decrescente escludendo valori vuoti."""
        counts = Counter(r.owner.strip() for r in records if r.owner and r.owner.strip())
        if not counts:
            return "N/D"
        if len(counts) == 1:
            return next(iter(counts))
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))
        return ", ".join(f"{name} ({count})" for name, count in ordered)

    @staticmethod
    def _choose_medoid(indexes: list[int], records: list[RowRecord], algorithm: str) -> int:
        if len(indexes) == 1:
            return indexes[0]

        # Full medoid on normal groups, capped for huge groups to keep the UI responsive.
        sample = indexes[:200]
        best_idx = sample[0]
        best_score = -1.0
        for candidate_idx in sample:
            candidate = records[candidate_idx]
            total = 0.0
            for other_idx in sample:
                if candidate_idx == other_idx:
                    continue
                other = records[other_idx]
                total += calculate_similarity(
                    candidate.normalized_text,
                    other.normalized_text,
                    candidate.tokens,
                    other.tokens,
                    algorithm,
                )
            if total > best_score:
                best_score = total
                best_idx = candidate_idx
        return best_idx
