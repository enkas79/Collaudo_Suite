# Test Report — Collaudo Suite

## 1. Baseline iniziale (pre-modifiche Fase 1)

- **Branch**: `feat/phase1-hardening-v242` (da `master` @ `1b28130`, versione `2.4.1`)
- **Data**: 2026-12-09
- **Comando lint**: `.\.venv\Scripts\python.exe -m ruff check collaudo_suite tests tools`
  - **Esito**: `All checks passed!` (0 errori)
- **Comando test**: `.\.venv\Scripts\python.exe -m pytest -v`
  - **Esito**: **100 passed in 56.73s**
  - File eseguiti:
    - `tests/test_ai_engine.py` (12 passed)
    - `tests/test_cleanup_contracts.py` (4 passed)
    - `tests/test_concepts.py` (4 passed)
    - `tests/test_core.py` (31 passed)
    - `tests/test_gui.py` (20 passed)
    - `tests/test_memory.py` (6 passed)
    - `tests/test_owner_pdf.py` (5 passed)
    - `tests/test_semantic.py` (5 passed)
    - `tests/test_updater.py` (8 passed)
    - `tests/test_v20.py` (5 passed)

---

## 2. Copertura prevista per Fase 1 (`v2.4.2`)

Ogni sezione §4–§9 sarà accompagnata da test automatici dedicati prima della chiusura della Fase 1:
- **§4**: test rigorosi su parser/validatori JSON LLM (`"false"`, `NaN`, `Infinity`, confidenza scala `[0, 1]`, campi mancanti/extra, testo estraneo, tipi errati, `REVIEW_REQUIRED` su errore/timeout, `coerente=False` su fallback cluster).
- **§5**: test gruppi incoerenti (`coerente=False` / `REVIEW_REQUIRED` esclusi da `summary`/`detail`, presenti in `review_groups`, motivazione, incompatibilità, proposta suddivisione non distruttiva su memoria, azione UI di separazione manuale).
- **§6**: test precedenza memoria confermata su verdetto LLM contrario, rifiuto manuale rispettato, anti-transitività `A~B / B~C / A!~C` in `ibrido` e `semantico`, rilevazione conflitti.
- **§7**: test conservazione anomalie isolate, contabilizzazione completa sorgenti (`grouped + review + isolated == records_read`), critiche (`Sicurezza`), non classificate, record esclusi, sezione report completo ed essenziali invariati.
- **§8**: test filtro temporale su colonna data assente, data mancante, non interpretabile, formati IT/ISO, seriali Excel, data futura, sezione `"Anomalie senza data verificata"`.
- **§9**: test anti formula-injection XLSX e CSV (`=`, `+`, `-`, `@`, `\t`, `\r`, spazi+formula) sia su `exporters.py` che su `control_exchange.py`, preservazione numeri e formule intenzionali.

---

## 3. Risultati post-implementazione Fase 1 (`v2.4.2`)

- **Branch**: `feat/phase1-hardening-v242` (versione aggiornata a `2.4.2` in `version.txt`, `PROMPT_VERSION = "1.2.0"`).
- **Data verifica finale**: 2026-12-09
- **Comando lint**: `.\.venv\Scripts\python.exe -m ruff check collaudo_suite tests tools`
  - **Esito**: **All checks passed!** (exit code `0`, 0 errori su tutto il repository).
- **Comando test completo**: `.\.venv\Scripts\python.exe -m pytest -v`
  - **Esito**: **107 passed in 81.19s (0:01:21)** (exit code `0`, `0 failed`).
  - Riepilogo per file di test:
    - `tests/test_ai_engine.py`: **12 passed**
    - `tests/test_cleanup_contracts.py`: **4 passed**
    - `tests/test_concepts.py`: **4 passed**
    - `tests/test_core.py`: **31 passed**
    - `tests/test_gui.py`: **20 passed**
    - `tests/test_memory.py`: **6 passed**
    - `tests/test_owner_pdf.py`: **5 passed**
    - `tests/test_phase1_hardening.py`: **7 passed** *(nuova suite dedicata ai requisiti §4–§9 + UI `ReviewRecordsPanel`)*
    - `tests/test_semantic.py`: **5 passed**
    - `tests/test_updater.py`: **8 passed**
    - `tests/test_v20.py`: **5 passed**

