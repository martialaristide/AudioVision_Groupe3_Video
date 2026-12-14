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
echo Installation terminée. Lancez lancer_windows.bat
pause
