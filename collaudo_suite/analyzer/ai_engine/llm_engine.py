"""Motore 2: LLM locale tramite OpenVINO GenAI (Qwen3 / Qwen3.5) con fallback CPU e JSON validato."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from .cache_manager import NORMALIZATION_RULES_VERSION, AICacheManager, compute_model_fingerprint
from .config import AIConfig, LLMModelSpec
from .hardware_detector import HardwareDetector, HardwareSnapshot
from .prompts import (
    ANOMALY_SCHEMA,
    CLUSTER_VALIDATION_SCHEMA,
    PAIR_EVAL_SCHEMA,
    PROMPT_VERSION,
    build_anomaly_analysis_prompt,
    build_cluster_validation_prompt,
    build_error_anomaly_result,
    build_error_cluster_result,
    build_error_pair_result,
    build_executive_summary_prompt,
    build_pair_evaluation_prompt,
    extract_json_object,
    validate_anomaly_payload,
    validate_cluster_payload,
    validate_pair_payload,
)

logger = logging.getLogger(__name__)


class LocalLLMEngine:
    """Wrapper OpenVINO GenAI LLMPipeline completamente offline con validazione JSON."""

    def __init__(
        self,
        config: AIConfig,
        *,
        custom_model_dir: str = "",
        cache: AICacheManager | None = None,
        detector: HardwareDetector | None = None,
        snapshot: HardwareSnapshot | None = None,
        dictionary_sha256: str = "",
    ) -> None:
        self.config = config
        self.spec: LLMModelSpec = config.get_llm_spec()
        self.custom_model_dir = custom_model_dir
        self.cache = cache
        self.detector = detector or HardwareDetector()
        self.snapshot = snapshot
        self.dictionary_sha256 = dictionary_sha256
        self.model_dir: Path = config.resolve_llm_dir(self.spec.id, custom_model_dir)
        self.device_used: str = "CPU"
        self.warnings: list[str] = []
        self.calls_count: int = 0
        self._pipeline: Any = None

    def model_fingerprint(self) -> str:
        return compute_model_fingerprint(self.model_dir, "openvino_genai")

    def _inference_cache_params(self, max_new_tokens: int) -> dict[str, Any]:
        return {
            "max_new_tokens": int(max_new_tokens),
            "disable_thinking": bool(self.spec.disable_thinking),
            "temperature": 0.0,
            "repetition_penalty": 1.05,
        }

    def model_ready(self) -> tuple[bool, str]:
        d = self.model_dir
        xml_ok = (d / "openvino_model.xml").is_file()
        bin_ok = (d / "openvino_model.bin").is_file()
        tok_ok = (d / "openvino_tokenizer.xml").is_file()
        if xml_ok and bin_ok and tok_ok:
            return True, "OK"
        missing = [
            n
            for n, ok in (
                ("openvino_model.xml", xml_ok),
                ("openvino_model.bin", bin_ok),
                ("openvino_tokenizer.xml", tok_ok),
            )
            if not ok
        ]
        return False, (
            f"Modello LLM '{self.spec.display_name}' non trovato in {d} "
            f"(mancano: {', '.join(missing)}). Eseguire tools/setup_ai_models.py --download {self.spec.id}."
        )

    def _check_ram_headroom(self) -> None:
        avail_mb = psutil.virtual_memory().available / (1024 * 1024)
        if avail_mb < self.spec.estimated_ram_mb * 0.65:
            self.warnings.append(
                f"RAM libera ridotta ({avail_mb:.0f} MB) rispetto al fabbisogno stimato di "
                f"{self.spec.display_name} ({self.spec.estimated_ram_mb} MB)."
            )

    def load(self) -> None:
        if self._pipeline is not None:
            return
        ok, msg = self.model_ready()
        if not ok:
            raise ValueError(msg)
        self._check_ram_headroom()

        device, notes = self.detector.resolve_device_for_model(
            self.config.device,
            supported_devices=self.spec.supported_devices,
            snapshot=self.snapshot,
            fallback_to_cpu=self.config.fallback_to_cpu,
        )
        self.warnings.extend(notes)

        try:
            self._pipeline = self._build_pipeline(device)
            self.device_used = device
        except Exception as exc:
            if device != "CPU" and self.config.fallback_to_cpu:
                warn = (
                    f"Inizializzazione LLM '{self.spec.id}' su {device} fallita ({exc}); "
                    "fallback automatico su CPU."
                )
                logger.warning(warn)
                self.warnings.append(warn)
                self._pipeline = self._build_pipeline("CPU")
                self.device_used = "CPU"
            else:
                raise

    def _build_pipeline(self, device: str) -> Any:
        import openvino_genai as ov_genai

        pipe_cfg: dict[str, Any] = {}
        if device == "NPU":
            # Configurazione statica conservativa richiesta dal plugin NPU per KV cache.
            pipe_cfg.update({"MAX_PROMPT_LEN": 1024, "MIN_RESPONSE_LEN": 256})
        elif device == "CPU":
            pipe_cfg["INFERENCE_NUM_THREADS"] = int(self.config.threads)
        return ov_genai.LLMPipeline(str(self.model_dir), device, pipe_cfg)

    def _generate_raw(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_new_tokens: int | None = None,
        timeout_sec: float | None = None,
        check_stop: Callable[[], None] = lambda: None,
    ) -> str:
        check_stop()
        self.load()
        import openvino_genai as ov_genai

        cfg = ov_genai.GenerationConfig()
        cfg.max_new_tokens = int(max_new_tokens or self.spec.max_new_tokens)
        cfg.do_sample = False
        cfg.temperature = 0.0
        cfg.repetition_penalty = 1.05
        cfg.apply_chat_template = True

        effective_prompt = f"/no_think\n{prompt}" if self.spec.disable_thinking else prompt

        if json_schema is not None and hasattr(ov_genai, "StructuredOutputConfig"):
            try:
                cfg.structured_output_config = ov_genai.StructuredOutputConfig(
                    json_schema=json.dumps(json_schema, ensure_ascii=False)
                )
            except Exception:
                pass

        limit_sec = float(
            timeout_sec if timeout_sec is not None else getattr(self.config, "llm_timeout_sec", 45.0) or 45.0
        )
        deadline = time.monotonic() + max(0.05, limit_sec)
        stopped = {"flag": False}
        timed_out = {"flag": False}

        def _streamer(_token: str) -> int:
            try:
                check_stop()
            except Exception:
                stopped["flag"] = True
                return 1  # StreamingStatus.STOP
            if time.monotonic() > deadline:
                timed_out["flag"] = True
                return 1  # StreamingStatus.STOP
            return 0  # StreamingStatus.RUNNING

        self.calls_count += 1
        try:
            result = self._pipeline.generate(effective_prompt, cfg, streamer=_streamer)
        except Exception:
            if stopped["flag"]:
                check_stop()
            if timed_out["flag"]:
                raise TimeoutError(f"Timeout generazione LLM superato ({limit_sec:.1f}s).") from None
            # Riprova senza structured_output_config se il backend/device non lo gradisce
            if json_schema is not None:
                cfg.structured_output_config = None
                result = self._pipeline.generate(effective_prompt, cfg, streamer=_streamer)
            else:
                raise
        check_stop()
        if timed_out["flag"]:
            raise TimeoutError(f"Timeout generazione LLM superato ({limit_sec:.1f}s).")
        if hasattr(result, "texts") and result.texts:
            return str(result.texts[0])
        return str(result)

    def analyze_anomaly(
        self,
        original_text: str,
        normalized_text: str,
        dict_context: dict[str, Any],
        *,
        check_stop: Callable[[], None] = lambda: None,
    ) -> dict[str, Any]:
        payload = {"orig": original_text, "norm": normalized_text, "ctx": dict_context}
        ckey = ""
        if self.cache is not None and self.cache.enabled:
            ckey = self.cache.make_llm_key(
                "anomaly",
                payload,
                model_id=self.spec.id,
                dictionary_sha256=self.dictionary_sha256,
                prompt_version=PROMPT_VERSION,
                model_fingerprint=self.model_fingerprint(),
                inference_params=self._inference_cache_params(int(self.spec.max_new_tokens)),
                normalization_version=NORMALIZATION_RULES_VERSION,
            )
            cached = self.cache.get_llm(ckey)
            if cached is not None:
                return cached

        prompt = build_anomaly_analysis_prompt(original_text, normalized_text, dict_context)
        try:
            raw = self._generate_raw(prompt, json_schema=ANOMALY_SCHEMA, check_stop=check_stop)
        except Exception as exc:
            if exc.__class__.__name__ in {"AnalysisCancelled", "InterruptedError"}:
                raise
            reason = f"Errore/timeout analisi anomalia LLM: {exc}"
            self.warnings.append(reason)
            return build_error_anomaly_result(original_text, reason)
        validated = validate_anomaly_payload(extract_json_object(raw), original_text)
        if not validated.get("valid_json"):
            self.warnings.append(f"Risposta LLM anomalia non valida ({validated.get('error_reason', '')}).")
        elif self.cache is not None and self.cache.enabled and ckey:
            self.cache.put_llm(ckey, model_id=self.spec.id, task_type="anomaly", payload=validated)
        return validated

    def evaluate_pair(
        self,
        text_a: str,
        norm_a: str,
        text_b: str,
        norm_b: str,
        dict_context: dict[str, Any],
        similarity_score: float,
        *,
        check_stop: Callable[[], None] = lambda: None,
    ) -> dict[str, Any]:
        ordered = sorted([(text_a, norm_a), (text_b, norm_b)], key=lambda item: item[0])
        payload = {
            "a": ordered[0],
            "b": ordered[1],
            "ctx": dict_context,
            "score": round(similarity_score, 1),
        }
        ckey = ""
        if self.cache is not None and self.cache.enabled:
            ckey = self.cache.make_llm_key(
                "pair",
                payload,
                model_id=self.spec.id,
                dictionary_sha256=self.dictionary_sha256,
                prompt_version=PROMPT_VERSION,
                model_fingerprint=self.model_fingerprint(),
                inference_params=self._inference_cache_params(220),
                normalization_version=NORMALIZATION_RULES_VERSION,
            )
            cached = self.cache.get_llm(ckey)
            if cached is not None:
                return cached

        prompt = build_pair_evaluation_prompt(text_a, norm_a, text_b, norm_b, dict_context, similarity_score)
        try:
            raw = self._generate_raw(prompt, json_schema=PAIR_EVAL_SCHEMA, max_new_tokens=220, check_stop=check_stop)
        except Exception as exc:
            if exc.__class__.__name__ in {"AnalysisCancelled", "InterruptedError"}:
                raise
            reason = f"Errore/timeout valutazione coppia LLM: {exc}"
            self.warnings.append(reason)
            return build_error_pair_result(reason)
        validated = validate_pair_payload(extract_json_object(raw))
        if not validated.get("valid_json"):
            self.warnings.append(f"Risposta LLM coppia non valida ({validated.get('error_reason', '')}).")
        elif self.cache is not None and self.cache.enabled and ckey:
            self.cache.put_llm(ckey, model_id=self.spec.id, task_type="pair", payload=validated)
        return validated

    def validate_cluster(
        self,
        representative_text: str,
        member_texts: list[str],
        dict_context: dict[str, Any],
        *,
        check_stop: Callable[[], None] = lambda: None,
    ) -> dict[str, Any]:
        payload = {"rep": representative_text, "members": sorted(set(member_texts))[:10], "ctx": dict_context}
        ckey = ""
        if self.cache is not None and self.cache.enabled:
            ckey = self.cache.make_llm_key(
                "cluster",
                payload,
                model_id=self.spec.id,
                dictionary_sha256=self.dictionary_sha256,
                prompt_version=PROMPT_VERSION,
                model_fingerprint=self.model_fingerprint(),
                inference_params=self._inference_cache_params(260),
                normalization_version=NORMALIZATION_RULES_VERSION,
            )
            cached = self.cache.get_llm(ckey)
            if cached is not None:
                return cached

        prompt = build_cluster_validation_prompt(representative_text, member_texts, dict_context)
        try:
            raw = self._generate_raw(prompt, json_schema=CLUSTER_VALIDATION_SCHEMA, max_new_tokens=260, check_stop=check_stop)
        except Exception as exc:
            if exc.__class__.__name__ in {"AnalysisCancelled", "InterruptedError"}:
                raise
            reason = f"Errore/timeout validazione gruppo LLM: {exc}"
            self.warnings.append(reason)
            return build_error_cluster_result(representative_text, reason)
        validated = validate_cluster_payload(extract_json_object(raw), representative_text)
        if not validated.get("valid_json"):
            self.warnings.append(f"Risposta LLM gruppo non valida ({validated.get('error_reason', '')}).")
        elif self.cache is not None and self.cache.enabled and ckey:
            self.cache.put_llm(ckey, model_id=self.spec.id, task_type="cluster", payload=validated)
        return validated

    def summarize_report(
        self,
        top_groups: list[dict[str, Any]],
        *,
        check_stop: Callable[[], None] = lambda: None,
    ) -> str:
        if not top_groups:
            return ""
        ckey = ""
        if self.cache is not None and self.cache.enabled:
            ckey = self.cache.make_llm_key(
                "summary",
                top_groups[:12],
                model_id=self.spec.id,
                dictionary_sha256=self.dictionary_sha256,
                prompt_version=PROMPT_VERSION,
                model_fingerprint=self.model_fingerprint(),
                inference_params=self._inference_cache_params(320),
                normalization_version=NORMALIZATION_RULES_VERSION,
            )
            cached = self.cache.get_llm(ckey)
            if cached is not None and isinstance(cached.get("summary_text"), str):
                return cached["summary_text"]

        prompt = build_executive_summary_prompt(top_groups)
        raw = self._generate_raw(prompt, json_schema=None, max_new_tokens=320, check_stop=check_stop)
        text = raw.split("</think>")[-1].strip()
        if self.cache is not None and self.cache.enabled and ckey and text:
            self.cache.put_llm(ckey, model_id=self.spec.id, task_type="summary", payload={"summary_text": text})
        return text

    def release(self) -> None:
        self._pipeline = None
        time.sleep(0.01)
