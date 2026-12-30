@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges for background window capture...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
"%~dp0.venv\Scripts\python.exe" "%~dp0test_unfocused_gamepad.py"
echo.
pause

