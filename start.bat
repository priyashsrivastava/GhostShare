@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher was not found. Install Python 3.11 or newer and enable Add Python to PATH.
  pause
  exit /b 1
)
py -3.11 -c "import sys" >nul 2>nul
if errorlevel 1 (
  set PY=py
) else (
  set PY=py -3.11
)
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed.
  pause
  exit /b 1
)
%PY% main.py
if errorlevel 1 pause
