"""Erreurs du module vidéo.

Chaque erreur prévue porte un message en français destiné à l'utilisateur
(``str(err)``) et, à part, les détails techniques (``err.details``) qui vont
dans le journal. Même logique que ``MixageError`` côté groupe 2.
"""

from __future__ import annotations


class VideoError(Exception):
    """Erreur du module vidéo, affichable telle quelle à l'utilisateur."""

    def __init__(self, message: str, details: str | None = None):
        super().__init__(message)
        self.details = details


class MediaError(VideoError):
    """Fichier introuvable, vide, illisible ou sans la piste attendue."""


class FFmpegError(VideoError):
    """FFmpeg absent, en échec ou trop long."""


class ContractError(VideoError):
    """Manifeste d'échange (groupe 2) absent ou non conforme."""


class ProjectError(VideoError):
    """Projet vidéo incohérent ou illisible."""


class SubtitleError(VideoError):
    """Fichier de sous-titres illisible ou horodatage invalide."""


class Cancelled(VideoError):
    """Opération annulée par l'utilisateur."""

    def __init__(self, message: str = "Opération annulée.", details: str | None = None):
        super().__init__(message, details)
