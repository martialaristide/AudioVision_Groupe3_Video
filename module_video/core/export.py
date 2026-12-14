"""Export du MP4 final : image de la vidéo + mixage du groupe 2 calé + sous-titres.

Règles respectées :

- les originaux ne sont jamais modifiés ; un export vers un fichier source est
  refusé ; un fichier existant n'est pas écrasé (suffixe ``_1``, ``_2``...) ;
- FFmpeg écrit d'abord dans un fichier temporaire du même dossier, renommé à
  la fin : une annulation ou une erreur ne laisse aucun MP4 à moitié écrit ;
- la vidéo garde sa durée : le mixage est décalé (calage), complété par du
  silence ou coupé pour tomber juste ;
- l'image est recopiée telle quelle quand c'est possible (rapide, sans perte) ;
  elle n'est réencodée qu'en H.264 pour incruster des sous-titres ou si son
  format ne convient pas au MP4.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import ffmpeg
from .errors import Cancelled, FFmpegError, MediaError, VideoError
from .media import MixInfo, VideoInfo, probe_video, read_mix
from .project import ExportSettings, VideoProject
from .subtitles import SubtitleTrack, read_srt, write_srt

log = logging.getLogger(__name__)

VIDEO_SCHEMA = "audiovision.video/v1"
COPYABLE_CODECS = ("h264", "hevc")
SUB_STYLE = "FontName=Arial,Fontsize=18,PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=22"


@dataclass
class ExportResult:
    path: str
    duration: float
    video_copied: bool
    audio_source: str            # « mixage » ou « original »
    offset: float
    subtitle_mode: str
    manifest_path: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def safe_output(output: str | os.PathLike, sources: list[str | None], overwrite: bool = False) -> Path:
    """Refuse d'écrire sur une source ; ajoute _1, _2... si le fichier existe."""
    out = Path(output).with_suffix(".mp4").resolve()
    src = {os.path.normcase(str(Path(s).resolve())) for s in sources if s}
    if os.path.normcase(str(out)) in src:
        raise VideoError("Le fichier de sortie est un fichier source (vidéo, mixage ou sous-titres) : choisissez un autre nom.")
    if out.exists() and not overwrite:
        i = 1
        while out.with_name(f"{out.stem}_{i}{out.suffix}").exists():
            i += 1
        out = out.with_name(f"{out.stem}_{i}{out.suffix}")
    return out


def _audio_filter(offset: float, duration: float) -> str:
    """Mixage -> 48 kHz stéréo, décalé de ``offset``, exactement ``duration`` secondes."""
    parts = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
    if offset > 0:
        parts.append(f"adelay=delays={int(round(offset * 1000))}:all=1")
    elif offset < 0:
        parts += [f"atrim=start={-offset:.3f}", "asetpts=PTS-STARTPTS"]
    parts += ["apad", f"atrim=end={duration:.3f}", "asetpts=PTS-STARTPTS"]
    return ",".join(parts)


