"""Ligne de commande.

    python -m module_video                       # application complète (3 onglets)
    python -m module_video info video.mp4
    python -m module_video sync video.mp4 mix.wav
    python -m module_video export video.mp4 --mix mix.wav --auto -o final.mp4 [--srt s.srt --subs incrustes]
"""

from __future__ import annotations

import argparse
import json
import sys

from .core.errors import VideoError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="module_video", description="AudioVision Studio : studio vidéo (groupe 3)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("gui", help="ouvrir l'application (par défaut)")
    i = sub.add_parser("info", help="propriétés d'une vidéo")
    i.add_argument("video")
    s = sub.add_parser("sync", help="calage automatique du mixage sur la vidéo")
    s.add_argument("video")
    s.add_argument("mix")
    e = sub.add_parser("export", help="exporter le MP4 final")
    e.add_argument("video")
    e.add_argument("--mix")
    g = e.add_mutually_exclusive_group()
    g.add_argument("--offset", type=float, default=0.0, help="décalage du mixage en secondes")
    g.add_argument("--auto", action="store_true", help="calage automatique")
    e.add_argument("--srt")
    e.add_argument("--subs", choices=["aucun", "incrustes", "piste"], default="incrustes")
    e.add_argument("-o", "--output", required=True)
    a = p.parse_args(argv)

    if a.cmd in (None, "gui"):
        from .app import run_app

        return run_app()
    from .logging_setup import setup_logging

    setup_logging(console=False)
    try:
        if a.cmd == "info":
            from .core.media import probe_video

            print(json.dumps(probe_video(a.video).to_dict(), ensure_ascii=False, indent=2))
        elif a.cmd == "sync":
            from .core.sync import estimate_offset

            r = estimate_offset(a.video, a.mix)
            print(json.dumps({"offset": r.offset, "confidence": round(r.confidence, 3), "message": r.describe()},
                             ensure_ascii=False))
        elif a.cmd == "export":
            from .core.export import export_video
            from .core.project import ExportSettings, VideoProject
            from .core.sync import estimate_offset

            offset = estimate_offset(a.video, a.mix).offset if a.auto and a.mix else a.offset
            proj = VideoProject(a.video, a.mix, offset, a.srt, ExportSettings(subtitle_mode=a.subs if a.srt else "aucun"))
            res = export_video(proj, a.output, progress=lambda f, m: print(f"\r{m}   ", end="", file=sys.stderr))
            print(file=sys.stderr)
            print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    except VideoError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()  # transcription en processus séparé, y compris une fois empaqueté
    sys.exit(main())
