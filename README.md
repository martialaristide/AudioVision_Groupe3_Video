# AudioVision Studio — Module 3 : studio vidéo et intégration (groupe 3)

Pose le mixage du groupe 2 sur une vidéo, le cale sur l'image, ajoute des sous-titres et exporte un MP4.
Réunit aussi les trois modules dans une seule fenêtre : **Traitement vocal**, **Montage audio**, **Studio vidéo**.

![Studio vidéo](docs/capture_studio_video.png)

## Installation sous Windows

1. Placez ce dossier **à côté** de celui du groupe 2 :
   ```
   C:\Users\…\AudioVision_Groupe2_Mixage
   C:\Users\…\AudioVision_Groupe3_Video
   ```
2. Double-cliquez sur `installer_windows.bat`, puis sur `lancer_windows.bat`.

L'installeur prend le module du groupe 2 dans le dossier voisin s'il existe (avec vos modifications locales),
sinon sur GitHub. Il installe aussi la transcription et propose de télécharger **une seule fois** le modèle
Whisper (« small », environ 480 Mo, recommandé pour le français ; ou « base », environ 145 Mo). Ensuite,
tout fonctionne sans internet. Pour le télécharger plus tard :

```powershell
python scripts\telecharger_modele_whisper.py small
```

En ligne de commande :

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt -r requirements-whisper.txt
pip install -e ..\AudioVision_Groupe2_Mixage
python scripts\telecharger_modele_whisper.py small
python -m module_video
```

## Utilisation

| Étape | Ce que fait l'onglet « Studio vidéo » |
|---|---|
| 1. Vidéo | MP4, MOV, MKV, AVI… ; affiche taille, images par seconde, durée, son |
| 2. Son | Reçoit **automatiquement** le mixage exporté depuis l'onglet « Montage audio » (Ctrl + E), ou se choisit à la main (WAV ou manifeste `.wav.json`) |
| 3. Calage | Calage automatique (son de la caméra comparé au mixage), puis réglage fin à la milliseconde |
| 4. Sous-titres | **Transcription automatique Whisper**, hors ligne : depuis les voix séparées (avec le nom de chaque intervenant), le mixage ou le son de la vidéo ; ou fichier SRT. Incrustés dans l'image ou en piste désactivable |
| 5. Export | MP4 H.264 + AAC 48 kHz stéréo, avec progression et bouton Annuler |

L'aperçu joue l'image avec le mixage calé (ou le son d'origine, pour comparer) et affiche le sous-titre courant.

## Ligne de commande

```bash
python -m module_video info video.mp4
python -m module_video sync video.mp4 mix_final.wav
python -m module_video export video.mp4 --mix mix_final.wav --auto --srt sous-titres.srt --subs incrustes -o final.mp4
```

## Règles du métier

- **Les originaux ne sont jamais modifiés.** Un export vers un fichier source est refusé ; un fichier existant
  n'est pas écrasé (`final_1.mp4`) ; FFmpeg écrit dans un fichier temporaire renommé à la fin, donc une annulation
  ne laisse jamais de MP4 à moitié écrit.
- **L'écran ne se fige jamais.** Calage et export tournent dans un fil séparé, avec progression et Annuler.
- **N'importe quel PC Windows.** Chemins avec accents, espaces et apostrophes ; aucun accès à internet ; aucune
  carte graphique ; projet enregistré avec des chemins relatifs.
- **Messages en français**, détails techniques dans `%LOCALAPPDATA%\AudioVision\logs\`.

## Échanges entre les groupes

| De → vers | Format |
|---|---|
| Groupe 1 → Groupe 2 | `audiovision.tracks/v1` (une piste WAV par voix) |
| Groupe 2 → Groupe 3 | `audiovision.mix/v1` : `mix_final.wav` 48 kHz stéréo + `mix_final.wav.json` |
| Groupe 3 → utilisateur | MP4 final + `final.mp4.json` (`audiovision.video/v1` : source, mixage, décalage, sous-titres) |
| Projet vidéo | `projet.avstudio.json` (`audiovision.studio/v1`) |

Le calage suit une convention unique : le **décalage** est le retard appliqué au mixage. +300 ms : le mixage
démarre 300 ms après le début de l'image ; une valeur négative coupe le début du mixage.

## Tests

```bash
python -m pytest          # 42 tests : vraie vidéo générée, export, calage, sous-titres, transcription, interface
python -m pytest -m slow  # avec le vrai modèle Whisper (après téléchargement)
```

## Arborescence

| Dossier | Contenu |
|---|---|
| `module_video/core/` | FFmpeg, médias, calage, sous-titres, transcription Whisper, projet, export (sans interface) |
| `scripts/` | Téléchargement du modèle Whisper |
| `module_video/gui/` | Onglet « Studio vidéo » (widget `VideoStudio` intégrable) |
| `module_video/app.py` | Fenêtre AudioVision Studio à trois onglets |
| `tests/` | Tests pytest |
| `third_party/` | FFmpeg livré avec l'application (voir `LISEZMOI.txt`) |
