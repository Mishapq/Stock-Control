@echo off
cd /d "%~dp0"
echo This deletes ALL data and loads fresh demo data.
set /p A=Type yes to continue: 
if /i "%A%"=="yes" .venv\Scripts\python -m backend.database.seed --reset
pause
