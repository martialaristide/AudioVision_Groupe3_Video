"""Cœur du module vidéo : lecture, calage, sous-titres, projet, export, règles du métier."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import BIPS, DECALAGE, DUREE, SR, bips, needs_ffmpeg, premier_bip
from module_video.core import ffmpeg
from module_video.core.errors import Cancelled, ContractError, MediaError, ProjectError, SubtitleError, VideoError
from module_video.core.export import build_command, export_video, safe_output
from module_video.core.media import extract_audio, probe_video, read_mix
from module_video.core.project import ExportSettings, VideoProject
from module_video.core.subtitles import (Cue, SubtitleTrack, format_time, from_srt, make_readable, parse_time,
                                         read_srt, to_srt)
from module_video.core.sync import estimate_offset, estimate_offset_arrays


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def flux(path) -> list[dict]:
    """Pistes d'un fichier, comme ffprobe : avec ffprobe s'il existe, sinon en lisant « ffmpeg -i ».

    Le FFmpeg d'imageio-ffmpeg (installé par défaut sous Windows) n'a pas de ffprobe.
    """
    if ffmpeg.find_ffprobe() and not os.environ.get("AV_TEST_SANS_FFPROBE"):
        out = subprocess.run([ffmpeg.find_ffprobe(), "-v", "error", "-show_streams", "-of", "json", str(path)],
                             capture_output=True, check=True).stdout
        return json.loads(out)["streams"]
    texte = subprocess.run([ffmpeg.find_ffmpeg(), "-hide_banner", "-nostdin", "-i", str(path)],
                           capture_output=True).stderr.decode("utf-8", "replace")
    pistes = []
    for m in re.finditer(r"Stream #\d+:\d+(?:\[\w+\])?(?:\((\w+)\))?: (Video|Audio|Subtitle): (\w+)([^\n]*)", texte):
        langue, genre, codec, reste = m.groups()
        d = {"codec_type": genre.lower(), "codec_name": codec, "tags": {"language": langue} if langue else {}}
        if genre == "Audio":
            hz = re.search(r"(\d+) Hz", reste)
            d["sample_rate"] = hz.group(1) if hz else "0"
            d["channels"] = 2 if "stereo" in reste else 1 if "mono" in reste else 0
        pistes.append(d)
    return pistes


# ------------------------------------------------------------------ lecture

@needs_ffmpeg
def test_proprietes_de_la_video(medias):
    info = probe_video(medias["video"])
    assert (info.width, info.height, round(info.fps)) == (640, 360, 25)
    assert abs(info.duration - DUREE) < 0.1 and info.video_codec == "h264" and info.has_audio


@needs_ffmpeg
def test_proprietes_sans_ffprobe(medias, monkeypatch):
    """FFmpeg d'imageio-ffmpeg : pas de ffprobe, on lit la sortie de « ffmpeg -i »."""
    monkeypatch.setattr(ffmpeg, "find_ffprobe", lambda: None)
    info = probe_video(medias["video"])
    assert (info.width, info.height, info.video_codec) == (640, 360, "h264")
    assert abs(info.duration - DUREE) < 0.1 and info.has_audio


def test_fichiers_invalides(tmp_path):
    with pytest.raises(MediaError, match="introuvable"):
        probe_video(tmp_path / "absent.mp4")
    vide = tmp_path / "vide.mp4"
    vide.write_bytes(b"")
    with pytest.raises(MediaError, match="vide"):
        probe_video(vide)


@needs_ffmpeg
def test_fichier_qui_n_est_pas_une_video(tmp_path, medias):
    with pytest.raises(MediaError):
        probe_video(medias["mix"])          # un WAV n'a pas d'image


@needs_ffmpeg
def test_manifeste_du_groupe_2(medias):
    m = read_mix(str(medias["mix"]) + ".json")
    assert Path(m.path) == medias["mix"] and (m.sample_rate, m.channels) == (SR, 2)
    assert abs(m.duration - DUREE) < 1e-3 and not m.warnings
    assert read_mix(medias["mix"]).manifest_path  # le WAV seul retrouve son manifeste


