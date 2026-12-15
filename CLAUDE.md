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
- 42 tests (41 au vert, 1 sauté sans modèle Whisper) (`python -m pytest`, interface en `QT_QPA_PLATFORM=offscreen`).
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
- **Whisper a figé un PC Windows** (tous les cœurs, priorité normale, dans le processus de l'interface). Il tourne maintenant dans un **processus séparé** (`run_transcription_process`, `spawn`), en priorité basse, sur un quart des fils du processeur (2 à 4, `AUDIOVISION_WHISPER_THREADS` pour forcer) ; cas réel : i7-7700HQ 8 fils figé à 7 fils ; Annuler termine le processus ; une mort brutale donne un message clair. Ne jamais revenir à une transcription dans le processus de l'interface. `multiprocessing.freeze_support()` est appelé dans `__main__.py` (indispensable avec PyInstaller).
- **Calage** : énergie sur 10 ms glissantes (une fenêtre de 1 ms fait « osciller » la musique) ; confiance = hauteur du pic en écarts-types × unicité du pic.

## Transcription Whisper : fait

`core/transcribe.py` + section 4 de l'onglet. faster-whisper sur CPU (`int8`), modèle cherché dans `AUDIOVISION_WHISPER_MODEL`, `third_party/whisper/<taille>`, puis `%LOCALAPPDATA%\AudioVision\whisper`, chargé avec `local_files_only=True`. Source « voix séparées » : pistes de voix du projet du groupe 2 (`regions_from_mix_project`, lu en direct dans l'éditeur via `studio.mix_project_provider`), replacées par `Clip.start + t - in_point`, puis décalage du calage. Garde-fous : VAD, `condition_on_previous_text=False`, rejet `no_speech_prob`/`avg_logprob`/`compression_ratio`. Le nom de l'intervenant entre dans le texte (règle des 42 caractères). Tests avec un faux moteur qui « entend » les bips ; `-m slow` avec le vrai modèle.

## Prochaine tâche

1. **Éditeur de sous-titres** dans l'onglet : tableau début / fin / texte, modifier, couper, fusionner, supprimer, horodatage invalide refusé, aperçu synchronisé (cliquer une ligne place la lecture), enregistrement du SRT.
2. **Installeur** : PyInstaller en dossier, Inno Setup, FFmpeg « full » + ffprobe dans `third_party/ffmpeg/bin`, modèle Whisper dans `third_party/whisper/small`, test sur un PC sans Python.

## Façon de travailler

- Explore et lance les tests avant de modifier ; état des lieux court ; accord avant toute restructuration.
- Un défaut à la fois : test qui échoue, correction, test qui passe.
- Ne modifie jamais le code des groupes 1 et 2 : adaptateur ici, et pull request chez eux si nécessaire.
- Commits courts en français ; pas de push sur `main` sans accord.
