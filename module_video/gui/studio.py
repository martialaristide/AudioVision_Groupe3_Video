"""Onglet « Studio vidéo » : vidéo + mixage calé + sous-titres + export MP4."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QGroupBox, QHBoxLayout, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QVBoxLayout, QWidget)

from ..core.errors import VideoError
from ..core.export import ExportResult, export_video
from ..core.media import VIDEO_EXTENSIONS, VideoInfo, probe_video, read_mix
from ..core.project import ExportSettings, VideoProject
from ..core import transcribe as tr
from ..core.subtitles import SubtitleTrack, read_srt, write_srt
from ..core.sync import SyncResult, estimate_offset
from .workers import Worker

log = logging.getLogger(__name__)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    HAVE_PREVIEW = True
except Exception:  # pragma: no cover - dépend de l'installation
    HAVE_PREVIEW = False

SOURCES = [("voix", "Voix séparées (recommandé)"), ("mix", "Mixage du groupe 2"), ("video", "Son de la vidéo")]
LANGUES = [("fr", "Français"), ("en", "Anglais"), (None, "Détection automatique")]
MODES = [("aucun", "Sans sous-titres"), ("incrustes", "Incrustés dans l'image"),
         ("piste", "Piste désactivable (lecteur vidéo)")]


def _best_output_device():
    """Même choix de sortie que la pré-écoute du groupe 2 (évite le profil d'appel Bluetooth)."""
    try:
        from module_mixage.gui.playback import output_candidates

        cands = output_candidates(QMediaDevices.defaultAudioOutput(), QMediaDevices.audioOutputs())
        if cands:
            return cands[0]
    except Exception:
        pass
    return QMediaDevices.defaultAudioOutput()


def _fmt(ms: int) -> str:
    s = max(0, ms) // 1000
    return f"{s // 60:02d}:{s % 60:02d}.{(max(0, ms) % 1000) // 100}"


class Preview(QWidget):
    """Aperçu : image de la vidéo + mixage calé (ou son d'origine) + sous-titre courant."""

    positionChanged = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.offset = 0.0
        self.use_mix = True
        self.track: SubtitleTrack | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if HAVE_PREVIEW:
            self.screen = QVideoWidget()
            self.screen.setMinimumSize(QSize(480, 270))
            self.screen.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.video = QMediaPlayer(self)
            self.video_out = QAudioOutput(_best_output_device(), self)
            self.video.setAudioOutput(self.video_out)
            self.video.setVideoOutput(self.screen)
            self.mix = QMediaPlayer(self)
            self.mix_out = QAudioOutput(_best_output_device(), self)
            self.mix.setAudioOutput(self.mix_out)
            self.video.positionChanged.connect(self._on_pos)
            self.video.durationChanged.connect(lambda d: self.slider.setRange(0, int(d)))
            self.video.playbackStateChanged.connect(self._on_state)
            self.video.errorOccurred.connect(lambda e, m: self.caption.setText(f"Aperçu impossible : {m}"))
        else:
            self.screen = QLabel("Aperçu vidéo indisponible (Qt Multimedia absent).")
            self.screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screen.setObjectName("videoScreen")
        lay.addWidget(self.screen, 1)

        self.caption = QLabel("")
        self.caption.setObjectName("subtitlePreview")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption.setWordWrap(True)
        self.caption.setMinimumHeight(48)
        lay.addWidget(self.caption)

        bar = QHBoxLayout()
        self.play_btn = QPushButton("▶ Lecture")
        self.play_btn.setEnabled(False)
        self.play_btn.clicked.connect(self.toggle)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.sliderMoved.connect(self.seek)
        self.time = QLabel("00:00.0")
        self.time.setObjectName("timeLabel")
        self.source = QComboBox()
        self.source.addItems(["Écouter le mixage calé", "Écouter le son d'origine"])
        self.source.currentIndexChanged.connect(self._on_source)
        self.mute_btn = QPushButton("🔊")
        self.mute_btn.setCheckable(True)
        self.mute_btn.setFixedWidth(40)
        self.mute_btn.setToolTip("Couper le son de l'aperçu")
        self.mute_btn.toggled.connect(self._on_mute)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(110)
        self.volume.setToolTip("Volume de l'aperçu (l'export n'est pas modifié)")
        self.volume.valueChanged.connect(self._on_volume)
        bar.addWidget(self.play_btn)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.time)
        bar.addWidget(self.source)
        bar.addWidget(self.mute_btn)
        bar.addWidget(self.volume)
        lay.addLayout(bar)
        self._settings = QSettings("AudioVision", "Studio")
        self.volume.setValue(int(self._settings.value("apercu/volume", 80)))
        self._on_volume(self.volume.value())

        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(400)
        self._sync_timer.timeout.connect(self._resync)
        self._mix_start = QTimer(self)
        self._mix_start.setSingleShot(True)
        self._mix_start.timeout.connect(lambda: self.mix.play() if HAVE_PREVIEW else None)

    # ---------------------------------------------------------------- sources
    def set_video(self, path: str | None) -> None:
        if not HAVE_PREVIEW:
            return
        self.stop()
        self.video.setSource(QUrl.fromLocalFile(path) if path else QUrl())
        self.play_btn.setEnabled(bool(path))
        self._apply_mute()

    def set_mix(self, path: str | None) -> None:
        if not HAVE_PREVIEW:
            return
        self.stop()
        self.mix.setSource(QUrl.fromLocalFile(path) if path else QUrl())
        self._apply_mute()

    def _on_volume(self, v: int) -> None:
        """Volume de l'aperçu, échelle perçue (le curseur suit l'oreille, pas la valeur linéaire)."""
        if HAVE_PREVIEW:
            try:
                from PySide6.QtMultimedia import QtAudio
                g = QtAudio.convertVolume(v / 100, QtAudio.VolumeScale.LogarithmicVolumeScale,
                                          QtAudio.VolumeScale.LinearVolumeScale)
            except Exception:
                g = (v / 100) ** 2
            self.video_out.setVolume(g)
            self.mix_out.setVolume(g)
        self.mute_btn.setText("🔇" if v == 0 or self.mute_btn.isChecked() else "🔊")
        if hasattr(self, "_settings"):
            self._settings.setValue("apercu/volume", v)

    def _on_mute(self, muted: bool) -> None:
        self.mute_btn.setText("🔇" if muted or self.volume.value() == 0 else "🔊")
        self._apply_mute()

    def _on_source(self, i: int) -> None:
        self.use_mix = i == 0
        self._apply_mute()
        self._resync(force=True)

    def _apply_mute(self) -> None:
        if not HAVE_PREVIEW:
            return
        has_mix = not self.mix.source().isEmpty()
        coupe = self.mute_btn.isChecked() if hasattr(self, "mute_btn") else False
        self.video_out.setMuted(coupe or (self.use_mix and has_mix))
        self.mix_out.setMuted(coupe or not (self.use_mix and has_mix))

    # ---------------------------------------------------------------- transport
    def toggle(self) -> None:
        if not HAVE_PREVIEW:
            return
        if self.video.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.pause()
        else:
            self.video.play()
            self._resync(force=True)
            self._sync_timer.start()

    def pause(self) -> None:
        if HAVE_PREVIEW:
            self.video.pause()
            self.mix.pause()
            self._mix_start.stop()
            self._sync_timer.stop()

    def stop(self) -> None:
        if HAVE_PREVIEW:
            self.video.stop()
            self.mix.stop()
            self._mix_start.stop()
            self._sync_timer.stop()

    def seek(self, ms: int) -> None:
        if HAVE_PREVIEW:
            self.video.setPosition(int(ms))
            self._resync(force=True)

    def _resync(self, force: bool = False) -> None:
        """Garde le mixage calé sur l'image : position du mixage = image - décalage."""
        if not HAVE_PREVIEW or self.mix.source().isEmpty():
            return
        playing = self.video.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        target = self.video.position() - int(self.offset * 1000)
        if target < 0:  # le mixage commence plus tard que l'image
            self.mix.pause()
            self.mix.setPosition(0)
            if playing:
                self._mix_start.start(-target)
            return
        if force or abs(self.mix.position() - target) > 80:
            self.mix.setPosition(target)
        if playing and self.mix.playbackState() != QMediaPlayer.PlaybackState.PlayingState and not self._mix_start.isActive():
            self.mix.play()

    def _on_pos(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(int(ms))
        self.time.setText(_fmt(ms))
        t = ms / 1000
        text = ""
        if self.track:
            cue = next((c for c in self.track.cues if c.start <= t < c.end), None)
            text = cue.display_text if cue else ""
        self.caption.setText(text)
        self.positionChanged.emit(t)

    def _on_state(self, st) -> None:
        playing = st == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setText("⏸ Pause" if playing else "▶ Lecture")
        if not playing:
            self.mix.pause()
            self._mix_start.stop()
            self._sync_timer.stop()


class VideoStudio(QWidget):
    """Widget intégrable : l'onglet « Studio vidéo » de l'application."""

    exported = Signal(str)            # chemin du MP4 final
    exportResult = Signal(dict)
    projectChanged = Signal()

    def __init__(self, parent=None, workspace: str | os.PathLike | None = None):
        super().__init__(parent)
        self.project = VideoProject()
        self.workspace = Path(workspace) if workspace else Path.home() / "Videos"
        self.info: VideoInfo | None = None
        self.track: SubtitleTrack | None = None
        self._job: Worker | None = None
        self._mix_project_file: str | None = None
        #: fonction qui renvoie le projet ouvert dans l'éditeur du groupe 2 (branchée par app.py)
        self.mix_project_provider = None
        #: fabrique du moteur de transcription (remplaçable dans les tests)
        self.engine_factory = tr.WhisperEngine
        self._whisper = (False, "Vérification de la transcription…")
        self._build()
        self._refresh()
        QTimer.singleShot(300, self._check_whisper)  # import de Whisper : après l'ouverture de la fenêtre

    # ------------------------------------------------------------------ interface
    def _section(self, titre: str) -> tuple[QGroupBox, QVBoxLayout]:
        box = QGroupBox(titre)
        lay = QVBoxLayout(box)
        self._steps.addWidget(box)
        return box, lay

    @staticmethod
    def _note(text: str = "") -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setObjectName("stepInfo")
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return lbl

    def _build(self) -> None:
        root = QHBoxLayout(self)
        self.preview = Preview()
        root.addWidget(self.preview, 3)

        side = QWidget()
        self._steps = QVBoxLayout(side)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(side)
        scroll.setMinimumWidth(360)
        scroll.setMaximumWidth(460)
        root.addWidget(scroll, 2)

        _, l1 = self._section("1. Vidéo")
        self.video_btn = QPushButton("Choisir une vidéo…")
        self.video_btn.clicked.connect(self.choose_video)
        self.video_info = self._note("Aucune vidéo. Formats : " + ", ".join(e[1:] for e in VIDEO_EXTENSIONS))
        l1.addWidget(self.video_btn)
        l1.addWidget(self.video_info)

        _, l2 = self._section("2. Son : mixage du groupe 2")
        self.mix_btn = QPushButton("Choisir un mixage…")
        self.mix_btn.clicked.connect(self.choose_mix)
        self.mix_info = self._note("Exportez le mixage depuis l'onglet « Montage audio » (Ctrl + E) : "
                                   "il arrive ici automatiquement.")
        l2.addWidget(self.mix_btn)
        l2.addWidget(self.mix_info)

        _, l3 = self._section("3. Calage du son sur l'image")
        self.auto_btn = QPushButton("Calage automatique")
        self.auto_btn.clicked.connect(self.auto_sync)
        row = QHBoxLayout()
        row.addWidget(QLabel("Décalage du mixage :"))
        self.offset_box = QDoubleSpinBox()
        self.offset_box.setRange(-30000, 30000)
        self.offset_box.setDecimals(0)
        self.offset_box.setSingleStep(10)
        self.offset_box.setSuffix(" ms")
        self.offset_box.setToolTip("Positif : le mixage démarre après le début de l'image. Flèches : 10 ms.")
        self.offset_box.valueChanged.connect(self._on_offset)
        row.addWidget(self.offset_box, 1)
        self.sync_info = self._note("Le calage compare le son enregistré par la caméra et le mixage.")
        l3.addWidget(self.auto_btn)
        l3.addLayout(row)
        l3.addWidget(self.sync_info)

        _, l4 = self._section("4. Sous-titres")
        self.srt_btn = QPushButton("Charger un fichier SRT…")
        self.srt_btn.clicked.connect(self.choose_srt)
        self.whisper_btn = QPushButton("Transcrire la parole (Whisper)")
        self.whisper_btn.clicked.connect(self.transcribe)
        self.source_box = QComboBox()
        for key, label in SOURCES:
            self.source_box.addItem(label, key)
        self.source_box.currentIndexChanged.connect(lambda _: self._refresh())
        self.lang_box = QComboBox()
        for key, label in LANGUES:
            self.lang_box.addItem(label, key)
        self.model_box = QComboBox()
        self.model_box.setToolTip("« base » : plus rapide et plus léger. « small » : plus précis, plus lourd.")
        trans = QVBoxLayout()
        for etiquette, boite in (("Source :", self.source_box), ("Langue :", self.lang_box), ("Modèle :", self.model_box)):
            boite.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            boite.setMinimumContentsLength(12)
            ligne = QHBoxLayout()
            lbl = QLabel(etiquette)
            lbl.setFixedWidth(62)
            ligne.addWidget(lbl)
            ligne.addWidget(boite, 1)
            trans.addLayout(ligne)
        self.mode_box = QComboBox()
        self.mode_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.mode_box.setMinimumContentsLength(12)
        for key, label in MODES:
            self.mode_box.addItem(label, key)
        self.mode_box.currentIndexChanged.connect(self._on_mode)
        self.srt_info = self._note("Aucun sous-titre.")
        l4.addLayout(trans)
        l4.addWidget(self.whisper_btn)
        l4.addWidget(self.srt_btn)
        l4.addWidget(self.mode_box)
        l4.addWidget(self.srt_info)

        _, l5 = self._section("5. Export du MP4")
        self.export_btn = QPushButton("Exporter le MP4…")
        self.export_btn.setObjectName("primaryButton")
        self.export_btn.clicked.connect(self.choose_export)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.cancel_btn = QPushButton("Annuler")
        self.cancel_btn.clicked.connect(self.cancel)
        self.cancel_btn.hide()
        self.export_info = self._note("H.264 + AAC 48 kHz. L'original n'est jamais modifié.")
        self.open_btn = QPushButton("Ouvrir le dossier")
        self.open_btn.hide()
        self.open_btn.clicked.connect(self._open_folder)
        l5.addWidget(self.export_btn)
        l5.addWidget(self.progress)
        l5.addWidget(self.cancel_btn)
        l5.addWidget(self.export_info)
        l5.addWidget(self.open_btn)
        self._steps.addStretch(1)

    # ------------------------------------------------------------------ choix
    def choose_video(self) -> None:
        filtre = "Vidéos (" + " ".join(f"*{e}" for e in VIDEO_EXTENSIONS) + ");;Tous les fichiers (*)"
        f, _ = QFileDialog.getOpenFileName(self, "Choisir une vidéo", str(self.workspace), filtre)
        if f:
            self.set_video(f)

    def choose_mix(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Choisir le mixage", str(self.workspace),
                                           "Mixage (*.wav *.wav.json *.json *.mp3 *.flac);;Tous les fichiers (*)")
        if f:
            self.set_mix(f)

    def choose_srt(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Charger des sous-titres", str(self.workspace), "Sous-titres (*.srt)")
        if f:
            self.set_subtitles(f)

    def set_video(self, path: str) -> bool:
        try:
            self.info = probe_video(path)
        except VideoError as exc:
            self._error("Vidéo", str(exc))
            return False
        self.project.video = self.info.path
        self.video_info.setText(f"{Path(path).name}\n{self.info.summary()}")
        if not self.info.has_audio:
            self.sync_info.setText("Cette vidéo n'a pas de son : réglez le décalage à la main (0 ms par défaut).")
        self.preview.set_video(self.info.path)
        self._choose_source()
        self._changed()
        return True

    def set_mix(self, path: str) -> bool:
        """Point d'entrée du groupe 2 : brancher ``mixExported`` ici."""
        try:
            mix = read_mix(path)
        except VideoError as exc:
            self._error("Mixage", str(exc))
            return False
        self.project.mix = mix.path
        self._mix_project_file = mix.project_file
        texte = f"{Path(mix.path).name}\n{mix.duration:.2f} s, {mix.sample_rate} Hz, {mix.channels} canaux"
        if mix.warnings:
            texte += "\n⚠ " + "\n⚠ ".join(mix.warnings)
        self.mix_info.setText(texte)
        self.preview.set_mix(mix.path)
        self._choose_source()
        self._changed()
        return True

    def set_subtitles(self, path: str) -> bool:
        try:
            track = read_srt(path)
            track.validate(self.info.duration if self.info else None)
        except VideoError as exc:
            self._error("Sous-titres", str(exc))
            return False
        self.project.subtitles = path
        self.track = track
        self.preview.track = track
        if self.mode_box.currentData() == "aucun":
            self.mode_box.setCurrentIndex(1)
        self.srt_info.setText(f"{Path(path).name} : {len(track.cues)} sous-titres.")
        self._changed()
        return True

    def set_offset(self, seconds: float) -> None:
        self.offset_box.setValue(round(seconds * 1000))

    def _on_offset(self, ms: float) -> None:
        self.project.offset = ms / 1000
        self.preview.offset = self.project.offset
        self.preview._resync(force=True)
        self._changed()

    def _on_mode(self) -> None:
        self.project.export.subtitle_mode = self.mode_box.currentData()
        self._changed()

    # ------------------------------------------------------------------ calcul
    def _start(self, fn, on_ok, label: str) -> None:
        if self._job is not None and self._job.isRunning():
            return
        self._job = Worker(fn, self)
        self._job.progress.connect(lambda f, m: (self.progress.setValue(int(f * 1000)), self.export_info.setText(m)))
        self._job.succeeded.connect(on_ok)
        self._job.failed.connect(lambda m: self._error(label, m))
        self._job.cancelled.connect(lambda: self.export_info.setText(f"{label} : opération annulée, aucun fichier n'a été écrit."))
        self._job.finished.connect(self._done)
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_btn.show()
        self.open_btn.hide()
        self._refresh(busy=True)
        self._job.start()

    def auto_sync(self) -> None:
        video, mix = self.project.video, self.project.mix
        self._start(lambda progress, cancel: estimate_offset(video, mix, cancel=cancel, progress=progress),
                    self._sync_done, "Calage")

    def _sync_done(self, res: SyncResult) -> None:
        self.set_offset(res.offset)
        self.sync_info.setText(res.describe())

    # ------------------------------------------------------------------ transcription
    def _check_whisper(self) -> None:
        self._whisper = tr.availability()
        self.model_box.clear()
        notes = {"tiny": "très rapide, peu précis", "base": "rapide, PC modeste", "small": "précis, plus lourd",
                 "medium": "très précis, très lourd"}
        for taille, chemin in tr.available_models():
            self.model_box.addItem(f"{taille} ({notes.get(taille, 'modèle')})", str(chemin))
        # sur un PC modeste, « base » d'abord s'il est présent (la transcription reste fluide)
        i = self.model_box.findText("base", Qt.MatchFlag.MatchStartsWith)
        self.model_box.setCurrentIndex(max(0, i))
        self.whisper_btn.setToolTip(self._whisper[1])
        self._refresh()

    def _has_voices(self) -> bool:
        """Des voix séparées sont-elles vraiment disponibles (éditeur du groupe 2 ou projet du mixage) ?"""
        try:
            projet = self._voice_project()
            return projet is not None and bool(tr.regions_from_mix_project(projet))
        except Exception:
            return False

    def _choose_source(self) -> None:
        """Source par défaut : voix séparées si présentes, sinon mixage, sinon son de la vidéo."""
        if self._has_voices():
            cle = "voix"
        elif self.project.mix:
            cle = "mix"
        else:
            cle = "video"
        self.source_box.setCurrentIndex(next(i for i, (k, _) in enumerate(SOURCES) if k == cle))

    def _voice_project(self):
        if self.mix_project_provider is not None:
            try:
                p = self.mix_project_provider()
                if p is not None and tr.regions_from_mix_project(p):
                    return p
            except Exception as exc:
                log.warning("Projet du groupe 2 illisible : %s", exc)
        return self._mix_project_file

    def _regions(self) -> tuple[list, float]:
        """Morceaux à transcrire et décalage à appliquer, selon la source choisie."""
        source = self.source_box.currentData()
        if source == "voix":
            projet = self._voice_project()
            if projet is None:
                raise VideoError("Aucune voix séparée trouvée : exportez d'abord le mixage depuis l'onglet "
                                 "« Montage audio », ou choisissez la source « Mixage ».")
            regions = tr.regions_from_mix_project(projet)
            if not regions:
                raise VideoError("Le projet du groupe 2 ne contient aucune piste de voix.")
            return regions, self.project.offset
        if source == "mix":
            return [tr.Region(self.project.mix, 0.0, None, 0.0)], self.project.offset
        return [tr.Region(self.project.video, 0.0, None, 0.0)], 0.0   # son déjà calé sur l'image

    def _srt_output(self) -> Path:
        base = Path(self.project.video or self.project.mix or "transcription")
        dossier = self.workspace / "30_video"
        out = dossier / f"{base.stem}_soustitres.srt"
        i = 1
        while out.exists():
            out = dossier / f"{base.stem}_soustitres_{i}.srt"
            i += 1
        return out

    def transcribe(self) -> None:
        try:
            regions, offset = self._regions()
        except VideoError as exc:
            self._error("Transcription", str(exc))
            return
        langue = self.lang_box.currentData()
        duree = self.info.duration if self.info else None
        sortie = self._srt_output()
        fabrique = self.engine_factory

        modele = self.model_box.currentData()

        def travail(progress, cancel):
            if fabrique is tr.WhisperEngine:
                # vrai Whisper : processus séparé, priorité basse, moitié des cœurs, Annuler immédiat
                res = tr.run_transcription_process(
                    regions, engine_kwargs={"model_dir": modele} if modele else {}, language=langue,
                    offset=offset, video_duration=duree, progress=progress, cancel=cancel)
            else:  # moteur fourni (tests)
                progress(0.0, "Chargement du modèle Whisper…")
                res = tr.transcribe_regions(regions, fabrique(), language=langue, offset=offset,
                                            video_duration=duree, progress=progress, cancel=cancel)
            write_srt(res.track, sortie)
            return str(sortie), res

        self._start(travail, self._transcribe_done, "Transcription")

    def _transcribe_done(self, resultat) -> None:
        chemin, res = resultat
        if self.set_subtitles(chemin):
            self.srt_info.setText(f"{Path(chemin).name} : {res.summary()}")
            self.export_info.setText("Sous-titres prêts. Vérifiez-les dans l'aperçu avant d'exporter.")

    def choose_export(self) -> None:
        if not self.project.video:
            return
        base = Path(self.project.video)
        f, _ = QFileDialog.getSaveFileName(self, "Exporter le MP4", str(base.with_name(base.stem + "_final.mp4")),
                                           "Vidéo MP4 (*.mp4)")
        if f:
            self.export(f)

    def export(self, output: str) -> None:
        proj = VideoProject(self.project.video, self.project.mix, self.project.offset, self.project.subtitles,
                            ExportSettings(**vars(self.project.export)))
        self._start(lambda progress, cancel: export_video(proj, output, progress=progress, cancel=cancel),
                    self._export_done, "Export")

    def _export_done(self, res: ExportResult) -> None:
        self._last = res.path
        texte = f"Terminé : {Path(res.path).name}\n" \
                f"Image {'recopiée sans perte' if res.video_copied else 'réencodée en H.264'}, " \
                f"son : {res.audio_source}, sous-titres : {res.subtitle_mode}."
        if res.warnings:
            texte += "\n⚠ " + "\n⚠ ".join(res.warnings)
        self.export_info.setText(texte)
        self.open_btn.show()
        self.exported.emit(res.path)
        self.exportResult.emit(res.to_dict())

    def cancel(self) -> None:
        if self._job is not None:
            self._job.cancel()

    def _done(self) -> None:
        self.progress.hide()
        self.cancel_btn.hide()
        self._refresh()

    def _open_folder(self) -> None:
        if getattr(self, "_last", None):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._last).parent)))

    # ------------------------------------------------------------------ projet
    def load_project(self, path: str) -> bool:
        try:
            p = VideoProject.load(path)
        except VideoError as exc:
            self._error("Projet", str(exc))
            return False
        self.project = VideoProject(path=p.path)
        if p.video:
            self.set_video(p.video)
        if p.mix:
            self.set_mix(p.mix)
        if p.subtitles:
            self.set_subtitles(p.subtitles)
        self.set_offset(p.offset)
        i = next((i for i, (k, _) in enumerate(MODES) if k == p.export.subtitle_mode), 0)
        self.mode_box.setCurrentIndex(i)
        self.project.export = p.export
        self.project.metadata = p.metadata
        return True

    def save_project(self, path: str | None = None) -> str | None:
        try:
            return self.project.save(path)
        except VideoError as exc:
            self._error("Projet", str(exc))
            return None

    # ------------------------------------------------------------------ divers
    def _changed(self) -> None:
        self._refresh()
        self.projectChanged.emit()

    def _refresh(self, busy: bool = False) -> None:
        has_video, has_mix = bool(self.project.video), bool(self.project.mix)
        for w in (self.video_btn, self.mix_btn, self.srt_btn, self.offset_box, self.mode_box,
                  self.source_box, self.lang_box, self.model_box):
            w.setEnabled(not busy)
        source = self.source_box.currentData()
        source_ok = {"voix": self._has_voices, "mix": lambda: has_mix,
                     "video": lambda: has_video and bool(self.info and self.info.has_audio)}[source]()
        self.whisper_btn.setToolTip(self._whisper[1] if not self._whisper[0] else
                                    "" if source_ok else "Cette source est vide : choisissez-en une autre.")
        self.whisper_btn.setEnabled(not busy and self._whisper[0] and source_ok)
        self.auto_btn.setEnabled(not busy and has_video and has_mix and bool(self.info and self.info.has_audio))
        self.export_btn.setEnabled(not busy and has_video)

    def _error(self, titre: str, message: str) -> None:
        self.export_info.setText(message)
        log.warning("%s : %s", titre, message)
        box = QMessageBox(QMessageBox.Icon.Warning, titre, message, QMessageBox.StandardButton.Ok, self)
        box.setWindowModality(Qt.WindowModality.WindowModal)
        box.open()  # non bloquant

    def busy(self) -> bool:
        return self._job is not None and self._job.isRunning()

    def shutdown(self) -> None:
        """À appeler avant de fermer : arrête l'aperçu et les calculs en cours."""
        self.preview.stop()
        if self.busy():
            self._job.cancel()
            self._job.wait(5000)
