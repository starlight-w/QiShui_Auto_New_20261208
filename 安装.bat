@echo off
chcp 65001 >nul
title 汽水音乐自动看广告 - 安装
cd /d "%~dp0"

echo ==========================================
echo   环境安装（只需要跑一次）
echo ==========================================
echo.

rem ============ 1. 找 Python（只认 3.9 ~ 3.12）============
rem rapidocr-onnxruntime 只发布到 Python 3.12 的轮子，3.13/3.14 都装不上，
rem 所以每个候选都要过版本闸门，不能直接信 PATH 里的 python。
set "PYEXE="
set "TOONEW="

if defined QISHUI_PYTHON call :try "%QISHUI_PYTHON%"
if not defined PYEXE call :scan
if not defined PYEXE call :auto_install
if not defined PYEXE goto :no_python
goto :got_python

rem ---------- 一个都没有：说清楚怎么办 ----------
:no_python
echo [错误] 没找到可用的 Python，自动安装也没成功。
for /f "delims=" %%v in ('python -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "TOONEW=%%v"
if defined TOONEW (
    echo        你机器上 PATH 里的 python 是 %TOONEW% ，太新了。
    echo        rapidocr-onnxruntime 只发布到 Python 3.12 的轮子，3.13/3.14 都装不上。
)
echo.
echo        手动装一个 Python 3.12 就好（装的时候勾选 Add Python to PATH）：
echo          https://www.python.org/downloads/
echo        或者用命令行：
echo          winget install -e --id Python.Python.3.12
echo.
echo        机器上已经有 3.12、只是没进 PATH？可以直接指给它：
echo          set QISHUI_PYTHON=D:\Python312\python.exe
echo          安装.bat
goto :end

rem ---------- 找到了：接着建环境 ----------
:got_python
echo [1/3] 使用 Python: %PYEXE%
%PYEXE% -c "import sys; print('       版本', sys.version.split()[0], ' 路径', sys.executable)"

rem ============ 2. 建虚拟环境 ============
set "VPY=%~dp0.venv\Scripts\python.exe"
if exist "%VPY%" (
    rem 已有的 venv 可能是用错版本建的，检查一下
    "%VPY%" -c "import sys;sys.exit(0 if sys.version_info<(3,13) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo [2/3] 现有 .venv 版本不兼容（3.13 及以上建的），正在重建...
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

rem ============ 3. 装依赖 ============
echo [3/3] 安装依赖（首次约 60MB，国内走清华镜像）...
"%VPY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1
"%VPY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败。检查网络，或手动执行：
    echo        .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo        若报 "No matching distribution found"，多半还是 Python 版本问题。
    goto :end
)

rem ============ 4. 准备 adb ============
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


rem ============================================================
rem  子程序区（上面用 goto :eof 挡住，不会被顺序执行到）
rem ============================================================

rem ---------- 扫一遍所有可能的位置 ----------
:scan
call :try py -3.12
call :try py -3.11
call :try py -3.10
call :try py -3.9
call :try python
call :try python3
for %%D in (312 311 310 39) do (
    call :try "%LOCALAPPDATA%\Programs\Python\Python%%D\python.exe"
    call :try "%USERPROFILE%\AppData\Local\Programs\Python\Python%%D\python.exe"
    call :try "C:\Python%%D\python.exe"
    call :try "%ProgramFiles%\Python%%D\python.exe"
)
for /d %%D in ("%APPDATA%\uv\python\cpython-3.12*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.11*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.10*") do call :try "%%~fD\python.exe"
for /d %%D in ("%APPDATA%\uv\python\cpython-3.9*")  do call :try "%%~fD\python.exe"
for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython-3.12*") do call :try "%%~fD\python.exe"
for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython-3.11*") do call :try "%%~fD\python.exe"
goto :eof

rem ---------- 试一个解释器，版本合格就记下来 ----------
:try
if defined PYEXE goto :eof
%* -c "import sys;sys.exit(0 if (3,9)<=sys.version_info<(3,13) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof

rem ---------- 一个都没有：用 winget 装一个（会先问） ----------
:auto_install
set "WG="
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe" set "WG=%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe"
if not defined WG for %%W in (winget.exe) do set "WG=%%~$PATH:W"
if not defined WG (
    echo [提示] 这台机器上没有 winget，没法自动装 Python。
    goto :eof
)
echo.
echo [提示] 没找到可用的 Python，可以用 winget 装一个官方的 3.12：
echo          · 用户级安装，不需要管理员权限
echo          · 约 25MB，装在 %LOCALAPPDATA%\Programs\Python\Python312
echo          · 只对你这个账户生效，随时能在「应用 ^& 功能」里卸载
echo.
set "ANS="
set /p "ANS=现在装吗？输 Y 回车 = 装，直接回车 = 跳过："
if /i not "%ANS%"=="Y" (
    echo         已跳过自动安装。
    goto :eof
)
echo.
echo         正在安装，可能要两三分钟，别关这个窗口...
call "%WG%" install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements --silent --disable-interactivity
echo.
echo         装完了，重新找一遍...
call :scan
if not defined PYEXE echo         winget 装完仍没找到可用的 Python，可能装到了别的位置。
goto :eof