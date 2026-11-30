@echo off
setlocal EnableExtensions EnableDelayedExpansion
title WashCall Device Reset Tool - Installer
cd /d "%~dp0"
set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
set "INSTALL_LOG=%TEMP%\washcall_install.log"

echo ============================================================
echo WashCall Device Reset Tool - Installer
echo ============================================================
echo Folder: %INSTALL_DIR%
echo Log:    %INSTALL_LOG%
echo.

if /I "%~1"=="--check" goto CHECK_ONLY
if /I "%~1"=="/check" goto CHECK_ONLY

echo [1/6] Checking Python 3.9+...
call :FindPython
if not defined PY_EXE (
    echo      Python was not found. Installing Python 3.12 for this user...
    call :InstallPython
    call :FindPython
)
if not defined PY_EXE goto FAIL_PYTHON
echo      Python: !PY_EXE!

echo [2/6] Checking pip and Selenium...
"!PY_EXE!" -m ensurepip --upgrade >>"!INSTALL_LOG!" 2>&1
"!PY_EXE!" -m pip install --user --upgrade pip >>"!INSTALL_LOG!" 2>&1
if exist "%INSTALL_DIR%\vendor\selenium" (
    "!PY_EXE!" -m pip install --user --no-index --find-links "%INSTALL_DIR%\vendor\selenium" selenium >>"!INSTALL_LOG!" 2>&1
)
"!PY_EXE!" -c "import selenium" >nul 2>&1
if errorlevel 1 (
    echo      Offline install unavailable; installing Selenium from the internet...
    "!PY_EXE!" -m pip install --user selenium >>"!INSTALL_LOG!" 2>&1
)
"!PY_EXE!" -c "import selenium; print('     Selenium ' + selenium.__version__)" 2>nul
if errorlevel 1 goto FAIL_SELENIUM

echo [3/6] Checking Google Chrome...
call :FindChrome
if not defined CHROME_EXE (
    echo      Chrome was not found. Installing Google Chrome...
    call :InstallChrome
    call :FindChrome
)
if defined CHROME_EXE (
    echo      Chrome: !CHROME_EXE!
) else (
    echo      WARNING: Chrome is still missing. Install it from:
    echo      https://www.google.com/chrome/
    echo.
)

echo [4/6] Preparing folders and configuration...
if not exist "%INSTALL_DIR%\logs" mkdir "%INSTALL_DIR%\logs"
if not exist "%INSTALL_DIR%\debug" mkdir "%INSTALL_DIR%\debug"
if not exist "%INSTALL_DIR%\config.json" (
    echo      config.json not found. Enter credentials locally:
    powershell -NoProfile -ExecutionPolicy Bypass -File "%INSTALL_DIR%\setup_config.ps1" -InstallDir "%INSTALL_DIR%"
    if errorlevel 1 goto FAIL_CONFIG
) else (
    echo      config.json already exists; keeping it.
)

echo [5/6] Creating desktop launchers...
call :CreateShortcuts

echo [6/6] Final verification...
call :FindPython
if not defined PY_EXE goto FAIL_PYTHON
"!PY_EXE!" -m py_compile "%INSTALL_DIR%\washcall_reset_tool.py" "%INSTALL_DIR%\web_app.py" "%INSTALL_DIR%\headless_runner.py" >nul 2>&1
if errorlevel 1 goto FAIL_COMPILE
echo      All checks passed.

echo.
echo Installation complete.
echo - Desktop shortcut: WashCall Reset Tool
echo - Desktop shortcut: WashCall Web Remote
echo - GUI launcher:     run.bat
echo - Phone launcher:   start_web.bat
echo.
choice /C YN /N /T 15 /D N /M "Launch the desktop tool now? [Y/N] "
if !errorlevel! equ 1 call "%INSTALL_DIR%\run.bat"
goto END

:CHECK_ONLY
echo --- CHECK ONLY MODE (nothing will be installed or changed) ---
call :FindPython
if defined PY_EXE (
    echo [OK] Python: !PY_EXE!
    "!PY_EXE!" -c "import selenium; print('[OK] Selenium', selenium.__version__)" 2>nul
    if errorlevel 1 echo [MISSING] Selenium
) else (
    echo [MISSING] Python 3.9+
)
call :FindChrome
if defined CHROME_EXE (echo [OK] Chrome: !CHROME_EXE!) else echo [MISSING] Chrome
if exist "%INSTALL_DIR%\config.json" (
    echo [OK] config.json exists
) else (
    echo [NOTE] config.json will be created by the installer
)
for %%F in (washcall_reset_tool.py web_app.py headless_runner.py run.bat start_web.bat setup_config.ps1 config.example.json requirements.txt GITHUB_ACTIONS.txt) do (
    if exist "%INSTALL_DIR%\%%F" (echo [OK] %%F) else echo [MISSING] %%F
)
if exist "%INSTALL_DIR%\vendor\selenium" (
    echo [OK] Offline Selenium wheels are included
) else (
    echo [NOTE] Selenium will be installed from the internet
)
goto END

