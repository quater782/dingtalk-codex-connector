@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -File "%~dp0control.ps1" -Action start
if errorlevel 1 (
  echo Failed to start. Check runtime\supervisor.stderr.log.
  if not defined TWIN_NONINTERACTIVE pause
  exit /b 1
)
echo Listener started in background. Runs continuously until you stop it.
echo Open dashboard.bat for drafts; stop.bat stops this listener.
if not defined TWIN_NONINTERACTIVE pause
