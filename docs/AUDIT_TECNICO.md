# Audit Tecnico — Collaudo Suite

- **Versione baseline**: `2.4.1` (commit `1b28130` su `master`, branch di consolidamento `feat/phase1-hardening-v242`)
- **Versione obiettivo Fase 1**: `2.4.2`
- **Data audit**: 2026-12-09
- **Ambiente**: Windows, Python 3.14.5 (`.venv`), PySide6, OpenVINO / OpenVINO GenAI, ONNX Runtime, SQLite, PyInstaller + NSIS

---

## 1. Struttura del repository e moduli principali

| Area | File principali | Responsabilità |
| --- | --- | --- |
| Shell applicativa | `collaudo_suite/main.py`, `app_info.py`, `styles.py`, `pdf_viewer.py`, `updater.py` | Finestra principale (`HomePage`, `AnalyzerWindow`, `ChecklistWindow`), toolbar/menu, QSS, guida PDF, updater GitHub con verifica SHA-256 |
| Scambio controlli | `collaudo_suite/control_exchange.py` | Dataclass `ExternalControl`, import/export `.xlsx`/`.csv`/`.json` tra Analyzer e Checklist |
| Analyzer — Core & UI | `collaudo_suite/analyzer/analysis.py`, `data_loader.py`, `models.py`, `exporters.py`, `classification.py`, `app.py`, `worker.py` | Importazione fogli Excel, normalizzazione, 3 motori (`combinato`, `semantico`, `ibrido`), classificazione a regole, export multi-formato (`.xlsx`, `.csv`, `.txt`, `.docx`, `.pdf`) e UI controlli/memoria |
| Analyzer — Semantica & Memoria | `collaudo_suite/analyzer/semantic.py`, `text_utils.py`, `similarity.py`, `memory.py`, `memory_ui.py` | Dizionario tecnico CSV, MiniLM ONNX CPU, guardie deterministiche (`compatible`, `numerically_compatible`), `AssociationMemory` SQLite (coppie `+1/-1` e concetti nominati) |
| Analyzer — AI Ibrida (`ai_engine/`) | `config.py`, `dictionary_manager.py`, `hardware_detector.py`, `cache_manager.py`, `embedding_engine.py`, `llm_engine.py`, `prompts.py`, `hybrid_engine.py`, `technical_classifier.py`, `model_installer.py`, `benchmark.py` | Catalogo modelli OpenVINO, dizionario integrato Breton (CSV + JSON), rilevamento CPU/GPU/NPU, cache SQLite, LLM locale JSON-constrained, orchestrazione embedding + LLM, auto-download Hugging Face locale |
| Checklist | `collaudo_suite/checklist/core.py`, `collaudo_suite/checklist/app.py` | Lettore MAP `.xlsx` (`zipfile` + `defusedxml`), estrazione link ticket e date, progetti `.rcl.json`, autosave, export/stampa PDF |
| Packaging & Tooling | `pyproject.toml`, `build_windows.bat`, `.github/workflows/build-installers.yml`, `packaging/windows/installer.nsi`, `tools/` | Build PyInstaller onedir, installer NSIS, utility CLI setup modelli, benchmark e valutazione profili |

---

## 2. Flussi di importazione, elaborazione ed esportazione

1. **Importazione Analyzer**: `ExcelDataLoader.collect_records()` legge file `.xlsx`/`.xlsm`/`.xls`, estrae colonna descrizione (`target_col`), data (`date_col`) e responsabile (`owner_col`), applica `_period_bounds(period_months)` e produce `RowRecord`.
2. **Elaborazione**: `ExcelAnalyzer.run()` instrada su `combinato` (RapidFuzz + Jaccard + UnionFind + medoid), `semantico` (Dizionario CSV + MiniLM ONNX + `AssociationMemory` + complete-link greedy) o `ibrido` (`BretonDictionaryManager` + `UnifiedEmbeddingEngine` + `LocalLLMEngine` tramite `HybridAIEngine`), quindi esegue `_classify_results()` (`ClassificationRules` / `HybridTechnicalClassifier`).
3. **Esportazione**: `exporters.export_report()` genera output in modalità completa o essenziale (4 colonne) su `.xlsx`, `.csv`, `.txt`, `.docx`, `.pdf`.
4. **Integrazione Analyzer ↔ Checklist**: in-memory via segnale `controls_ready` (`ExternalControl`) o su file tramite `control_exchange.py`.

---

## 3. Baseline iniziale

