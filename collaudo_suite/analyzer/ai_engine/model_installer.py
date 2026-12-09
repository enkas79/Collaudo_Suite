"""Verifica, download automatico e installazione locale dei modelli AI (LLM e Embedding)."""
from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .config import AIConfig

logger = logging.getLogger(__name__)

_SSL_LOCK = threading.Lock()
_SSL_CONFIGURED = False

_DIR_LOCKS_GUARD = threading.Lock()
_DIR_LOCKS: dict[Path, threading.Lock] = {}


@dataclass(slots=True)
class ModelInstallResult:
    kind: str  # "llm" | "embedding"
    model_id: str
    display_name: str
    target_dir: Path
    downloaded: bool
    ready: bool
    message: str = ""


def _dir_lock(target: Path) -> threading.Lock:
    resolved = target.resolve()
    with _DIR_LOCKS_GUARD:
        lock = _DIR_LOCKS.get(resolved)
        if lock is None:
            lock = threading.Lock()
            _DIR_LOCKS[resolved] = lock
        return lock


def _incomplete_mb(target: Path) -> float:
    """Restituisce i MB attualmente presenti nei download parziali della directory target."""
    cache_dl = target / ".cache" / "huggingface" / "download"
    if not cache_dl.is_dir():
        return 0.0
    total = 0
    try:
        for p in cache_dl.glob("*.incomplete"):
            with contextlib.suppress(OSError):
                total += p.stat().st_size
    except OSError:
        return 0.0
    return total / 1_048_576


@contextlib.contextmanager
def _acquire_lock_cancellable(
    lock: threading.Lock,
    *,
    label: str,
    target: Path,
    check_stop: Callable[[], None],
    log: Callable[[str], None],
    status: Callable[[str], None],
):
    """Acquisisce il lock della directory modello restando cancellabile e informando la UI."""
    check_stop()
    acquired = lock.acquire(blocking=False)
    if not acquired:
        status(f"Download '{label}' già avviato in background, attendo completamento...")
        log(f"Download di '{label}' già in corso in background: attendo il completamento in {target}...\n")
        last_report = time.monotonic()
        while not acquired:
            check_stop()
            acquired = lock.acquire(timeout=0.4)
            if not acquired and (time.monotonic() - last_report) >= 10.0:
                mb = _incomplete_mb(target)
                msg = (
                    f"Download '{label}' in corso ({mb:.1f} MB scaricati)..."
                    if mb > 0
                    else f"Download '{label}' in corso in background..."
                )
                status(msg)
                log(f"  {msg}\n")
                last_report = time.monotonic()
    try:
        yield
    finally:
        lock.release()


def _configure_tls() -> None:
    """Inietta l'archivio certificati di sistema (Windows/aziendale) per i download HTTPS."""
    global _SSL_CONFIGURED
    if _SSL_CONFIGURED:
        return
    with _SSL_LOCK:
        if _SSL_CONFIGURED:
            return
        try:
            import truststore

            truststore.inject_into_ssl()
        except Exception as exc:  # pragma: no cover - dipendenza opzionale a runtime
            logger.debug("Impossibile iniettare truststore SSL: %s", exc)
        _SSL_CONFIGURED = True


