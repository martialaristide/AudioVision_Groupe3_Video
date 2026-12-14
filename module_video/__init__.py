"""
AudioVision Studio — Module 3 : studio vidéo et intégration (Groupe 3)
=====================================================================

Pose le mixage du groupe 2 sur une vidéo, le cale sur l'image, ajoute des
sous-titres et exporte un MP4. Réunit les trois modules dans une seule fenêtre.

Utilisation :

1. Application complète :      ``python -m module_video``
2. Ligne de commande :         ``python -m module_video export video.mp4 --mix mix.wav -o final.mp4``
3. Bibliothèque Python :       voir :mod:`module_video.core`
"""

from .core.errors import (Cancelled, ContractError, FFmpegError, MediaError, ProjectError, SubtitleError,
                          VideoError)
from .core.export import ExportResult, export_video
from .core.media import MixInfo, VideoInfo, probe_video, read_mix
from .core.project import ExportSettings, VideoProject
from .core.subtitles import Cue, SubtitleTrack, read_srt, write_srt
from .core.sync import SyncResult, estimate_offset

__version__ = "0.1.0"
MODULE_ID = "audiovision.video"

__all__ = [
    "VideoError", "MediaError", "FFmpegError", "ContractError", "ProjectError", "SubtitleError", "Cancelled",
    "VideoInfo", "MixInfo", "probe_video", "read_mix", "VideoProject", "ExportSettings", "export_video",
    "ExportResult", "estimate_offset", "SyncResult", "Cue", "SubtitleTrack", "read_srt", "write_srt",
    "__version__", "MODULE_ID",
]
