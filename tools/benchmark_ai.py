"""Script CLI per eseguire benchmark reale hardware/modelli sul dataset Breton."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from collaudo_suite.analyzer.ai_engine.benchmark import export_benchmark_json, run_benchmark_suite
    from collaudo_suite.analyzer.ai_engine.config import load_ai_config

    parser = argparse.ArgumentParser(description="Benchmark reale AI ibrida Collaudo Suite")
    parser.add_argument("--device", default="AUTO", choices=["AUTO", "CPU", "GPU", "NPU"], help="Dispositivo OpenVINO")
    parser.add_argument(
        "--dataset",
        default="independent",
        choices=["independent", "breton", "both"],
        help="Dataset validazione: independent (>=520 coppie sintetiche), breton, both",
    )
    parser.add_argument("--output", default="", help="Percorso file JSON output benchmark")
    args = parser.parse_args(argv)

    cfg = load_ai_config()
    cfg.device = args.device
    report = run_benchmark_suite(cfg, use_cache=False, dataset=args.dataset)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        saved = export_benchmark_json(report, args.output)
        print(f"Benchmark salvato in: {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
