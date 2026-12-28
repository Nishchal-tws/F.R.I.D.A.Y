"""Where FRIDAY keeps its own private files.
These live in the OS user data directory — never inside the workspace FRIDAY is
allowed to edit — so the file tools cannot reach them. Override with the
FRIDAY_DATA_DIR environment variable (used by tests and Linux setups).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def user_data_dir() -> Path:
    override = os.getenv("FRIDAY_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform.startswith("win"):
        base = os.getenv("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / "FRIDAY"
        return Path.home() / "AppData" / "Local" / "FRIDAY"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "FRIDAY"

    xdg = os.getenv("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg) / "friday"
    return Path.home() / ".local" / "share" / "friday"