### Verifica copertura per requisito (§4–§9)
- **§4 (`test_prompts_reject_malformed_boolean_strings_nan_infinity_missing_extra_and_prose`, `test_llm_engine_timeout_and_runtime_error_produce_review_required_and_no_cache`, `test_ai_engine.py`)**: verificati rifiuto stringhe booleane (`"false"`), JSON vuoto/incompleto, `NaN`/`Infinity`, campi mancanti o extra, testo estraneo fuori JSON, scala interna `[0.0, 1.0]`, esiti `ACCEPTED`/`REJECTED`/`REVIEW_REQUIRED`, abort su timeout tramite `_streamer` e non-caching degli errori.
- **§5 (`test_incoherent_group_excluded_from_validated_and_routed_to_review`, `test_gui_review_records_panel_and_manual_separation`)**: verificati esclusione dei gruppi incoerenti/da revisionare da `summary`/`detail`, instradamento in `review_groups`/`review_group_members`, motivazione, coppie incompatibili, proposta di suddivisione non distruttiva su memoria e separazione esplicita da UI (`AssociationMemory` aggiornata a `-1` solo su conferma).
- **§6 (`test_memory_hierarchy_and_anti_transitivity_in_hybrid_engine`, `test_memory.py`, `test_semantic.py`)**: verificati precedenza della memoria confermata su LLM avverso, blocco su conflitto tecnico esplicito (`Porta cabina aperta` vs `chiusa` in `memory_conflicts`), anti-transitività `A~B / A!~C` e rispetto dei rifiuti manuali.
- **§7 (`test_isolated_critical_unclassified_and_temporal_conservation_and_exports`, `test_v20.py`, `test_owner_pdf.py`)**: verificata conservazione integrale dei record (`grouped + review + isolated == records_read`), estrazione di `isolated_records`, `critical_records` (`Sicurezza`), `unclassified_records`, `excluded_records` ed export completi + essenziali a 4 colonne invariati.
- **§8 (`test_isolated_critical_unclassified_and_temporal_conservation_and_exports`, `test_core.py`)**: verificati colonna data assente, celle vuote, date non interpretabili, formati IT/ISO, seriali Excel, date future, filtro periodo attivo e sezione `Anomalie senza data verificata`.
- **§9 (`test_formula_injection_sanitized_in_xlsx_csv_and_control_exchange`)**: verificata neutralizzazione di `=`, `+`, `-`, `@`, `\t` in `exporters.py` (XLSX e CSV) e `control_exchange.py` (`export_controls_xlsx`), con preservazione dei tipi numerici e di `IntentionalFormula`.

---

## 4. Risultati post-implementazione Fase 2 (`v2.4.3`)

- **Branch**: `feat/phase2-stats-ai-v243` (da `master` @ `b4e590e`, versione aggiornata a `2.4.3` in `version.txt`, `PROMPT_VERSION = "1.3.0"`, `NORMALIZATION_RULES_VERSION = "2.4.3-norm-1"`).
- **Data verifica finale**: 2026-12-14
- **Comando lint**: `.\.venv\Scripts\python.exe -m ruff check collaudo_suite tests tools`
  - **Esito**: **All checks passed!** (exit code `0`, 0 errori su tutto il repository).
- **Comando test completo**: `.\.venv\Scripts\python.exe -m pytest -v`
  - **Esito**: **115 passed in 149.18s (0:02:29)** (exit code `0`, `0 failed`).
  - Riepilogo per file di test:
    - `tests/test_ai_engine.py`: **12 passed**
    - `tests/test_cleanup_contracts.py`: **4 passed**
    - `tests/test_concepts.py`: **4 passed**
    - `tests/test_core.py`: **31 passed**
    - `tests/test_gui.py`: **20 passed**
    - `tests/test_memory.py`: **6 passed**
    - `tests/test_owner_pdf.py`: **5 passed**
    - `tests/test_phase1_hardening.py`: **7 passed**
    - `tests/test_phase2_stats_ai.py`: **8 passed** *(nuova suite dedicata ai requisiti §10–§14 + controlli cache UI)*
    - `tests/test_semantic.py`: **5 passed**
    - `tests/test_updater.py`: **8 passed**
    - `tests/test_v20.py`: **5 passed**

