@echo off
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .venv\ready (
  echo First start: installing packages, this takes a few minutes...
  %PY% -m venv .venv || goto fail
  .venv\Scripts\python -m pip install -r requirements.txt || goto fail
  echo ok> .venv\ready
)
.venv\Scripts\python -m backend
pause
exit /b
:fail
echo.
echo Installation failed. Install Python 3.10 or newer from python.org and tick "Add Python to PATH".
pause