- `ruff check collaudo_suite tests tools`: **0 errori** (`All checks passed!`).
- `pytest -v`: **100 test passati in 56.73s** (`tests/test_ai_engine.py`, `test_cleanup_contracts.py`, `test_concepts.py`, `test_core.py`, `test_gui.py`, `test_memory.py`, `test_owner_pdf.py`, `test_semantic.py`, `test_updater.py`, `test_v20.py`).
- Stato Git: branch `feat/phase1-hardening-v242` creato da `master` (`1b28130`).

---

## 4. Verifica puntuale delle criticità di Fase 1 (§4–§9)

### §4 — Validazione rigorosa delle risposte LLM (`prompts.py`, `llm_engine.py`, `technical_classifier.py`, `config.py`)
**Stato: CONFERMATA (criticità reali rilevabili nel codice).**
- `extract_json_object()` esegue fallback `cleaned.find("{") ... cleaned.rfind("}")` accettando testo arbitrario prima/dopo il JSON, e usa `json.loads()` standard che accetta `NaN`, `Infinity` e `-Infinity`.
- `validate_pair_payload()`, `validate_anomaly_payload()` e `validate_cluster_payload()` usano `bool(payload.get(...))` su stringhe come `"false"` (valutate `True`), non verificano la presenza e il tipo dei campi obbligatori né chiavi sconosciute, e in caso di `payload=None` per il cluster impostano **`"coerente": True`**.
- La scala di confidenza è ambigua: `validate_pair_payload` / `validate_anomaly_payload` moltiplicano per `100` se `<= 1.0`, portandola a `0..100`, mentre `config.classification_threshold` è `0..100` e internamente non esiste una scala normalizzata unica `[0.0, 1.0]` con conversione a `%` solo in UI.
- Manca lo stato decisionale esplicito (`ACCEPTED`, `REJECTED`, `REVIEW_REQUIRED`) e manca un timeout configurabile di generazione su `LocalLLMEngine`.
- *Impatto*: risposte corrotte, parziali o errori del modello possono essere trattati come validazioni positive o coerenze confermate.

### §5 — Gestione dei gruppi incoerenti (`hybrid_engine.py`, `analysis.py`, `exporters.py`, `app.py`)
**Stato: CONFERMATA (criticità grave).**
- `HybridAIEngine.run_hybrid_clustering()` salva l'output di `llm_engine.validate_cluster()` in `cluster_validations[grp_num]`, ma `ExcelAnalyzer._run_clustering()` (righe 671-725) usa solo `descrizione_sintetica`, `intervento_tipico` e `note_validazione` **ignorando completamente `coerente == False` e qualsiasi stato di errore/revisione**.
- Un gruppo dichiarato incoerente dall'LLM entra quindi direttamente in `report.summary` e `report.detail` come gruppo valido, viene inviato alla Checklist e non espone né motivazione, né anomalie incompatibili, né proposta di suddivisione o azione di separazione manuale in Analyzer.

### §6 — Precedenza della memoria validata rispetto all'AI (`hybrid_engine.py`, `semantic.py`, `analysis.py`)
**Stato: PARZIALMENTE CONFERMATA.**
- *Già presente e verificato*: in `semantic.py` (`cluster()`), le coppie in `concept_members` e `confirmed` vengono seedate prima dei vicini non validati e `decision == -1` blocca il merge; in `hybrid_engine.py`, `deterministic_pair_score()` controlla `compatible()`, `check_technical_conflict()`, `decisions` e `concepts`.
- *Criticità confermate da correggere*:
  1. In `hybrid_engine.py` (modalità `APPROFONDITA`, riga 252), anche coppie già confermate manualmente (`decision == 1` o stesso concetto) con score `100.0 >= low_band` finiscono in `borderline_pairs`, vengono sottoposte a LLM e `effective()` (riga 331) consente a un verdetto LLM (`correlata_differente` / `non_correlata`) di **sovrascrivere la decisione confermata dall'operatore** restituendo `-1.0`.
  2. In `hybrid_engine.py`, il seeding iniziale `confirmed` itera solo su `confirmed` e **non** esegue il pre-raggruppamento controllato di `concept_members` e delle coppie confermate con verifica completa di tutti i cross-pair (`group_a x group_b`, anti-transitivo `A~B, B~C, A!~C`), né `cand_roots` include `same_concept` o `same_normalized`.
  3. Non esiste tracciamento esplicito dei conflitti (es. memoria confermata vs vincolo tecnico o memoria vs valutazione LLM) da portare in revisione all'operatore.
  4. In `analysis.py` (`_filter_coherent_members` per motore classico `combinato`, riga 772), viene controllato `numerically_compatible` ma non `compatible_for_comparison` rispetto al rappresentante.

