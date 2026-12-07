@echo off
setlocal
cd /d "%~dp0"

rem Starts the normal application on a dummy rig. No hardware is used.
set "PY=%USERPROFILE%\.flow-controller-v3\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" goto :notinstalled

"%PY%" demos\rehearsal.py %*
if errorlevel 1 pause
exit /b %errorlevel%

:notinstalled
echo Flow Controller v3 is not installed yet. Run install.bat first.
pause
exit /b 1
