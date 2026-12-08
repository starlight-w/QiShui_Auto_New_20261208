@echo off
chcp 65001 >nul
title 汽水音乐自动看广告 - 安装
cd /d "%~dp0"

echo ==========================================
echo   环境安装（只需要跑一次）
echo ==========================================
echo.

rem ---------- 1. 找 Python ----------
set "PYEXE="
for %%V in (3.12 3.11 3.10 3.9) do (
    if not defined PYEXE (
        py -%%V -c "import sys" >nul 2>&1 && set "PYEXE=py -%%V"
    )
)
if not defined PYEXE (
    python -c "import sys" >nul 2>&1 && set "PYEXE=python"
)
if not defined PYEXE (
    echo [错误] 没找到 Python。
    echo        请到 python.org 装 Python 3.10~3.12，安装时勾选 Add Python to PATH。
    echo        注意：3.13 及以上装不上 rapidocr，别装最新版。
    goto :end
)
echo [1/3] 使用 Python: %PYEXE%
%PYEXE% -c "import sys; print('       版本', sys.version.split()[0])"

rem ---------- 2. 建虚拟环境 ----------
if exist ".venv\Scripts\python.exe" (
    echo [2/3] 虚拟环境已存在，跳过创建
) else (
    echo [2/3] 创建虚拟环境 .venv ...
    %PYEXE% -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        goto :end
    )
)

set "VPY=%~dp0.venv\Scripts\python.exe"

rem ---------- 3. 装依赖 ----------
echo [3/3] 安装依赖（首次约 60MB，国内走清华镜像）...
"%VPY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1
"%VPY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [错误] 依赖安装失败。检查网络，或手动执行：
    echo        .venv\Scripts\pip install -r requirements.txt
    goto :end
)

rem ---------- 4. 准备 adb ----------
if exist "platform-tools\adb.exe" (
    echo [附加] adb 已就绪
) else (
    echo [附加] 没找到 adb，正在下载 platform-tools...
    curl -L -# -o pt.zip https://dl.google.com/android/repository/platform-tools-latest-windows.zip
    if exist "pt.zip" (
        powershell -NoProfile -Command "Expand-Archive -LiteralPath '%~dp0pt.zip' -DestinationPath '%~dp0' -Force"
        del /q pt.zip
    )
    if exist "platform-tools\adb.exe" (
        echo [附加] adb 下载完成
    ) else (
        echo [警告] adb 没下成功。可手动下载后解压到本目录：
        echo        https://dl.google.com/android/repository/platform-tools-latest-windows.zip
    )
)

echo.
echo ==========================================
echo   安装结束，正在自检...
echo ==========================================
"%VPY%" doctor.py

:end
echo.
pause