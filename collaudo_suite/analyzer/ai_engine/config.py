"""Configurazione centralizzata dei modelli AI, licenze, dispositivi e soglie."""
from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..memory import data_dir

SEED_AI_CONFIG = Path(__file__).resolve().parents[2] / "assets" / "ai_config.json"


def _is_dir_writable(path: Path) -> bool:
    """Verifica con un singolo tentativo atomico se la directory (o il suo antenato) è scrivibile.

    Evita ``tempfile.mkstemp`` perché su Windows + Python 3.11 ritenta fino a
    ``TMP_MAX`` volte su ``PermissionError`` quando l'ACL nega la scrittura (es. Program Files).
    """
    target = Path(path)
    if target.exists():
        if not target.is_dir():
            return False
        probe = target / f".write_probe_{os.getpid()}_{uuid.uuid4().hex[:10]}"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(str(probe), flags, 0o600)
        except OSError:
            return False
        try:
            os.close(fd)
        finally:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
        return True
    probe_parent = target.parent
    while not probe_parent.exists() and probe_parent != probe_parent.parent:
        probe_parent = probe_parent.parent
    if not probe_parent.exists() or not probe_parent.is_dir():
        return False
    return _is_dir_writable(probe_parent)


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
    auto_download_models: bool = True
    device: str = DevicePreference.AUTO.value
    similarity_threshold: int = 75
    classification_threshold: int = 70
    threads: int = 4
    batch_size: int = 16
    max_ram_gb: float = 12.0
    fallback_to_cpu: bool = True
    enable_cache: bool = True
    cache_max_mb: int = 512
    max_llm_pairs_hybrid: int = 80
    max_llm_clusters_hybrid: int = 40
    llm_timeout_sec: float = 45.0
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

    def candidate_models_roots(self) -> list[Path]:
        """Restituisce in ordine di priorità le radici possibili per i modelli locali."""
        configured = Path(self.models_dir or "models").expanduser()
        if configured.is_absolute():
            return [configured]
        if getattr(sys, "frozen", False):
            return [
                Path(sys.executable).resolve().parent / configured,
                data_dir() / configured,
            ]
        return [
            Path(__file__).resolve().parents[3] / configured,
            data_dir() / configured,
        ]

    def resolve_models_root(self) -> Path:
        """Individua la directory radice dei modelli locali (sviluppo, exe PyInstaller o AppData)."""
        candidates = self.candidate_models_roots()
        for cand in candidates:
            if cand.exists():
                return cand
        return candidates[0]

    def resolve_writable_models_root(self) -> Path:
        """Individua la directory radice scrivibile dove scaricare/installare i modelli AI."""
        candidates = self.candidate_models_roots()
        for cand in candidates:
            if _is_dir_writable(cand):
                return cand
        return data_dir() / Path(self.models_dir or "models")

    def is_embedding_dir_ready(self, model_id: str | None = None, directory: Path | None = None) -> bool:
        spec = self.get_embedding_spec(model_id)
        d = directory if directory is not None else self.resolve_embedding_dir(spec.id)
        if spec.backend == "onnx":
            return (d / "model_quint8_avx2.onnx").is_file() and (d / "tokenizer.json").is_file()
        xml_ok = (d / "openvino_model.xml").is_file()
        bin_ok = (d / "openvino_model.bin").is_file()
        tok_ok = (d / "openvino_tokenizer.xml").is_file() or (d / "tokenizer.json").is_file()
        return xml_ok and bin_ok and tok_ok

    def is_llm_dir_ready(self, model_id: str | None = None, directory: Path | None = None) -> bool:
        spec = self.get_llm_spec(model_id)
        d = directory if directory is not None else self.resolve_llm_dir(spec.id)
        return (
            (d / "openvino_model.xml").is_file()
            and (d / "openvino_model.bin").is_file()
            and (d / "openvino_tokenizer.xml").is_file()
        )

    def resolve_embedding_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_embedding_spec(model_id)
        candidates = [root / spec.local_subdir for root in self.candidate_models_roots()]
        for cand in candidates:
            if self.is_embedding_dir_ready(spec.id, cand):
                return cand
        for cand in candidates:
            if cand.exists() and _is_dir_writable(cand):
                return cand
        return self.resolve_embedding_install_dir(spec.id)

    def resolve_llm_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_llm_spec(model_id)
        candidates = [root / spec.local_subdir for root in self.candidate_models_roots()]
        for cand in candidates:
            if self.is_llm_dir_ready(spec.id, cand):
                return cand
        for cand in candidates:
            if cand.exists() and _is_dir_writable(cand):
                return cand
        return self.resolve_llm_install_dir(spec.id)

    def resolve_embedding_install_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_embedding_spec(model_id)
        for root in self.candidate_models_roots():
            cand = root / spec.local_subdir
            if self.is_embedding_dir_ready(spec.id, cand):
                return cand
        return self.resolve_writable_models_root() / spec.local_subdir

    def resolve_llm_install_dir(self, model_id: str | None = None, custom_dir: str = "") -> Path:
        if custom_dir and custom_dir.strip():
            return Path(custom_dir).expanduser()
        spec = self.get_llm_spec(model_id)
        for root in self.candidate_models_roots():
            cand = root / spec.local_subdir
            if self.is_llm_dir_ready(spec.id, cand):
                return cand
        return self.resolve_writable_models_root() / spec.local_subdir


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
        auto_download_models=bool(merged.get("auto_download_models", True)),
        device=device,
        similarity_threshold=max(0, min(100, int(merged.get("similarity_threshold", 75)))),
        classification_threshold=max(0, min(100, int(merged.get("classification_threshold", 70)))),
        threads=max(1, min(16, int(merged.get("threads", 4)))),
        batch_size=max(1, min(128, int(merged.get("batch_size", 16)))),
        max_ram_gb=max(2.0, float(merged.get("max_ram_gb", 12.0))),
        fallback_to_cpu=bool(merged.get("fallback_to_cpu", True)),
        enable_cache=bool(merged.get("enable_cache", True)),
        cache_max_mb=max(16, int(merged.get("cache_max_mb", 512))),
        max_llm_pairs_hybrid=max(5, int(merged.get("max_llm_pairs_hybrid", 80))),
        max_llm_clusters_hybrid=max(5, int(merged.get("max_llm_clusters_hybrid", 40))),
        llm_timeout_sec=max(5.0, float(merged.get("llm_timeout_sec", 45.0))),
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
