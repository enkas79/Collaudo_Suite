from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

APP_TITLE = "Collaudo Suite"
GITHUB_OWNER = "enkas79"
GITHUB_REPO = "Collaudo_Suite"
APP_AUTHOR = "Enrico Martini"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

# Usato solo se version.txt non è raggiungibile da nessuna posizione nota.
_FALLBACK_VERSION = "0.0.0"


def startup_log_path() -> Path:
    """Restituisce il percorso del log di bootstrap nella directory dati utente."""
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "CollaudoSuite"
    return base / "startup.log"


def log_startup(message: str, *, reset: bool = False) -> None:
    """Scrive una riga diagnostica su startup.log senza sollevare eccezioni in bootstrap."""
    try:
        log_path = startup_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if reset else "a"
        ts = datetime.now().isoformat(timespec="milliseconds")
        with open(log_path, mode, encoding="utf-8") as stream:
            stream.write(f"[{ts}] {message}\n")
            stream.flush()
    except OSError:
        pass


def _version_file_candidates() -> list[Path]:
    candidates = [Path(__file__).resolve().parent.parent / "version.txt"]

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / "version.txt")

    executable_dir = Path(sys.executable).resolve().parent
    candidates.append(executable_dir / "version.txt")
    candidates.append(executable_dir / "_internal" / "version.txt")
    return candidates


def app_icon_path() -> Path:
    """Icona dell'applicazione (sorgente e build PyInstaller: asset nel package)."""
    return Path(__file__).resolve().parent / "assets" / "app_icon.png"


def get_app_version() -> str:
    """Legge la versione corrente da version.txt (sorgente o build PyInstaller)."""
    for candidate in _version_file_candidates():
        try:
            if candidate.exists():
                text = candidate.read_text(encoding="utf-8").strip()
                if text:
                    return text
        except (OSError, UnicodeDecodeError):
            continue
    try:
        # Pacchetto installato senza version.txt accanto (es. wheel): versione dai metadati.
        from importlib.metadata import PackageNotFoundError, version

        return version("collaudo-suite")
    except PackageNotFoundError:
        return _FALLBACK_VERSION
