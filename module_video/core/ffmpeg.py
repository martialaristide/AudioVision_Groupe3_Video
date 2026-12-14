"""Appels contrôlés à FFmpeg et ffprobe (règle commune : FFmpeg appelé de façon contrôlée).

- un seul FFmpeg pour toute l'application : si le module du groupe 2 est
  installé, on reprend son exécutable ; sinon même ordre de recherche que lui
  (``AUDIOVISION_FFMPEG``, ``third_party/ffmpeg/bin``, application empaquetée,
  ``PATH``, paquet ``imageio-ffmpeg``) ;
- liste d'arguments, jamais de shell ; pas de fenêtre console sous Windows ;
- progression lue sur ``-progress pipe:1`` ; annulation réelle (FFmpeg est
  arrêté en moins de 2 s) ; délai maximal ;
- toute erreur devient :class:`FFmpegError` avec un message lisible.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .errors import Cancelled, FFmpegError

log = logging.getLogger(__name__)

ENV_FFMPEG = "AUDIOVISION_FFMPEG"
ENV_FFPROBE = "AUDIOVISION_FFPROBE"
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_SUBDIRS = (Path("third_party") / "ffmpeg" / "bin", Path("third_party") / "ffmpeg", Path("ffmpeg") / "bin", Path("ffmpeg"))

ProgressCallback = Callable[[float, str], None]


def _exe(tool: str) -> str:
    return f"{tool}.exe" if os.name == "nt" else tool


def _app_dirs() -> list[Path]:
    dirs = [_PACKAGE_ROOT]
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
        dirs.append(Path(sys.executable).resolve().parent)
    return list(dict.fromkeys(dirs))


def _search(tool: str, env_var: str) -> str | None:
    env = os.environ.get(env_var)
    if env and Path(env).is_file():
        return env
    for base in _app_dirs():
        for sub in _SUBDIRS:
            cand = base / sub / _exe(tool)
            if cand.is_file():
                return str(cand)
        if base != _PACKAGE_ROOT and (base / _exe(tool)).is_file():
            return str(base / _exe(tool))
    return shutil.which(tool)


@lru_cache(maxsize=1)
def find_ffmpeg() -> str | None:
    """Chemin de FFmpeg, ou ``None``."""
    found = _search("ffmpeg", ENV_FFMPEG)
    if found:
        return found
    try:  # même exécutable que le module de mixage du groupe 2
        from module_mixage.core.ffmpeg_tools import find_ffmpeg as g2_find

        g2 = g2_find()
        if g2:
            return g2
    except Exception:
        pass
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


@lru_cache(maxsize=1)
def find_ffprobe() -> str | None:
    """Chemin de ffprobe (à côté de FFmpeg de préférence), ou ``None``."""
    env = os.environ.get(ENV_FFPROBE)
    if env and Path(env).is_file():
        return env
    ff = find_ffmpeg()
    if ff:
        sibling = Path(ff).with_name(_exe("ffprobe"))
        if sibling.is_file():
            return str(sibling)
    return _search("ffprobe", ENV_FFPROBE)


def clear_cache() -> None:
    find_ffmpeg.cache_clear()
    find_ffprobe.cache_clear()
    capabilities.cache_clear()


def require_ffmpeg() -> str:
    path = find_ffmpeg()
    if not path:
        raise FFmpegError(
            "FFmpeg est introuvable. Réinstallez l'application, ou copiez ffmpeg.exe "
            "dans le dossier third_party/ffmpeg/bin."
        )
    return path


def _popen_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


def _last_line(err: str) -> str:
    lines = [l for l in err.strip().splitlines() if l.strip()]
    return lines[-1] if lines else "erreur inconnue"


def run(args: list[str], *, duration: float | None = None, progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None, timeout: float | None = None, label: str = "Traitement",
        cwd: str | os.PathLike | None = None) -> None:
    """Lance FFmpeg pour produire un fichier (sortie standard ignorée).

    :param duration: durée attendue du résultat (s), pour calculer la progression.
    :param progress: ``progress(fraction 0..1, message)``.
    :param cancel:   ``threading.Event`` ; levé, FFmpeg est arrêté et :class:`Cancelled` levée.
    :param cwd:      dossier de travail (sous-titres incrustés : voir ``export.py``).
    """
    exe = require_ffmpeg()
    cmd = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-nostats", "-progress", "pipe:1", *args]
    log.debug("FFmpeg : %s", subprocess.list2cmdline(cmd))
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=str(cwd) if cwd else None, **_popen_kwargs())
    except OSError as exc:
        raise FFmpegError("Impossible de lancer FFmpeg.", str(exc)) from exc

    err_tail: deque[str] = deque(maxlen=40)
    done = {"t": 0.0}

    def read_progress():
        for raw in proc.stdout:  # lignes « clé=valeur »
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    done["t"] = max(0.0, int(line.split("=", 1)[1]) / 1e6)
                except ValueError:
                    pass

    def read_errors():
        for raw in proc.stderr:
            err_tail.append(raw.decode("utf-8", "replace").rstrip())

    readers = [threading.Thread(target=read_progress, daemon=True), threading.Thread(target=read_errors, daemon=True)]
    for r in readers:
        r.start()
    t0 = time.monotonic()
    last = -1.0
    while proc.poll() is None:
        time.sleep(0.05)
        if cancel is not None and cancel.is_set():
            _stop(proc)
            log.info("FFmpeg arrêté à la demande de l'utilisateur.")
            raise Cancelled()
        if timeout is not None and time.monotonic() - t0 > timeout:
            _stop(proc)
            raise FFmpegError("FFmpeg n'a pas répondu dans le délai imparti.", f"délai de {timeout:.0f} s dépassé")
        if progress and duration and duration > 0:
            frac = min(0.999, done["t"] / duration)
            if frac - last >= 0.005:
                last = frac
                progress(frac, f"{label} : {int(frac * 100)} %")
    for r in readers:
        r.join(2.0)
    if proc.returncode != 0:
        tail = "\n".join(err_tail)
        log.error("FFmpeg a échoué (%s) : %s", proc.returncode, tail)
        raise FFmpegError(f"FFmpeg a échoué : {_last_line(tail)}", tail)
    if progress:
        progress(1.0, f"{label} : terminé")


def capture(args: list[str], *, tool: str = "ffmpeg", cancel: threading.Event | None = None,
            timeout: float = 600.0) -> bytes:
    """Lance FFmpeg ou ffprobe et renvoie sa sortie standard (données brutes, JSON...)."""
    if tool == "ffprobe":
        exe = find_ffprobe()
        if not exe:
            raise FFmpegError("ffprobe est introuvable.")
        cmd = [exe, "-hide_banner", "-loglevel", "error", *args]
    else:
        cmd = [require_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error", *args]
    log.debug("%s : %s", tool, subprocess.list2cmdline(cmd))
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **_popen_kwargs())
    except OSError as exc:
        raise FFmpegError(f"Impossible de lancer {tool}.", str(exc)) from exc
    result: dict[str, bytes] = {}
    reader = threading.Thread(target=lambda: result.update(zip(("out", "err"), proc.communicate())), daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    while reader.is_alive():
        reader.join(0.05)
        if cancel is not None and cancel.is_set():
            _stop(proc)
            reader.join(2.0)
            raise Cancelled()
        if time.monotonic() > deadline:
            _stop(proc)
            reader.join(2.0)
            raise FFmpegError(f"{tool} n'a pas répondu dans le délai imparti.")
    if proc.returncode != 0:
        tail = result.get("err", b"").decode("utf-8", "replace")
        raise FFmpegError(f"{tool} a échoué : {_last_line(tail)}", tail)
    return result.get("out", b"")


@lru_cache(maxsize=1)
def capabilities() -> dict[str, bool]:
    """Ce que sait faire le FFmpeg trouvé (les versions minimales n'ont pas tout)."""
    caps = {"libx264": False, "subtitles": False, "mov_text": False, "aac": False}
    try:
        enc = capture(["-encoders"], timeout=20).decode("utf-8", "replace")
        filt = capture(["-filters"], timeout=20).decode("utf-8", "replace")
    except Exception as exc:  # FFmpeg absent : tout reste à False
        log.warning("Capacités FFmpeg inconnues : %s", exc)
        return caps
    caps["libx264"] = " libx264 " in enc
    caps["mov_text"] = " mov_text " in enc
    caps["aac"] = " aac " in enc
    caps["subtitles"] = " subtitles " in filt
    return caps