### Verifica copertura per requisito (§10–§14)
- **§10 (`test_order_statistics_duplicates_revisions_zero_anomalies_and_recidive`, `test_unidentifiable_orders_yield_nd_incidence_kpi`)**: verificati scarto duplicati esatti via SHA-256, rilevamento copie/revisioni e configurazioni macchina divergenti, conservazione dei file con 0 anomalie nel denominatore commesse, calcolo `RECIDIVE COMMESSA` e `INCIDENZA COMMESSE (%)`, stato `"N/D"` su commesse non identificabili, ed export dei fogli `Commesse` e `Audit file e commesse`.
- **§11 (`test_semantic_and_dictionary_block_all_section11_incompatibilities`, `test_prompts_and_classifier_distinguish_failure_mode_condition_and_confirmed_cause`)**: verificate tutte le incompatibilità §11 (assi X/Y/Z, sensori alto/basso, pressione alta/bassa, avvio/arresto mandrino, salita/discesa asse Z, acqua/olio, gioco eccessivo/assenza, mancato/intempestivo intervento protezione, porte aperte/chiuse, ON/OFF, licenze mancanti/registrazione), preservazione coppie compatibili legittime, schema 12 chiavi retrocompatibile a 9 chiavi (`modalita_guasto`, `condizione_operativa`, `causa_confermata`) e propagazione in `HybridTechnicalClassifier`.
- **§12 (`test_cache_fingerprints_keys_migration_lru_selective_clear_and_corruption_recovery`, `test_gui_cache_status_and_clear_controls`)**: verificati fingerprint modello/tokenizer, chiavi cache con `normalization_version` e `inference_params`, migrazione schema SQLite senza `last_accessed_at`, eviction LRU con riduzione effettiva su disco (`VACUUM`), pulizia selettiva (`embeddings`, `llm`, `older_than_days`), recovery automatico da DB corrotto senza toccare `associations.sqlite3`, e controlli UI in `AnalyzerWindow`.
- **§13 (`test_hybrid_avoids_nxn_keeps_clustering_parity_and_enforces_ram_budget`)**: verificati assenza di allocazione densa `NxN` (`nxn_matrix_avoided=True`), parità di clustering rispetto a `semantic.cluster()`, riduzione dinamica `effective_batch_size` sotto RAM bassa, fallback controllato del caricamento LLM oltre `max_ram_gb`, e telemetria per fase in `performance_report`.
- **§14 (`test_independent_benchmark_dataset_disjoint_balanced_and_comparative_suite`)**: verificati dataset indipendente (`540` coppie, `400` anomalie disgiunte da `BRETON_DICT_SEED["evidences"]`), marcatura `dataset_origin = "synthetic_test"`, calcolo `cluster_accuracy` e `llm_calls`.

### Benchmark comparativo CLI reale (`tools/benchmark_ai.py --dataset independent`)
- **Hardware rilevato**: `Intel(R) Core(TM) Ultra 5 225U` (CPU 0.591 ms), `Intel(R) Graphics (iGPU)` (0.465 ms), `Intel(R) AI Boost` NPU (0.910 ms) — OpenVINO `2026.5.0`, RAM `3.51 / 15.43 GB`.
- **Dataset**: `independent` (`dataset_origin = "synthetic_test"`, `400` anomalie, `540` coppie etichettate; distinto da corpus reali `operator_approved_real`).

| Motore | Dispositivo | Precision | Recall | F1 | Cluster F1 | FP / FN | Tempo (s) | RAM picco (MB) | Stato |
| --- | --- | ---: | ---: | ---: | ---: | :---: | ---: | ---: | --- |
| `Classico:combinato` | CPU | 1.0000 | 0.0083 | 0.0165 | 0.0064 | 0 / 238 | 6.941 | 321.4 | Disponibile |
| `Embedding:minilm_onnx` | CPU | 0.9767 | 0.1750 | 0.2968 | 0.0897 | 1 / 198 | 13.202 | 739.4 | Disponibile |
| `Embedding:qwen3_embedding_0_6b` | GPU | 0.9608 | 0.4083 | 0.5731 | 0.2219 | 4 / 142 | 18.717 | 1793.4 | Disponibile |
| `Embedding:multilingual_e5_base` | AUTO | - | - | - | - | - | - | - | Pesi locali non scaricati |
| `Embedding:bge_m3` | AUTO | - | - | - | - | - | - | - | Pesi locali non scaricati |
| `Ibrido:qwen3_embedding_0_6b+qwen3_5_4b_int4` | AUTO | - | - | - | - | - | - | - | LLM `Qwen3.5-4B-int4-ov` non scaricato in locale |

