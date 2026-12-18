import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
except ImportError:  # PySide6 non installato nell'ambiente di test
    QCoreApplication = None
    QApplication = None

if QCoreApplication is not None:
    from collaudo_suite.updater import (
        UpdateDownloadWorker,
        UpdateInfo,
        _pick_asset_url,
        can_self_install,
        installer_download_path,
        is_newer_version,
    )


def _info(download_url: str) -> "UpdateInfo":
    return UpdateInfo(version="1.2.0", notes="", download_url=download_url, release_url="https://example.invalid/r")


@unittest.skipIf(QCoreApplication is None, "PySide6 non disponibile")
class UpdaterLogicTests(unittest.TestCase):
    def test_version_comparison(self):
        self.assertTrue(is_newer_version("v1.2.0", "1.1.13"))
        self.assertTrue(is_newer_version("1.10.0", "1.9.9"))
        self.assertFalse(is_newer_version("1.1.13", "1.1.13"))
        self.assertFalse(is_newer_version("1.1.9", "1.1.10"))

    def test_self_install_only_for_windows_exe(self):
        self.assertTrue(can_self_install(_info("https://x/CollaudoSuite-Setup-1.2.0.exe"), platform="win32"))
        self.assertFalse(can_self_install(_info("https://x/CollaudoSuite-Setup-1.2.0.exe"), platform="linux"))
        self.assertFalse(can_self_install(_info("https://x/CollaudoSuite-1.2.0.zip"), platform="win32"))
        self.assertFalse(can_self_install(_info(""), platform="win32"))

    def test_download_path_stays_in_target_directory_and_blocks_traversal(self):
        base = Path(tempfile.gettempdir()) / "cs-test"
        path = installer_download_path(_info("https://x/dl/CollaudoSuite-Setup-1.2.0.exe"), base)
        self.assertEqual(path, base / "CollaudoSuite-Setup-1.2.0.exe")
        fallback = installer_download_path(_info("https://x/"), base)
        self.assertEqual(fallback.parent, base)
        traversal = installer_download_path(_info("https://x/%2e%2e%2f%2e%2e%2fevil.exe"), base)
        self.assertEqual(traversal.parent, base)
        dot_only = installer_download_path(_info("https://x/.."), base)
        self.assertEqual(dot_only, base / "CollaudoSuite-Setup-1.2.0.exe")

    def test_pick_asset_url_rejects_insecure_http(self):
        assets = [
            {"name": "CollaudoSuite-Setup-1.2.0.exe", "browser_download_url": "http://insecure.invalid/setup.exe"},
            {"name": "CollaudoSuite-Setup-1.2.0.exe", "browser_download_url": "https://secure.invalid/setup.exe"},
        ]
        self.assertEqual(_pick_asset_url(assets), "https://secure.invalid/setup.exe")


@unittest.skipIf(QCoreApplication is None, "PySide6 non disponibile")
class UpdateDownloadWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app_cls = QApplication or QCoreApplication
        cls.app = QCoreApplication.instance() or app_cls([])

    def _run(self, worker: "UpdateDownloadWorker") -> dict:
        result: dict = {}
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        worker.download_finished.connect(lambda path: result.update(path=path))
        worker.download_failed.connect(lambda message: result.update(error=message))
        worker.finished.connect(loop.quit)
        timer.start(10000)
        worker.start()
        try:
            loop.exec()
        finally:
            timer.stop()
        worker.wait(2000)
        worker.deleteLater()
        self.app.processEvents()
        return result

    def test_downloads_file_with_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.exe"
            payload = os.urandom(700_000)
            source.write_bytes(payload)
            destination = Path(tmp) / "out" / "CollaudoSuite-Setup-1.2.0.exe"
            worker = UpdateDownloadWorker(source.as_uri(), destination)
            progress: list[tuple[int, int]] = []
            worker.progress.connect(lambda received, total: progress.append((received, total)))
            result = self._run(worker)

            self.assertNotIn("error", result)
            self.assertEqual(Path(result["path"]), destination)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertFalse(destination.with_name(destination.name + ".part").exists())
            self.assertTrue(progress)
            self.assertEqual(progress[-1], (len(payload), len(payload)))

    def test_failed_download_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "setup.exe"
            worker = UpdateDownloadWorker((Path(tmp) / "missing.exe").as_uri(), destination)
            result = self._run(worker)

            self.assertIn("error", result)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("setup.exe.part").exists())

    def test_sha256_verification_passes_with_matching_checksum_file(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "setup.exe"
            payload = b"installer-binary-content" * 100
            source.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            checksum_file = Path(tmp) / "setup.exe.sha256"
            checksum_file.write_text(f"{digest}  setup.exe\n", encoding="utf-8")

            destination = Path(tmp) / "out" / "setup.exe"
            worker = UpdateDownloadWorker(
                source.as_uri(),
                destination,
                sha256_url=checksum_file.as_uri(),
            )
            result = self._run(worker)

            self.assertNotIn("error", result)
            self.assertEqual(destination.read_bytes(), payload)

    def test_sha256_mismatch_fails_and_removes_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "setup.exe"
            source.write_bytes(b"corrupted-payload")
            checksum_file = Path(tmp) / "setup.exe.sha256"
            checksum_file.write_text(("0" * 64) + "  setup.exe\n", encoding="utf-8")

            destination = Path(tmp) / "out" / "setup.exe"
            worker = UpdateDownloadWorker(
                source.as_uri(),
                destination,
                sha256_url=checksum_file.as_uri(),
            )
            result = self._run(worker)

            self.assertIn("error", result)
            self.assertIn("SHA-256", result["error"])
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_name("setup.exe.part").exists())


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(QCoreApplication is None, "PySide6 non disponibile")
class RollbackTests(unittest.TestCase):
    def test_pick_previous_release_skips_newer_prerelease_and_missing_installer(self):
        from collaudo_suite.updater import pick_previous_release

        def rel(tag, **extra):
            assets = [{"name": f"Setup-{tag}.exe", "browser_download_url": f"https://x/Setup-{tag}.exe"}]
            return {"tag_name": tag, "assets": assets, **extra}

        payloads = [
            rel("v2.6.0"),
            rel("v2.5.4"),
            rel("v2.5.3"),
            rel("v2.5.2", prerelease=True),
            {"tag_name": "v2.5.1", "assets": []},
        ]
        self.assertEqual(pick_previous_release(payloads, "2.5.4").version, "2.5.3")
        self.assertIsNone(pick_previous_release(payloads[:1], "2.5.0"))
