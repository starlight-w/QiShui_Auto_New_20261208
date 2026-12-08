@echo off
chcp 65001 >nul <nul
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
if exist "%~dp0python_path.txt" call :read_saved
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

rem ---------- 读上次记住的路径 ----------
:read_saved
set "PYPATH="
for /f "usebackq delims=" %%p in ("%~dp0python_path.txt") do if not defined PYPATH set "PYPATH=%%p"
if not defined PYPATH goto :eof
call :try "%PYPATH%"
goto :eof

rem ---------- 试一个解释器，版本合格就记下来 ----------
:try
if defined PYEXE goto :eof
%* -c "import sys;sys.exit(0 if (3,9)<=sys.version_info<(3,13) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof

rem ============================================================
rem  一个都没有：把选择权交给你，别替你决定
rem ============================================================
:auto_install
set "WG="
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe" set "WG=%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe"
if not defined WG for %%W in (winget.exe) do set "WG=%%~$PATH:W"

echo.
echo [提示] 这台电脑上没找到能用的 Python（本脚本需要 3.9 ~ 3.12）。
echo        怎么处理由你定，下面四选一：
echo.
echo   1  让脚本用 winget 装官方 Python 3.12
if defined WG echo         用户级安装、不需要管理员、约 25MB、不往系统 PATH 里塞东西
if defined WG echo         装完随时能在「设置 - 应用 - 已安装的应用」里卸载
if not defined WG echo         这台机器上没有 winget，这一项用不了，请选 2 或 3
echo   2  我自己去 python.org 下安装包，装好回来点一下
echo         脚本帮你打开下载页，装的时候记得勾 Add Python to PATH
echo   3  我机器上已经有 3.12，只是没在 PATH 里，我把路径告诉你
echo         路径会记进 python_path.txt，下次不用再输
echo   Q  先不装，退出（以后装好了再双击 安装.bat 就行）
echo.
set "SEL="
set /p "SEL=输入 1 / 2 / 3 / Q 后回车（直接回车 = Q）："
if not defined SEL goto :eof
rem 去掉空格和可能的回车残留，只留第一个字符，防止手抖多打个空格
set "SEL=%SEL: =%"
set "SEL=%SEL:~0,1%"
if /i "%SEL%"=="1" goto :ai_winget
if /i "%SEL%"=="2" goto :ai_manual
if /i "%SEL%"=="3" goto :ai_path
echo 没看懂这个选项，按 Q 处理，先退出。
goto :eof

rem ---- 选项 1：winget 装 ----
:ai_winget
if not defined WG (
    echo 这台机器上没有 winget，请选 2 或 3。
    goto :eof
)
echo 正在安装，可能要两三分钟，别关这个窗口...
call "%WG%" install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements --silent --disable-interactivity
echo 装完了，重新找一遍...
call :scan
if not defined PYEXE echo 装完仍没找到可用的 Python，可以返回去选 3，直接把 python.exe 路径给我。
goto :eof

rem ---- 选项 2：自己去装 ----
:ai_manual
echo 正在打开 python.org 下载页...
start "" "https://www.python.org/downloads/"
echo 装的时候记得勾 Add Python to PATH，装好回来按任意键，我重新找一遍...
pause >nul
call :scan
if not defined PYEXE echo 还是没找到。也可以退回去选 3，直接把 python.exe 的路径给我。
goto :eof

rem ---- 选项 3：我自己指路径 ----
:ai_path
set "PYPATH="
set /p "PYPATH=把 python.exe 的完整路径粘进来（也可以把文件直接拖进这个窗口）后回车："
if not defined PYPATH goto :eof
set PYPATH=%PYPATH:"=%
call :try "%PYPATH%"
if not defined PYEXE (
    echo 这个路径没通过检查：要么文件不存在，要么版本不是 3.9 ~ 3.12。
    goto :eof
)
echo %PYPATH%>"%~dp0python_path.txt"
echo 已记住：%PYPATH%
goto :eof