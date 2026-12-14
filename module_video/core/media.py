"""Lecture des médias : propriétés d'une vidéo, extraction du son, manifeste du groupe 2."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from . import ffmpeg
from .errors import ContractError, FFmpegError, MediaError

log = logging.getLogger(__name__)

VIDEO_EXTENSIONS = (".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".wmv")
MIX_SCHEMA = "audiovision.mix/v1"


@dataclass
class VideoInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    rotation: int = 0
    has_audio: bool = False
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_channels: int | None = None

    @property
    def display_size(self) -> tuple[int, int]:
        """Taille à l'écran, rotation comprise (vidéo verticale de téléphone)."""
        return (self.height, self.width) if self.rotation % 180 else (self.width, self.height)

    def summary(self) -> str:
        w, h = self.display_size
        son = f"son {self.audio_codec}, {self.audio_sample_rate} Hz" if self.has_audio else "sans son"
        return f"{w}×{h}, {self.fps:.2f} i/s, {self.duration:.2f} s, {self.video_codec}, {son}"

    def to_dict(self) -> dict:
        return asdict(self)


def _check_file(path: str | os.PathLike) -> Path:
    p = Path(path)
    if not p.is_file():
        raise MediaError(f"Fichier introuvable : {p}")
    if p.stat().st_size == 0:
        raise MediaError(f"Le fichier est vide : {p.name}")
    return p


def _fraction(text: str | None) -> float:
    if not text or text in ("0/0", "N/A"):
        return 0.0
    if "/" in text:
        a, b = text.split("/", 1)
        return float(a) / float(b) if float(b) else 0.0
    return float(text)


def probe_video(path: str | os.PathLike) -> VideoInfo:
    """Propriétés d'une vidéo (ffprobe ; à défaut, analyse de la sortie de ``ffmpeg -i``)."""
    p = _check_file(path)
    if ffmpeg.find_ffprobe():
        try:
            return _probe_with_ffprobe(p)
        except FFmpegError as exc:
            raise MediaError(f"Vidéo illisible ou format non pris en charge : {p.name}", exc.details) from exc
    return _probe_with_ffmpeg(p)


