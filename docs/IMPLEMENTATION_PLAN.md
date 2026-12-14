# Piano di Implementazione — Fase 1 (v2.4.2)

Obiettivo: risoluzione completa e verificata delle criticità §4–§9 su branch `feat/phase1-hardening-v242`, senza aggiungere funzionalità estranee né alterare i contratti di compatibilità di Checklist, memoria validata, dizionario Breton ed export essenziali.

---

## Ordine di esecuzione per priorità

### Incremento 1 — Sicurezza esportazioni Excel e CSV (§9) — *Priorità Critica*
- **Moduli**: `collaudo_suite/analyzer/exporters.py`, `collaudo_suite/control_exchange.py`.
- **Modifiche**:
  - Introdurre `sanitize_spreadsheet_value(value, *, allow_formula=False)` per neutralizzare le stringhe potenzialmente interpretabili come formule (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, o spazi iniziali seguiti da `=`, `+`, `-`, `@`) prefissando `'`, rimuovendo i caratteri XML illegali.
  - Preservare integralmente `int`, `float` (finiti) e `bool`, nonché eventuali formule applicative marcate esplicitamente (`allow_formula=True`).
  - Applicare la sanitizzazione a tutti i fogli XLSX e file CSV in `exporters.py` e in `export_controls_xlsx()` in `control_exchange.py`.
- **Verifica**: test di regressione su XLSX e CSV con payload `=CMD|...`, `+1+1`, `-2*3`, `@SUM(A1)`, `\t=1+1`, verifica integrità numeri reali e grafici.

### Incremento 2 — Correzione filtro temporale e tracciamento record esclusi (§8) — *Priorità Alta*
- **Moduli**: `collaudo_suite/analyzer/models.py`, `collaudo_suite/analyzer/data_loader.py`, `collaudo_suite/analyzer/analysis.py`.
- **Modifiche**:
  - Aggiungere su `AnalysisReport` e `LoadResult` / statistiche loader le raccolte tracciabili: `unverified_date_records` ("Anomalie senza data verificata"), `excluded_records` (record esclusi con `MOTIVO_ESCLUSIONE`, `DETTAGLIO`, origine `FILE`, `PERCORSO_FILE`, `FOGLIO`, `RIGA`, `CELLA`, `DATA_GREZZA`, `TESTO_ORIGINALE`), oltre ai conteggi dettagliati nei metadati (`excluded_unverified_date`, `excluded_future_date`, `excluded_out_of_period`, `excluded_empty_or_invalid_text`, `excluded_files_or_sheets`).
  - In `data_loader.py`: distinguere esplicitamente `Colonna data assente`, `Data mancante`, `Data non interpretabile`, `Data futura`, `Fuori periodo`. Quando `period_months > 0`, i record senza data verificabile **non** entrano nelle statistiche del periodo e vengono registrati in `unverified_date_records` e `excluded_records`. Quando `period_months == 0`, i record senza data vengono analizzati (con stato data `"Non verificata"` segnalato nei metadati/avvisi) mentre eventuali date future restano comunque tracciate.
  - Migliorare `_parse_cell_date_iso()` gestendo `datetime`/`date`/`pd.Timestamp`, seriali numerici Excel validi, formati ISO e italiani (`dd/mm/yyyy`, `dd-mm-yyyy`, `dd.mm.yyyy`), rifiutando stringhe numeriche ambigue o date fuori range realistico.
- **Verifica**: test su colonna data assente, celle vuote, testo non interpretabile, formati IT/ISO, seriali Excel, date future, intervalli temporali attivi e `period_months=0`.