### §7 — Conservazione delle anomalie isolate (`analysis.py`, `models.py`, `exporters.py`, `app.py`)
**Stato: CONFERMATA.**
- Le righe che non raggiungono `min_occurrences` vengono scartate dal clustering (`len < min_occurrences`) e riflesse solo nel contatore numerico `rows_not_grouped`, perdendo contenuto, origine, classificazione e tracciabilità.
- In `analysis.py` riga 575, se `total_records < params.min_occurrences`, `_run_clustering()` ritorna subito prima di `_classify_results()` e senza popolare anomalie isolate, critiche o non classificate.
- Non esistono strutture distinte né viste dedicate (UI Analyzer ed export completi) per: anomalie isolate, gruppi da riesaminare, anomalie critiche, record non classificati, record esclusi con motivazione.
- *Nota sui vincoli contrattuali*: i test esistenti vietano la colonna `PRIORITA PROPOSTA` nei dizionari e la tab `"Da riesaminare"` in Checklist/Analyzer (`test_gui.py::test_controls_table_has_no_priority_column_and_no_review_tab`, `test_v20.py`). L'identificazione delle "anomalie critiche" dovrà quindi basarsi esclusivamente sulle regole reali di sicurezza già presenti in `Regole_classificazione.json` (categoria `Sicurezza`), senza inventare priorità arbitrarie, e la nuova scheda in Analyzer si chiamerà `"Revisione gruppi e record"` senza attributo `review_table` e senza fogli/file denominati esattamente `"Da riesaminare"`.

### §8 — Correzione del filtro temporale (`data_loader.py`, `models.py`, `analysis.py`)
**Stato: CONFERMATA.**
- Quando `period_months > 0` ma la colonna data `date_col` è assente nel foglio, `data_loader.py` analizza comunque tutte le righe senza data (includendole nelle statistiche di periodo).
- Quando `date_col` è presente ma una cella è vuota, non interpretabile o con data futura (`> period_end`), il record viene scartato senza alcuna distinzione tra fuori periodo storico, data mancante/invalida e data futura, e senza creare la sezione `"Anomalie senza data verificata"`.
- *Nota test esistente*: `tests/test_core.py` riga 574 verifica esplicitamente il vecchio comportamento ("missing date_col Z with period_months=12 still analyzes rows without date"): questo test andrà aggiornato per riflettere il requisito §8.

### §9 — Sicurezza delle esportazioni Excel e CSV (`exporters.py`, `control_exchange.py`)
**Stato: CONFERMATA.**
- Né `exporters.py` (`_export_xlsx`, `_export_csv`) né `control_exchange.py` (`export_controls_xlsx`) neutralizzano stringhe che iniziano con `=`, `+`, `-`, `@`, tabulazioni (`\t`), `\r`/`\n` o spazi seguiti da prefissi di formula.
- I valori numerici legittimi (`int`/`float`) vanno invece preservati come numeri per non rompere formattazioni e grafici Excel.

---

## 5. Rischi di regressione identificati

1. **Contratti test GUI e export esistenti**: `test_controls_table_has_no_priority_column_and_no_review_tab`, `test_v20.py` (`'Da riesaminare' not in wb.sheetnames`), `test_owner_pdf.py` (export essenziale rigorosamente a 4 colonne / 1 foglio / 1 CSV / 1 tabella DOCX), `test_single_record_below_minimum_produces_no_groups` (`report.has_results` deve restare `False` se `summary` e `detail` sono vuoti).
2. **Cache LLM esistente (`ai_cache.sqlite3`)**: il passaggio della confidenza interna da `0..100` a `[0.0, 1.0]` richiede il bump di `PROMPT_VERSION` (`"1.1.0"` -> `"1.2.0"`) per evitare lettura di vecchi payload in cache con scala `0..100`.
3. **Compatibilità modelli/file legacy**: nessuna modifica distruttiva al formato `.rcl.json`, a `associations.sqlite3`, a `Dizionario_tecnico.csv` o a `Dizionario_sinonimi_Breton.json`.

---

## 6. Stato finale Fase 1 (`v2.4.2`)

Tutte le criticità §4–§9 confermate nell'audit sopra riportato sono state risolte in `v2.4.2` preservando al 100% i contratti storici GUI, export essenziali, memoria validata e dizionario Breton:
- **`ruff check collaudo_suite tests tools`**: `All checks passed!` (0 errori).
- **`pytest -v`**: **107 passed in 81.19s** (0 fallimenti).

