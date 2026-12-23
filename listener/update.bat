@echo off
setlocal
cd /d "%~dp0"
set "TWIN_PYTHON=python"
if exist "%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" set "TWIN_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
"%TWIN_PYTHON%" -X utf8 update_service.py %*
set "RESULT=%ERRORLEVEL%"
if not defined TWIN_NONINTERACTIVE pause
exit /b %RESULT%