def build_command(info: VideoInfo, output: str, mix: MixInfo | None = None, offset: float = 0.0,
                  srt: str | None = None, settings: ExportSettings | None = None,
                  caps: dict | None = None) -> tuple[list[str], bool]:
    """Arguments FFmpeg (sans l'exécutable) et indicateur « image recopiée ».

    Pour l'incrustation, ``srt`` doit être un nom simple, relatif au dossier de
    travail de FFmpeg (voir :func:`export_video`).
    """
    settings = settings or ExportSettings()
    caps = caps or ffmpeg.capabilities()
    mode = settings.subtitle_mode if srt else "aucun"
    args = ["-y", "-i", info.path]
    if mix is not None:
        args += ["-i", mix.path]
    sub_index = None
    if mode == "piste":
        sub_index = 2 if mix is not None else 1
        args += ["-i", srt]

    filters, vmap, amap = [], "0:v:0", None
    if mode == "incrustes":
        filters.append(f"[0:v:0]subtitles=filename={srt}:charenc=UTF-8:force_style='{SUB_STYLE}'[v]")
        vmap = "[v]"
    if mix is not None:
        filters.append(f"[1:a:0]{_audio_filter(offset, info.duration)}[a]")
        amap = "[a]"
    elif info.has_audio:
        amap = "0:a:0"
    if filters:
        args += ["-filter_complex", ";".join(filters)]
    args += ["-map", vmap]
    if amap:
        args += ["-map", amap]
    if sub_index is not None:
        args += ["-map", f"{sub_index}:0"]

    copy_video = mode != "incrustes" and info.video_codec in COPYABLE_CODECS
    if copy_video:
        args += ["-c:v", "copy"]
        if info.video_codec == "hevc":
            args += ["-tag:v", "hvc1"]  # lisible par les lecteurs Apple et Windows
    elif caps.get("libx264"):
        args += ["-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf), "-pix_fmt", "yuv420p"]
    else:
        args += ["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p"]
    if amap:
        args += ["-c:a", "aac", "-b:a", f"{settings.audio_bitrate_kbps}k", "-ar", "48000", "-ac", "2"]
    if sub_index is not None:
        args += ["-c:s", "mov_text", "-metadata:s:s:0", "language=fre", "-disposition:s:0", "default"]
    args += ["-t", f"{info.duration:.3f}", "-movflags", "+faststart", "-f", "mp4", output]
    return args, copy_video


def export_video(project: VideoProject, output: str | os.PathLike, *, overwrite: bool = False,
                 progress=None, cancel: threading.Event | None = None, write_manifest: bool = True) -> ExportResult:
    """Exporte le MP4 final. Voir les règles en tête du module."""
    if not project.video:
        raise VideoError("Choisissez d'abord une vidéo.")
    settings = project.export
    settings.validate()
    if progress:
        progress(0.0, "Analyse de la vidéo")
    info = probe_video(project.video)
    mix = read_mix(project.mix) if project.mix else None
    warnings = list(mix.warnings) if mix else []
    if mix is None:
        warnings.append("Aucun mixage choisi : le son d'origine de la vidéo est conservé.")
    caps = ffmpeg.capabilities()

    mode = settings.subtitle_mode if project.subtitles else "aucun"
    if settings.subtitle_mode != "aucun" and not project.subtitles:
        warnings.append("Aucun fichier de sous-titres : export sans sous-titres.")
    if mode == "incrustes" and not caps.get("subtitles"):
        raise FFmpegError("Ce FFmpeg ne sait pas incruster de sous-titres (filtre « subtitles » absent). "
                          "Choisissez « piste de sous-titres » ou installez la version complète de FFmpeg.")

    out = safe_output(output, [project.video, project.mix, project.subtitles], overwrite)
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(f".{out.stem}.partiel.mp4")
    work = Path(tempfile.mkdtemp(prefix="avstudio_"))
    try:
        srt_arg = None
        if mode != "aucun":
            # Sous-titres recalés sur l'image et recopiés sous un nom simple : le filtre
            # « subtitles » de FFmpeg ne supporte pas bien « C:\\ », les apostrophes, les
            # espaces ni les accents dans un chemin. FFmpeg est lancé depuis ce dossier.
            track: SubtitleTrack = read_srt(project.subtitles).clipped(info.duration)
            if not track.cues:
                warnings.append("Le fichier de sous-titres ne contient aucun sous-titre dans la durée de la vidéo.")
                mode = "aucun"
            else:
                write_srt(track, work / "soustitres.srt")
                srt_arg = "soustitres.srt" if mode == "incrustes" else str(work / "soustitres.srt")
        eff = ExportSettings(**{**asdict(settings), "subtitle_mode": mode})
        args, copied = build_command(info, str(partial), mix, project.offset, srt_arg, eff, caps)
        ffmpeg.run(args, duration=info.duration, progress=progress, cancel=cancel, label="Export du MP4", cwd=work)
        if not partial.is_file() or partial.stat().st_size == 0:
            raise FFmpegError("FFmpeg n'a produit aucun fichier.")
        os.replace(partial, out)
    except BaseException:
        try:
            partial.unlink()
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)

    res = ExportResult(str(out), info.duration, copied, "mixage" if mix else "original", project.offset, mode,
                       warnings=warnings)
    if write_manifest:
        res.manifest_path = _write_manifest(res, project, info, mix)
    log.info("Export vidéo : %s (%.2f s, image %s, son %s, décalage %+.3f s, sous-titres %s)",
             out, info.duration, "recopiée" if copied else "réencodée", res.audio_source, project.offset, mode)
    return res


def _write_manifest(res: ExportResult, project: VideoProject, info: VideoInfo, mix: MixInfo | None) -> str:
    path = Path(res.path + ".json")
    data = {
        "schema": VIDEO_SCHEMA, "producer": "groupe3.video", "path": Path(res.path).name,
        "duration": round(res.duration, 6), "video_source": Path(info.path).name,
        "audio": {"source": res.audio_source, "mix": Path(mix.path).name if mix else None, "offset": round(res.offset, 4)},
        "subtitles": res.subtitle_mode, "video_copied": res.video_copied, "warnings": res.warnings,
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


__all__ = ["ExportResult", "build_command", "export_video", "safe_output", "Cancelled", "MediaError"]
