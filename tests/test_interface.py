"""Interface (sans écran : QT_QPA_PLATFORM=offscreen) : onglet Studio vidéo et fenêtre à trois onglets."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from conftest import DECALAGE, needs_ffmpeg  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def attendre(app, condition, delai=60.0):
    t0 = time.monotonic()
    while not condition() and time.monotonic() - t0 < delai:
        app.processEvents()
        time.sleep(0.02)
    return condition()


@needs_ffmpeg
def test_parcours_complet_dans_l_onglet(app, medias, tmp_path):
    from module_video.gui.studio import VideoStudio

    s = VideoStudio(workspace=tmp_path)
    assert not s.export_btn.isEnabled() and not s.auto_btn.isEnabled()
    assert s.set_video(str(medias["video"]))
    assert s.set_mix(str(medias["mix"]))
    assert s.auto_btn.isEnabled() and s.export_btn.isEnabled()

    s.auto_sync()                                     # dans un fil séparé
    assert s.busy() and not s.export_btn.isEnabled()  # interface verrouillée pendant le calcul
    assert attendre(app, lambda: not s.busy())
    app.processEvents()
    assert abs(s.offset_box.value() - DECALAGE * 1000) <= 5
    assert "fiable" in s.sync_info.text()

    assert s.set_subtitles(str(medias["srt"]))
    assert s.mode_box.currentData() == "incrustes"
    s.mode_box.setCurrentIndex(2)                     # piste désactivable (plus rapide)
    recu = []
    s.exported.connect(recu.append)
    s.export(str(tmp_path / "final.mp4"))
    assert attendre(app, lambda: not s.busy())
    app.processEvents()
    assert recu and Path(recu[0]).is_file() and "Terminé" in s.export_info.text()

    s.save_project(str(tmp_path / "projet.avstudio.json"))
    d = json.loads((tmp_path / "projet.avstudio.json").read_text(encoding="utf-8"))
    assert d["offset"] == pytest.approx(DECALAGE, abs=0.005) and d["export"]["subtitle_mode"] == "piste"
    s2 = VideoStudio(workspace=tmp_path)
    assert s2.load_project(str(tmp_path / "projet.avstudio.json"))
    assert s2.offset_box.value() == s.offset_box.value() and s2.mode_box.currentData() == "piste"
    s.shutdown()
    s2.shutdown()


@needs_ffmpeg
def test_annuler_l_export_depuis_l_interface(app, medias, tmp_path):
    from module_video.gui.studio import VideoStudio

    s = VideoStudio(workspace=tmp_path)
    s.set_video(str(medias["video"]))
    s.set_mix(str(medias["mix"]))
    s.mode_box.setCurrentIndex(0)
    s.project.export.preset = "veryslow"
    s.set_subtitles(str(medias["srt"]))
    s.mode_box.setCurrentIndex(1)                      # incrustation : réencodage
    s.export(str(tmp_path / "annule.mp4"))
    assert s.cancel_btn.isVisibleTo(s)
    s.cancel()
    assert attendre(app, lambda: not s.busy(), 10)
    app.processEvents()
    assert "annulée" in s.export_info.text() and not (tmp_path / "annule.mp4").exists()
    s.shutdown()


def test_erreur_lisible_sans_trace_python(app, tmp_path):
    from module_video.gui.studio import VideoStudio

    s = VideoStudio(workspace=tmp_path)
    assert not s.set_video(str(tmp_path / "absente.mp4"))
    assert "introuvable" in s.export_info.text() and "Traceback" not in s.export_info.text()


@needs_ffmpeg
def test_fenetre_trois_onglets_et_mixage_transmis(app, medias, tmp_path):
    pytest.importorskip("module_mixage")
    from module_video.app import MainWindow, apply_app_theme

    apply_app_theme(app)
    w = MainWindow(workspace=tmp_path)
    titres = [w.tabs.tabText(i) for i in range(w.tabs.count())]
    assert titres == ["1. Traitement vocal", "2. Montage audio", "3. Studio vidéo"]
    assert w.editor is not None
    w.studio.set_video(str(medias["video"]))

    w.editor.import_group1([str(medias["mix"])])       # une piste quelconque dans l'éditeur du groupe 2
    attendre(app, lambda: any(t.clips for t in w.editor.current_project().tracks), 20)
    w.editor.export_mix(str(tmp_path / "mix_groupe2.wav"), "wav")
    assert attendre(app, lambda: bool(w.studio.project.mix), 30)   # reçu par le studio sans clic
    assert Path(w.studio.project.mix).name.startswith("mix_groupe2")
    w.editor.shutdown()
    w.studio.shutdown()



def test_volume_de_l_apercu(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from module_video.gui import studio

    if not studio.HAVE_PREVIEW:
        pytest.skip("Qt Multimedia absent")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    p = studio.Preview()
    p.volume.setValue(50)
    assert 0 < p.video_out.volume() < 0.5 and p.video_out.volume() == p.mix_out.volume()  # échelle perçue
    p.volume.setValue(100)
    assert p.mix_out.volume() == pytest.approx(1.0)
    p.mute_btn.setChecked(True)
    assert p.video_out.isMuted() and p.mix_out.isMuted() and p.mute_btn.text() == "🔇"
    p.mute_btn.setChecked(False)
    p.volume.setValue(30)
    assert studio.Preview().volume.value() == 30                 # volume mémorisé



@needs_ffmpeg
def test_transcription_depuis_le_mixage_dans_l_onglet(app, medias, tmp_path):
    from test_transcription import OreilleBips

    from conftest import BIPS
    from module_video.gui.studio import VideoStudio

    s = VideoStudio(workspace=tmp_path)
    s.engine_factory = OreilleBips
    s._whisper = (True, "faux moteur")
    s.set_video(str(medias["video"]))
    s.set_mix(str(medias["mix"]))
    s.set_offset(DECALAGE)
    s.source_box.setCurrentIndex(1)                     # mixage du groupe 2
    assert s.whisper_btn.isEnabled()
    s.transcribe()
    assert attendre(app, lambda: not s.busy())
    app.processEvents()
    srt = list((tmp_path / "30_video").glob("*_soustitres.srt"))
    assert len(srt) == 1 and s.project.subtitles == str(srt[0])
    debuts = [round(c.start, 2) for c in s.track.cues]
    assert debuts == [round(b, 2) for b in BIPS]         # mixage en avance de 0,3 s, recalé sur l'image
    assert s.mode_box.currentData() == "incrustes" and "3 sous-titres" in s.srt_info.text()
    s.shutdown()


def test_bouton_whisper_desactive_sans_modele(app, tmp_path):
    from module_video.gui.studio import VideoStudio

    s = VideoStudio(workspace=tmp_path)
    s._whisper = (False, "Aucun modèle Whisper trouvé.")
    s._refresh()
    assert not s.whisper_btn.isEnabled()


@needs_ffmpeg
def test_voix_separees_lues_dans_l_editeur_du_groupe_2(app, medias, tmp_path):
    pytest.importorskip("module_mixage")
    import soundfile as sf
    from test_transcription import OreilleBips

    from conftest import bips
    from module_video.app import MainWindow

    a, b = tmp_path / "voix_A.wav", tmp_path / "voix_B.wav"
    sf.write(a, bips([1.0, 3.0], duree=5.0, sr=16000, bruit=0.001), 16000)
    sf.write(b, bips([2.0], duree=5.0, sr=16000, bruit=0.001, seed=2), 16000)
    w = MainWindow(workspace=tmp_path)
    w.editor.import_group1([str(a), str(b)])
    assert attendre(app, lambda: sum(len(t.clips) for t in w.editor.current_project().tracks) >= 2, 20)
    w.studio.engine_factory = OreilleBips
    w.studio._whisper = (True, "faux moteur")
    w.studio.set_video(str(medias["video"]))
    w.studio.source_box.setCurrentIndex(0)              # voix séparées
    w.studio._refresh()
    assert w.studio.whisper_btn.isEnabled()
    w.studio.transcribe()
    assert attendre(app, lambda: not w.studio.busy())
    app.processEvents()
    textes = [c.display_text for c in w.studio.track.cues]       # nom de l'intervenant + phrase
    assert textes and all(t.startswith(("Intervenant A", "Intervenant B")) for t in textes)
    assert "2 intervenants" in w.studio.srt_info.text()
    w.editor.shutdown()
    w.studio.shutdown()



@needs_ffmpeg
def test_source_de_transcription_choisie_automatiquement(app, medias, tmp_path):
    """Cas réel : éditeur du groupe 2 vide, l'utilisateur charge seulement une vidéo."""
    pytest.importorskip("module_mixage")
    from module_video.app import MainWindow

    w = MainWindow(workspace=tmp_path)
    w.studio._whisper = (True, "faux moteur")
    w.studio.set_video(str(medias["video"]))
    assert w.studio.source_box.currentData() == "video" and w.studio.whisper_btn.isEnabled()
    w.studio.source_box.setCurrentIndex(0)              # voix séparées : l'éditeur n'en a aucune
    assert not w.studio.whisper_btn.isEnabled()
    w.studio.set_mix(str(medias["mix"]))
    assert w.studio.source_box.currentData() == "mix"
    w.editor.shutdown()
    w.studio.shutdown()


