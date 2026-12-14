"""Motore 1: embedding semantici multi-modello (ONNX MiniLM + OpenVINO)."""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from .cache_manager import NORMALIZATION_RULES_VERSION, AICacheManager, compute_model_fingerprint
from .config import AIConfig, EmbeddingModelSpec
from .hardware_detector import HardwareDetector, HardwareSnapshot

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class EmbeddingRunInfo:
    model_id: str
    display_name: str
    backend: str
    device_used: str
    dimensions: int
    license: str
    calibrated_threshold: int
    cache_hits: int = 0
    cache_misses: int = 0
    elapsed_sec: float = 0.0
    effective_batch_size: int = 16
    warnings: list[str] | None = None


class UnifiedEmbeddingEngine:
    """Wrapper unificato per ONNX Legacy e modelli di embedding OpenVINO."""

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
        self.spec: EmbeddingModelSpec = config.get_embedding_spec()
        self.custom_model_dir = custom_model_dir
        self.cache = cache
        self.detector = detector or HardwareDetector()
        self.snapshot = snapshot
        self.dictionary_sha256 = dictionary_sha256
        self.warnings: list[str] = []
        self.device_used: str = "CPU"
        self.model_dir: Path = config.resolve_embedding_dir(self.spec.id, custom_model_dir)
        self._onnx_encoder: Any = None
        self._ov_genai_pipe: Any = None
        self._ov_compiled: Any = None
        self._ov_input_names: set[str] = set()
        self._hf_tokenizer: Any = None

    def model_fingerprint(self) -> str:
        return compute_model_fingerprint(self.model_dir, self.spec.backend)

    def _inference_cache_params(self) -> dict[str, Any]:
        return {
            "backend": self.spec.backend,
            "max_length": self.spec.max_length,
            "pooling": self.spec.pooling,
            "padding_side": self.spec.padding_side,
            "query_prefix": self.spec.query_prefix,
            "document_prefix": self.spec.document_prefix,
            "dimensions": self.spec.dimensions,
        }

    def effective_batch_size(self) -> int:
        configured = max(1, int(self.config.batch_size))
        try:
            avail_mb = psutil.virtual_memory().available / (1024 * 1024)
            rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
        except Exception:
            return configured
        budget_mb = max(2.0, float(self.config.max_ram_gb)) * 1024.0
        remaining_budget_mb = budget_mb - rss_mb
        if avail_mb < 512.0 or remaining_budget_mb < 256.0:
            reduced = min(configured, 2)
        elif avail_mb < 1200.0 or remaining_budget_mb < 768.0:
            reduced = min(configured, 4)
        elif avail_mb < 2048.0 or remaining_budget_mb < 1536.0:
            reduced = min(configured, 8)
        else:
            reduced = configured
        if reduced < configured:
            msg = (
                f"Batch embedding ridotto dinamicamente da {configured} a {reduced} "
                f"per vincolo RAM (libera: {avail_mb:.0f} MB, budget residuo: {max(0.0, remaining_budget_mb):.0f} MB)."
            )
            if msg not in self.warnings:
                self.warnings.append(msg)
        return reduced

    def model_ready(self) -> tuple[bool, str]:
        """Verifica presenza offline dei pesi necessari senza avviare inferenza."""
        d = self.model_dir
        if self.spec.backend == "onnx":
            from ..semantic import MODEL_FILE

            missing = [n for n in (MODEL_FILE, "tokenizer.json") if not (d / n).is_file()]
            if missing:
                return False, f"Modello ONNX incompleto in {d}: mancano {', '.join(missing)}"
            return True, "OK"

        xml_ok = (d / "openvino_model.xml").is_file()
        bin_ok = (d / "openvino_model.bin").is_file()
        tok_ok = (d / "openvino_tokenizer.xml").is_file() or (d / "tokenizer.json").is_file()
        if xml_ok and bin_ok and tok_ok:
            return True, "OK"
        missing = []
        if not xml_ok:
            missing.append("openvino_model.xml")
        if not bin_ok:
            missing.append("openvino_model.bin")
        if not tok_ok:
            missing.append("openvino_tokenizer.xml o tokenizer.json")
        return False, (
            f"Modello OpenVINO '{self.spec.display_name}' non presente in {d} "
            f"(mancano: {', '.join(missing)}). Eseguire tools/setup_ai_models.py --download {self.spec.id}."
        )

    def _resolve_device(self) -> str:
        supported = ["CPU"]
        if self.spec.gpu_supported:
            supported.append("GPU")
        if self.spec.npu_supported:
            supported.append("NPU")
        dev, notes = self.detector.resolve_device_for_model(
            self.config.device,
            supported_devices=supported,
            snapshot=self.snapshot,
            fallback_to_cpu=self.config.fallback_to_cpu,
        )
        self.warnings.extend(notes)
        return dev

    def load(self) -> None:
        if self._onnx_encoder is not None or self._ov_genai_pipe is not None or self._ov_compiled is not None:
            return
        ok, msg = self.model_ready()
        if not ok:
            raise ValueError(msg)

        if self.spec.backend == "onnx":
            from ..semantic import LocalEncoder

            self._onnx_encoder = LocalEncoder(str(self.model_dir))
            self.device_used = "CPU"
            return

        target_device = self._resolve_device()
        try:
            self._load_openvino_backend(target_device)
            self.device_used = target_device
        except Exception as exc:
            if target_device != "CPU" and self.config.fallback_to_cpu:
                warn = (
                    f"Caricamento embedding '{self.spec.id}' fallito su {target_device} ({exc}); "
                    "eseguito fallback automatico su CPU."
                )
                logger.warning(warn)
                self.warnings.append(warn)
                self._load_openvino_backend("CPU")
                self.device_used = "CPU"
            else:
                raise

    def _load_openvino_backend(self, device: str) -> None:
        has_ov_tokenizer = (self.model_dir / "openvino_tokenizer.xml").is_file()
        props: dict[str, Any] = {}
        if device == "CPU":
            props["INFERENCE_NUM_THREADS"] = int(self.config.threads)

        if has_ov_tokenizer:
            try:
                import openvino_genai as ov_genai

                cfg = ov_genai.TextEmbeddingPipeline.Config()
                cfg.max_length = int(self.spec.max_length)
                cfg.normalize = True
                cfg.padding_side = self.spec.padding_side
                pooling_map = {
                    "MEAN": ov_genai.TextEmbeddingPipeline.PoolingType.MEAN,
                    "CLS": ov_genai.TextEmbeddingPipeline.PoolingType.CLS,
                    "LAST_TOKEN": ov_genai.TextEmbeddingPipeline.PoolingType.LAST_TOKEN,
                }
                cfg.pooling_type = pooling_map.get(self.spec.pooling.upper(), ov_genai.TextEmbeddingPipeline.PoolingType.MEAN)
                if self.spec.query_prefix:
                    cfg.query_instruction = self.spec.query_prefix
                if self.spec.document_prefix:
                    cfg.embed_instruction = self.spec.document_prefix
                self._ov_genai_pipe = ov_genai.TextEmbeddingPipeline(str(self.model_dir), device, cfg, **props)
                return
            except Exception as exc:
                if not (self.model_dir / "tokenizer.json").is_file():
                    raise RuntimeError(f"Errore TextEmbeddingPipeline su {device}: {exc}") from exc
                logger.info("Fallback a openvino.Core + tokenizer.json per %s: %s", self.spec.id, exc)

        # Fallback: openvino.Core + tokenizers.Tokenizer
        import openvino as ov
        from tokenizers import Tokenizer

        tok_file = self.model_dir / "tokenizer.json"
        if not tok_file.is_file():
            raise ValueError(f"tokenizer.json assente in {self.model_dir}")
        self._hf_tokenizer = Tokenizer.from_file(str(tok_file))
        pad_id = self._hf_tokenizer.token_to_id("<pad>")
        if pad_id is None:
            pad_id = self._hf_tokenizer.token_to_id("[PAD]") or 0
        pad_tok = self._hf_tokenizer.id_to_token(pad_id) or "<pad>"
        self._hf_tokenizer.enable_truncation(max_length=self.spec.max_length)
        self._hf_tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_tok)

        core = self.detector._get_core() or ov.Core()
        model = core.read_model(str(self.model_dir / "openvino_model.xml"))
        self._ov_compiled = core.compile_model(model, device, props)
        self._ov_input_names = {inp.get_any_name() for inp in self._ov_compiled.inputs}

    def encode(
        self,
        texts: list[str],
        *,
        is_query: bool = False,
        check_stop: Callable[[], None] = lambda: None,
        update_progress: Callable[[int], None] = lambda _n: None,
    ) -> tuple[np.ndarray, EmbeddingRunInfo]:
        t0 = time.perf_counter()
        eff_batch = self.effective_batch_size()
        if not texts:
            return np.empty((0, self.spec.dimensions), dtype=np.float32), EmbeddingRunInfo(
                model_id=self.spec.id,
                display_name=self.spec.display_name,
                backend=self.spec.backend,
                device_used=self.device_used,
                dimensions=self.spec.dimensions,
                license=self.spec.license,
                calibrated_threshold=self.spec.calibrated_threshold,
                effective_batch_size=eff_batch,
                warnings=self.warnings.copy(),
            )

        unique_texts = list(dict.fromkeys(texts))
        keys_by_text: dict[str, str] = {}
        cached_vecs: dict[str, np.ndarray] = {}
        missing_texts: list[str] = unique_texts
        fp = self.model_fingerprint()
        inf_params = self._inference_cache_params()

        if self.cache is not None and self.cache.enabled:
            keys_by_text = {
                t: self.cache.make_embedding_key(
                    t,
                    model_id=self.spec.id,
                    dictionary_sha256=self.dictionary_sha256,
                    is_query=is_query,
                    model_fingerprint=fp,
                    inference_params=inf_params,
                    normalization_version=NORMALIZATION_RULES_VERSION,
                )
                for t in unique_texts
            }
            found = self.cache.get_embeddings_batch(list(keys_by_text.values()), expected_dim=self.spec.dimensions)
            cached_vecs = {t: found[k] for t, k in keys_by_text.items() if k in found}
            missing_texts = [t for t in unique_texts if t not in cached_vecs]

        hits = len(unique_texts) - len(missing_texts)
        misses = len(missing_texts)

        computed_vecs: dict[str, np.ndarray] = {}
        if missing_texts:
            self.load()
            arr = self._encode_uncached(
                missing_texts,
                is_query=is_query,
                batch_sz=eff_batch,
                check_stop=check_stop,
                update_progress=update_progress,
            )
            to_store: list[tuple[str, str, np.ndarray]] = []
            for idx, txt in enumerate(missing_texts):
                vec = np.asarray(arr[idx], dtype=np.float32)
                computed_vecs[txt] = vec
                if self.cache is not None and self.cache.enabled:
                    to_store.append((keys_by_text[txt], self.spec.id, vec))
            if self.cache is not None and to_store:
                self.cache.put_embeddings_batch(to_store)
        else:
            update_progress(len(unique_texts))

        ordered = [cached_vecs[t] if t in cached_vecs else computed_vecs[t] for t in texts]
        matrix = np.vstack(ordered).astype(np.float32)
        elapsed = round(time.perf_counter() - t0, 3)

        return matrix, EmbeddingRunInfo(
            model_id=self.spec.id,
            display_name=self.spec.display_name,
            backend=self.spec.backend,
            device_used=self.device_used,
            dimensions=int(matrix.shape[1]),
            license=self.spec.license,
            calibrated_threshold=self.spec.calibrated_threshold,
            cache_hits=hits,
            cache_misses=misses,
            elapsed_sec=elapsed,
            effective_batch_size=eff_batch,
            warnings=self.warnings.copy(),
        )

    def _encode_uncached(
        self,
        texts: list[str],
        *,
        is_query: bool,
        batch_sz: int | None = None,
        check_stop: Callable[[], None],
        update_progress: Callable[[int], None],
    ) -> np.ndarray:
        if self._onnx_encoder is not None:
            return self._onnx_encoder.encode(texts, check_stop, update_progress)

        batch_sz = max(1, int(batch_sz if batch_sz is not None else self.effective_batch_size()))
        blocks: list[np.ndarray] = []

        if self._ov_genai_pipe is not None:
            for start in range(0, len(texts), batch_sz):
                check_stop()
                chunk = texts[start : start + batch_sz]
                if is_query:
                    res = [np.asarray(self._ov_genai_pipe.embed_query(t), dtype=np.float32) for t in chunk]
                    mat = np.vstack(res)
                else:
                    mat = np.asarray(self._ov_genai_pipe.embed_documents(chunk), dtype=np.float32)
                norms = np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-12)
                blocks.append((mat / norms).astype(np.float32))
                update_progress(min(start + batch_sz, len(texts)))
            return np.vstack(blocks)

        # Fallback openvino.Core + tokenizers
        prefix = self.spec.query_prefix if is_query else self.spec.document_prefix
        req = self._ov_compiled.create_infer_request()
        for start in range(0, len(texts), batch_sz):
            check_stop()
            chunk = [prefix + t for t in texts[start : start + batch_sz]]
            enc = self._hf_tokenizer.encode_batch(chunk)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed: dict[str, Any] = {
                "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": mask,
                "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
            }
            feed = {k: v for k, v in feed.items() if k in self._ov_input_names}
            outputs = req.infer(feed)
            hidden = next(iter(outputs.values()))
            if hidden.ndim == 2:
                pooled = hidden
            elif self.spec.pooling.upper() == "CLS":
                pooled = hidden[:, 0, :]
            elif self.spec.pooling.upper() == "LAST_TOKEN":
                last_idx = np.maximum(mask.sum(axis=1) - 1, 0)
                pooled = hidden[np.arange(hidden.shape[0]), last_idx]
            else:
                pooled = (hidden * mask[..., None]).sum(axis=1) / np.maximum(mask.sum(axis=1, keepdims=True), 1)
            norms = np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)
            blocks.append((pooled / norms).astype(np.float32))
            update_progress(min(start + batch_sz, len(texts)))
        return np.vstack(blocks)
