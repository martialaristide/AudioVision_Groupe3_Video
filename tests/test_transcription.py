"""Transcription : placement sur l'image, intervenants, garde-fous, annulation, vrai modèle si présent."""

from __future__ import annotations

import os
import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest
import soundfile as sf

from conftest import bips, needs_ffmpeg
from module_video.core import transcribe as tr
from module_video.core.errors import Cancelled
from module_video.core.transcribe import NoSpeech, RawSegment, Region, regions_from_mix_project, transcribe_regions


class OreilleBips:
    """Faux moteur qui « entend » les bips : une phrase par bip, à l'instant exact du bip."""

    def __init__(self, texte="Bonjour à tous", rejet_tous=False):
        self.texte, self.rejet_tous, self.appels = texte, rejet_tous, 0

    def transcribe(self, samples, language):
        self.appels += 1
        bloc = tr.RATE // 100                                   # énergie par tranches de 10 ms
        n = samples.size // bloc
        env = np.sqrt((samples[: n * bloc].reshape(n, bloc) ** 2).mean(axis=1)) > 0.2
        debuts = np.flatnonzero(env[1:] & ~env[:-1]) + 1
        if env.size and env[0]:
            debuts = np.r_[0, debuts]
        for i in debuts:
            t = i * bloc / tr.RATE
            yield RawSegment(t, t + 0.8, self.texte, no_speech_prob=0.9 if self.rejet_tous else 0.05,
                             avg_logprob=-1.5 if self.rejet_tous else -0.2)


@pytest.fixture
def voix(tmp_path):
    """Deux voix séparées (groupe 1) : A parle à 1,0 s et 3,0 s ; B à 2,0 s (dans leur fichier)."""
    a, b = tmp_path / "voix_A.wav", tmp_path / "voix_B.wav"
    sf.write(a, bips([1.0, 3.0], duree=5.0, sr=tr.RATE, bruit=0.001), tr.RATE)
    sf.write(b, bips([2.0], duree=5.0, sr=tr.RATE, bruit=0.001, seed=2), tr.RATE)
    return str(a), str(b)


def projet_groupe2(a, b):
    """Projet du groupe 2 réduit à ce que lit la transcription (mêmes attributs que module_mixage)."""
    clip = lambda src, start, inp, dur, name="", **k: NS(source=src, start=start, in_point=inp, duration=dur,
                                                         name=name, muted=k.get("muted", False), loop=k.get("loop", False))
    kind = lambda v: NS(value=v)
    return NS(tracks=[
        NS(name="Voix principale", kind=kind("voix_principale"), mute=False,
           clips=[clip(a, start=10.0, inp=0.5, dur=4.0, name="Intervenant A")]),   # A déplacée à 10 s, début coupé
        NS(name="Voix secondaire", kind=kind("voix_secondaire"), mute=False, clips=[clip(b, 0.0, 0.0, 5.0)]),
        NS(name="Musique", kind=kind("musique"), mute=False, clips=[clip(b, 0.0, 0.0, 60.0, loop=True)]),
    ])


@needs_ffmpeg
def test_voix_replacees_sur_la_timeline_puis_sur_l_image(voix):
    regions = regions_from_mix_project(projet_groupe2(*voix))
    assert [(r.speaker, r.timeline_start, r.src_start) for r in regions] == \
        [("Intervenant A", 10.0, 0.5), ("Intervenant B", 0.0, 0.0)]     # musique ignorée
    res = transcribe_regions(regions, OreilleBips(), offset=0.3)
    textes = [(round(c.start, 2), c.text) for c in res.track.cues]
    # A : bips à 1,0 et 3,0 s dans son fichier, lu depuis 0,5 s, posé à 10 s, puis +0,3 s de calage
    assert textes == [(2.3, "Intervenant B : Bonjour à tous"), (10.8, "Intervenant A : Bonjour à tous"),
                      (12.8, "Intervenant A : Bonjour à tous")]
    assert res.speakers == ["Intervenant A", "Intervenant B"]
    assert "3 sous-titres, 2 intervenants" in res.summary()


@needs_ffmpeg
def test_un_seul_intervenant_sans_nom_et_regles_de_lisibilite(voix):
    long = "Voici une phrase assez longue pour devoir être coupée en plusieurs lignes et même en deux sous-titres."
    res = transcribe_regions([Region(voix[0], 0.0, None, 0.0)], OreilleBips(long))
    for c in res.track.cues:
        assert not c.text.startswith("Intervenant")
        assert all(len(l) <= 42 for l in c.text.split("\n")) and len(c.text.split("\n")) <= 2


@needs_ffmpeg
def test_silence_aucune_parole_aucun_sous_titre(tmp_path):
    silence = tmp_path / "silence.wav"
    sf.write(silence, np.zeros(tr.RATE * 3, np.float32), tr.RATE)
    with pytest.raises(NoSpeech, match="Aucune parole"):
        transcribe_regions([Region(str(silence), 0.0, None, 0.0)], OreilleBips())


