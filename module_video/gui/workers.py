"""Traitements longs hors du fil de l'interface (règle : ne jamais figer l'écran)."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from ..core.errors import Cancelled, VideoError

log = logging.getLogger(__name__)


class Worker(QThread):
    """Exécute ``fn(progress=..., cancel=...)`` dans un fil séparé et publie le résultat par signaux."""

    progress = Signal(float, str)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, fn: Callable[..., Any], parent=None):
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            result = self._fn(progress=lambda f, m: self.progress.emit(float(f), str(m)), cancel=self.cancel_event)
        except Cancelled:
            self.cancelled.emit()
        except VideoError as exc:
            log.error("Erreur : %s | %s", exc, exc.details or "")
            self.failed.emit(str(exc))
        except Exception as exc:  # sécurité : jamais de trace Python à l'écran
            log.exception("Erreur inattendue")
            self.failed.emit(f"Erreur inattendue : {exc}")
        else:
            self.succeeded.emit(result)