### Incremento 3 — Validazione rigorosa risposte LLM e timeout (§4) — *Priorità Alta*
- **Moduli**: `collaudo_suite/analyzer/ai_engine/prompts.py`, `config.py`, `llm_engine.py`, `technical_classifier.py`, `hybrid_engine.py`.
- **Modifiche**:
  - Aggiornare `PROMPT_VERSION = "1.2.0"`.
  - `extract_json_object()`: rimuovere `<think>...</think>` e un eventuale blocco fence ` ```json ... ``` `; rifiutare testo estraneo prima/dopo il JSON; rifiutare `NaN`, `Infinity`, `-Infinity` tramite `parse_constant`; verificare che il risultato sia un `dict`.
  - Validatori `validate_pair_payload()`, `validate_anomaly_payload()`, `validate_cluster_payload()`:
    - Controllo rigoroso dei campi obbligatori (nessun campo mancante), tipo rigoroso (`isinstance(val, bool)` — mai `bool("false")`), rifiuto chiavi extra inattese (`additionalProperties`), confidenza strettamente numerica finita normalizzata internamente nella scala `[0.0, 1.0]` (`<= 1.0` già `0..1`, `(1.0, 100.0]` convertita dividendo per `100.0`, valori `<0` o `>100` o `bool` o `NaN` considerati invalidi).
    - Esito decisionale tri-stato esplicito: `"decision"` in `{"ACCEPTED", "REJECTED", "REVIEW_REQUIRED"}`.
    - In caso di errore di parsing, schema incompleto, tipo errato, `valid_json=False`, errore o timeout del modello: **`decision = "REVIEW_REQUIRED"`** e per `validate_cluster_payload()` **`coerente = False`** (mai auto-conferma).
  - Aggiungere `llm_timeout_sec: float = 45.0` in `AIConfig` (`config.py`) e enforcement via `_streamer` + gestione `TimeoutError`/eccezioni in `llm_engine.py` restituendo fallback esplicito con `decision = "REVIEW_REQUIRED"` anziché propagare crash parziali o accettare output invalidi.
  - Adeguare `technical_classifier.py` e `hybrid_engine.py` alla scala interna `[0.0, 1.0]` (convertendo `classification_threshold / 100.0` al confine di configurazione e `conf * 100.0` solo per display/score su scala `0..100`).
- **Verifica**: test unitari su `"false"`, JSON vuoto, `NaN`, `Infinity`, confidenza `0..1` e `0..100` e fuori range, campi mancanti, campi extra, testo estraneo, tipi imprevisti, timeout ed errori pipeline LLM.

### Incremento 4 — Precedenza memoria validata, anti-transitività e conflitti (§6) — *Priorità Alta*
- **Moduli**: `collaudo_suite/analyzer/ai_engine/hybrid_engine.py`, `collaudo_suite/analyzer/semantic.py`, `collaudo_suite/analyzer/analysis.py`.
- **Modifiche**:
  - Formalizzare in `hybrid_engine.py` la gerarchia decisionale a 7 livelli:
    1. Vincoli tecnici e incompatibilità esplicite (`compatible` + `dictionary.check_technical_conflict`).
    2. Decisioni validate manualmente (`AssociationMemory.decisions`: `+1` / `-1`).
    3. Concetti tecnici validati (`AssociationMemory.concepts`).
    4. Dizionario tecnico Breton.
    5. Similarità lessicale (`TEXT_WEIGHT * fuzzy`).
    6. Similarità semantica tramite embedding (`SEMANTIC_WEIGHT * cosine`).
    7. Valutazione LLM (solo per coppie non già decise dalla memoria o bloccate dai vincoli tecnici).
  - Impedire che `borderline_pairs` invii all'LLM coppie già confermate manualmente (`decision == 1` o stesso concetto) e impedire che un verdetto LLM negi o scavalchi la memoria confermata o rifiuti manuali (`decision == -1` rimane sempre `-1.0`).
  - Eseguire in `hybrid_engine.py` il seeding prioritario di `concept_members` e `confirmed` con verifica completa di tutti i cross-pair (`group_a x group_b`) evitando qualsiasi chiusura transitiva illegittima (`A~B`, `B~C`, `A!~C`).
  - Rilevare e registrare i conflitti (`memory_conflicts`: memoria confermata vs vincolo tecnico o memoria vs valutazione/coerenza AI) per portarli in revisione.
  - Verificare in `analysis.py::_filter_coherent_members` anche `compatible_for_comparison` per il motore classico.
