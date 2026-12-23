@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0control.ps1" -Action notify-test
if errorlevel 1 (
  echo Notification test failed.
  if not defined TWIN_NONINTERACTIVE pause
  exit /b 1
)
echo Notification test completed.
if not defined TWIN_NONINTERACTIVE pause