def _probe_with_ffprobe(p: Path) -> VideoInfo:
    out = ffmpeg.capture(["-print_format", "json", "-show_format", "-show_streams", str(p)], tool="ffprobe", timeout=60)
    data = json.loads(out.decode("utf-8", "replace") or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise MediaError(f"Ce fichier ne contient pas d'image vidéo : {p.name}")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = _fraction(data.get("format", {}).get("duration")) or _fraction(video.get("duration"))
    rotation = 0
    for sd in video.get("side_data_list", []) or []:
        if "rotation" in sd:
            rotation = int(round(float(sd["rotation"]))) % 360
    if not rotation and "rotate" in (video.get("tags") or {}):
        rotation = int(video["tags"]["rotate"]) % 360
    if duration <= 0:
        raise MediaError(f"Durée de la vidéo inconnue ou nulle : {p.name}")
    return VideoInfo(
        path=str(p), duration=duration, width=int(video.get("width", 0)), height=int(video.get("height", 0)),
        fps=_fraction(video.get("avg_frame_rate")) or _fraction(video.get("r_frame_rate")),
        video_codec=video.get("codec_name", "?"), rotation=rotation, has_audio=audio is not None,
        audio_codec=audio.get("codec_name") if audio else None,
        audio_sample_rate=int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
        audio_channels=int(audio["channels"]) if audio and audio.get("channels") else None,
    )


_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID = re.compile(r"Stream #\S+.*?Video:\s*(\w+).*?(\d{2,5})x(\d{2,5})(?:.*?([\d.]+)\s*fps)?")
_AUD = re.compile(r"Stream #\S+.*?Audio:\s*(\w+).*?(\d{4,6})\s*Hz,\s*([\w.]+)")


def _probe_with_ffmpeg(p: Path) -> VideoInfo:
    """Repli quand ffprobe manque (FFmpeg d'imageio-ffmpeg) : on lit ce qu'affiche ``ffmpeg -i``."""
    import subprocess

    # « ffmpeg -i fichier » sans sortie : FFmpeg décrit le fichier puis s'arrête en erreur (attendu).
    r = subprocess.run([ffmpeg.require_ffmpeg(), "-hide_banner", "-nostdin", "-i", str(p)],
                       capture_output=True, timeout=60, **ffmpeg._popen_kwargs())
    text = r.stderr.decode("utf-8", "replace")
    d, v, a = _DUR.search(text), _VID.search(text), _AUD.search(text)
    if not v:
        raise MediaError(f"Vidéo illisible ou format non pris en charge : {p.name}", text[-1500:])
    duration = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    rot = re.search(r"rotation of (-?[\d.]+) degrees|rotate\s*:\s*(-?\d+)", text)
    rotation = int(round(float(rot.group(1) or rot.group(2)))) % 360 if rot else 0
    chans = {"mono": 1, "stereo": 2}.get(a.group(3), None) if a else None
    return VideoInfo(str(p), duration, int(v.group(2)), int(v.group(3)), float(v.group(4) or 0), v.group(1),
                     rotation, a is not None, a.group(1) if a else None, int(a.group(2)) if a else None, chans)


def extract_audio(path: str | os.PathLike, sample_rate: int = 16000, channels: int = 1,
                  cancel: threading.Event | None = None, max_seconds: float | None = None) -> np.ndarray:
    """Son d'un fichier (vidéo ou audio) en float32 ``(n,)`` mono ou ``(n, ch)``, sans fichier temporaire."""
    p = _check_file(path)
    args = ["-i", str(p), "-vn", "-ac", str(channels), "-ar", str(sample_rate)]
    if max_seconds:
        args += ["-t", f"{max_seconds:.3f}"]
    args += ["-f", "f32le", "-acodec", "pcm_f32le", "pipe:1"]
    try:
        raw = ffmpeg.capture(args, cancel=cancel, timeout=1800)
    except FFmpegError as exc:
        raise MediaError(f"Impossible de lire le son de {p.name}", exc.details) from exc
    data = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    if data.size == 0:
        raise MediaError(f"Aucun son dans {p.name}.")
    return data if channels == 1 else data.reshape(-1, channels)


# ---------------------------------------------------------------------- groupe 2

@dataclass
class MixInfo:
    """Mixage reçu du groupe 2 (manifeste ``audiovision.mix/v1``)."""

    path: str
    duration: float
    sample_rate: int
    channels: int
    format: str = "wav"
    manifest_path: str | None = None
    warnings: list[str] = field(default_factory=list)
    project_file: str | None = None      # projet .avproj du groupe 2, s'il est retrouvé


def read_mix(path: str | os.PathLike) -> MixInfo:
    """Accepte le WAV du mixage, son manifeste ``.wav.json``, ou tout fichier audio.

    Les écarts avec le contrat (format autre que WAV, durée ou fréquence
    déclarées fausses) sont signalés dans ``warnings`` sans bloquer.
    """
    p = Path(path)
    manifest: dict | None = None
    if p.suffix.lower() == ".json":
        try:
            manifest = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ContractError(f"Manifeste du mixage illisible : {p.name}", str(exc)) from exc
        if manifest.get("schema") != MIX_SCHEMA:
            raise ContractError(f"Manifeste non reconnu ({manifest.get('schema')!r}) : {MIX_SCHEMA} attendu.")
        audio = Path(manifest.get("path", ""))
        audio = audio if audio.is_absolute() else p.parent / audio
        manifest_path = str(p)
    else:
        audio = p
        side = Path(str(p) + ".json")
        manifest_path = str(side) if side.is_file() else None
        if manifest_path:
            try:
                manifest = json.loads(side.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = None
    _check_file(audio)
    warnings: list[str] = []
    real = _audio_props(audio)
    if audio.suffix.lower() != ".wav":
        warnings.append(f"« {audio.name} » n'est pas un WAV : le contrat prévoit un WAV, il sera décodé.")
    if manifest:
        if manifest.get("sample_rate") and int(manifest["sample_rate"]) != real[1]:
            warnings.append(f"Fréquence déclarée {manifest['sample_rate']} Hz, réelle {real[1]} Hz.")
        if manifest.get("duration") and abs(float(manifest["duration"]) - real[0]) > 0.05:
            warnings.append(f"Durée déclarée {float(manifest['duration']):.2f} s, réelle {real[0]:.2f} s.")
    for w in warnings:
        log.warning("Mixage : %s", w)
    project_file = None
    if manifest and manifest.get("project") and manifest_path:
        cand = Path(manifest["project"])
        for c in ([cand] if cand.is_absolute() else [Path(manifest_path).parent / cand, Path(manifest_path).parent.parent / cand]):
            if c.is_file():
                project_file = str(c)
                break
    return MixInfo(str(audio), real[0], real[1], real[2], audio.suffix.lstrip(".").lower() or "wav",
                   manifest_path, warnings, project_file)


def _audio_props(path: Path) -> tuple[float, int, int]:
    try:
        import soundfile as sf

        info = sf.info(str(path))
        if info.frames > 0:
            return info.frames / info.samplerate, int(info.samplerate), int(info.channels)
    except Exception:
        pass
    data = extract_audio(path, 48000, 1)
    return data.size / 48000, 48000, 1