def _make_tqdm_class(
    *,
    label: str,
    check_stop: Callable[[], None],
    progress: Callable[[int], None],
    status: Callable[[str], None],
    log: Callable[[str], None] = lambda _m: None,
    last_activity_ref: list[float] | None = None,
):
    import io

    from huggingface_hub.utils import tqdm as hf_tqdm

    class _InstallTqdm(hf_tqdm):
        def __init__(self, *args, **kwargs) -> None:
            # In eseguibili PyInstaller --windowed sys.stderr può essere None: evita crash di tqdm.
            kwargs.setdefault("file", io.StringIO())
            super().__init__(*args, **kwargs)
            self._last_pct = -1
            self._last_log_bucket = -1

        def update(self, n: int = 1) -> bool | None:
            check_stop()
            res = super().update(n)
            total = getattr(self, "total", None) or 0
            current = getattr(self, "n", 0) or 0
            if total > 0:
                pct = max(0, min(100, int((current / total) * 100)))
                if pct != self._last_pct:
                    self._last_pct = pct
                    progress(pct)
                    if getattr(self, "unit", "") == "B":
                        mb_done = current / 1_048_576
                        mb_tot = total / 1_048_576
                        msg = f"Download {label}: {mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)"
                    else:
                        msg = f"Download {label}: {pct}%"
                    status(msg)
                    if last_activity_ref is not None:
                        last_activity_ref[0] = time.monotonic()
                    bucket = pct // 10
                    if bucket > self._last_log_bucket and pct > 0:
                        self._last_log_bucket = bucket
                        log(f"  {msg}\n")
            return res

        def close(self) -> None:
            try:
                super().close()
            except Exception:
                pass

    return _InstallTqdm


@contextlib.contextmanager
def _download_heartbeat(
    *,
    label: str,
    target: Path,
    status: Callable[[str], None],
    log: Callable[[str], None],
    last_activity_ref: list[float],
    interval_sec: float = 12.0,
):
    """Emette aggiornamenti periodici se hf_xet resta silenzioso durante blocchi molto grandi."""
    stop_evt = threading.Event()

    def _run() -> None:
        while not stop_evt.wait(interval_sec):
            if (time.monotonic() - last_activity_ref[0]) >= interval_sec:
                mb = _incomplete_mb(target)
                msg = (
                    f"Download {label} in corso ({mb:.1f} MB su disco)..."
                    if mb > 0
                    else f"Download {label} in corso..."
                )
                status(msg)
                log(f"  {msg}\n")
                last_activity_ref[0] = time.monotonic()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop_evt.set()
        t.join(timeout=1.0)


def _import_hf_hub():
    _configure_tls()
    try:
        from huggingface_hub import hf_hub_download, snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "Libreria 'huggingface-hub' non installata: impossibile scaricare automaticamente i modelli AI."
        ) from exc
    return snapshot_download, hf_hub_download


def missing_ai_models(
    config: AIConfig,
    *,
    include_embedding: bool = True,
    include_llm: bool = True,
    custom_embedding_dir: str = "",
    custom_llm_dir: str = "",
) -> list[tuple[str, str, Path]]:
    """Elenca i modelli configurati attualmente mancanti nella directory locale."""
    missing: list[tuple[str, str, Path]] = []
    if include_embedding:
        emb_dir = config.resolve_embedding_dir(config.embedding_model, custom_embedding_dir)
        if not config.is_embedding_dir_ready(config.embedding_model, emb_dir):
            missing.append(("embedding", config.embedding_model, config.resolve_embedding_install_dir(config.embedding_model, custom_embedding_dir)))
    if include_llm and config.llm_enabled:
        llm_dir = config.resolve_llm_dir(config.llm_model, custom_llm_dir)
        if not config.is_llm_dir_ready(config.llm_model, llm_dir):
            missing.append(("llm", config.llm_model, config.resolve_llm_install_dir(config.llm_model, custom_llm_dir)))
    return missing