---

## 5. Risultati post-implementazione Fase 3 (`v2.5.0`)

- **Branch**: `feat/phase3-checklist-v250` (da `master` @ `f6ce944`, versione aggiornata a `2.5.0` in `version.txt`).
- **Data verifica finale**: 2026-12-14
- **Comando lint**: `.\.venv\Scripts\python.exe -m ruff check collaudo_suite tests tools`
  - **Esito**: **All checks passed!** (exit code `0`, 0 errori su tutto il repository).
- **Comando test completo**: `.\.venv\Scripts\python.exe -m pytest -v`
  - **Esito**: **125 passed in 117.76s (0:01:57)** (`0 failed`; `test_gui.py` + `test_phase3_checklist.py`: `30 passed in 39.15s`, `exit code 0`).
  - Riepilogo per file di test:
    - `tests/test_ai_engine.py`: **12 passed**
    - `tests/test_cleanup_contracts.py`: **4 passed**
    - `tests/test_concepts.py`: **4 passed**
    - `tests/test_core.py`: **31 passed**
    - `tests/test_gui.py`: **20 passed**
    - `tests/test_memory.py`: **6 passed**
    - `tests/test_owner_pdf.py`: **5 passed**
    - `tests/test_phase1_hardening.py`: **7 passed**
    - `tests/test_phase2_stats_ai.py`: **8 passed**
    - `tests/test_phase3_checklist.py`: **10 passed** *(nuova suite dedicata ai requisiti §15–§17, parser multi-formato, `control_exchange` e UI `ChecklistWindow`/`AnalyzerWindow`)*
    - `tests/test_semantic.py`: **5 passed**
    - `tests/test_updater.py`: **8 passed**
    - `tests/test_v20.py`: **5 passed**

### Verifica copertura per requisito (§15–§17)
- **§15 (`test_structured_control_complete_fields_without_invented_data`, `test_structured_control_hazard_guardrail_and_operator_validation`, `test_control_exchange_preserves_structured_payload_roundtrip`, `test_analyzer_populate_controls_builds_and_exports_structured_controls`)**: verificati tutti i campi operativi 5W+1H (`WHAT`, `WHY`, `WHO`, `WHEN`, `WHERE`, `HOW`), condizioni di prova, strumentazione, unità di misura, criteri di accettazione, tolleranza, evidenza richiesta, blocco di istruzioni potenzialmente pericolose, fallback esplicito su dato tecnico mancante, roundtrip completo in XLSX (`Dettaglio_Strutturato`) e JSON, ed integrazione `AnalyzerWindow`.
- **§16 (`test_procedure_library_imports_all_supported_formats`, `test_procedure_approved_only_and_conflict_detection`, `test_dialogs_procedure_structured_and_sampling_config`)**: verificati parsing ed estrazione revisione/metadati da DOCX, PDF, TXT, Markdown e HTML, filtri metadati (`machine_family`, `component`, ecc.), esclusione automatica di procedure non approvate, rilevamento conflitti tra fonti approvate senza scelta arbitraria, e dialoghi GUI di gestione/validazione.
- **§17 (`test_risk_mixed_sampling_mandatory_safety_llm_guard_and_audit`, `test_load_enriched_map_pool_from_xlsx_with_dates_status_and_occurrences`, `test_checklist_window_phase3_workflow_and_project_roundtrip`)**: verificati conservazione modalità `random`, nuova modalità `risk_mixed`, inclusione non campionabile della sezione `SICUREZZA`, divieto di promozione a critico sulla sola base LLM, arricchimento pool MAP con date/stato/occorrenze, salvataggio/caricamento `.rcl.json` compatibile e presenza di `SamplingAudit` (seed, versione dataset, filtri, popolazione) nell'export PDF.