def test_manifeste_non_conforme(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"schema": "autre/v9"}', encoding="utf-8")
    with pytest.raises(ContractError):
        read_mix(p)


# ------------------------------------------------------------------ calage

def test_calage_sur_signaux_connus():
    for vrai in (0.300, -0.450, 0.0, 1.234):
        video = bips(BIPS, sr=16000, bruit=0.03, freq=900, seed=3)
        mix = bips([b - vrai for b in BIPS], sr=16000, bruit=0.005, seed=4)
        r = estimate_offset_arrays(video, mix, 16000)
        assert abs(r.offset - vrai) <= 0.002, (vrai, r)
        assert r.reliable


def test_calage_incertain_sur_une_musique_sans_rapport():
    t = np.arange(16000 * 5) / 16000
    musique = (0.3 * np.sin(2 * np.pi * 300 * t) * (t % 0.5 < 0.2)).astype(np.float32)
    r = estimate_offset_arrays(bips([0.7, 3.1], sr=16000, duree=5, seed=5), musique, 16000)
    assert not r.reliable


def test_calage_incertain_sur_du_bruit():
    rng = np.random.default_rng(0)
    r = estimate_offset_arrays(rng.standard_normal(16000 * 5).astype(np.float32),
                               rng.standard_normal(16000 * 5).astype(np.float32), 16000)
    assert not r.reliable


@needs_ffmpeg
def test_calage_automatique_sur_les_fichiers(medias):
    r = estimate_offset(str(medias["video"]), str(medias["mix"]))
    assert abs(r.offset - DECALAGE) <= 0.005 and r.reliable


# ------------------------------------------------------------------ sous-titres

def test_srt_aller_retour_et_format():
    t = SubtitleTrack([Cue(1.25, 3.8, "Bonjour à tous"), Cue(4.0, 5.5, "Deuxième ligne", "Intervenant B")])
    texte = to_srt(t)
    assert texte.startswith("1\n00:00:01,250 --> 00:00:03,800\nBonjour à tous\n")
    retour = from_srt(texte)
    assert [(c.start, c.end, c.text, c.speaker) for c in retour.cues] == \
        [(1.25, 3.8, "Bonjour à tous", None), (4.0, 5.5, "Deuxième ligne", "Intervenant B")]


def test_temps_srt():
    assert format_time(3725.5) == "01:02:05,500"
    assert parse_time("00:00:01,25") == 1.25
    with pytest.raises(SubtitleError):
        parse_time("1 minute")


def test_regles_de_lisibilite():
    long = "Ceci est une phrase vraiment très longue qui ne tient pas sur deux lignes de sous-titres " \
           "et qu'il faut donc découper proprement en plusieurs sous-titres successifs."
    cues = make_readable([Cue(0.0, 0.4, "Oui."), Cue(1.0, 9.0, long), Cue(9.0, 30.0, "Fin.")], video_duration=20.0)
    for c in cues:
        lignes = c.text.split("\n")
        assert len(lignes) <= 2 and all(len(l) <= 42 for l in lignes)
        assert c.end - c.start <= 7.0 + 1e-9
    assert cues[0].end >= cues[1].start - 0.041                         # « Oui. » allongé jusqu'au suivant (1 s visé)
    assert all(a.end <= b.start for a, b in zip(cues, cues[1:]))        # aucun chevauchement
    assert cues[-1].end <= 20.0


def test_decalage_des_sous_titres():
    t = SubtitleTrack([Cue(0.1, 1.0, "a"), Cue(2.0, 3.0, "b")]).shifted(-0.5)
    assert [(c.start, c.end) for c in t.cues] == [(0.0, 0.5), (1.5, 2.5)]


def test_horodatage_invalide_refuse():
    with pytest.raises(SubtitleError):
        Cue(3.0, 2.0, "fin avant début").validate()
    with pytest.raises(SubtitleError):
        Cue(30.0, 31.0, "après la vidéo").validate(video_duration=10.0)


