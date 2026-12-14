"""Journal des opérations du module vidéo et de l'application.

Même dossier que le module du groupe 2 :

- Windows : ``%LOCALAPPDATA%\\AudioVision\\logs\\video.log``
- Linux/macOS : ``~/.local/state/AudioVision/logs/video.log``

``AUDIOVISION_LOG_DIR`` permet de choisir un autre dossier.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def log_dir() -> Path:
    env = os.environ.get("AUDIOVISION_LOG_DIR")
    if env:
        return Path(env)
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "AudioVision" / "logs"


def setup_logging(level: int = logging.INFO, console: bool = True, name: str = "video") -> Path | None:
    """Configure le journal tournant (2 Mo × 3). Appels suivants sans effet."""
    root = logging.getLogger("module_video")
    if getattr(root, "_avvideo_configured", False):
        return None
    root.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s : %(message)s")
    path: Path | None = None
    try:
        d = log_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.log"
        fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.setLevel(logging.DEBUG)
        root.addHandler(fh)
    except OSError:
        path = None
    if console:
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        ch.setLevel(level)
        root.addHandler(ch)
    root._avvideo_configured = True  # type: ignore[attr-defined]
    return path
