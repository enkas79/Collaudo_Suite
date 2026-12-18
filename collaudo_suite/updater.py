from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .app_info import GITHUB_OWNER, GITHUB_REPO

RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_LIST_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases?per_page=20"
REQUEST_TIMEOUT = 6
DOWNLOAD_TIMEOUT = 30
DOWNLOAD_CHUNK_SIZE = 256 * 1024
USER_AGENT = "CollaudoSuite-Updater"
_SHA256_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")


def _ssl_context() -> ssl.SSLContext:
    """Usa l'archivio certificati nativo del sistema (Windows/ aziendale) se truststore è disponibile."""
    try:
        import truststore  # type: ignore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


def _validate_url_scheme(url: str, *, allow_file: bool = False) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    allowed = {"https", "file"} if allow_file else {"https"}
    if parsed.scheme.lower() not in allowed:
        raise ValueError(f"Schema URL non consentito per l'aggiornamento: {parsed.scheme or 'vuoto'}")
    return url.strip()


def _urlopen(request: urllib.request.Request, timeout: float):
    if request.type == "https":
        return urllib.request.urlopen(request, timeout=timeout, context=_ssl_context())
    return urllib.request.urlopen(request, timeout=timeout)


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    notes: str
    download_url: str
    release_url: str
    sha256_url: str = ""


def _parse_version(text: str) -> tuple[int, ...]:
    text = text.strip().lstrip("vV")
    parts: list[int] = []
    for chunk in text.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer_version(remote: str, local: str) -> bool:
    return _parse_version(remote) > _parse_version(local)


def _pick_asset_url(assets: list[dict]) -> str:
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith((".exe", ".msi", ".zip")):
            url = str(asset.get("browser_download_url", "")).strip()
            if url.lower().startswith("https://"):
                return url
    return ""


def _pick_sha256_url(assets: list[dict], installer_url: str = "") -> str:
    installer_name = installer_url.rstrip("/").rsplit("/", 1)[-1].lower() if installer_url else ""
    fallback = ""
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith(".sha256"):
            url = str(asset.get("browser_download_url", "")).strip()
            if not url.lower().startswith("https://"):
                continue
            if installer_name and name == f"{installer_name}.sha256":
                return url
            if not fallback:
                fallback = url
    return fallback


def _parse_sha256_digest(text: str) -> str:
    match = _SHA256_RE.search(text or "")
    if not match:
        raise ValueError("File checksum SHA-256 non valido o vuoto.")
    return match.group(1).lower()


def _fetch_expected_sha256(url: str) -> str:
    safe_url = _validate_url_scheme(url, allow_file=True)
    request = urllib.request.Request(safe_url, headers={"User-Agent": USER_AGENT})
    with _urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        content = response.read(4096).decode("utf-8", errors="replace")
    return _parse_sha256_digest(content)


def fetch_latest_release() -> UpdateInfo | None:
    """Interroga le GitHub Releases per l'ultima versione pubblicata.

    Nessuna eccezione di rete viene soppressa qui: il chiamante (il worker in
    background) decide come trattare l'assenza di connessione, tipica sui PC
    di reparto senza accesso a Internet.
    """
    request = urllib.request.Request(
        RELEASES_API_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    with _urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))

    return _info_from_payload(payload)


def _info_from_payload(payload: dict) -> UpdateInfo | None:
    tag = str(payload.get("tag_name", "")).strip()
    if not tag:
        return None

    assets = payload.get("assets", []) or []
    download_url = _pick_asset_url(assets)
    html_url = str(payload.get("html_url", "")).strip()
    release_url = html_url if html_url.lower().startswith("https://") else ""
    return UpdateInfo(
        version=tag.lstrip("vV"),
        notes=str(payload.get("body", "")).strip(),
        download_url=download_url,
        release_url=release_url,
        sha256_url=_pick_sha256_url(assets, download_url),
    )


def pick_previous_release(payloads: list[dict], current_version: str) -> UpdateInfo | None:
    """Release stabile più recente con versione < corrente e installer scaricabile."""
    best: UpdateInfo | None = None
    for payload in payloads:
        if payload.get("draft") or payload.get("prerelease"):
            continue
        info = _info_from_payload(payload)
        if info is None or not info.download_url or not is_newer_version(current_version, info.version):
            continue
        if best is None or is_newer_version(info.version, best.version):
            best = info
    return best


