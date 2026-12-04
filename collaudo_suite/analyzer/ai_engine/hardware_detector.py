"""Rilevamento hardware Intel OpenVINO (CPU / GPU / NPU), micro-benchmark e fallback."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import psutil

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DeviceInfo:
    name: str  # CPU | GPU | NPU
    full_name: str
    architecture: str = ""
    available: bool = True
    benchmark_ms: float | None = None
    notes: str = ""


@dataclass(slots=True)
class HardwareSnapshot:
    openvino_available: bool
    openvino_version: str
    total_ram_gb: float
    available_ram_gb: float
    cpu_count_logical: int
    devices: list[DeviceInfo] = field(default_factory=list)
    recommended_embedding_device: str = "CPU"
    recommended_llm_device: str = "CPU"
    warnings: list[str] = field(default_factory=list)


class HardwareDetector:
    """Rileva dispositivi OpenVINO disponibili, ne verifica le prestazioni reali e gestisce il fallback CPU."""

    def __init__(self) -> None:
        self._core: Any | None = None

    def _get_core(self) -> Any | None:
        if self._core is not None:
            return self._core
        try:
            import openvino as ov

            self._core = ov.Core()
            return self._core
        except Exception as exc:
            logger.warning("OpenVINO non disponibile: %s", exc)
            return None

    def detect(self, *, run_microbenchmark: bool = False) -> HardwareSnapshot:
        vm = psutil.virtual_memory()
        total_gb = round(vm.total / (1024**3), 2)
        avail_gb = round(vm.available / (1024**3), 2)
        cpu_threads = psutil.cpu_count(logical=True) or 4

        core = self._get_core()
        if core is None:
            return HardwareSnapshot(
                openvino_available=False,
                openvino_version="non installato",
                total_ram_gb=total_gb,
                available_ram_gb=avail_gb,
                cpu_count_logical=cpu_threads,
                devices=[
                    DeviceInfo(
                        name="CPU",
                        full_name="CPU standard (OpenVINO non rilevato)",
                        available=True,
                        notes="Fallback ONNX/CPU attivo",
                    )
                ],
                recommended_embedding_device="CPU",
                recommended_llm_device="CPU",
                warnings=["OpenVINO non rilevato nell'ambiente: uso fallback CPU/ONNX."],
            )

        import openvino as ov

        ov_version = getattr(ov, "__version__", "sconosciuta")
        devices: list[DeviceInfo] = []
        warnings: list[str] = []

        for raw_dev in core.available_devices:
            dev_key = raw_dev.split(".")[0].upper()
            if dev_key not in {"CPU", "GPU", "NPU"}:
                continue
            try:
                supported_props = set(core.get_property(raw_dev, "SUPPORTED_PROPERTIES"))
            except Exception:
                supported_props = set()
            full_name = dev_key
            arch = ""
            if "FULL_DEVICE_NAME" in supported_props:
                try:
                    full_name = str(core.get_property(raw_dev, "FULL_DEVICE_NAME"))
                except Exception:
                    pass
            if "DEVICE_ARCHITECTURE" in supported_props:
                try:
                    arch = str(core.get_property(raw_dev, "DEVICE_ARCHITECTURE"))
                except Exception:
                    pass
            bench_ms = self._microbenchmark_device(core, raw_dev) if run_microbenchmark else None
            notes = ""
            if run_microbenchmark and bench_ms is None:
                notes = "Compilazione test MatMul non supportata o in errore -> escluso dall'uso automatico."
                warnings.append(f"Dispositivo {raw_dev} ({full_name}): micro-benchmark fallito, fallback su CPU.")
            devices.append(
                DeviceInfo(
                    name=raw_dev,
                    full_name=full_name,
                    architecture=arch,
                    available=bench_ms is not None or not run_microbenchmark,
                    benchmark_ms=bench_ms,
                    notes=notes,
                )
            )

        if not any(d.name.startswith("CPU") for d in devices):
            devices.insert(0, DeviceInfo(name="CPU", full_name="CPU fallback", available=True))

        rec_emb = self._pick_best_device(devices, preferred_order=("GPU", "CPU", "NPU"))
        rec_llm = self._pick_best_device(devices, preferred_order=("GPU", "CPU", "NPU"))

        if avail_gb < 5.0:
            warnings.append(
                f"RAM libera limitata ({avail_gb:.1f} GB su {total_gb:.1f} GB): "
                "consigliata modalita VELOCE o IBRIDA con modello 4B."
            )

        return HardwareSnapshot(
            openvino_available=True,
            openvino_version=str(ov_version),
            total_ram_gb=total_gb,
            available_ram_gb=avail_gb,
            cpu_count_logical=cpu_threads,
            devices=devices,
            recommended_embedding_device=rec_emb,
            recommended_llm_device=rec_llm,
            warnings=warnings,
        )

    @staticmethod
    def _pick_best_device(devices: list[DeviceInfo], preferred_order: tuple[str, ...]) -> str:
        valid = [d for d in devices if d.available]
        if not valid:
            return "CPU"
        benched = [d for d in valid if d.benchmark_ms is not None]
        if benched:
            # Non presumiamo che NPU/GPU battano sempre la CPU: scegliamo il minore tempo misurato.
            fastest = min(benched, key=lambda d: d.benchmark_ms or float("inf"))
            return fastest.name
        for pref in preferred_order:
            for d in valid:
                if d.name == pref:
                    return d.name
        return "CPU"

    @staticmethod
    def _microbenchmark_device(core: Any, device: str) -> float | None:
        """Compila ed esegue una piccola moltiplicazione matriciale float16/float32 reale su OpenVINO."""
        try:
            import openvino as ov
            from openvino import opset13 as ops

            param_a = ops.parameter([1, 64, 256], np.float32, name="a")
            param_b = ops.parameter([1, 256, 256], np.float32, name="b")
            matmul = ops.matmul(param_a, param_b, transpose_a=False, transpose_b=False)
            model = ov.Model([matmul], [param_a, param_b], "microbench_matmul")
            compiled = core.compile_model(model, device)
            req = compiled.create_infer_request()
            rng = np.random.default_rng(42)
            a = rng.standard_normal((1, 64, 256), dtype=np.float32)
            b = rng.standard_normal((1, 256, 256), dtype=np.float32)
            # Warmup
            req.infer({"a": a, "b": b})
            t0 = time.perf_counter()
            for _ in range(5):
                req.infer({"a": a, "b": b})
            elapsed_ms = (time.perf_counter() - t0) * 1000.0 / 5.0
            return round(elapsed_ms, 3)
        except Exception as exc:
            logger.debug("Microbenchmark fallito su %s: %s", device, exc)
            return None

    def resolve_device_for_model(
        self,
        requested_device: str,
        *,
        supported_devices: list[str] | tuple[str, ...],
        snapshot: HardwareSnapshot | None = None,
        fallback_to_cpu: bool = True,
    ) -> tuple[str, list[str]]:
        """Risolve il dispositivo reale per un modello, applicando fallback sicuro verso CPU."""
        snap = snapshot or self.detect(run_microbenchmark=False)
        available_names = {d.name for d in snap.devices if d.available}
        req = (requested_device or "AUTO").upper()
        supported_set = {d.upper() for d in supported_devices}
        notes: list[str] = []

        if req == "AUTO":
            for cand in (snap.recommended_llm_device, "GPU", "CPU", "NPU"):
                if cand in available_names and cand in supported_set:
                    return cand, notes
            return "CPU", ["Nessun acceleratore compatibile rilevato: uso CPU."]

        if req not in available_names:
            msg = f"Dispositivo richiesto '{req}' non disponibile sul sistema; fallback su CPU."
            if fallback_to_cpu:
                notes.append(msg)
                return "CPU", notes
            raise RuntimeError(msg)

        if req not in supported_set:
            # es. Qwen3.5 su NPU o MiniLM su NPU
            fallback = "GPU" if ("GPU" in available_names and "GPU" in supported_set) else "CPU"
            msg = (
                f"Dispositivo '{req}' non compatibile con l'architettura/quantizzazione del modello "
                f"(supportati: {', '.join(sorted(supported_set))}); fallback automatico su {fallback}."
            )
            if fallback_to_cpu or fallback in supported_set:
                notes.append(msg)
                return fallback, notes
            raise RuntimeError(msg)

        return req, notes