@needs_ffmpeg
def test_phrases_inventees_ecartees(voix):
    """Whisper invente parfois du texte sur la musique : segments improbables rejetés."""
    with pytest.raises(NoSpeech):
        transcribe_regions([Region(voix[0], 0.0, None, 0.0)], OreilleBips(rejet_tous=True))
    assert not RawSegment(0, 1, "Merci d'avoir regardé !", compression_ratio=3.1).plausible()
    assert RawSegment(0, 1, "Bonjour", no_speech_prob=0.7, avg_logprob=-0.3).plausible()


@needs_ffmpeg
def test_decalage_negatif_rien_avant_l_image(voix):
    res = transcribe_regions([Region(voix[1], 0.0, None, 0.0)], OreilleBips(), offset=-2.5)
    assert res.track.cues == [] or all(c.start >= 0 for c in res.track.cues)


@needs_ffmpeg
def test_annulation(voix):
    stop = threading.Event()
    stop.set()
    with pytest.raises(Cancelled):
        transcribe_regions([Region(voix[0], 0.0, None, 0.0)], OreilleBips(), cancel=stop)


def test_modele_cherche_hors_ligne(tmp_path, monkeypatch):
    monkeypatch.setenv(tr.ENV_MODEL, str(tmp_path / "aucun"))
    monkeypatch.setattr(tr, "_PACKAGE_ROOT", tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "local"))
    assert tr.find_model() is None
    ok, msg = tr.availability()
    assert not ok and ("telecharger_modele_whisper" in msg or "bibliothèque" in msg)
    modele = tmp_path / "third_party" / "whisper" / "base"
    modele.mkdir(parents=True)
    (modele / "model.bin").write_bytes(b"x")
    assert tr.find_model() == modele and tr.find_model("small") is None


# ---------------------------------------------------------------- vrai modèle (sur le PC de l'utilisateur)

@pytest.mark.slow
@needs_ffmpeg
@pytest.mark.skipif(tr.find_model() is None, reason="modèle Whisper absent (scripts/telecharger_modele_whisper.py)")
def test_vrai_modele_sur_du_silence_et_du_bruit(tmp_path):
    """Le vrai Whisper ne doit rien inventer sur du silence ni sur du bruit."""
    pytest.importorskip("faster_whisper")
    moteur = tr.WhisperEngine()
    for nom, x in (("silence", np.zeros(tr.RATE * 5, np.float32)),
                   ("bruit", (0.05 * np.random.default_rng(0).standard_normal(tr.RATE * 5)).astype(np.float32))):
        f = tmp_path / f"{nom}.wav"
        sf.write(f, x, tr.RATE)
        with pytest.raises(NoSpeech):
            transcribe_regions([Region(str(f), 0.0, None, 0.0)], moteur)



# ---------------------------------------------------------------- processus séparé (PC qui ne se fige plus)

class OreilleLente(OreilleBips):
    """Simule un vrai modèle sur un PC lent : chaque phrase prend du temps."""

    def transcribe(self, samples, language):
        import time

        for seg in super().transcribe(samples, language):
            time.sleep(1.5)
            yield seg


class MoteurQuiPlante:
    def __init__(self, **_):
        os._exit(3)               # comme un processus tué par le manque de mémoire


@needs_ffmpeg
def test_processus_separe_meme_resultat(voix):
    regions = regions_from_mix_project(projet_groupe2(*voix))
    etapes = []
    res = tr.run_transcription_process(regions, engine="test_transcription:OreilleBips", offset=0.3,
                                       progress=lambda f, m: etapes.append(f))
    assert [round(c.start, 2) for c in res.track.cues] == [2.3, 10.8, 12.8]
    assert etapes and etapes[-1] == 1.0


@needs_ffmpeg
def test_processus_separe_annulation_immediate(voix):
    import time

    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        tr.run_transcription_process([Region(voix[0], 0.0, None, 0.0)], engine="test_transcription:OreilleLente",
                                     cancel=stop)
    assert time.monotonic() - t0 < 4.5          # arrêté net, sans attendre la phrase en cours


@needs_ffmpeg
def test_processus_qui_meurt_message_clair(voix):
    with pytest.raises(tr.TranscriptionError, match="base"):
        tr.run_transcription_process([Region(voix[0], 0.0, None, 0.0)], engine="test_transcription:MoteurQuiPlante")


@needs_ffmpeg
def test_processus_separe_silence(tmp_path):
    silence = tmp_path / "silence.wav"
    sf.write(silence, np.zeros(tr.RATE * 2, np.float32), tr.RATE)
    with pytest.raises(NoSpeech):
        tr.run_transcription_process([Region(str(silence), 0.0, None, 0.0)], engine="test_transcription:OreilleBips")


def test_nombre_de_fils_raisonnable(monkeypatch):
    monkeypatch.delenv("AUDIOVISION_WHISPER_THREADS", raising=False)
    assert tr.default_threads(8) == 2          # i7-7700HQ (4 cœurs, 8 fils) : le portable qui s'est figé
    assert tr.default_threads(4) == 2
    assert tr.default_threads(2) == 1
    assert tr.default_threads(16) == 4 and tr.default_threads(32) == 4
    monkeypatch.setenv("AUDIOVISION_WHISPER_THREADS", "6")
    assert tr.default_threads(8) == 6
