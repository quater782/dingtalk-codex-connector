@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -File "%~dp0control.ps1" -Action open
if errorlevel 1 (
  echo Workbench could not open. Check the security software alert or runtime\workbench-script.error.log.
  if not defined TWIN_NONINTERACTIVE pause
  exit /b 1
)
