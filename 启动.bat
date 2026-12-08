@echo off
chcp 936 >nul <nul
title 汽水音乐自动看广告
cd /d "%~dp0"

set "PATH=%~dp0platform-tools;%PATH%"

if not exist ".venv\Scripts\python.exe" (
    echo [提示] 还没装环境，先双击运行 安装.bat
    echo.
    pause
    exit /b 1
)

echo ==========================================
echo   汽水音乐自动看广告
echo   停止：在本窗口按 Ctrl+C
echo ==========================================
echo.

"%~dp0.venv\Scripts\python.exe" qishui_auto.py %*

echo.
echo 已退出。
pause