"""Windows worker app-catalog behavior, independent of the host OS."""

import json
import time
from types import SimpleNamespace

import pytest

from app import desktop_worker


def test_open_app_only_launches_an_exact_catalog_entry(monkeypatch):
    desktop_worker._app_catalog_cache = (
        time.monotonic(),
        [{"name": "Google Chrome", "app_id": "Chrome.AUMID"}],
    )
    calls = []
    shell32 = SimpleNamespace(ShellExecuteW=lambda *args: calls.append(args) or 42)
    monkeypatch.setattr(desktop_worker.ctypes, "windll", SimpleNamespace(shell32=shell32), raising=False)

    response = json.loads(desktop_worker.open_app("Chrome.AUMID"))

    assert response == {"app_id": "Chrome.AUMID", "name": "Google Chrome", "started": True}
    assert calls[0][2] == r"shell:AppsFolder\Chrome.AUMID"


def test_open_app_refuses_an_id_missing_from_the_current_catalog():
    desktop_worker._app_catalog_cache = (time.monotonic(), [{"name": "Firefox", "app_id": "Firefox.AUMID"}])

    with pytest.raises(ValueError, match="not in the current Windows app catalog"):
        desktop_worker.open_app("made-up.exe")


def test_open_app_reports_windows_shell_launch_failure(monkeypatch):
    desktop_worker._app_catalog_cache = (time.monotonic(), [{"name": "Firefox", "app_id": "Firefox.AUMID"}])
    shell32 = SimpleNamespace(ShellExecuteW=lambda *args: 31)
    monkeypatch.setattr(desktop_worker.ctypes, "windll", SimpleNamespace(shell32=shell32), raising=False)

    with pytest.raises(OSError, match="ShellExecute status 31"):
        desktop_worker.open_app("Firefox.AUMID")

