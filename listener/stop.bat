@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0control.ps1" -Action stop
if errorlevel 1 (
  echo Stop request failed.
  if not defined TWIN_NONINTERACTIVE pause
  exit /b 1
)
echo Stop requested. Please wait up to 40 seconds for clean shutdown.
if not defined TWIN_NONINTERACTIVE pause
