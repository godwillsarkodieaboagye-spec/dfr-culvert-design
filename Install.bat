@echo off
REM ---------------------------------------------------------------------------
REM  DFR Culvert Design - one-time setup on a PC that has Python 3.12.
REM  Creates the .venv folder, installs the tested package versions and puts a
REM  "DFR Culvert Design" icon on the Desktop and in the Start menu.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"
echo.
echo  DFR Culvert Design - setup
echo  ==========================
py -3.12 --version >nul 2>nul
if errorlevel 1 (
  echo  Python 3.12 was not found.
  echo  Install it from https://www.python.org/downloads/ ^(Windows installer 64-bit,
  echo  tick "Add python.exe to PATH"^), then run Install.bat again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo  Creating the Python environment...
  py -3.12 -m venv .venv || goto :fail
)
echo  Installing packages ^(first time: several minutes, about 250 MB^)...
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check -q || goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt --only-binary=:all: --disable-pip-version-check || goto :fail
echo  Checking the app starts...
".venv\Scripts\python.exe" launcher.py --selftest || goto :fail
".venv\Scripts\python.exe" launcher.py --make-shortcut || goto :fail
echo.
echo  Done. Start the app with the "DFR Culvert Design" icon on your Desktop.
pause
exit /b 0
:fail
echo.
echo  Setup failed. Copy the messages above and send them for help.
pause
exit /b 1
