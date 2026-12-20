@echo off
setlocal
cd /d "%~dp0"
if "%GHOSTSHARE_PUBLIC_URL%"=="" (
  echo Set GHOSTSHARE_PUBLIC_URL to your public HTTPS relay URL before using this in production.
)
if "%GHOSTSHARE_RELAY_KEY%"=="" (
  echo WARNING: GHOSTSHARE_RELAY_KEY is not set. Relay uploads will be rejected.
)
py -m pip install -r relay-requirements.txt
py relay_server.py
pause
