"""Script CLI per preparazione, download iniziale e verifica offline dei modelli AI locali."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _ensure_root_in_path() -> None:
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))


def _list_catalog() -> None:
    _ensure_root_in_path()
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config

    cfg = load_ai_config()
    print("=== MODELLI EMBEDDING ===")
    for k, s in cfg.embedding_models.items():
        target = cfg.resolve_embedding_dir(k)
        print(f"- {k:22s} | {s.display_name} | Licenza: {s.license:10s} | Repo: {s.hf_repo} | Dir: {target}")
    print("\n=== MODELLI LLM (OpenVINO GenAI) ===")
    for k, s in cfg.llm_models.items():
        target = cfg.resolve_llm_dir(k)
        devs = ",".join(s.supported_devices)
        print(f"- {k:22s} | {s.display_name} | Licenza: {s.license:10s} | Dev: {devs} | Repo: {s.hf_repo} | Dir: {target}")


def _verify_all() -> int:
    _ensure_root_in_path()
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config
    from collaudo_suite.analyzer.ai_engine.hardware_detector import HardwareDetector

    cfg = load_ai_config()
    snap = HardwareDetector().detect(run_microbenchmark=False)
    print(f"OpenVINO: {snap.openvino_version} | RAM: {snap.available_ram_gb}/{snap.total_ram_gb} GB")
    for d in snap.devices:
        print(f"  Device {d.name}: {d.full_name} ({d.architecture})")

    missing_count = 0
    print("\nStato modelli locali:")
    for k, s in cfg.embedding_models.items():
        d = cfg.resolve_embedding_dir(k)
        if s.backend == "onnx":
            ok = (d / "model_quint8_avx2.onnx").is_file() and (d / "tokenizer.json").is_file()
        else:
            ok = (d / "openvino_model.xml").is_file() and (d / "openvino_model.bin").is_file()
        status = "PRONTO" if ok else "ASSENTE"
        if not ok:
            missing_count += 1
        print(f"  [EMB] {k:22s} -> {status} ({d})")

    for k in cfg.llm_models:
        d = cfg.resolve_llm_dir(k)
        ok = (
            (d / "openvino_model.xml").is_file()
            and (d / "openvino_model.bin").is_file()
            and (d / "openvino_tokenizer.xml").is_file()
        )
        status = "PRONTO" if ok else "ASSENTE"
        if not ok:
            missing_count += 1
        print(f"  [LLM] {k:22s} -> {status} ({d})")
    return 0 if missing_count == 0 else 1


def _download_model(model_id: str) -> None:
    _ensure_root_in_path()
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config

    cfg = load_ai_config()
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "Per scaricare i modelli installare temporaneamente 'huggingface-hub' (es. pip install huggingface-hub)."
        ) from exc

    if model_id == "minilm_onnx":
        from huggingface_hub import hf_hub_download

        target = cfg.resolve_embedding_dir("minilm_onnx")
        target.mkdir(parents=True, exist_ok=True)
        print(f"Download MiniLM ONNX in {target} (Licenza: Apache-2.0)...")
        onnx_path = hf_hub_download(
            repo_id="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            filename="onnx/model_quint8_avx2.onnx",
            local_dir=str(target),
        )
        downloaded = Path(onnx_path)
        dest = target / "model_quint8_avx2.onnx"
        if downloaded.resolve() != dest.resolve():
            dest.write_bytes(downloaded.read_bytes())
        if not (target / "tokenizer.json").is_file():
            hf_hub_download(
                repo_id="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                filename="tokenizer.json",
                local_dir=str(target),
            )
        print("MiniLM ONNX completato.")
        return

    if model_id in cfg.embedding_models:
        spec = cfg.get_embedding_spec(model_id)
        target = cfg.resolve_embedding_dir(model_id)
        target.mkdir(parents=True, exist_ok=True)
        print(f"Download Embedding '{spec.display_name}' ({spec.hf_repo}, Licenza: {spec.license}) -> {target}")
        snapshot_download(repo_id=spec.hf_repo, local_dir=str(target))
        print("Completato.")
        return

    if model_id in cfg.llm_models:
        spec = cfg.get_llm_spec(model_id)
        target = cfg.resolve_llm_dir(model_id)
        target.mkdir(parents=True, exist_ok=True)
        print(f"Download LLM '{spec.display_name}' ({spec.hf_repo}, Licenza: {spec.license}) -> {target}")
        snapshot_download(repo_id=spec.hf_repo, local_dir=str(target))
        print("Completato.")
        return

    raise ValueError(f"Modello sconosciuto: {model_id}. Usare --list per vedere i codici disponibili.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Setup modelli AI offline Collaudo Suite")
    parser.add_argument("--list", action="store_true", help="Elenca i modelli supportati e le rispettive licenze")
    parser.add_argument("--verify", action="store_true", help="Verifica dispositivi OpenVINO e modelli presenti offline")
    parser.add_argument("--download", action="append", default=[], help="Scarica il modello indicato (ripetibile)")
    parser.add_argument(
        "--download-recommended",
        action="store_true",
        help="Scarica lo stack consigliato: minilm_onnx, qwen3_embedding_0_6b e qwen3_4b_int4",
    )
    args = parser.parse_args(argv)

    if args.list:
        _list_catalog()
    for mid in args.download:
        _download_model(mid)
    if args.download_recommended:
        for mid in ("minilm_onnx", "qwen3_embedding_0_6b", "qwen3_4b_int4"):
            _download_model(mid)
    if args.verify or (not args.list and not args.download and not args.download_recommended):
        return _verify_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
