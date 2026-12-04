"""Configurazione centralizzata dei modelli AI, licenze, dispositivi e soglie."""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..memory import data_dir

SEED_AI_CONFIG = Path(__file__).resolve().parents[2] / "assets" / "ai_config.json"


class AIMode(StrEnum):
    """Modalità operative del motore AI ibrido."""

    VELOCE = "VELOCE"
    IBRIDA = "IBRIDA"
    APPROFONDITA = "APPROFONDITA"


class DevicePreference(StrEnum):
    """Selezione dispositivo hardware Intel OpenVINO."""

    AUTO = "AUTO"
    CPU = "CPU"
    GPU = "GPU"
    NPU = "NPU"


@dataclass(slots=True)
class EmbeddingModelSpec:
    id: str
    display_name: str
    hf_repo: str
    backend: str  # onnx | openvino_genai | openvino_ir
    local_subdir: str
    dimensions: int
    calibrated_threshold: int
    max_length: int = 256
    pooling: str = "MEAN"
    padding_side: str = "right"
    query_prefix: str = ""
    document_prefix: str = ""
    license: str = "Apache-2.0"
    estimated_ram_mb: int = 512
    npu_supported: bool = False
    gpu_supported: bool = True


@dataclass(slots=True)
class LLMModelSpec:
    id: str
    display_name: str
    hf_repo: str
    local_subdir: str
    license: str = "Apache-2.0"
    estimated_ram_mb: int = 3100
    max_new_tokens: int = 384
    disable_thinking: bool = True
    supported_devices: list[str] = field(default_factory=lambda: ["CPU", "GPU"])
    preferred_device: str = "GPU"


@dataclass(slots=True)
class AIConfig:
    active_mode: str = AIMode.IBRIDA.value
    embedding_model: str = "qwen3_embedding_0_6b"
    llm_model: str = "qwen3_4b_int4"
    llm_enabled: bool = True
    device: str = DevicePreference.AUTO.value
    similarity_threshold: int = 75
    classification_threshold: int = 70
    threads: int = 4
    batch_size: int = 16
    max_ram_gb: float = 12.0
    fallback_to_cpu: bool = True
    enable_cache: bool = True
    max_llm_pairs_hybrid: int = 80
    max_llm_clusters_hybrid: int = 40
    uncertainty_margin_low: float = 15.0
    uncertainty_margin_high: float = 8.0
    models_dir: str = "models"
    embedding_models: dict[str, EmbeddingModelSpec] = field(default_factory=dict)
    llm_models: dict[str, LLMModelSpec] = field(default_factory=dict)

    def get_embedding_spec(self, model_id: str | None = None) -> EmbeddingModelSpec:
        key = model_id or self.embedding_model
        if key not in self.embedding_models:
            raise ValueError(f"Modello di embedding non supportato: {key}")
        return self.embedding_models[key]

    def get_llm_spec(self, model_id: str | None = None) -> LLMModelSpec:
        key = model_id or self.llm_model
        if key not in self.llm_models:
            raise ValueError(f"Modello LLM non supportato: {key}")
        return self.llm_models[key]

    def resolve_models_root(self) -> Path:
        """Individua la directory radice dei modelli locali (sviluppo, exe PyInstaller o AppData)."""
        configured = Path(self.models_dir or "models").expanduser()
        if configured.is_absolute():
            return configured
        candidates: list[Path] = []
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).resolve().parent / configured)
            candidates.append(data_dir() / configured)
        else:
            candidates.append(Path(__file__).resolve().parents[3] / configured)
            candidates.append(data_dir() / configured)
        for cand in candidates:
            if cand.exists():
                return cand
        return candidates[0]

    def resolve_embedding_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_embedding_spec(model_id)
        root = self.resolve_models_root()
        direct = root / spec.local_subdir
        if direct.exists():
            return direct
        fallback = data_dir() / "models" / spec.local_subdir
        return fallback if fallback.exists() else direct

    def resolve_llm_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_llm_spec(model_id)
        root = self.resolve_models_root()
        direct = root / spec.local_subdir
        if direct.exists():
            return direct
        fallback = data_dir() / "models" / spec.local_subdir
        return fallback if fallback.exists() else direct


def _default_catalog_data() -> dict[str, Any]:
    return json.loads(SEED_AI_CONFIG.read_text(encoding="utf-8"))


def default_user_config_path() -> Path:
    return data_dir() / "ai_config.json"


def project_config_path() -> Path:
    return Path(__file__).resolve().parents[3] / "config" / "ai_config.json"


def load_ai_config(path: str | Path | None = None) -> AIConfig:
    """Carica configurazione AI unendo il catalogo di base con eventuali override utente."""
    base = _default_catalog_data()
    override_paths: list[Path] = []
    if path is not None:
        override_paths.append(Path(path).expanduser())
    else:
        proj_cfg = project_config_path()
        if proj_cfg.is_file():
            override_paths.append(proj_cfg)
        usr_cfg = default_user_config_path()
        if usr_cfg.is_file():
            override_paths.append(usr_cfg)

    merged = dict(base)
    for ov_path in override_paths:
        if not ov_path.is_file():
            continue
        try:
            payload = json.loads(ov_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(payload, dict):
            for k, v in payload.items():
                if k not in {"embedding_models", "llm_models"}:
                    merged[k] = v

    emb_specs = {
        k: EmbeddingModelSpec(**v)
        for k, v in merged.get("embedding_models", base["embedding_models"]).items()
    }
    llm_specs = {
        k: LLMModelSpec(**v)
        for k, v in merged.get("llm_models", base["llm_models"]).items()
    }
    mode = str(merged.get("active_mode", AIMode.IBRIDA.value)).upper()
    if mode not in {m.value for m in AIMode}:
        mode = AIMode.IBRIDA.value
    device = str(merged.get("device", DevicePreference.AUTO.value)).upper()
    if device not in {d.value for d in DevicePreference}:
        device = DevicePreference.AUTO.value

    return AIConfig(
        active_mode=mode,
        embedding_model=str(merged.get("embedding_model", "qwen3_embedding_0_6b")),
        llm_model=str(merged.get("llm_model", "qwen3_4b_int4")),
        llm_enabled=bool(merged.get("llm_enabled", True)),
        device=device,
        similarity_threshold=max(0, min(100, int(merged.get("similarity_threshold", 75)))),
        classification_threshold=max(0, min(100, int(merged.get("classification_threshold", 70)))),
        threads=max(1, min(16, int(merged.get("threads", 4)))),
        batch_size=max(1, min(128, int(merged.get("batch_size", 16)))),
        max_ram_gb=max(2.0, float(merged.get("max_ram_gb", 12.0))),
        fallback_to_cpu=bool(merged.get("fallback_to_cpu", True)),
        enable_cache=bool(merged.get("enable_cache", True)),
        max_llm_pairs_hybrid=max(5, int(merged.get("max_llm_pairs_hybrid", 80))),
        max_llm_clusters_hybrid=max(5, int(merged.get("max_llm_clusters_hybrid", 40))),
        uncertainty_margin_low=float(merged.get("uncertainty_margin_low", 15.0)),
        uncertainty_margin_high=float(merged.get("uncertainty_margin_high", 8.0)),
        models_dir=str(merged.get("models_dir", "models")),
        embedding_models=emb_specs,
        llm_models=llm_specs,
    )


def save_ai_config(config: AIConfig, path: str | Path | None = None) -> Path:
    """Salva le preferenze AI dell'utente senza duplicare inutilmente il catalogo statico."""
    target = Path(path).expanduser() if path else default_user_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = asdict(config)
    raw["schema"] = 1
    target.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