def fetch_previous_release(current_version: str) -> UpdateInfo | None:
    """Rollback: ultima release precedente a quella installata (None se assente)."""
    request = urllib.request.Request(
        RELEASES_LIST_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    with _urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        payloads = json.loads(response.read().decode("utf-8"))
    return pick_previous_release(payloads if isinstance(payloads, list) else [], current_version)


def verify_authenticode(path: Path) -> None:
    """Verifica la firma Authenticode dell'installer (solo Windows).

    Firma valida o assente: accettato (gli installer attuali non sono firmati,
    l'integrità resta garantita dallo SHA-256). Firma presente ma non valida
    (manomessa o non attendibile): errore.
    shortcut: installer non firmati accettati, rendere obbligatoria la firma quando esiste un certificato code-signing.
    """
    if sys.platform != "win32":
        return
    script = "(Get-AuthenticodeSignature -LiteralPath $args[0]).Status"
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script, str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    status = result.stdout.strip()
    if status not in {"Valid", "NotSigned"}:
        raise ValueError(f"Verifica firma Authenticode non riuscita (stato: {status or result.stderr.strip() or 'sconosciuto'}).")


def can_self_install(info: UpdateInfo, platform: str | None = None) -> bool:
    """True se l'aggiornamento può essere scaricato e avviato direttamente dall'app.

    Serve un installer Windows (.exe): negli altri casi resta solo l'apertura
    della pagina di download.
    """
    platform = sys.platform if platform is None else platform
    return platform == "win32" and info.download_url.lower().endswith(".exe")


def installer_download_path(info: UpdateInfo, directory: Path | None = None) -> Path:
    """Percorso locale (cartella temporanea) in cui salvare l'installer scaricato."""
    fallback_name = f"CollaudoSuite-Setup-{info.version}.exe"
    raw_name = info.download_url.rstrip("/").rsplit("/", 1)[-1] or fallback_name
    # Evita che un nome remoto anomalo esca dalla cartella di destinazione.
    name = Path(urllib.parse.unquote(raw_name)).name
    if not name or name in {".", ".."}:
        name = fallback_name
    base = directory if directory is not None else Path(tempfile.gettempdir()) / "CollaudoSuite-update"
    return base / name


def launch_installer(path: Path) -> None:
    """Avvia l'installer scaricato tramite la shell di Windows (gestisce il prompt UAC)."""
    if sys.platform != "win32":
        raise OSError("L'installazione automatica è supportata solo su Windows.")
    os.startfile(str(path))  # type: ignore[attr-defined]  # disponibile solo su Windows


class UpdateDownloadWorker(QThread):
    """Scarica l'installer della nuova versione in background, con avanzamento."""

    progress = Signal(int, int)  # byte ricevuti, byte totali (0 se sconosciuti)
    download_finished = Signal(str)  # percorso del file scaricato
    download_failed = Signal(str)

    def __init__(
        self,
        url: str,
        destination: Path,
        parent=None,
        *,
        sha256_url: str = "",
        expected_sha256: str = "",
    ) -> None:
        super().__init__(parent)
        self._url = url
        self._destination = destination
        self._sha256_url = sha256_url
        self._expected_sha256 = expected_sha256

    def run(self) -> None:
        partial = self._destination.with_name(self._destination.name + ".part")
        try:
            safe_url = _validate_url_scheme(self._url, allow_file=True)
            self._destination.parent.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(safe_url, headers={"User-Agent": USER_AGENT})
            hasher = hashlib.sha256()
            with _urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                total = int(response.headers.get("Content-Length") or 0)
                received = 0
                with open(partial, "wb") as handle:
                    while True:
                        if self.isInterruptionRequested():
                            raise InterruptedError("Download annullato dall'utente.")
                        chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                        if not chunk:
                            break
                        handle.write(chunk)
                        hasher.update(chunk)
                        received += len(chunk)
                        self.progress.emit(received, total)
            if total and received != total:
                raise OSError(f"Download incompleto: ricevuti {received} byte su {total}.")

            expected = self._expected_sha256.strip().lower()
            if not expected and self._sha256_url:
                expected = _fetch_expected_sha256(self._sha256_url)
            if expected:
                actual = hasher.hexdigest().lower()
                if actual != expected:
                    raise ValueError(
                        f"Verifica integrità SHA-256 non riuscita (atteso {expected[:12]}..., ottenuto {actual[:12]}...)."
                    )

            os.replace(partial, self._destination)
            try:
                verify_authenticode(self._destination)
            except Exception:
                self._destination.unlink(missing_ok=True)
                raise
        except Exception as exc:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            self.download_failed.emit(str(exc))
            return
        self.download_finished.emit(str(self._destination))


class UpdateCheckWorker(QThread):
    """Verifica in background la presenza di una nuova versione su GitHub Releases.

    Eseguito in QThread per non bloccare mai la GUI con una chiamata di rete,
    come richiesto per qualunque I/O nella suite.
    """

    update_available = Signal(object)  # UpdateInfo
    no_update = Signal()
    check_failed = Signal(str)

    def __init__(self, current_version: str, parent=None, *, rollback: bool = False) -> None:
        super().__init__(parent)
        self._current_version = current_version
        self._rollback = rollback

    def run(self) -> None:
        try:
            info = fetch_previous_release(self._current_version) if self._rollback else fetch_latest_release()
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.check_failed.emit(str(exc))
            return

        if self.isInterruptionRequested():
            return

        if self._rollback:
            if info is None:
                self.no_update.emit()
            else:
                self.update_available.emit(info)
            return

        if info is None:
            self.check_failed.emit("Risposta GitHub non valida: 'tag_name' mancante.")
            return

        if is_newer_version(info.version, self._current_version):
            self.update_available.emit(info)
        else:
            self.no_update.emit()