- **Verifica**: test su precedenza manuale vs LLM negativo, rifiuto manuale non riproposto, anti-transitività `A~B / B~C / A!~C` in `ibrido` e `semantico`, rilevazione conflitti.

### Incremento 5 — Gestione gruppi incoerenti, conservazione anomalie isolate e UI Analyzer (§5, §7) — *Priorità Alta*
- **Moduli**: `collaudo_suite/analyzer/models.py`, `hybrid_engine.py`, `analysis.py`, `exporters.py`, `app.py`.
- **Modifiche**:
  - In `hybrid_engine.py` e `analysis.py`:
    - I gruppi con `coerente is False` o `decision != "ACCEPTED"` (o affetti da conflitto interno tra memoria/vincoli/LLM) **non** entrano in `report.summary`/`report.detail` come gruppi validati, ma vengono instradati in `report.review_groups` e `report.review_group_members`, con: `MOTIVAZIONE`, `STATO_VALIDAZIONE`, `ANOMALIE_INCOMPATIBILI`, `PROPOSTA_SUDDIVISIONE` (proposta automatica di sottogruppi coerenti **senza alterare la memoria validata**), e tracciabilità completa di ogni riga originale.
    - Classificare ed esporre tutte le categorie su `AnalysisReport`: `isolated_records` (righe sotto `min_occurrences`, conservando categoria/origine), `critical_records` (record con categoria `Sicurezza` da `Regole_classificazione.json`), `unclassified_records` (record con categoria `"Non classificata"`), `unverified_date_records` (§8), `excluded_records` (§8).
    - Rimuovere il ritorno anticipato prima della classificazione quando `total_records < min_occurrences`, garantendo contabilizzazione completa: `rows_grouped + rows_in_review_groups + rows_isolated == records_read`, mantenendo `report.has_results` legato a `bool(self.summary or self.detail)` per compatibilità con i test esistenti.
  - In `exporters.py`:
    - Nella vista **essenziale**, preservare invariata la struttura a 4 colonne (1 foglio/tabella/CSV).
    - Nella vista **completa**, aggiungere fogli/sezioni/CSV per: `Gruppi da riesaminare` (`_gruppi_da_riesaminare.csv`), `Anomalie isolate` (`_isolate.csv`), `Anomalie critiche` (`_critiche.csv`), `Record non classificati` (`_non_classificati.csv`), `Anomalie senza data verificata` (`_senza_data.csv`), `Record esclusi` (`_esclusi.csv`) con motivazioni e totali riconciliati nei `Metadati`. *Nota*: evitare il nome esatto `"Da riesaminare"` / `_da_riesaminare.csv` per rispettare il contratto di `test_v20.py`.
  - In `analyzer/app.py`:
    - Aggiungere il tab `"Revisione gruppi e record"` in `AnalyzerWindow` (senza toccare `ChecklistWindow` e senza creare l'attributo `self.review_table` per rispettare `test_gui.py`), con sotto-schede per Gruppi da riesaminare (con visualizzazione motivazione, coppie incompatibili, proposta automatica di suddivisione, e pulsante **"Separa membri selezionati in memoria"** con conferma esplicita dell'operatore che salva separazioni `-1` in `AssociationMemory`), Anomalie isolate, Anomalie critiche, Non classificate, Senza data verificata, Record esclusi.
- **Verifica**: test su gruppi incoerenti (esclusi da `summary`, presenti in `review_groups` con split proposal e separazione manuale in memoria), contabilizzazione 100% righe senza perdita di isolate, separazione UI senza rompere `test_gui.py` e `test_v20.py`.

---

## Versioning e verifica finale Fase 1 — `[x] Completato`

