"""Transcription de la parole en sous-titres (Whisper, hors ligne).

Choix de conception :

- **faster-whisper** (CTranslate2) sur processeur, en ``int8`` : rapide sans
  carte graphique ; la carte graphique n'est utilisée que si elle est détectée.
- **Modèle livré avec l'application** (``third_party/whisper/<taille>``, ou
  ``%LOCALAPPDATA%\\AudioVision\\whisper\\<taille>``) et chargé avec
  ``local_files_only=True`` : aucun accès à internet pendant l'utilisation.
  Le script ``scripts/telecharger_modele_whisper.py`` le télécharge une fois.
- **Source à privilégier : les voix séparées du groupe 1**, une par
  intervenant. Elles sont propres (pas de musique) et on sait qui parle. Leurs
  morceaux sont replacés sur la timeline du mixage du groupe 2 (``Clip.start``,
  ``in_point``, ``duration``) puis sur l'image (décalage du calage).
  À défaut : le mixage, ou le son de la vidéo.
- **Garde-fous contre les phrases inventées** sur le silence ou la musique :
  détection de voix (VAD), pas de reprise du texte précédent, et rejet des
  segments improbables (``no_speech_prob``, ``avg_logprob``, ``compression_ratio``).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Protocol

import numpy as np

from .errors import Cancelled, MediaError, VideoError
from .media import extract_audio
from .subtitles import Cue, SubtitleTrack, make_readable

log = logging.getLogger(__name__)

RATE = 16000
MODEL_SIZES = ("small", "base", "tiny", "medium")     # ordre de préférence
DEFAULT_SIZE = "small"
ENV_MODEL = "AUDIOVISION_WHISPER_MODEL"
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]

# seuils de rejet d'un segment (valeurs d'usage de Whisper)
MAX_NO_SPEECH = 0.6
MIN_AVG_LOGPROB = -1.0
MAX_COMPRESSION = 2.4


class TranscriptionError(VideoError):
    """Transcription impossible (modèle absent, bibliothèque manquante...)."""


class NoSpeech(VideoError):
    """Aucune parole détectée."""

    def __init__(self, message: str = "Aucune parole détectée : aucun sous-titre n'a été créé."):
        super().__init__(message)


@dataclass
class RawSegment:
    start: float
    end: float
    text: str
    no_speech_prob: float = 0.0
    avg_logprob: float = 0.0
    compression_ratio: float = 1.0

    def plausible(self) -> bool:
        if not self.text.strip() or self.end <= self.start:
            return False
        if self.no_speech_prob > MAX_NO_SPEECH and self.avg_logprob < MIN_AVG_LOGPROB:
            return False
        return self.compression_ratio <= MAX_COMPRESSION


class Engine(Protocol):
    def transcribe(self, samples: np.ndarray, language: str | None) -> Iterable[RawSegment]: ...


# ---------------------------------------------------------------------- modèle

def model_dirs() -> list[Path]:
    """Dossiers où chercher les modèles, du plus spécifique au plus général."""
    dirs = []
    env = os.environ.get(ENV_MODEL)
    if env:
        dirs.append(Path(env))
    bases = [_PACKAGE_ROOT]
    if getattr(sys, "frozen", False):
        if getattr(sys, "_MEIPASS", None):
            bases.append(Path(sys._MEIPASS))
        bases.append(Path(sys.executable).resolve().parent)
    dirs += [b / "third_party" / "whisper" for b in bases]
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    dirs.append(Path(local or Path.home() / ".local" / "share") / "AudioVision" / "whisper")
    return dirs


def find_model(size: str | None = None) -> Path | None:
    """Dossier d'un modèle CTranslate2 complet (``model.bin``), ou ``None``."""
    sizes = [size] if size else list(MODEL_SIZES)
    for d in model_dirs():
        if (d / "model.bin").is_file():  # AUDIOVISION_WHISPER_MODEL pointe directement sur un modèle
            return d
        for s in sizes:
            if (d / s / "model.bin").is_file():
                return d / s
    return None