:FindPython
set "PY_EXE="
py -3 -c "import sys;raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
if !errorlevel! equ 0 (
    for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY_EXE=%%P"
    if defined PY_EXE exit /b 0
)
python -c "import sys;raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
if !errorlevel! equ 0 (
    for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PY_EXE=%%P"
    if defined PY_EXE exit /b 0
)
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%ProgramFiles%\Python313\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "%ProgramFiles%\Python311\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
) do (
    if exist "%%~P" (
        "%%~P" -c "import sys;raise SystemExit(0 if sys.version_info >= (3,9) else 1)" >nul 2>&1
        if !errorlevel! equ 0 (
            set "PY_EXE=%%~P"
            exit /b 0
        )
    )
)
exit /b 1

:InstallPython
set "PY_VER=3.12.9"
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" (
    set "PY_ARCH=arm64"
) else if /I "%PROCESSOR_ARCHITECTURE%"=="x86" (
    set "PY_ARCH=win32"
) else (
    set "PY_ARCH=amd64"
)
where winget >nul 2>&1
if !errorlevel! equ 0 (
    winget install --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements --silent >>"!INSTALL_LOG!" 2>&1
    if errorlevel 1 winget install --id Python.Python.3.11 --scope user --accept-package-agreements --accept-source-agreements --silent >>"!INSTALL_LOG!" 2>&1
) else (
    set "PY_URL=https://www.python.org/ftp/python/!PY_VER!/python-!PY_VER!-!PY_ARCH!.exe"
    set "PY_SETUP=%TEMP%\washcall-python-!PY_VER!-!PY_ARCH!.exe"
    powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '!PY_URL!' -OutFile '!PY_SETUP!' -UseBasicParsing" >>"!INSTALL_LOG!" 2>&1
    if exist "!PY_SETUP!" (
        "!PY_SETUP!" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 SimpleInstall=1 >>"!INSTALL_LOG!" 2>&1
    )
)
exit /b 0

:FindChrome
set "CHROME_EXE="
for %%C in (
    "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
    "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
    "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
) do (
    if exist "%%~C" set "CHROME_EXE=%%~C"
)
exit /b 0

:InstallChrome
where winget >nul 2>&1
if !errorlevel! equ 0 (
    winget install --id Google.Chrome --scope user --accept-package-agreements --accept-source-agreements --silent >>"!INSTALL_LOG!" 2>&1
) else (
    set "CHROME_SETUP=%TEMP%\washcall-chrome_installer.exe"
    powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://dl.google.com/chrome/install/latest/chrome_installer.exe' -OutFile '!CHROME_SETUP!' -UseBasicParsing" >>"!INSTALL_LOG!" 2>&1
    if exist "!CHROME_SETUP!" (
        start /wait "" "!CHROME_SETUP!" /silent /install >>"!INSTALL_LOG!" 2>&1
    )
)
exit /b 0

:CreateShortcuts
set "DESKTOP=%USERPROFILE%\Desktop"
if not exist "!DESKTOP!" (
    for /f "delims=" %%D in ('powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')" 2^>nul') do set "DESKTOP=%%D"
)
if not exist "!DESKTOP!" (
    echo      Desktop folder not found; skipped shortcuts.
    exit /b 0
)
> "!DESKTOP!\WashCall Reset Tool.bat" echo @echo off
>> "!DESKTOP!\WashCall Reset Tool.bat" echo cd /d "!INSTALL_DIR!"
>> "!DESKTOP!\WashCall Reset Tool.bat" echo call "!INSTALL_DIR!\run.bat" %%*
>> "!DESKTOP!\WashCall Reset Tool.bat" echo pause
> "!DESKTOP!\WashCall Web Remote.bat" echo @echo off
>> "!DESKTOP!\WashCall Web Remote.bat" echo cd /d "!INSTALL_DIR!"
>> "!DESKTOP!\WashCall Web Remote.bat" echo call "!INSTALL_DIR!\start_web.bat" %%*
exit /b 0

:FAIL_PYTHON
echo ERROR: Python 3.9+ could not be found or installed.
echo Restart the PC once and run install.bat again, or install Python from python.org.
goto FAIL

:FAIL_SELENIUM
echo ERROR: Selenium could not be installed.
echo Check your internet connection and run install.bat again.
goto FAIL

:FAIL_CONFIG
echo ERROR: config.json could not be created.
goto FAIL

:FAIL_COMPILE
echo ERROR: Python source verification failed. See log: !INSTALL_LOG!
goto FAIL

:FAIL
echo Installation did not finish. Details: !INSTALL_LOG!
pause
exit /b 1

:END
echo.
echo Installer finished.
endlocal
exit /b 0