def test_srt_windows_ancien(tmp_path):
    p = tmp_path / "ancien.srt"
    p.write_bytes("1\r\n00:00:01,000 --> 00:00:02,000\r\nÉté réussi\r\n".encode("cp1252"))
    assert read_srt(p).cues[0].text == "Été réussi"


# ------------------------------------------------------------------ projet

def test_projet_chemins_relatifs_et_deplacement(tmp_path):
    d = tmp_path / "Projet été"
    (d / "media").mkdir(parents=True)
    for n in ("v.mp4", "m.wav", "s.srt"):
        (d / "media" / n).write_bytes(b"x")
    p = VideoProject(str(d / "media" / "v.mp4"), str(d / "media" / "m.wav"), 0.25, str(d / "media" / "s.srt"),
                     ExportSettings(subtitle_mode="piste"))
    p.save(d / "projet.avstudio.json")
    assert json.loads((d / "projet.avstudio.json").read_text(encoding="utf-8"))["video"] == "media/v.mp4"
    shutil.copytree(d, tmp_path / "ailleurs")
    q = VideoProject.load(tmp_path / "ailleurs" / "projet.avstudio.json")
    assert Path(q.video) == (tmp_path / "ailleurs" / "media" / "v.mp4").resolve()
    assert q.offset == 0.25 and q.export.subtitle_mode == "piste"


def test_projet_illisible(tmp_path):
    p = tmp_path / "x.avstudio.json"
    p.write_text("{pas du json", encoding="utf-8")
    with pytest.raises(ProjectError):
        VideoProject.load(p)


# ------------------------------------------------------------------ export

@needs_ffmpeg
def test_export_mixage_cale_image_recopiee(medias, tmp_path):
    empreintes = {k: sha(medias[k]) for k in ("video", "mix", "srt")}
    projet = VideoProject(str(medias["video"]), str(medias["mix"]), DECALAGE)
    etapes = []
    res = export_video(projet, tmp_path / "sortie" / "Vidéo finale.mp4", progress=lambda f, m: etapes.append(f))

    assert res.video_copied and res.audio_source == "mixage" and Path(res.path).is_file()
    streams = flux(res.path)
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next(s for s in streams if s["codec_type"] == "audio")
    assert v["codec_name"] == "h264" and a["codec_name"] == "aac"
    assert int(a["sample_rate"]) == 48000 and a["channels"] == 2
    assert abs(probe_video(res.path).duration - DUREE) < 0.1          # la vidéo garde sa durée
    son = extract_audio(res.path, 48000, 1)
    assert abs(premier_bip(son, 48000) - BIPS[0]) < 0.03              # bip du mixage revenu sur l'image
    assert etapes and etapes[-1] == 1.0
    assert all(sha(medias[k]) == h for k, h in empreintes.items())   # originaux intacts
    manifeste = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))
    assert manifeste["schema"] == "audiovision.video/v1" and manifeste["audio"]["offset"] == DECALAGE


@needs_ffmpeg
def test_export_decalage_negatif_et_mixage_plus_court(medias, tmp_path):
    """Mixage coupé au début (décalage négatif) puis complété par du silence."""
    court = tmp_path / "court.wav"
    import soundfile as sf

    sf.write(court, bips([0.5, 1.5], duree=2.0), SR)
    res = export_video(VideoProject(str(medias["video"]), str(court), -0.2), tmp_path / "o.mp4")
    son = extract_audio(res.path, 48000, 1)
    assert abs(son.size / 48000 - DUREE) < 0.1
    assert abs(premier_bip(son, 48000) - 0.3) < 0.03
    assert np.abs(son[int(3 * 48000):]).max() < 0.01                 # silence après la fin du mixage


