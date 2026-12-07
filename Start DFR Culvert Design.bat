@echo off
REM Starts the app without the desktop icon (run Install.bat first).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Run Install.bat first.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" launcher.py