1. `[x]` Aggiornamento `version.txt` da `2.4.1` a `2.4.2` e `PROMPT_VERSION = "1.2.0"`.
2. `[x]` Implementazione completa incrementi 1–5 (§4–§9) + pannello UI `ReviewRecordsPanel` (`collaudo_suite/analyzer/review_ui.py`).
3. `[x]` Esecuzione finale `ruff check collaudo_suite tests tools`: **All checks passed!** (0 errori).
4. `[x]` Esecuzione finale `pytest -v`: **107 passed in 81.19s** (inclusi 7 nuovi test dedicati in `tests/test_phase1_hardening.py`).
5. `[x]` Aggiornamento `docs/AUDIT_TECNICO.md`, `docs/IMPLEMENTATION_PLAN.md`, `docs/TEST_REPORT.md`.
6. `[x]` Commit, merge in `master` e verifica finale repository.

---

# Piano di Implementazione — Fase 2 (v2.4.3)

Obiettivo: consolidamento statistico, semantico, cache AI, prestazioni/RAM e benchmark comparativo (`§10–§14`) su branch `feat/phase2-stats-ai-v243`.

### Incremento 6 — Indicatori statistici reali e identificazione commesse (§10) — *Priorità Alta* `[COMPLETATO — v2.4.3]`
- **Moduli**: `collaudo_suite/analyzer/models.py`, `data_loader.py`, `analysis.py`, `exporters.py`, `review_ui.py`.
- **Modifiche**:
  - Estrazione metadati commessa/matricola/configurazione macchina da celle di intestazione e nome file normalizzato (anche con delimitatori `_`), con rilevamento SHA-256 di duplicati esatti, copie e revisioni successive.
  - Distinzione esplicita tra file importati, file validamente analizzati (inclusi file con 0 anomalie), file scartati, commesse univoche (identificate vs non identificabili), commesse con anomalie, totale anomalie, commesse coinvolte e recidive sulla stessa commessa.
  - Calcolo `INCIDENZA COMMESSE (%)` con esposizione del `DENOMINATORE INCIDENZA` e valore `"N/D"` quando il denominatore non è determinabile.
  - Sezioni dedicate `Audit file e commesse` e `Commesse` in report completo (XLSX, CSV, TXT, DOCX, PDF) e tab UI `Commesse e audit file`, preservando export essenziale e compatibilità `test_v20.py`.

### Incremento 7 — Guardie semantiche Breton e distinzione sintomo/causa/intervento (§11) — *Priorità Alta* `[COMPLETATO — v2.4.3]`
- **Moduli**: `collaudo_suite/analyzer/semantic.py`, `ai_engine/dictionary_manager.py`, `ai_engine/prompts.py`, `ai_engine/technical_classifier.py`, `analysis.py`.
- **Modifiche**:
  - Guardie tecniche esplicite per assi (`X/Y/Z/A/B/C` con match singolare/plurale `\bass[ei]`), posizioni (`alto/basso`, `superiore/inferiore`, `anteriore/posteriore`, `interno/esterno`, `destro/sinistro`), soglie/pressioni opposte (`alta/bassa`, `eccessivo/assenza`), stati operativi opposti (`non si avvia/non si arresta`, `non sale/non scende`, `mancato intervento/intervento intempestivo`) e media incompatibili (`acqua/olio/aria/grasso`).
  - Estensione compatibile dello schema (`PROMPT_VERSION = "1.3.0"`) e dell'estrazione tecnica per distinguere `componente`, `sintomo`, `modalita_guasto`, `condizione_operativa`, `causa_ipotetica`, `causa_confermata`, `intervento_correttivo`.