def default_threads(logical: int | None = None) -> int:
    """Nombre de fils pour Whisper : un quart des fils du processeur (2 au moins, 4 au plus).

    Cas réel : un portable Core i7-7700HQ (4 cœurs, 8 fils) s'est figé quand
    Whisper occupait 7 fils pendant plusieurs minutes (surchauffe). Avec 2 fils,
    les cœurs physiques restent en partie libres pour Windows et l'aperçu.
    ``AUDIOVISION_WHISPER_THREADS`` permet d'imposer une autre valeur.
    """
    env = os.environ.get("AUDIOVISION_WHISPER_THREADS")
    if env and env.isdigit() and int(env) > 0:
        return int(env)
    n = logical or os.cpu_count() or 2
    return max(1, min(n // 2, max(2, min(4, n // 4))))


def available_models() -> list[tuple[str, Path]]:
    """Modèles présents sur ce PC, du plus léger au plus précis."""
    ordre = ("tiny", "base", "small", "medium")
    trouves = {}
    for d in model_dirs():
        if (d / "model.bin").is_file():
            trouves.setdefault(d.name, d)
        for s in ordre:
            if (d / s / "model.bin").is_file():
                trouves.setdefault(s, d / s)
    return [(s, trouves[s]) for s in ordre if s in trouves] + \
           [(k, v) for k, v in trouves.items() if k not in ordre]


def availability() -> tuple[bool, str]:
    """La transcription est-elle possible sur ce PC ? Et sinon, pourquoi (en français)."""
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False, ("La bibliothèque de transcription n'est pas installée. "
                       "Relancez installer_windows.bat (ou pip install -r requirements-whisper.txt).")
    m = find_model()
    if m is None:
        return False, ("Aucun modèle Whisper trouvé. Lancez une fois, avec internet : "
                       "python scripts/telecharger_modele_whisper.py")
    return True, f"Modèle Whisper : {m.name} ({m})"


class WhisperEngine:
    """faster-whisper, hors ligne. Le chargement prend quelques secondes."""

    def __init__(self, model_dir: str | os.PathLike | None = None, threads: int | None = None):
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise TranscriptionError(availability()[1], str(exc)) from exc
        path = Path(model_dir) if model_dir else find_model()
        if path is None or not (path / "model.bin").is_file():
            raise TranscriptionError(availability()[1])
        device, compute = "cpu", "int8"
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                device, compute = "cuda", "float16"
        except Exception:
            pass
        try:
            self.model = WhisperModel(str(path), device=device, compute_type=compute, local_files_only=True,
                                      cpu_threads=threads or default_threads())
        except Exception as exc:
            raise TranscriptionError(f"Le modèle Whisper n'a pas pu être chargé ({path.name}).", str(exc)) from exc
        self.name = path.name
        log.info("Whisper : modèle %s sur %s (%s)", path.name, device, compute)

    def transcribe(self, samples: np.ndarray, language: str | None) -> Iterator[RawSegment]:
        segments, _info = self.model.transcribe(
            samples.astype(np.float32), language=language, beam_size=5, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500}, condition_on_previous_text=False,
            no_speech_threshold=MAX_NO_SPEECH, log_prob_threshold=MIN_AVG_LOGPROB,
            compression_ratio_threshold=MAX_COMPRESSION)
        for s in segments:  # générateur : le calcul se fait au fil de la lecture
            yield RawSegment(s.start, s.end, s.text.strip(), s.no_speech_prob, s.avg_logprob, s.compression_ratio)


# ---------------------------------------------------------------------- sources

@dataclass
class Region:
    """Morceau d'un fichier son à transcrire, et sa place sur la timeline finale."""

    source: str
    src_start: float          # s, début dans le fichier
    duration: float | None    # s (None : jusqu'à la fin)
    timeline_start: float     # s, position du début sur la timeline (avant calage)
    speaker: str | None = None


def regions_from_mix_project(project) -> list[Region]:
    """Voix du groupe 1 telles que placées dans le projet du groupe 2 (objet ``Project`` ou chemin ``.avproj``).

    Seules les pistes de voix non coupées sont prises ; les morceaux bouclés
    (musique) et coupés sont ignorés. Un intervenant par piste de voix :
    « Intervenant A », « Intervenant B »... (ou le nom donné par le groupe 1).
    """
    if isinstance(project, (str, os.PathLike)):
        try:
            from module_mixage.api import load_project
        except ImportError as exc:
            raise TranscriptionError("Le module du groupe 2 est nécessaire pour lire ce projet.") from exc
        project = load_project(project)
    voix = [t for t in project.tracks
            if getattr(getattr(t, "kind", None), "value", str(getattr(t, "kind", ""))) in ("voix_principale", "voix_secondaire")
            and not getattr(t, "mute", False) and t.clips]
    regions = []
    for i, track in enumerate(voix):
        nom = next((c.name for c in track.clips if (c.name or "").startswith("Intervenant")), None)
        speaker = nom or f"Intervenant {chr(ord('A') + i)}"
        for c in track.clips:
            if getattr(c, "muted", False) or getattr(c, "loop", False):
                continue
            regions.append(Region(c.source, c.in_point, c.duration, c.start, speaker))
    return regions


@dataclass
class TranscriptionResult:
    track: SubtitleTrack
    speakers: list[str] = field(default_factory=list)
    speech_seconds: float = 0.0
    rejected: int = 0

    def summary(self) -> str:
        qui = f", {len(self.speakers)} intervenants" if len(self.speakers) > 1 else ""
        return f"{len(self.track.cues)} sous-titres{qui}, {self.speech_seconds:.0f} s de parole."


def transcribe_regions(regions: list[Region], engine: Engine, *, language: str | None = "fr",
                       offset: float = 0.0, video_duration: float | None = None, progress=None,
                       cancel: threading.Event | None = None) -> TranscriptionResult:
    """Transcrit chaque morceau, replace les phrases sur l'image et applique les règles de lisibilité.

    :param offset: décalage du calage (s), ajouté à tous les horodatages
        (0 pour le son de la vidéo elle-même, déjà calé sur l'image).
    """
    if not regions:
        raise MediaError("Rien à transcrire : choisissez une source contenant de la parole.")
    sons: dict[str, np.ndarray] = {}
    morceaux = []
    for r in regions:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if r.source not in sons:
            sons[r.source] = extract_audio(r.source, RATE, 1, cancel=cancel)
        x = sons[r.source]
        a = int(round(r.src_start * RATE))
        b = x.size if r.duration is None else min(x.size, a + int(round(r.duration * RATE)))
        if b > a:
            morceaux.append((r, x[a:b]))
    total = sum(m.size for _, m in morceaux) / RATE or 1.0
    fait, cues, rejetes, parole, intervenants = 0.0, [], 0, 0.0, []
    for r, samples in morceaux:
        for seg in engine.transcribe(samples, language):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if progress:
                progress(min(0.99, (fait + seg.end) / total), f"Transcription : {int(100 * (fait + seg.end) / total)} %")
            if not seg.plausible():
                rejetes += 1
                continue
            t0, t1 = r.timeline_start + seg.start + offset, r.timeline_start + seg.end + offset
            cues.append(Cue(t0, t1, seg.text, r.speaker))
            parole += seg.end - seg.start
            if r.speaker and r.speaker not in intervenants:
                intervenants.append(r.speaker)
        fait += samples.size / RATE
    if rejetes:
        log.info("Transcription : %d segment(s) improbable(s) écarté(s)", rejetes)
    if not cues:
        raise NoSpeech()
    # Le nom de l'intervenant entre dans le texte (et donc dans le calcul des
    # 42 caractères par ligne) ; avec un seul intervenant, on ne le répète pas.
    for c in cues:
        if len(intervenants) > 1 and c.speaker:
            c.text = f"{c.speaker} : {c.text}"
        c.speaker = None
    cues = SubtitleTrack(cues).shifted(0.0).cues   # rien avant le début de l'image
    lisibles = make_readable(cues, video_duration)
    if progress:
        progress(1.0, "Transcription terminée")
    return TranscriptionResult(SubtitleTrack(lisibles, language or "fr"), intervenants, parole, rejetes)



# ---------------------------------------------------------------------- processus séparé

def _lower_priority() -> None:
    """Priorité basse pour ce processus : le reste du PC passe avant la transcription."""
    try:
        if os.name == "nt":
            import ctypes

            BELOW_NORMAL = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
        else:
            os.nice(10)
    except Exception:  # pragma: no cover - dépend du système
        pass


def _load(spec: str):
    module, _, name = spec.partition(":")
    import importlib

    return getattr(importlib.import_module(module), name)


def _child(queue, regions, engine_spec, engine_kwargs, language, offset, video_duration, low_priority):
    if low_priority:
        _lower_priority()
    try:
        moteur = _load(engine_spec)(**engine_kwargs)
        queue.put(("p", 0.02, "Modèle chargé, transcription en cours…"))
        res = transcribe_regions(regions, moteur, language=language, offset=offset, video_duration=video_duration,
                                 progress=lambda f, m: queue.put(("p", f, m)))
        queue.put(("ok", res))
    except VideoError as exc:
        queue.put(("err", type(exc).__name__, str(exc), exc.details))
    except BaseException as exc:  # jamais de trace Python à l'écran
        queue.put(("err", "TranscriptionError", f"Erreur pendant la transcription : {exc}", repr(exc)))


def run_transcription_process(regions: list[Region], *, engine: str = "module_video.core.transcribe:WhisperEngine",
                              engine_kwargs: dict | None = None, language: str | None = "fr", offset: float = 0.0,
                              video_duration: float | None = None, progress=None,
                              cancel: threading.Event | None = None, low_priority: bool = True) -> TranscriptionResult:
    """Transcription dans un **processus séparé**, en priorité basse.

    - le processeur reste partagé avec Windows et l'interface (plus de PC figé) ;
    - Annuler arrête le processus immédiatement, même au milieu d'une phrase ;
    - si le processus meurt (mémoire insuffisante...), un message clair remplace le plantage.
    """
    import multiprocessing as mp
    import queue as q

    ctx = mp.get_context("spawn")
    file = ctx.Queue()
    proc = ctx.Process(target=_child, daemon=True,
                       args=(file, regions, engine, engine_kwargs or {}, language, offset, video_duration, low_priority))
    if progress:
        progress(0.0, "Chargement du modèle Whisper…")
    proc.start()
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                msg = file.get(timeout=0.1)
            except q.Empty:
                if not proc.is_alive():
                    try:  # dernier message arrivé juste avant la fin
                        msg = file.get(timeout=0.5)
                    except q.Empty:
                        raise TranscriptionError(
                            "La transcription s'est arrêtée brutalement (mémoire insuffisante ?). "
                            "Essayez le modèle « base », plus léger.", f"code de sortie {proc.exitcode}")
                else:
                    continue
            if msg[0] == "p":
                if progress:
                    progress(msg[1], msg[2])
            elif msg[0] == "ok":
                return msg[1]
            else:
                _, nom, texte, details = msg
                raise {"NoSpeech": NoSpeech, "Cancelled": Cancelled}.get(nom, TranscriptionError)(texte) \
                    if nom != "TranscriptionError" else TranscriptionError(texte, details)
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(2.0)
            if proc.is_alive():
                proc.kill()
        proc.join(1.0)
        file.close()
