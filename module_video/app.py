"""AudioVision Studio : la fenêtre unique qui réunit les trois modules.

Groupe 1 (traitement vocal) -> Groupe 2 (montage audio) -> Groupe 3 (studio vidéo).
Chaque module reste lançable seul ; ici, ils sont branchés les uns aux autres.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton, QTabWidget,
                               QVBoxLayout, QWidget)

from . import __version__
from .core import ffmpeg
from .logging_setup import log_dir, setup_logging

log = logging.getLogger(__name__)

APP_NAME = "AudioVision Studio"
EXTRA_STYLE = """
QTabBar::tab { padding: 8px 18px; }
QGroupBox { font-weight: 600; margin-top: 14px; padding-top: 8px; border: 1px solid #303A47; border-radius: 7px;
            background: #1C222B; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #8FD5E8; }
QGroupBox QLabel { background: #1C222B; }
QLabel#stepInfo { color: #A2ADBC; font-weight: normal; background: #1C222B; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
QLabel#subtitlePreview { color: #FFFFFF; background: #0E1116; font-size: 13pt; padding: 6px; border-radius: 5px; }
QPushButton#primaryButton { background: #237A9A; color: #FFFFFF; border: 1px solid #3296B9; font-weight: 600; }
QPushButton#primaryButton:hover { background: #2B8EAF; }
QPushButton#primaryButton:disabled { background: #20252D; color: #6D7888; border-color: #2C333D; }
"""

FALLBACK_STYLE = "QWidget { background: #171B22; color: #E4EAF2; font-size: 10pt; }"


def apply_app_theme(app: QApplication) -> str:
    """Thème du groupe 2 pour toute l'application (sinon, repli sombre minimal)."""
    try:
        from module_mixage.integration.group3_adapter import apply_theme  # pull request « thème »

        apply_theme(app, EXTRA_STYLE)
        return "groupe2.apply_theme"
    except ImportError:
        pass
    try:
        from module_mixage.gui.theme import STYLESHEET

        app.setStyle("Fusion")
        app.setStyleSheet(STYLESHEET + EXTRA_STYLE)
        return "groupe2.STYLESHEET"
    except ImportError:
        app.setStyle("Fusion")
        app.setStyleSheet(FALLBACK_STYLE + EXTRA_STYLE)
        return "repli"


def _placeholder(titre: str, texte: str) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.addStretch(1)
    t = QLabel(titre)
    t.setStyleSheet("font-size: 15pt; font-weight: 600;")
    t.setAlignment(Qt.AlignmentFlag.AlignCenter)
    m = QLabel(texte)
    m.setWordWrap(True)
    m.setAlignment(Qt.AlignmentFlag.AlignCenter)
    m.setObjectName("stepInfo")
    lay.addWidget(t)
    lay.addWidget(m)
    lay.addStretch(1)
    return w


class MainWindow(QMainWindow):
    def __init__(self, workspace: str | os.PathLike | None = None):
        super().__init__()
        from .gui.studio import VideoStudio

        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1366, 800)
        self.setMinimumSize(1100, 680)
        self.workspace = Path(workspace) if workspace else Path.home() / "Documents" / "AudioVision"
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        # --- Groupe 1 : traitement vocal (module non livré : emplacement prêt)
        self.tabs.addTab(self._build_group1(), "1. Traitement vocal")

        # --- Groupe 2 : montage audio
        self.editor = None
        try:
            from module_mixage.integration.group3_adapter import create_editor_widget

            self.editor = create_editor_widget(parent=self, workspace=self.workspace / "20_mixage")
            self.tabs.addTab(self.editor, "2. Montage audio")
        except ImportError as exc:
            log.warning("Module du groupe 2 absent : %s", exc)
            self.tabs.addTab(_placeholder("Montage audio (groupe 2)", "Module de mixage non installé : "
                                          "pip install -r requirements.txt"), "2. Montage audio")

        # --- Groupe 3 : studio vidéo
        self.studio = VideoStudio(self, workspace=self.workspace)
        self.tabs.addTab(self.studio, "3. Studio vidéo")

        if self.editor is not None:
            self.editor.mixExported.connect(self._mix_received)
            self.studio.mix_project_provider = self.editor.current_project
        self.studio.exported.connect(lambda p: self.statusBar().showMessage(f"Vidéo exportée : {p}", 10000))
        self._build_menus()
        self.statusBar().showMessage(f"FFmpeg : {ffmpeg.find_ffmpeg() or 'introuvable'}", 10000)

    def _build_group1(self) -> QWidget:
        w = _placeholder("Traitement vocal (groupe 1)",
                         "Le module du groupe 1 (séparation des voix et nettoyage) n'est pas encore livré.\n"
                         "En attendant, importez ses voix séparées via leur manifeste audiovision.tracks/v1.")
        btn = QPushButton("Importer des voix séparées (manifeste JSON ou dossier de WAV)…")
        btn.clicked.connect(self._import_group1)
        w.layout().insertWidget(3, btn, 0, Qt.AlignmentFlag.AlignCenter)
        return w

    def _import_group1(self) -> None:
        if self.editor is None:
            return
        f, _ = QFileDialog.getOpenFileName(self, "Voix séparées (groupe 1)", str(self.workspace),
                                           "Manifeste (*.json);;Audio WAV (*.wav)")
        if f:
            self.editor.import_group1(f)
            self.tabs.setCurrentWidget(self.editor)

    def _mix_received(self, path: str) -> None:
        if path.lower().endswith(".wav") or path.lower().endswith(".mp3"):
            if self.studio.set_mix(path):
                self.statusBar().showMessage("Mixage transmis au studio vidéo (onglet 3).", 8000)

    def _build_menus(self) -> None:
        m = self.menuBar().addMenu("&Projet vidéo")
        for text, key, slot in (("Ouvrir…", QKeySequence.StandardKey.Open, self._open),
                                ("Enregistrer", QKeySequence.StandardKey.Save, self._save),
                                ("Enregistrer sous…", QKeySequence.StandardKey.SaveAs, lambda: self._save(True))):
            a = QAction(text, self)
            a.setShortcut(key)
            a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            a.triggered.connect(slot)
            m.addAction(a)
            self.studio.addAction(a)
        m.addSeparator()
        quit_ = QAction("Quitter", self)
        quit_.triggered.connect(self.close)
        m.addAction(quit_)
        h = self.menuBar().addMenu("&Aide")
        about = QAction("À propos", self)
        about.triggered.connect(self._about)
        h.addAction(about)

    def _open(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Ouvrir un projet vidéo", str(self.workspace),
                                           "Projet AudioVision (*.avstudio.json)")
        if f and self.studio.load_project(f):
            self.tabs.setCurrentWidget(self.studio)

    def _save(self, ask: bool = False) -> None:
        path = self.studio.project.path
        if ask or not path:
            path, _ = QFileDialog.getSaveFileName(self, "Enregistrer le projet vidéo",
                                                  str(self.workspace / "projet.avstudio.json"),
                                                  "Projet AudioVision (*.avstudio.json)")
        if path:
            saved = self.studio.save_project(path)
            if saved:
                self.statusBar().showMessage(f"Projet enregistré : {saved}", 6000)

    def _about(self) -> None:
        versions = [f"Studio vidéo (groupe 3) : {__version__}"]
        try:
            from module_mixage import __version__ as v2

            versions.append(f"Montage audio (groupe 2) : {v2}")
        except ImportError:
            versions.append("Montage audio (groupe 2) : non installé")
        QMessageBox.about(self, APP_NAME, "\n".join(versions + [
            f"FFmpeg : {ffmpeg.find_ffmpeg() or 'introuvable'}",
            f"ffprobe : {ffmpeg.find_ffprobe() or 'absent'}",
            f"Journal : {log_dir()}",
            "", "Projet AIA4, ÉNSP Yaoundé."]))

    def closeEvent(self, ev) -> None:
        if self.studio.busy():
            r = QMessageBox.question(self, APP_NAME, "Un export est en cours. L'annuler et quitter ?")
            if r != QMessageBox.StandardButton.Yes:
                ev.ignore()
                return
        if self.editor is not None and not self.editor.maybe_save():
            ev.ignore()
            return
        if self.editor is not None:
            self.editor.shutdown()
        self.studio.shutdown()
        ev.accept()


def run_app(argv: list[str] | None = None) -> int:
    setup_logging(name="studio")
    # un seul FFmpeg pour toute l'application, transmis au groupe 2 avant son import
    ff = ffmpeg.find_ffmpeg()
    if ff:
        os.environ.setdefault("AUDIOVISION_FFMPEG", ff)
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    theme = apply_app_theme(app)
    log.info("Démarrage %s %s (thème : %s, FFmpeg : %s)", APP_NAME, __version__, theme, ff)
    w = MainWindow()
    w.show()
    return app.exec()
