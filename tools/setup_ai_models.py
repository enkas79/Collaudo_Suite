"""Script CLI per preparazione, download automatico e verifica offline dei modelli AI locali."""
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
    for k in cfg.embedding_models:
        d = cfg.resolve_embedding_dir(k)
        ok = cfg.is_embedding_dir_ready(k, d)
        status = "PRONTO" if ok else "ASSENTE"
        if not ok:
            missing_count += 1
        print(f"  [EMB] {k:22s} -> {status} ({d})")

    for k in cfg.llm_models:
        d = cfg.resolve_llm_dir(k)
        ok = cfg.is_llm_dir_ready(k, d)
        status = "PRONTO" if ok else "ASSENTE"
        if not ok:
            missing_count += 1
        print(f"  [LLM] {k:22s} -> {status} ({d})")
    return 0 if missing_count == 0 else 1


def _download_model(model_id: str) -> None:
    _ensure_root_in_path()
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config
    from collaudo_suite.analyzer.ai_engine.model_installer import (
        ensure_embedding_installed,
        ensure_llm_installed,
    )

    cfg = load_ai_config()
    if model_id in cfg.embedding_models:
        res = ensure_embedding_installed(
            cfg,
            model_id,
            log=lambda m: print(m, end=""),
            status=lambda s: print(s),
        )
        print(f"Embedding pronto in: {res.target_dir}")
        return

    if model_id in cfg.llm_models:
        res = ensure_llm_installed(
            cfg,
            model_id,
            log=lambda m: print(m, end=""),
            status=lambda s: print(s),
        )
        print(f"LLM pronto in: {res.target_dir}")
        return

    raise ValueError(f"Modello sconosciuto: {model_id}. Usare --list per vedere i codici disponibili.")


def _ensure_configured() -> None:
    _ensure_root_in_path()
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config
    from collaudo_suite.analyzer.ai_engine.model_installer import ensure_configured_ai_models

    cfg = load_ai_config()
    results = ensure_configured_ai_models(
        cfg,
        include_embedding=True,
        include_llm=cfg.llm_enabled,
        log=lambda m: print(m, end=""),
        status=lambda s: print(s),
    )
    for res in results:
        tag = "SCARICATO" if res.downloaded else "GIA_PRONTO"
        print(f"[{tag}] {res.kind.upper()} {res.model_id} -> {res.target_dir}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Setup modelli AI offline Collaudo Suite")
    parser.add_argument("--list", action="store_true", help="Elenca i modelli supportati e le rispettive licenze")
    parser.add_argument("--verify", action="store_true", help="Verifica dispositivi OpenVINO e modelli presenti offline")
    parser.add_argument(
        "--ensure",
        action="store_true",
        help="Verifica i modelli configurati (embedding + LLM) e scarica/installa automaticamente i mancanti",
    )
    parser.add_argument("--download", action="append", default=[], help="Scarica il modello indicato (ripetibile)")
    parser.add_argument(
        "--download-recommended",
        action="store_true",
        help="Scarica lo stack consigliato: minilm_onnx, qwen3_embedding_0_6b e qwen3_4b_int4",
    )
    args = parser.parse_args(argv)

    if args.list:
        _list_catalog()
    if args.ensure:
        _ensure_configured()
    for mid in args.download:
        _download_model(mid)
    if args.download_recommended:
        for mid in ("minilm_onnx", "qwen3_embedding_0_6b", "qwen3_4b_int4"):
            _download_model(mid)
    if args.verify or (not args.list and not args.ensure and not args.download and not args.download_recommended):
        return _verify_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
