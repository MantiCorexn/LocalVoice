@echo off
setlocal
cd /d "%~dp0"
echo.
echo   LocalVoice installer
echo   --------------------
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