@needs_ffmpeg
def test_interface_utilise_le_processus_separe(app, medias, tmp_path, monkeypatch):
    """Avec le vrai Whisper, l'onglet passe par le processus séparé (priorité basse, Annuler immédiat)."""
    from module_video.core import transcribe as tr
    from module_video.gui.studio import VideoStudio

    vrai = tr.run_transcription_process
    appels = []

    def espion(regions, **kw):
        appels.append(dict(kw))
        kw.pop("engine_kwargs", None)
        return vrai(regions, engine="test_transcription:OreilleBips", **kw)

    monkeypatch.setattr(tr, "run_transcription_process", espion)
    s = VideoStudio(workspace=tmp_path)            # engine_factory = WhisperEngine (comme en vrai)
    s._whisper = (True, "modèle présent")
    s.model_box.addItem("base (rapide, PC modeste)", str(tmp_path / "base"))
    s.set_video(str(medias["video"]))
    s.set_mix(str(medias["mix"]))
    s.set_offset(0.3)
    s.transcribe()
    assert attendre(app, lambda: not s.busy())
    app.processEvents()
    assert appels and appels[0]["engine_kwargs"] == {"model_dir": str(tmp_path / "base")}
    assert s.track is not None and len(s.track.cues) == 3
    s.shutdown()
