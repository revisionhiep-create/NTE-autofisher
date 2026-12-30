@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0nte_background_fisher.py"
