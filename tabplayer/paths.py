"""Bundled resources, persistent state and stable identifiers for source and portable launches."""

import hashlib
import os
import sys
from pathlib import Path

# PyInstaller unpacks resources into _internal; user data belongs beside the EXE.
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
STATE_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else RESOURCE_ROOT
DECODER = RESOURCE_ROOT / ".tools/vgmstream" / ("vgmstream-cli.exe" if sys.platform == "win32" else "vgmstream-cli")


def identity(value: str) -> str:
    """A stable, URL-safe id for a path or a combination of keys."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))
