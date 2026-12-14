"""Sous-titres : modèle, règles de lisibilité, lecture et écriture SRT.

La transcription Whisper (étape suivante du projet) produit des segments
horodatés ; ce module les découpe selon les règles d'usage du sous-titrage,
les décale avec le calage, les valide et les écrit en SRT UTF-8.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .errors import SubtitleError

MAX_CHARS = 42           # caractères par ligne
MAX_LINES = 2
MIN_DURATION = 1.0       # s
MAX_DURATION = 7.0       # s
MIN_GAP = 0.04           # s entre deux sous-titres (une image à 25 i/s)


@dataclass
class Cue:
    start: float
    end: float
    text: str
    speaker: str | None = None

    def validate(self, video_duration: float | None = None) -> None:
        if self.start < 0:
            raise SubtitleError(f"Début négatif ({self.start:.3f} s) : « {self.text[:30]} »")
        if self.end <= self.start:
            raise SubtitleError(f"La fin doit être après le début : « {self.text[:30]} »")
        if video_duration is not None and self.start >= video_duration:
            raise SubtitleError(f"Sous-titre après la fin de la vidéo ({self.start:.2f} s) : « {self.text[:30]} »")
        if not self.text.strip():
            raise SubtitleError(f"Sous-titre vide à {format_time(self.start)}.")

    @property
    def display_text(self) -> str:
        return f"{self.speaker} : {self.text}" if self.speaker else self.text


@dataclass
class SubtitleTrack:
    cues: list[Cue] = field(default_factory=list)
    language: str = "fr"

    def sorted(self) -> "SubtitleTrack":
        return SubtitleTrack(sorted(self.cues, key=lambda c: (c.start, c.end)), self.language)

    def shifted(self, seconds: float) -> "SubtitleTrack":
        """Décale tout (calage du mixage) ; ce qui tombe avant 0 est coupé ou retiré."""
        out = []
        for c in self.cues:
            s, e = c.start + seconds, c.end + seconds
            if e <= 0:
                continue
            out.append(Cue(max(0.0, s), e, c.text, c.speaker))
        return SubtitleTrack(out, self.language)

    def validate(self, video_duration: float | None = None) -> None:
        for c in self.cues:
            c.validate(video_duration)

    def clipped(self, video_duration: float) -> "SubtitleTrack":
        out = [Cue(c.start, min(c.end, video_duration), c.text, c.speaker)
               for c in self.cues if c.start < video_duration]
        return SubtitleTrack(out, self.language)


# ---------------------------------------------------------------------- lisibilité

def wrap(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Coupe un texte en lignes de ``max_chars`` au plus, sur les espaces."""
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    if cur:
        lines.append(cur)
    return lines


def balance(lines: list[str]) -> str:
    """Deux lignes de longueurs proches se lisent mieux qu'une longue et une courte."""
    if len(lines) != 2:
        return "\n".join(lines)
    words = " ".join(lines).split()
    best, best_gap = lines, abs(len(lines[0]) - len(lines[1]))
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if len(a) <= MAX_CHARS and len(b) <= MAX_CHARS and abs(len(a) - len(b)) < best_gap:
            best, best_gap = [a, b], abs(len(a) - len(b))
    return "\n".join(best)


def make_readable(cues: list[Cue], video_duration: float | None = None) -> list[Cue]:
    """Applique les règles : 2 lignes × 42 caractères, 1 à 7 s, pas de chevauchement.

    Un segment trop long est découpé en plusieurs sous-titres, le temps étant
    réparti au prorata du nombre de caractères.
    """
    out: list[Cue] = []
    for c in sorted(cues, key=lambda c: c.start):
        lines = wrap(c.text.replace("\n", " "))
        blocks = [lines[i:i + MAX_LINES] for i in range(0, len(lines), MAX_LINES)] or [[""]]
        total = sum(len(" ".join(b)) for b in blocks) or 1
        t = c.start
        span = max(c.end - c.start, 0.001)
        for b in blocks:
            d = span * len(" ".join(b)) / total
            out.append(Cue(t, t + d, balance(b), c.speaker))
            t += d
    # durées et chevauchements
    for i, c in enumerate(out):
        nxt = out[i + 1].start if i + 1 < len(out) else None
        limit = (nxt - MIN_GAP) if nxt is not None else (video_duration if video_duration else c.end + MAX_DURATION)
        c.end = min(max(c.end, c.start + MIN_DURATION), c.start + MAX_DURATION, max(limit, c.start + 0.2))
        if video_duration:
            c.end = min(c.end, video_duration)
    return [c for c in out if c.end > c.start and c.text.strip()]


# ---------------------------------------------------------------------- SRT

def format_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")


def parse_time(text: str) -> float:
    m = _TIME.fullmatch(text.strip())
    if not m:
        raise SubtitleError(f"Horodatage invalide : « {text.strip()} » (attendu 00:00:01,250)")
    h, mi, s, ms = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def to_srt(track: SubtitleTrack) -> str:
    blocks = []
    for i, c in enumerate(track.sorted().cues, 1):
        blocks.append(f"{i}\n{format_time(c.start)} --> {format_time(c.end)}\n{c.display_text}\n")
    return "\n".join(blocks)


def from_srt(text: str) -> SubtitleTrack:
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [l for l in block.split("\n")]
        if not lines or not lines[0].strip():
            continue
        if "-->" not in lines[0]:
            lines = lines[1:]  # numéro
        if not lines or "-->" not in lines[0]:
            raise SubtitleError(f"Bloc SRT invalide : « {block[:40]} »")
        a, b = lines[0].split("-->", 1)
        start, end = parse_time(a), parse_time(b.strip().split()[0])
        body = "\n".join(lines[1:]).strip()
        speaker = None
        m = re.match(r"^([^:\n]{1,30}) : (.+)$", body, re.S)
        if m and m.group(1).startswith("Intervenant"):
            speaker, body = m.group(1), m.group(2)
        cues.append(Cue(start, end, body, speaker))
    return SubtitleTrack(cues)


def write_srt(track: SubtitleTrack, path: str | os.PathLike) -> str:
    """Écrit en UTF-8 (sans BOM), de façon atomique."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(to_srt(track), encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return str(p)


def read_srt(path: str | os.PathLike) -> SubtitleTrack:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise SubtitleError(f"Fichier de sous-titres illisible : {p.name}", str(exc)) from exc
    for enc in ("utf-8-sig", "cp1252", "latin-1"):  # SRT Windows anciens
        try:
            return from_srt(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    raise SubtitleError(f"Encodage du fichier de sous-titres non reconnu : {p.name}")
