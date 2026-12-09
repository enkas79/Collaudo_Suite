"""Sottosistema AI ibrido locale OpenVINO per analisi tecnica anomalie Collaudo Suite."""
from __future__ import annotations

from .cache_manager import AICacheManager
from .config import (
    AIConfig,
    AIMode,
    DevicePreference,
    EmbeddingModelSpec,
    LLMModelSpec,
    load_ai_config,
    save_ai_config,
)
from .dictionary_manager import BretonDictionaryManager
from .hardware_detector import DeviceInfo, HardwareDetector
from .model_installer import (
    ModelInstallResult,
    ensure_configured_ai_models,
    ensure_embedding_installed,
    ensure_llm_installed,
    missing_ai_models,
)

__all__ = [
    "AICacheManager",
    "AIConfig",
    "AIMode",
    "BretonDictionaryManager",
    "DeviceInfo",
    "DevicePreference",
    "EmbeddingModelSpec",
    "HardwareDetector",
    "LLMModelSpec",
    "ModelInstallResult",
    "ensure_configured_ai_models",
    "ensure_embedding_installed",
    "ensure_llm_installed",
    "load_ai_config",
    "missing_ai_models",
    "save_ai_config",
]