@needs_ffmpeg
def test_export_sous_titres_incrustes(medias, tmp_path):
    p = VideoProject(str(medias["video"]), str(medias["mix"]), DECALAGE, str(medias["srt"]),
                     ExportSettings(subtitle_mode="incrustes", preset="ultrafast"))
    res = export_video(p, tmp_path / "incrustes.mp4")
    assert not res.video_copied and res.subtitle_mode == "incrustes"
    assert not any(s["codec_type"] == "subtitle" for s in flux(res.path))
    # l'image change bien là où le sous-titre est affiché (bas de l'image, à 1 s)
    sans = export_video(VideoProject(str(medias["video"]), str(medias["mix"]), DECALAGE), tmp_path / "sans.mp4")
    img = lambda f: subprocess.run([ffmpeg.find_ffmpeg(), "-v", "error", "-ss", "1.0", "-i", f, "-frames:v", "1",
                                     "-vf", "crop=640:70:0:290", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                    capture_output=True, check=True).stdout
    a, b = np.frombuffer(img(res.path), np.uint8), np.frombuffer(img(sans.path), np.uint8)
    assert np.abs(a.astype(int) - b.astype(int)).mean() > 5


@needs_ffmpeg
def test_export_piste_de_sous_titres(medias, tmp_path):
    p = VideoProject(str(medias["video"]), str(medias["mix"]), DECALAGE, str(medias["srt"]),
                     ExportSettings(subtitle_mode="piste"))
    res = export_video(p, tmp_path / "piste.mp4")
    s = next(s for s in flux(res.path) if s["codec_type"] == "subtitle")
    assert s["codec_name"] == "mov_text" and s.get("tags", {}).get("language") == "fre"
    assert res.video_copied


@needs_ffmpeg
def test_export_sans_mixage_garde_le_son_d_origine(medias, tmp_path):
    res = export_video(VideoProject(str(medias["video"])), tmp_path / "o.mp4")
    assert res.audio_source == "original" and res.warnings


@needs_ffmpeg
def test_jamais_d_ecrasement_ni_d_ecriture_sur_une_source(medias, tmp_path):
    p = VideoProject(str(medias["video"]), str(medias["mix"]), DECALAGE)
    a = export_video(p, tmp_path / "final.mp4")
    b = export_video(p, tmp_path / "final.mp4")
    assert Path(b.path).name == "final_1.mp4" and Path(a.path).is_file()
    with pytest.raises(VideoError, match="fichier source"):
        export_video(p, medias["video"])
    assert safe_output(tmp_path / "x.mov", []).suffix == ".mp4"


@needs_ffmpeg
def test_annulation_sans_fichier_partiel(medias, tmp_path):
    longue = tmp_path / "longue.mp4"
    subprocess.run([ffmpeg.find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=120",
                    "-f", "lavfi", "-i", "sine=f=440:d=120", "-c:v", "mpeg4", "-q:v", "5", "-c:a", "aac", str(longue)], check=True)
    stop = threading.Event()
    p = VideoProject(str(longue), str(medias["mix"]), 0.0, export=ExportSettings(preset="slow", crf=18))
    threading.Timer(1.0, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        export_video(p, tmp_path / "annule.mp4", cancel=stop)        # mpeg4 -> réencodage H.264, long
    assert time.monotonic() - t0 < 6
    assert not list(tmp_path.glob("*annule*")) and not list(tmp_path.glob(".*partiel*"))


def test_commande_ffmpeg_sans_shell_et_chemin_simple_pour_l_incrustation(tmp_path):
    from module_video.core.media import VideoInfo

    info = VideoInfo(r"C:\Users\Lénovo\Réunion d'équipe.mp4", 10.0, 1920, 1080, 25.0, "h264", has_audio=True)
    args, copie = build_command(info, "sortie.mp4", None, 0.0, "soustitres.srt",
                                ExportSettings(subtitle_mode="incrustes"), {"libx264": True})
    graphe = args[args.index("-filter_complex") + 1]
    assert "subtitles=filename=soustitres.srt" in graphe and "C:" not in graphe
    assert not copie and args[args.index("-c:v") + 1] == "libx264"
