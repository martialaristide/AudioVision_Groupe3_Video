@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === AudioVision Studio : installation ===
if not exist .venv (
    py -3 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
if exist "..\AudioVision_Groupe2_Mixage\pyproject.toml" (
    echo Module du groupe 2 : dossier voisin ..\AudioVision_Groupe2_Mixage
    pip install -e "..\AudioVision_Groupe2_Mixage"
) else (
    echo Module du groupe 2 : depuis GitHub
    pip install "git+https://github.com/maxenceschnieder/AudioVision_Groupe2_Mixage.git"
)
echo.
echo === Transcription automatique (Whisper) ===
pip install -r requirements-whisper.txt || echo La transcription ne sera pas disponible.
echo.
echo Modèle Whisper à télécharger une seule fois (internet nécessaire) :
echo   1 = small (plus précis, environ 480 Mo, PC récent)
echo   2 = base  (plus léger et plus rapide, environ 145 Mo, PC modeste)
echo   3 = plus tard
choice /c 123 /n /m "Votre choix (1, 2 ou 3) : "
if errorlevel 3 goto fin
if errorlevel 2 (python scripts\telecharger_modele_whisper.py base) else (python scripts\telecharger_modele_whisper.py small)
:fin
echo.
echo Installation terminée. Lancez lancer_windows.bat
pause
