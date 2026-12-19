@echo off
setlocal
cd /d "%~dp0"
set "IB_PORT=7496"

if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" -m portfolio.web
) else (
    python -m portfolio.web
)

pause
