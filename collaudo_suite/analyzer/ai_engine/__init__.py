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
    "load_ai_config",
    "save_ai_config",
]
