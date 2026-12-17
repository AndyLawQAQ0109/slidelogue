@echo off
cd /d "%~dp0"
rem A .venv in this folder, if there is one, keeps the Python packages with the app.
if exist ".venv\Scripts\python.exe" set "PATH=%~dp0.venv\Scripts;%PATH%"
python app.py
if errorlevel 1 pause