def ensure_embedding_installed(
    config: AIConfig,
    model_id: str | None = None,
    *,
    custom_dir: str = "",
    force: bool = False,
    log: Callable[[str], None] = lambda _m: None,
    status: Callable[[str], None] = lambda _s: None,
    progress: Callable[[int], None] = lambda _p: None,
    check_stop: Callable[[], None] = lambda: None,
) -> ModelInstallResult:
    """Verifica se il modello di embedding è presente; se assente lo scarica e installa dove serve."""
    spec = config.get_embedding_spec(model_id)
    existing = config.resolve_embedding_dir(spec.id, custom_dir)
    if not force and config.is_embedding_dir_ready(spec.id, existing):
        return ModelInstallResult(
            kind="embedding",
            model_id=spec.id,
            display_name=spec.display_name,
            target_dir=existing,
            downloaded=False,
            ready=True,
            message="Modello embedding già presente.",
        )

    target = config.resolve_embedding_install_dir(spec.id, custom_dir)
    lock = _dir_lock(target)
    with _acquire_lock_cancellable(
        lock,
        label=spec.display_name,
        target=target,
        check_stop=check_stop,
        log=log,
        status=status,
    ):
        check_stop()
        if not force:
            recheck = config.resolve_embedding_dir(spec.id, custom_dir)
            if config.is_embedding_dir_ready(spec.id, recheck):
                return ModelInstallResult(
                    kind="embedding",
                    model_id=spec.id,
                    display_name=spec.display_name,
                    target_dir=recheck,
                    downloaded=False,
                    ready=True,
                    message="Modello embedding già presente.",
                )

        target.mkdir(parents=True, exist_ok=True)
        snapshot_download, hf_hub_download = _import_hf_hub()
        status(f"Download automatico embedding '{spec.display_name}'...")
        log(f"Modello embedding '{spec.display_name}' assente: download da {spec.hf_repo} in {target}...\n")
        progress(0)

        if spec.id == "minilm_onnx":
            onnx_path = hf_hub_download(
                repo_id=spec.hf_repo,
                filename="onnx/model_quint8_avx2.onnx",
                local_dir=str(target),
                force_download=force,
            )
            check_stop()
            downloaded = Path(onnx_path)
            dest = target / "model_quint8_avx2.onnx"
            if downloaded.resolve() != dest.resolve():
                dest.write_bytes(downloaded.read_bytes())
            if force or not (target / "tokenizer.json").is_file():
                hf_hub_download(
                    repo_id=spec.hf_repo,
                    filename="tokenizer.json",
                    local_dir=str(target),
                    force_download=force,
                )
        else:
            last_activity = [time.monotonic()]
            tqdm_cls = _make_tqdm_class(
                label=spec.display_name,
                check_stop=check_stop,
                progress=progress,
                status=status,
                log=log,
                last_activity_ref=last_activity,
            )
            with _download_heartbeat(
                label=spec.display_name,
                target=target,
                status=status,
                log=log,
                last_activity_ref=last_activity,
            ):
                snapshot_download(
                    repo_id=spec.hf_repo,
                    local_dir=str(target),
                    force_download=force,
                    max_workers=4,
                    tqdm_class=tqdm_cls,
                )

        check_stop()
        if not config.is_embedding_dir_ready(spec.id, target):
            raise RuntimeError(
                f"Installazione embedding '{spec.display_name}' incompleta in {target}."
            )
        progress(100)
        status(f"Embedding '{spec.display_name}' installato.")
        log(f"Modello embedding '{spec.display_name}' installato in {target}.\n")
        return ModelInstallResult(
            kind="embedding",
            model_id=spec.id,
            display_name=spec.display_name,
            target_dir=target,
            downloaded=True,
            ready=True,
            message="Modello embedding scaricato e installato.",
        )


