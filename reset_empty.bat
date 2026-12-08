@echo off
cd /d "%~dp0"
echo This deletes ALL data. At the next start the first-run screen asks how to begin.
set /p A=Type yes to continue: 
if /i "%A%"=="yes" .venv\Scripts\python -m backend.database.seed --empty
pause
