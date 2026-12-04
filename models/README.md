# Cartella modelli AI locali (offline)

Questa directory ospita i pesi dei modelli locali **non tracciati in Git** per motivi di dimensione:

- `models/MiniLM/` -> `model_quint8_avx2.onnx` + `tokenizer.json` (Motore ONNX Legacy, Apache-2.0)
- `models/embedding/` -> Modelli OpenVINO Embedding:
  - `Qwen3-Embedding-0.6B-int8-ov` (Apache-2.0)
  - `multilingual-e5-base-ov` (MIT)
  - `bge-m3-ov` (MIT)
- `models/llm/` -> Modelli LLM OpenVINO GenAI:
  - `Qwen3-4B-int4-ov` (Apache-2.0)
  - `Qwen3-4B-Instruct-2507-int4-cw-ov` (Apache-2.0, compatibile anche NPU)
  - `Qwen3.5-4B-int4-ov` (Apache-2.0)
  - `Qwen3-8B-int4-ov` (Apache-2.0)

Per preparare automaticamente l'installazione offline iniziale:

```bash
python tools/setup_ai_models.py --list
python tools/setup_ai_models.py --download qwen3_embedding_0_6b
python tools/setup_ai_models.py --download qwen3_4b_int4
python tools/setup_ai_models.py --verify
```
