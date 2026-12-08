@echo off
chcp 65001 >nul
title 汽水音乐自动看广告 - 自检
cd /d "%~dp0"

set "PATH=%~dp0platform-tools;%PATH%"

if exist ".venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" doctor.py %*
) else (
    python doctor.py %*
)

echo.
pause