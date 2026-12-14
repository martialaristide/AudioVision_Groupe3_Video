"""Calage automatique du mixage sur l'image.

Principe : la caméra a enregistré son propre son pendant le tournage. On
cherche le décalage qui superpose le mieux ce son et le mixage du groupe 2,
par **corrélation croisée** calculée par FFT.

On ne corrèle pas les signaux bruts (la musique du mixage et le bruit de la
caméra les rendent très différents) mais leurs **enveloppes d'attaque** :
l'énergie sur 10 ms glissantes, relevée chaque milliseconde, en échelle
logarithmique, dont on ne garde que les montées. Les débuts de syllabes et les claquements, communs aux deux,
dominent alors le calcul.

Convention : ``offset`` (s) est le retard à appliquer au mixage. Un offset de
+0,250 s fait démarrer le mixage 250 ms après le début de la vidéo ; un offset
négatif coupe le début du mixage.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np

from .errors import Cancelled, MediaError
from .media import extract_audio

log = logging.getLogger(__name__)

ANALYSIS_RATE = 16000     # Hz, fréquence d'analyse
ENVELOPE_RATE = 1000      # Hz, une valeur par milliseconde
MAX_ANALYSIS = 180.0      # s, durée analysée au plus (début des fichiers)


@dataclass
class SyncResult:
    offset: float          # s, retard à appliquer au mixage
    confidence: float      # 0..1
    score: float           # rapport entre le meilleur pic et le second (hors ±50 ms)

    @property
    def reliable(self) -> bool:
        return self.confidence >= 0.5

    def describe(self) -> str:
        sens = "après" if self.offset >= 0 else "avant"
        niveau = "fiable" if self.reliable else "incertain : vérifiez à l'écoute"
        return f"Mixage décalé de {abs(self.offset) * 1000:.0f} ms ({sens} le début de la vidéo), calage {niveau}."


def onset_envelope(x: np.ndarray, sr: int = ANALYSIS_RATE, rate: int = ENVELOPE_RATE) -> np.ndarray:
    """Enveloppe d'attaque normalisée, échantillonnée à ``rate`` Hz."""
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    hop = sr // rate
    n = x.size // hop
    if n < 10:
        raise MediaError("Son trop court pour caler automatiquement (moins de 10 ms).")
    # énergie sur 10 ms glissantes, une valeur par milliseconde : une fenêtre plus
    # courte que la période d'une note grave ferait « osciller » la musique
    from scipy.ndimage import uniform_filter1d

    power = uniform_filter1d(x[: n * hop].astype(np.float64) ** 2, size=10 * hop, mode="nearest")
    energy = np.sqrt(power[hop // 2::hop][:n])
    loud = 20 * np.log10(energy + 1e-6)
    rise = np.maximum(np.diff(loud, prepend=loud[0]), 0.0)
    rise -= rise.mean()
    std = rise.std()
    return (rise / std if std > 0 else rise).astype(np.float32)


def estimate_offset_arrays(video_audio: np.ndarray, mix_audio: np.ndarray, sr: int = ANALYSIS_RATE,
                           max_lag: float = 10.0) -> SyncResult:
    """Décalage entre deux signaux déjà chargés (voir la convention du module)."""
    a = onset_envelope(video_audio, sr)
    b = onset_envelope(mix_audio, sr)
    n = a.size + b.size - 1
    size = 1 << (n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)
    # corr[k] (k >= 0) : le mixage retardé de k ms ; corr[size - k] : avancé de k ms
    lags = np.concatenate([np.arange(0, a.size), np.arange(-(b.size - 1), 0)])
    values = np.concatenate([corr[: a.size], corr[size - (b.size - 1):]])
    keep = np.abs(lags) <= int(max_lag * ENVELOPE_RATE)
    lags, values = lags[keep], values[keep]
    if values.size == 0:
        raise MediaError("Aucun décalage possible dans la plage demandée.")
    i = int(np.argmax(values))
    best = float(values[i])
    # second pic, hors d'une zone de ±50 ms autour du premier
    far = np.abs(lags - lags[i]) > 50
    second = float(values[far].max()) if far.any() else 0.0
    # Hauteur du pic en écarts-types : un vrai calage dépasse 15, le hasard reste
    # vers 4 à 5. Le rapport au second pic écarte les sons répétitifs (musique
    # régulière), qui donnent plusieurs pics presque égaux.
    spread = float(values.std()) or 1.0
    z = (best - float(values.mean())) / spread
    score = best / second if second > 0 else float("inf")
    confidence = float(np.clip((z - 6.0) / 8.0, 0.0, 1.0) * np.clip((score - 1.0) / 0.15, 0.0, 1.0))
    result = SyncResult(offset=lags[i] / ENVELOPE_RATE, confidence=confidence, score=score)
    log.info("Calage : %+.3f s (confiance %.2f, rapport des pics %.2f)", result.offset, confidence, score)
    return result


def estimate_offset(video_path: str, mix_path: str, max_lag: float = 10.0,
                    cancel: threading.Event | None = None, progress=None) -> SyncResult:
    """Décalage à appliquer au mixage pour qu'il colle à l'image de ``video_path``."""
    if progress:
        progress(0.05, "Lecture du son de la vidéo")
    try:
        v = extract_audio(video_path, ANALYSIS_RATE, 1, cancel=cancel, max_seconds=MAX_ANALYSIS + max_lag)
    except MediaError as exc:
        raise MediaError("La vidéo n'a pas de son exploitable : calage automatique impossible, "
                         "réglez le décalage à la main.", exc.details) from exc
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if progress:
        progress(0.45, "Lecture du mixage")
    m = extract_audio(mix_path, ANALYSIS_RATE, 1, cancel=cancel, max_seconds=MAX_ANALYSIS + max_lag)
    if progress:
        progress(0.8, "Recherche du meilleur calage")
    res = estimate_offset_arrays(v, m, ANALYSIS_RATE, max_lag)
    if progress:
        progress(1.0, res.describe())
    return res
