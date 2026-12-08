@echo off
chcp 65001 >nul
title 汽水音乐自动看广告 - 安装
cd /d "%~dp0"

echo ==========================================
echo   环境安装（只需要跑一次）
echo ==========================================
echo.

rem ---------- 1. 找 Python（只认 3.9 ~ 3.12） ----------
rem 说明：rapidocr-onnxruntime 目前没有 Python 3.14 的轮子，
rem       所以不能无脑用 PATH 里那个 python，必须做版本闸门。
set "PYEXE="
set "TOONEW="

if defined QISHUI_PYTHON call :try "%QISHUI_PYTHON%"

rem 1) py 启动器（装了官方 Python 才有）
call :try py -3.12
call :try py -3.11
call :try py -3.10
call :try py -3.9

rem 2) PATH 里的 python / python3
call :try python
call :try python3

rem 3) 官方安装包默认路径
for %%D in (312 311 310 39) do (
    call :try "%LOCALAPPDATA%\Programs\Python\Python%%D\python.exe"
    call :try "C:\Python%%D\python.exe"
    call :try "%ProgramFiles%\Python%%D\python.exe"
)

rem 4) uv 管理的解释器（很多人装过但没进 PATH）
for /d %%D in ("%APPDATA%\uv\python\cpython-3.12*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.11*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.10*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.9*")  do call :try "%%~fD\python.exe"
for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython-3.12*") do call :try "%%~fD\python.exe"
for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython-3.11*") do call :try "%%~fD\python.exe"

if not defined PYEXE (
    echo [错误] 没找到可用的 Python。
    rem 看看 PATH 里那个到底几版，好把话说清楚
    for /f "delims=" %%v in ('python -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "TOONEW=%%v"
    if defined TOONEW (
        echo        PATH 里的 python 是 %TOONEW% ，太新了。
        echo        rapidocr-onnxruntime 只发布到 Python 3.12 的轮子，3.13/3.14 都装不上。
    )
    echo.
    echo        请装 Python 3.12（推荐），装的时候勾选 Add Python to PATH：
    echo          winget install -e --id Python.Python.3.12
    echo        或到 https://www.python.org/downloads/ 下 3.12 的 Windows installer
    echo.
    echo        如果机器上已经有 3.12、只是没进 PATH，可以直接指定它：
    echo          set QISHUI_PYTHON=D:\Python312\python.exe
    echo          安装.bat
    goto :end
)
echo [1/3] 使用 Python: %PYEXE%
%PYEXE% -c "import sys; print('       版本', sys.version.split()[0], ' 路径', sys.executable)"

rem ---------- 2. 建虚拟环境 ----------
set "VPY=%~dp0.venv\Scripts\python.exe"
if exist "%VPY%" (
    rem 已有的 venv 可能是用错版本建的，检查一下
    "%VPY%" -c "import sys;sys.exit(0 if sys.version_info<(3,13) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo [2/3] 现有 .venv 版本不兼容（3.13+ 建的），正在重建...
        rmdir /s /q ".venv"
        %PYEXE% -m venv .venv
    ) else (
        echo [2/3] 虚拟环境已存在，跳过创建
    )
) else (
    echo [2/3] 创建虚拟环境 .venv ...
    %PYEXE% -m venv .venv
)
if not exist "%VPY%" (
    echo [错误] 创建虚拟环境失败。
    goto :end
)

rem ---------- 3. 装依赖 ----------
echo [3/3] 安装依赖（首次约 60MB，国内走清华镜像）...
"%VPY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1
"%VPY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败。检查网络，或手动执行：
    echo        .venv\Scripts\pip install -r requirements.txt
    echo        若报 "No matching distribution found"，多半还是 Python 版本问题。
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
goto :eof

rem ---------- 子程序：试一个解释器，版本合格就记下来 ----------
:try
if defined PYEXE goto :eof
%* -c "import sys;sys.exit(0 if (3,9)<=sys.version_info<(3,13) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof