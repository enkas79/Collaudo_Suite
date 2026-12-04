# Collaudo Suite 2.4.0 — Motore AI Ibrido Locale (OpenVINO + LLM)

## 1. Architettura Ibrida a Due Motori

Il sistema mantiene completamente offline l'analisi dei Giornali Macchina senza Ollama, servizi esterni o trasmissioni in rete:

- **Motore 1 (Similarità semantica / Embedding)**:
  - `MiniLM L12 v2` ONNX (`Apache-2.0`): preservato integralmente per compatibilità e basso consumo RAM (~280 MB).
  - `Qwen3 Embedding 0.6B INT8` (`OpenVINO/Qwen3-Embedding-0.6B-int8-ov`, `Apache-2.0`): consigliato per precisione su testo tecnico multilingua (1024D, soglia calibrata 72).
  - `Multilingual E5 Base INT8` (`intfloat/multilingual-e5-base`, `MIT`): compatto (768D, soglia calibrata 78), compatibile CPU/GPU/NPU.
  - `BGE-M3` (`OpenVINO/bge-m3-fp16-ov`, `MIT`): alta copertura lessicale/semantica (1024D, soglia calibrata 74).
- **Motore 2 (LLM Generativo locale tramite `openvino_genai.LLMPipeline`)**:
  - `Qwen3 4B INT4` (`OpenVINO/Qwen3-4B-int4-ov`, `Apache-2.0`): CPU/GPU consigliati (~3.1 GB).
  - `Qwen3 4B Instruct 2507 CW-INT4` (`OpenVINO/Qwen3-4B-Instruct-2507-int4-cw-ov`, `Apache-2.0`): quantizzazione simmetrica compatibile CPU/GPU/NPU.
  - `Qwen3.5 4B INT4` (`OpenVINO/Qwen3.5-4B-int4-ov`, `Apache-2.0`): CPU/GPU (NPU automaticamente esclusa per architettura ibrida GatedDeltaNet -> fallback automatico GPU/CPU).
  - `Qwen3 8B INT4` (`OpenVINO/Qwen3-8B-int4-ov`, `Apache-2.0`): uso opzionale solo con >= 5.5 GB di RAM libera.

L'LLM **non viene mai eseguito in modalità quadratica $O(N^2)$** su tutte le coppie: il Motore 1 pre-seleziona candidati e banda di incertezza, e l'LLM interviene solo sui casi ambigui (`equivalente`, `correlata_differente`, `non_correlata`, `informazioni_insufficienti`), sulla validazione/sintesi dei gruppi e sull'estrazione tecnica strutturata.

## 2. Hardware Target e Rilevamento Dispositivi (Intel Core Ultra 5 225U)

`HardwareDetector` rileva dinamicamente `CPU`, `GPU` (Intel Graphics integrata) e `NPU` (Intel AI Boost) tramite `openvino.Core` (`2026.5.0`, licenza `Apache-2.0`):
- In modalità `AUTO`, esegue una verifica reale delle compatibilità modello/dispositivo e seleziona l'acceleratore più performante dai benchmark (su Intel Core Ultra 5 225U, iGPU e CPU risultano spesso più rapide della NPU per operazioni matriciali/embedding).
- In caso di errore o incompatibilità su GPU o NPU, esegue **fallback automatico e loggato su CPU**.

## 3. Dizionario Tecnico Integrato (CSV + Breton)

`BretonDictionaryManager` unisce:
1. `collaudo_suite/assets/Dizionario_tecnico.csv` (156 righe originali preservate).
2. `collaudo_suite/assets/Dizionario_sinonimi_Breton.json` (103 regole terminologiche `T*` sensibili al contesto, 58 proposte concetti `A*`, regole di sicurezza *Non accorpare / preservare*).

Il testo originale delle anomalie viene sempre preservato separato da `normalized_text`. Per ogni chiamata LLM vengono estratti **solo** i frammenti di dizionario rilevanti per il testo analizzato.

## 4. Preparazione Offline e Build PyInstaller Windows

```bat
python -m pip install -r requirements.txt
python tools\setup_ai_models.py --download-recommended
python tools\setup_ai_models.py --verify
python tools\benchmark_ai.py --device AUTO --output benchmark_report.json
build_windows.bat
```

Dopo `--download-recommended`, copiare la cartella `models\` accanto a `CollaudoSuite.exe` (o in `%LOCALAPPDATA%\CollaudoSuite\models\`) per il funzionamento 100% offline.
