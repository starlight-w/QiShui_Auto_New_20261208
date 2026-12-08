@echo off
chcp 936 >nul <nul
title 汽水音乐自动看广告 - 安装
cd /d "%~dp0"
rem 有些电脑 PATH 被改得很残缺，powershell/curl 直接敲名字可能找不到，所以先定位好
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=powershell"
rem 有的机器装过 PowerShell 7 之类，PSModulePath 被改乱，导致下面调签名校验直接报错。
rem 这里只改本窗口的环境变量（关掉窗口就还原），保证调用的是 Windows 自带的那套模块。
set "PSModulePath=%ProgramFiles%\WindowsPowerShell\Modules;%SystemRoot%\system32\WindowsPowerShell\v1.0\Modules"

echo ==========================================
echo   环境安装（只需要跑一次）
echo ==========================================
echo.

rem ============ 1. 找 Python（只认 3.9 ~ 3.12）============
rem 为什么要卡版本：脚本认字用的 rapidocr-onnxruntime 只提供到 Python 3.12 的安装包，
rem 3.13/3.14 装不上，所以每个候选都要先验版本才能用。
set "PYEXE="
set "TOONEW="

if defined QISHUI_PYTHON call :try "%QISHUI_PYTHON%"
if not defined PYEXE call :scan
if not defined PYEXE call :ask_install
if not defined PYEXE goto :no_python
goto :got_python

rem ---------- 没找到，说清楚怎么办 ----------
:no_python
echo [错误] 没有可用的 Python，安装没继续。
rem 用 PowerShell 探一下 PATH 上那个 python 的真实版本（排除商店假入口，避免弹窗）
rem 注意：for /f 里不能直接塞带引号的 powershell 全路径，cmd 会把引号拆坏，所以先落到临时文件再读
"%PS%" -NoProfile -Command "$c=Get-Command python -ErrorAction SilentlyContinue; if($c -and $c.Source -notmatch 'WindowsApps'){ & $c.Source -c 'import sys;print(sys.version.split()[0])' }" >"%TEMP%\qishui_pyver.txt" 2>nul
if exist "%TEMP%\qishui_pyver.txt" for /f "usebackq delims=" %%v in ("%TEMP%\qishui_pyver.txt") do if not defined TOONEW set "TOONEW=%%v"
if exist "%TEMP%\qishui_pyver.txt" del /q "%TEMP%\qishui_pyver.txt" >nul 2>&1
if defined TOONEW (
    echo        你这台电脑上的 python 是 %TOONEW% 版，太新了。
    echo        这个脚本需要 3.9 ~ 3.12 的版本，3.13 和 3.14 都用不了。
)
echo.
echo        想自己装的话，到这个页面下载 3.12 的 Windows 安装包：
echo          https://www.python.org/downloads/windows/
echo        安装时勾选 "Add Python to PATH"，装完再双击 安装.bat。
echo.
echo        已经装了但没被认出来，也可以直接告诉脚本路径：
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
    rem 已有的 .venv 可能是用错版本建的，检查一下
    "%VPY%" -c "import sys;sys.exit(0 if sys.version_info<(3,13) else 1)" >nul 2>&1
    if errorlevel 1 (
        echo [2/3] 原来的 .venv 版本不对，正在重建成 3.12 ...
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
    echo [错误] 创建虚拟环境失败，可能是磁盘空间不够或杀毒软件拦了。
    goto :end
)

rem ============ 3. 装依赖 ============
echo [3/3] 安装依赖（约 60MB，走国内清华镜像，慢的话等几分钟）...
"%VPY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>&1
"%VPY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo.
    echo [错误] 依赖没装成功。先看是不是网断了，然后手动补一下：
    echo        .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    goto :end
)

