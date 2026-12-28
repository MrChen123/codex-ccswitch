@echo off
setlocal
cd /d "%~dp0"
where python.exe >nul 2>nul
if errorlevel 1 (
    py -3 -B -X utf8 app.py %*
) else (
    python -B -X utf8 app.py %*
)
if errorlevel 1 pause
