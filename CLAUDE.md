# CLAUDE.md : AudioVision Studio, Groupe 3 (studio vidéo et intégration)

Lis ce fichier en entier avant de toucher au code, puis relis la section « Prochaine tâche ».

## Le projet

Classe AIA4 (ÉNSP Yaoundé) : logiciel Windows **AudioVision Studio**. Une conversation enregistrée entre, une vidéo au son propre sort.

| Groupe | Module | Fournit |
|---|---|---|
| 1 | Séparation de deux voix, débruitage | Pistes WAV + `audiovision.tracks/v1` (**pas encore livré**) |
| 2 | Montage et mixage (`module_mixage`, dépôt `maxenceschnieder/AudioVision_Groupe2_Mixage`) | `mix_final.wav` 48 kHz stéréo + `audiovision.mix/v1` |
| **3 (ce dépôt)** | Studio vidéo (`module_video`) + fenêtre qui réunit les trois | MP4 final + `audiovision.video/v1`, et l'installeur |

## État du dépôt

- `module_video/core/` : `ffmpeg.py` (recherche, progression, annulation), `media.py` (propriétés vidéo, son, manifeste du groupe 2), `sync.py` (calage par corrélation des attaques, précision 1 ms), `subtitles.py` (SRT, règles 2 × 42 caractères, 1 à 7 s), `project.py` (`audiovision.studio/v1`), `export.py` (MP4).
- `module_video/gui/studio.py` : widget `VideoStudio` ; `module_video/app.py` : fenêtre à trois onglets.
- 30 tests au vert (`python -m pytest`, interface en `QT_QPA_PLATFORM=offscreen`).
- L'application démarre avec le groupe 2 amélioré, avec sa version d'origine, et sans lui.

## Règles non négociables (chacune a ses tests)

1. **Originaux intacts** : lecture seule ; export vers une source refusé ; suffixe `_1` ; écriture dans un fichier temporaire renommé à la fin.
2. **Écran jamais figé** : tout calcul long dans `gui/workers.Worker`, progression, Annuler qui arrête vraiment FFmpeg.
3. **Tout PC Windows** : `pathlib`, chemins avec accents et apostrophes, aucun internet à l'exécution, CPU seul, pas de chemin de développeur.
4. **Messages en français**, exceptions dérivées de `VideoError`, détails dans `err.details` et le journal (`%LOCALAPPDATA%\AudioVision\logs`).

## Pièges déjà rencontrés (ne pas les réintroduire)

- **PySide6 ≥ 6.7** : `QAudioSink.error()`/`state()` renvoient des valeurs `QtAudio`, jamais égales aux valeurs `QAudio` de même nom. Comparer par `.name`.
- **Casques Bluetooth** : Windows peut choisir le profil « Hands-Free AG Audio » (muet hors appel). Choisir la sortie avec `module_mixage.gui.playback.output_candidates` (déjà fait dans l'aperçu).
- **Filtre `subtitles` de FFmpeg** : il ne supporte pas `C:\`, les apostrophes ni les accents dans un chemin. `export.py` recopie le SRT sous un nom simple et lance FFmpeg depuis ce dossier : garder ce mécanisme.
- **FFmpeg d'`imageio-ffmpeg`** : pas de ffprobe (repli déjà prévu dans `media.py`) ; l'incrustation demande un FFmpeg « full » (libx264 + libass), vérifié par `ffmpeg.capabilities()`.
- **Calage** : énergie sur 10 ms glissantes (une fenêtre de 1 ms fait « osciller » la musique) ; confiance = hauteur du pic en écarts-types × unicité du pic.

## Prochaine tâche : transcription Whisper (onglet Sous-titres)

Le bouton « Transcrire la parole (Whisper) » existe, désactivé. À faire dans `core/transcribe.py` + branchement dans `gui/studio.py` :

1. `faster-whisper` sur CPU (`compute_type="int8"`), GPU seulement s'il est détecté ; modèle **livré** dans `third_party/whisper/<taille>` et chargé avec `local_files_only=True` (aucun internet).
2. Entrée : de préférence **chaque voix séparée du groupe 1** (plus propre, et on sait qui parle : « Intervenant A / B »), replacée sur la timeline du `.avproj` du groupe 2 (`Clip.start`, `in_point`, `duration`) ; à défaut, le mixage, avec `vad_filter=True` (sinon Whisper invente du texte sur le silence).
3. Conversion interne en 16 kHz mono (`media.extract_audio`), jamais dans les fichiers échangés.
4. Segments -> `subtitles.make_readable()` -> SRT ; décalage `project.offset` appliqué (`SubtitleTrack.shifted`).
5. Tâche dans un `Worker` avec progression (segments traités / durée) et Annuler en moins de 2 s.
6. Tests : silence -> « Aucune parole détectée » et aucun sous-titre ; modèle `tiny` pour les tests rapides, `@pytest.mark.slow` pour le modèle livré.

Ensuite : éditeur de sous-titres (modifier, couper, fusionner), puis installeur (PyInstaller en dossier, Inno Setup, FFmpeg full + ffprobe, modèle Whisper, test sur un PC sans Python).

## Façon de travailler

- Explore et lance les tests avant de modifier ; état des lieux court ; accord avant toute restructuration.
- Un défaut à la fois : test qui échoue, correction, test qui passe.
- Ne modifie jamais le code des groupes 1 et 2 : adaptateur ici, et pull request chez eux si nécessaire.
- Commits courts en français ; pas de push sur `main` sans accord.
