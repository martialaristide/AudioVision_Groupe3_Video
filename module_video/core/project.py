"""Projet vidéo : ce que l'utilisateur a choisi dans l'onglet « Studio vidéo ».

Enregistré en JSON (schéma ``audiovision.studio/v1``), chemins relatifs au
fichier projet avec des « / », écriture atomique : le dossier du projet peut
être copié sur un autre PC.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import ProjectError

SCHEMA = "audiovision.studio/v1"
SUBTITLE_MODES = ("aucun", "incrustes", "piste")


@dataclass
class ExportSettings:
    subtitle_mode: str = "aucun"     # aucun | incrustes (dans l'image) | piste (désactivables)
    crf: int = 20                    # qualité H.264 (plus petit = meilleur, 18 à 28)
    preset: str = "veryfast"
    audio_bitrate_kbps: int = 192

    def validate(self) -> None:
        if self.subtitle_mode not in SUBTITLE_MODES:
            raise ProjectError(f"Mode de sous-titres inconnu : {self.subtitle_mode}")
        if not 0 <= self.crf <= 51:
            raise ProjectError("La qualité vidéo (CRF) doit être comprise entre 0 et 51.")


@dataclass
class VideoProject:
    video: str | None = None
    mix: str | None = None
    offset: float = 0.0                  # s, retard appliqué au mixage (voir sync.py)
    subtitles: str | None = None         # fichier SRT
    export: ExportSettings = field(default_factory=ExportSettings)
    path: str | None = None              # fichier projet (non enregistré dedans)
    metadata: dict = field(default_factory=dict)

    # ------------------------------------------------------------------ fichier
    def to_dict(self, base: Path | None = None) -> dict:
        def rel(p: str | None) -> str | None:
            if not p:
                return None
            if base is None:
                return Path(p).as_posix()
            try:
                return Path(os.path.relpath(p, base)).as_posix()
            except ValueError:  # autre lecteur sous Windows : chemin absolu
                return Path(p).as_posix()

        return {"schema": SCHEMA, "video": rel(self.video), "mix": rel(self.mix), "offset": round(self.offset, 4),
                "subtitles": rel(self.subtitles), "export": asdict(self.export), "metadata": self.metadata}

    def save(self, path: str | os.PathLike | None = None) -> str:
        p = Path(path or self.path or "")
        if not str(p):
            raise ProjectError("Aucun nom de fichier pour enregistrer le projet.")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(p.parent.resolve()), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        self.path = str(p)
        return str(p)

    @classmethod
    def load(cls, path: str | os.PathLike) -> "VideoProject":
        p = Path(path)
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProjectError(f"Projet illisible : {p.name}", str(exc)) from exc
        if d.get("schema") != SCHEMA:
            raise ProjectError(f"Ce fichier n'est pas un projet AudioVision Studio : {p.name}")

        def absolu(v: str | None) -> str | None:
            if not v:
                return None
            q = Path(v)
            return str(q if q.is_absolute() else (p.parent / q).resolve())

        exp = ExportSettings(**{k: v for k, v in (d.get("export") or {}).items() if k in ExportSettings.__dataclass_fields__})
        exp.validate()
        return cls(absolu(d.get("video")), absolu(d.get("mix")), float(d.get("offset", 0.0)),
                   absolu(d.get("subtitles")), exp, str(p), dict(d.get("metadata") or {}))