### Incremento 8 — Ottimizzazione e invalidazione affidabile della cache AI (§12) — *Priorità Alta* `[COMPLETATO — v2.4.3]`
- **Moduli**: `collaudo_suite/analyzer/ai_engine/cache_manager.py`, `config.py`, `embedding_engine.py`, `llm_engine.py`, `app.py`.
- **Modifiche**:
  - Fingerprint modello + tokenizer, versione regole di normalizzazione (`2.4.3-norm-1`), parametri di inferenza e `PROMPT_VERSION` nelle chiavi cache.
  - API dimensione cache, pulizia selettiva (`embeddings`/`llm`/`all`, filtro modello ed età), limite configurabile `cache_max_mb` con eviction LRU e `VACUUM`, recupero difensivo SQLite con chiusura deterministica degli handle su Windows, e controlli UI in `AnalyzerWindow` senza mai toccare `AssociationMemory`.

### Incremento 9 — Rimozione NxN, budget RAM operativo e report prestazioni (§13) — *Priorità Alta* `[COMPLETATO — v2.4.3]`
- **Moduli**: `collaudo_suite/analyzer/ai_engine/hybrid_engine.py`, `embedding_engine.py`, `semantic.py`, `analysis.py`, `exporters.py`.
- **Modifiche**:
  - Sostituzione matrice `cos_mat = vecs_u @ vecs_u.T` con ricerca a blocchi + prodotto scalare puntuale.
  - Monitoraggio ed enforcement di `AIConfig.max_ram_gb` con batch adattivi e fallback controllato prima di OOM.
  - Report prestazioni esplicito per fase salvato in `HybridClusteringResult.performance_report` e `AnalysisReport.metadata`.

### Incremento 10 — Benchmark comparativo completo e dataset indipendente >= 500 coppie (§14) — *Priorità Media-Alta* `[COMPLETATO — v2.4.3]`
- **Moduli**: `collaudo_suite/analyzer/ai_engine/benchmark.py`, `tools/benchmark_ai.py`, `analyzer/app.py`.
- **Modifiche**:
  - Confronto tra motore Classico (`combinato`), Embedding e Ibrido (+ LLM locale se disponibile) con metriche `precision`, `recall`, `f1`, `cluster_accuracy`, `false_positives`, `false_negatives`, `total_time_sec`, `peak_ram_mb`, `llm_calls`.
  - Dataset indipendente da `540` coppie (`400` anomalie, disgiunto dalle evidenze Breton) con esplicita etichettatura `dataset_origin = "synthetic_test"` distinta da dati reali approvati (`operator_approved_real`).

### Verifica finale Fase 2 (`v2.4.3`)
1. `[x]` Aggiornamento `version.txt` a `2.4.3`.
2. `[x]` Aggiunta suite dedicata `tests/test_phase2_stats_ai.py` (8 nuovi test completi §10–§14 + GUI).
3. `[x]` Esecuzione finale `ruff check collaudo_suite tests tools`: **All checks passed!** (0 errori).
4. `[x]` Esecuzione finale `pytest -v`: **115 passed in 149.18s** (0 fallimenti).
5. `[x]` Esecuzione benchmark CLI reale `tools/benchmark_ai.py --dataset independent` (risultati registrati in `docs/TEST_REPORT.md`).
6. `[x]` Aggiornamento `docs/AUDIT_TECNICO.md`, `docs/IMPLEMENTATION_PLAN.md`, `docs/TEST_REPORT.md`.

---

# Piano di Implementazione — Fase 3 (v2.5.0)

Obiettivo: consolidamento e strutturazione della generazione controlli, integrazione procedure tecniche Breton e campionamento MAP basato sul rischio (`§15–§17`) su branch `feat/phase3-checklist-v250`, preservando al 100% i contratti GUI, `control_exchange` e la retrocompatibilità `.rcl.json`.

