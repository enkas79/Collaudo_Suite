from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_SESSION_TMP = Path(tempfile.mkdtemp(prefix="collaudo_suite_pytest_"))
_SETTINGS_DIR = _SESSION_TMP / "qsettings"
_APPDATA_DIR = _SESSION_TMP / "localappdata"
_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
_APPDATA_DIR.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(_APPDATA_DIR)

try:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None
    QSettings = None

if QSettings is not None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(_SETTINGS_DIR))
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(_SETTINGS_DIR))


@pytest.fixture(scope="session", autouse=True)
def _qt_session_environment():
    app = None
    if QApplication is not None:
        app = QApplication.instance() or QApplication([])
    yield app
    shutil.rmtree(_SESSION_TMP, ignore_errors=True)
