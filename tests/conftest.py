"""Médias de test générés à la volée : vidéo avec bips repérables et mixage décalé."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from module_video.core import ffmpeg  # noqa: E402

SR = 48000
BIPS = [1.0, 2.3, 4.1]          # instants des bips dans le son de la caméra (s), espacés irrégulièrement
DECALAGE = 0.300                # le mixage est en avance de 300 ms sur l'image
DUREE = 6.0

needs_ffmpeg = pytest.mark.skipif(ffmpeg.find_ffmpeg() is None, reason="FFmpeg absent")


def bips(instants, duree=DUREE, sr=SR, freq=1000.0, amp=0.6, bruit=0.01, seed=0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = bruit * rng.standard_normal(int(duree * sr)).astype(np.float32)
    n = int(0.12 * sr)
    tone = amp * np.sin(2 * np.pi * freq * np.arange(n) / sr).astype(np.float32)
    for t in instants:
        i = int(round(t * sr))
        if 0 <= i < x.size:
            x[i:i + n] += tone[: x.size - i]
    return x


def premier_bip(x: np.ndarray, sr: int, seuil: float = 0.25) -> float:
    env = np.abs(x.mean(axis=1) if x.ndim == 2 else x)
    return int(np.argmax(env > seuil)) / sr


def _ffmpeg(*args):
    subprocess.run([ffmpeg.require_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="session")
def medias(tmp_path_factory):
    """Dossier au nom difficile avec : video.mp4 (mire + bips), mix.wav (+ manifeste), sous-titres.srt."""
    if ffmpeg.find_ffmpeg() is None:
        pytest.skip("FFmpeg absent")
    d = tmp_path_factory.mktemp("medias") / "Réunion d'équipe 2026 (copie)"
    d.mkdir()
    camera = d / "son_camera.wav"
    sf.write(camera, bips(BIPS, bruit=0.03, freq=900.0), SR, subtype="PCM_16")
    video = d / "Entretien filmé.mp4"
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={DUREE}", "-i", str(camera),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video))
    camera.unlink()

    # mixage du groupe 2 : mêmes bips 300 ms plus tôt, voix plus propre, musique de fond
    t = np.arange(int(DUREE * SR)) / SR
    musique = (0.05 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t))).astype(np.float32)
    voix = bips([b - DECALAGE for b in BIPS], bruit=0.002, freq=1000.0, seed=1)
    mix = d / "mix final é'.wav"
    sf.write(mix, np.stack([voix + musique, voix + musique], axis=1), SR, subtype="PCM_24")
    Path(str(mix) + ".json").write_text(
        '{"schema": "audiovision.mix/v1", "producer": "groupe2.mixage", "path": "mix final é\'.wav", '
        f'"format": "wav", "sample_rate": {SR}, "channels": 2, "duration": {DUREE}' + "}", encoding="utf-8")

    srt = d / "sous-titres.srt"
    srt.write_text("1\n00:00:00,500 --> 00:00:02,000\nBonjour à tous, voici l'équipe.\n\n"
                   "2\n00:00:02,500 --> 00:00:04,500\nÇa marche : accents, œ, apostrophes.\n", encoding="utf-8")
    return {"dir": d, "video": video, "mix": mix, "srt": srt}