def ensure_llm_installed(
    config: AIConfig,
    model_id: str | None = None,
    *,
    custom_dir: str = "",
    force: bool = False,
    log: Callable[[str], None] = lambda _m: None,
    status: Callable[[str], None] = lambda _s: None,
    progress: Callable[[int], None] = lambda _p: None,
    check_stop: Callable[[], None] = lambda: None,
) -> ModelInstallResult:
    """Verifica se l'LLM configurato è presente; se assente lo scarica e installa dove serve."""
    spec = config.get_llm_spec(model_id)
    existing = config.resolve_llm_dir(spec.id, custom_dir)
    if not force and config.is_llm_dir_ready(spec.id, existing):
        return ModelInstallResult(
            kind="llm",
            model_id=spec.id,
            display_name=spec.display_name,
            target_dir=existing,
            downloaded=False,
            ready=True,
            message="Modello LLM già presente.",
        )

    target = config.resolve_llm_install_dir(spec.id, custom_dir)
    lock = _dir_lock(target)
    with _acquire_lock_cancellable(
        lock,
        label=spec.display_name,
        target=target,
        check_stop=check_stop,
        log=log,
        status=status,
    ):
        check_stop()
        if not force:
            recheck = config.resolve_llm_dir(spec.id, custom_dir)
            if config.is_llm_dir_ready(spec.id, recheck):
                return ModelInstallResult(
                    kind="llm",
                    model_id=spec.id,
                    display_name=spec.display_name,
                    target_dir=recheck,
                    downloaded=False,
                    ready=True,
                    message="Modello LLM già presente.",
                )

        target.mkdir(parents=True, exist_ok=True)
        snapshot_download, _ = _import_hf_hub()
        status(f"Download automatico LLM '{spec.display_name}'...")
        log(f"Modello LLM '{spec.display_name}' assente: download da {spec.hf_repo} in {target}...\n")
        progress(0)

        last_activity = [time.monotonic()]
        tqdm_cls = _make_tqdm_class(
            label=spec.display_name,
            check_stop=check_stop,
            progress=progress,
            status=status,
            log=log,
            last_activity_ref=last_activity,
        )
        with _download_heartbeat(
            label=spec.display_name,
            target=target,
            status=status,
            log=log,
            last_activity_ref=last_activity,
        ):
            snapshot_download(
                repo_id=spec.hf_repo,
                local_dir=str(target),
                force_download=force,
                max_workers=4,
                tqdm_class=tqdm_cls,
            )

        check_stop()
        if not config.is_llm_dir_ready(spec.id, target):
            missing = [
                name
                for name in ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml")
                if not (target / name).is_file()
            ]
            raise RuntimeError(
                f"Installazione LLM '{spec.display_name}' incompleta in {target} (mancano: {', '.join(missing)})."
            )
        progress(100)
        status(f"LLM '{spec.display_name}' installato.")
        log(f"Modello LLM '{spec.display_name}' installato in {target}.\n")
        return ModelInstallResult(
            kind="llm",
            model_id=spec.id,
            display_name=spec.display_name,
            target_dir=target,
            downloaded=True,
            ready=True,
            message="Modello LLM scaricato e installato.",
        )


def ensure_configured_ai_models(
    config: AIConfig,
    *,
    include_embedding: bool = True,
    include_llm: bool = True,
    custom_embedding_dir: str = "",
    custom_llm_dir: str = "",
    force: bool = False,
    log: Callable[[str], None] = lambda _m: None,
    status: Callable[[str], None] = lambda _s: None,
    progress: Callable[[int], None] = lambda _p: None,
    check_stop: Callable[[], None] = lambda: None,
) -> list[ModelInstallResult]:
    """Assicura la presenza locale di embedding e/o LLM configurati, scaricando i mancanti."""
    results: list[ModelInstallResult] = []
    tasks: list[str] = []
    if include_embedding:
        tasks.append("embedding")
    if include_llm and config.llm_enabled:
        tasks.append("llm")
    if not tasks:
        return results

    total_tasks = len(tasks)
    for idx, kind in enumerate(tasks):
        base_pct = int(idx / total_tasks * 100)
        span_pct = int(100 / total_tasks)

        def sub_progress(p: int, b: int = base_pct, s: int = span_pct) -> None:
            progress(min(100, b + int(p * s / 100)))

        if kind == "embedding":
            results.append(
                ensure_embedding_installed(
                    config,
                    config.embedding_model,
                    custom_dir=custom_embedding_dir,
                    force=force,
                    log=log,
                    status=status,
                    progress=sub_progress,
                    check_stop=check_stop,
                )
            )
        elif kind == "llm":
            results.append(
                ensure_llm_installed(
                    config,
                    config.llm_model,
                    custom_dir=custom_llm_dir,
                    force=force,
                    log=log,
                    status=status,
                    progress=sub_progress,
                    check_stop=check_stop,
                )
            )
    progress(100)
    return results