### Incremento 11 — Generazione intelligente dei controlli strutturati (§15) — *Priorità Alta* `[COMPLETATO — v2.5.0]`
- **Moduli**: `collaudo_suite/checklist/structured_controls.py`, `collaudo_suite/control_exchange.py`, `collaudo_suite/analyzer/app.py`, `collaudo_suite/checklist/dialogs.py`, `collaudo_suite/checklist/app.py`.
- **Modifiche**:
  - Dataclass `StructuredControl` completa di ID controllo, titolo, macchina/configurazione, componente, anomalia di origine, modello 5W+1H (`WHAT`, `WHY`, `WHO`, `WHEN`, `WHERE`, `HOW`), condizioni di prova, strumentazione, unità di misura, criteri di accettazione, tolleranza, evidenza richiesta, procedura di riferimento + revisione, ticket MAP, frequenza, criticità, stato di validazione e origine dato.
  - Guardrail sicurezza: nessuna istruzione operativa pericolosa generata da descrizioni di anomalia; assenza di fonti tecniche approvate esplicitata con `"Dato tecnico non disponibile – Richiesta validazione dell'operatore"`.
  - Roundtrip completo di `structured` in `export_controls_xlsx`/`_import_xlsx` (`Dettaglio_Strutturato`), JSON exchange, `.rcl.json` e finestra ispezione/validazione `StructuredControlDialog`.

### Incremento 12 — Libreria procedure tecniche Breton multi-formato (§16) — *Priorità Alta* `[COMPLETATO — v2.5.0]`
- **Moduli**: `collaudo_suite/checklist/procedures.py`, `collaudo_suite/checklist/dialogs.py`, `collaudo_suite/checklist/app.py`.
- **Modifiche**:
  - Parser locale multi-formato per **DOCX** (`python-docx`), **PDF** (`PySide6.QtPdf.QPdfDocument` + fallback pure-Python `zlib`), **TXT**, **Markdown** e **HTML** (`html.parser`), senza nuove dipendenze esterne.
  - Indice locale `TechnicalProcedureLibrary` con filtri per `machine_family`, `machine_model`, `configuration`, `component`, `test_phase`, `control_type`.
  - Risoluzione vincolata alle sole procedure `approved=True`, citazione automatica documento + revisione + sezione, rilevamento conflitti tra procedure approvate senza scelta arbitraria e separazione dei controlli `AI_GENERATED` da `APPROVED_PROCEDURE` e `OPERATOR_VALIDATED`.

### Incremento 13 — Campionamento MAP basato sul rischio e audit (§17) — *Priorità Alta* `[COMPLETATO — v2.5.0]`
- **Moduli**: `collaudo_suite/checklist/sampling.py`, `collaudo_suite/checklist/core.py`, `collaudo_suite/checklist/dialogs.py`, `collaudo_suite/checklist/app.py`.
- **Modifiche**:
  - Conservazione della modalità `"random"` e introduzione della modalità configurabile `"risk_mixed"` (`RiskSamplingConfig`, `SamplingConfigDialog`) che combina controlli di sicurezza obbligatori non campionabili (`"SICUREZZA"`), controlli critici da regole deterministiche (con blocco assoluto di gravità basate sul solo LLM), controlli ricorrenti, recenti e casuali.
  - Loader arricchito `load_enriched_map_pool()` in worker `QThread` con rilevazione stato, data, codice commerciale, occorrenze e hash dataset.
  - Esportazione `export_pdf(..., sampling_audit=...)` in `checklist/core.py` con sezione audit tracciabile (seed, versione dataset, filtri applicati, composizione popolazione) e aggiornamento scheda riepilogo `ChecklistWindow`.

### Verifica finale Fase 3 (`v2.5.0`)
1. `[x]` Aggiornamento `version.txt` a `2.5.0`.
2. `[x]` Aggiunta suite dedicata `tests/test_phase3_checklist.py` (10 test completi §15–§17, GUI e `control_exchange`).
3. `[x]` Esecuzione finale `ruff check collaudo_suite tests tools`: **All checks passed!** (0 errori).
4. `[x]` Esecuzione finale `pytest -v`: **125 passed** (0 fallimenti).
5. `[x]` Aggiornamento `docs/AUDIT_TECNICO.md`, `docs/IMPLEMENTATION_PLAN.md`, `docs/TEST_REPORT.md`.