rem ============ 4. 准备 adb ============
if exist "platform-tools\adb.exe" (
    echo [附加] adb 已就绪
) else (
    echo [附加] 没找到 adb，正在下载（约 12MB）...
    set "INS=%~dp0pt.zip"
    set "DL="
    call :download "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" 5000000
    if defined DL "%PS%" -NoProfile -Command "Expand-Archive -LiteralPath '%~dp0pt.zip' -DestinationPath '%~dp0' -Force"
    if exist "%~dp0pt.zip" del /q "%~dp0pt.zip" >nul 2>&1
    if exist "platform-tools\adb.exe" (
        echo [附加] adb 下载完成
    ) else (
        echo [警告] adb 没下成功。可以手动下载后解压到本目录：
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
rem  以下是内部用的子程序，不会被顺序执行到
rem ============================================================

rem ---------- 读上次记住的路径 ----------
:read_saved
set "PYPATH="
for /f "usebackq delims=" %%p in ("%~dp0python_path.txt") do if not defined PYPATH set "PYPATH=%%p"
if not defined PYPATH goto :eof
call :try "%PYPATH%"
goto :eof

rem ---------- 扫描所有常见位置 ----------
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

rem ---------- 试一个解释器，版本合格就记下来 ----------
:try
if defined PYEXE goto :eof
rem Windows 自带的那个 python.exe 只是个“去应用商店下载”的假入口，一调就弹商店，直接跳过
echo %*| findstr /i /c:"WindowsApps" >nul
if not errorlevel 1 goto :eof
%* -c "import sys;sys.exit(0 if (3,9)<=sys.version_info<(3,13) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof

rem ============================================================
rem  找不到 Python：讲清楚几件事，让用户自己选
rem ============================================================
:ask_install
echo.
echo [提示] 这台电脑上没找到 Python。这个脚本要用 Python 3.9 ~ 3.12 才能跑。
echo.
echo   1  帮我装好（推荐，拿不准就按 1）
echo         脚本自己下载 Python 的官方安装包（约 26MB）并装好，中途不用管
echo         只装在你自己的账户下，不需要管理员密码，也不会弹一堆窗口
echo         装完会告诉你装在哪；以后不想要了，去「设置 - 应用」里卸载
echo   2  我自己去官网下载安装
echo         脚本帮你打开下载页，装的时候记得勾上 "Add Python to PATH"
echo   3  我电脑里其实有 Python，只是脚本没找到
echo         把 python.exe 的路径告诉脚本就行（把文件直接拖进这个窗口也可以）
echo         路径会记下来，下次不用再输
echo   4  先不装，退出（以后装好了再双击 安装.bat）
echo.
set "SEL="
set /p "SEL=输入 1 / 2 / 3 / 4 后回车（直接回车 = 4）："
if not defined SEL goto :eof
rem 去掉空格和可能的回车残留，只留第一个字符，防止手抖多打个空格
set "SEL=%SEL: =%"
set "SEL=%SEL:~0,1%"
if "%SEL%"=="1" goto :ai_install
if "%SEL%"=="2" goto :ai_manual
if "%SEL%"=="3" goto :ai_path
if "%SEL%"=="4" goto :eof
echo 没看懂这个选项，按 4 处理，先退出。
goto :eof

rem ---- 选项 1：下载官方安装包并静默安装（不依赖 winget）----
:ai_install
set "INS=%~dp0python_setup.exe"
set "DL="
echo.
echo 正在下载安装包（约 26MB），网慢的话等一两分钟...
call :download "https://mirrors.huaweicloud.com/python/3.12.10/python-3.12.10-amd64.exe"
if not defined DL call :download "https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
if not defined DL call :download "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
if not defined DL goto :ai_dl_fail

echo 检查安装包是不是官方的...
rem 三态：0=签名有效且是 PSF 签的；1=签名无效（真危险）；2=本机没法做校验
"%PS%" -NoProfile -Command "if(-not $env:PSModulePath){$env:PSModulePath=$env:ProgramFiles+'\WindowsPowerShell\Modules;'+$env:SystemRoot+'\system32\WindowsPowerShell\v1.0\Modules'}; try{$s=Get-AuthenticodeSignature '%INS%' -ErrorAction Stop}catch{exit 2}; if(-not $s){exit 2}; if($s.Status -ne 'Valid'){exit 1}; if($s.SignerCertificate.Subject -notmatch 'Python Software Foundation'){exit 1}; exit 0"
if errorlevel 2 goto :ai_cert_unknown
if errorlevel 1 goto :ai_dl_bad

:ai_pick_dir
call :pick_target

:ai_do_install
echo 开始安装（安静模式，1~2 分钟，别关窗口）...
echo   目标目录：%TARGETDIR%
"%INS%" /quiet InstallAllUsers=0 TargetDir="%TARGETDIR%" PrependPath=0 Include_test=0 Include_launcher=0 Include_doc=0 Shortcuts=0 AssociateFiles=0 /log "%~dp0python_install.log"
del /q "%INS%" >nul 2>&1
if exist "%TARGETDIR%\python.exe" set "PYEXE=%TARGETDIR%\python.exe"
if not defined PYEXE call :scan
if not defined PYEXE goto :ai_inst_fail
echo 装好了，路径是：
echo   %PYEXE%
rem 记下来，以后不用再扫一遍（换 Python 时删掉这个文件即可）
(echo %PYEXE%)>"%~dp0python_path.txt"
goto :eof

:ai_dl_fail
echo.
echo [错误] 三个下载地址都没连上，估计是网络问题。
echo        可以稍后再试，或者选 2 自己去官网下载。
del /q "%INS%" >nul 2>&1
goto :eof

:ai_cert_unknown
echo.
echo [提醒] 这台电脑上我没法验证安装包的官方签名（缺系统组件或被安全软件拦了）。
echo        文件已经下完，但我不能替你打包票说它一定没问题。
echo.
echo   1  我信这个下载源，继续装（装坏了可以到「设置-应用」里卸载）
echo   2  算了，我自己去官网手动下载安装（更稳妥）
echo.
set /p "SEL2=输入 1 / 2 后回车（直接回车 = 2）："
set "SEL2=%SEL2: =%"
if not "%SEL2%"=="1" goto :ai_cert_abort
echo 好，继续安装。
goto :ai_pick_dir

:ai_cert_abort
del /q "%INS%" >nul 2>&1
echo 已取消，安装包已删除。想装的话选 2 走官网。
goto :eof

:ai_dl_bad
echo.
echo [错误] 下载到的安装包校验没过（可能被网络劫持或被安全软件改过），已删除。
echo        为了安全，这次不装了。请选 2 去官网手动下载。
del /q "%INS%" >nul 2>&1
goto :eof

:ai_inst_fail
echo.
echo [错误] 安装程序跑完了，但没找到 Python。
echo        可能被安全软件拦了，或者装到了别的位置。
echo        去 %TARGETDIR% 看一眼有没有 python.exe；
echo        有就选 3 把它的路径告诉脚本，没有就选 2 自己去官网装。
echo        另外：如果你这台电脑本来就装过 Python 3.12，只是不在常见目录里，
echo        也会走到这里（安装程序认为已安装就不重复装），直接选 3 指路径最快。
goto :eof

rem ---- 下载一个文件，成功就把地址记在 DL 里 ----
:download
set "MINB=20000000"
if not "%~2"=="" set "MINB=%~2"
if exist "%INS%" del /q "%INS%" >nul 2>&1
curl --version >nul 2>&1
if errorlevel 1 goto :dl_ps
curl -L --fail --retry 2 --connect-timeout 15 -o "%INS%" "%~1"
goto :dl_check
:dl_ps
"%PS%" -NoProfile -Command "$ProgressPreference='SilentlyContinue'; try{Invoke-WebRequest -Uri '%~1' -OutFile '%INS%' -UseBasicParsing -TimeoutSec 300}catch{exit 1}"
:dl_check
if not exist "%INS%" goto :eof
for %%F in ("%INS%") do if %%~zF LSS %MINB% goto :eof
set "DL=%~1"
goto :eof

rem ---- 选项 2：自己去官网装 ----
:ai_manual
echo 正在打开 python.org 下载页...
start "" "https://www.python.org/downloads/windows/"
echo 下载 3.12 的 "Windows installer (64-bit)"，安装时勾上 "Add Python to PATH"。
echo 装好回来按任意键，脚本重新找一遍...
pause >nul
call :scan
if not defined PYEXE echo 还是没找到。也可以退回去选 3，直接把 python.exe 的路径告诉脚本。
goto :eof

rem ---- 选项 3：用户自己指路径 ----
:ai_path
set "PYPATH="
set /p "PYPATH=把 python.exe 的完整路径粘进来（或把文件拖进这个窗口）后回车："
if not defined PYPATH goto :eof
rem 去掉拖文件带进来的引号和末尾空格
set "PYPATH=%PYPATH:"=%"
:trim_tail
if not defined PYPATH goto :eof
if not "%PYPATH:~-1%"==" " goto :trim_done
set "PYPATH=%PYPATH:~0,-1%"
goto :trim_tail
:trim_done
call :try "%PYPATH%"
if not defined PYEXE goto :ai_path_bad
(echo %PYPATH%)>"%~dp0python_path.txt"
echo 记住了，以后自动用它：%PYPATH%
goto :eof

:ai_path_bad
echo 这个路径用不了：可能文件不存在，或者版本不在 3.9 ~ 3.12 之间。
goto :eof
rem ============================================================
rem  装哪里：默认位置 or 用户自己指定（要校验路径，避免中文/空格坑）
rem ============================================================
:pick_target
set "TARGETDIR=%LOCALAPPDATA%\Programs\Python\Python312"
echo.
echo ==========================================
echo   把 Python 装到哪个目录？
echo ==========================================
echo   1  默认位置（推荐，直接回车就是它）
echo        %TARGETDIR%
echo        在你自己的用户目录下，不需要管理员权限，最省事
echo   2  我自己指定一个目录（比如 D:\Python312）
echo        注意：只能用英文、数字，不要中文、空格、@ # 这类符号。
echo        装到中文或带空格的目录里，后面装依赖经常报奇怪的错。
echo        也别选 C:\ 根目录或 Program Files，那需要管理员权限。
echo.
set "DIRSEL="
set /p "DIRSEL=输入 1 / 2 后回车（直接回车 = 1）："
if not defined DIRSEL goto :pt_done
set "DIRSEL=%DIRSEL: =%"
if not "%DIRSEL%"=="2" goto :pt_done

set /a DTRIES=0
:pt_ask
set "CUST="
set /p "CUST=把安装目录粘进来（例如 D:\Python312）后回车（直接回车 = 用默认）："
if not defined CUST goto :pt_done
set "CUST=%CUST:"=%"
set "PP=%CUST%"
if "%PP:~-1%"=="\" set "PP=%PP:~0,-1%"
rem 用 PowerShell 校验：不是绝对路径/含中文/含空格 分别给不同退出码
"%PS%" -NoProfile -Command "if($env:PP.Length -lt 3 -or $env:PP[1] -ne ':'){exit 1}; if($env:PP -match '[^\x20-\x7E]'){exit 2}; if($env:PP -match ' '){exit 3}; exit 0"
if errorlevel 3 (
    echo   [不行] 路径里有空格。空格虽然有时能装，但 pip 和虚拟环境经常出怪问题，换一个。
    goto :pt_retry
)
if errorlevel 2 (
    echo   [不行] 路径里有中文或特殊字符。Python 装在中文目录下，装依赖时容易报错，换成纯英文的。
    goto :pt_retry
)
if errorlevel 1 (
    echo   [不行] 这是相对路径。要写成带盘符的完整路径，比如 D:\Python312
    goto :pt_retry
)
rem 试着建一下目录：建不出来说明没权限或者盘不存在
if not exist "%PP%\" mkdir "%PP%" >nul 2>&1
if not exist "%PP%\" (
    echo   [不行] 这个目录建不出来：可能盘不存在，或者需要管理员权限。
    echo          换一个（比如 D:\Python312），或者直接回车用默认位置。
    goto :pt_retry
)
set "TARGETDIR=%PP%"
goto :pt_done

:pt_retry
set /a DTRIES+=1
if %DTRIES% GEQ 3 (
    echo   试了 3 次都不合适，那就用默认位置，稳一点。
    goto :pt_done
)
goto :pt_ask

:pt_done
echo.
echo 将安装到：%TARGETDIR%
set "PP="
set "CUST="
set "DIRSEL="
goto :eof
