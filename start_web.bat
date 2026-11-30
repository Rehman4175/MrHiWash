@echo off
cd /d "%~dp0"
set "PY_EXE="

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
    if exist "%%~P" if not defined PY_EXE set "PY_EXE=%%~P"
)

if not defined PY_EXE (
    for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do if not defined PY_EXE set "PY_EXE=%%P"
)
if not defined PY_EXE (
    for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)" 2^>nul') do if not defined PY_EXE set "PY_EXE=%%P"
)

if not defined PY_EXE (
    echo Python was not found. Run install.bat first.
    pause
    exit /b 1
)

if not exist "config.json" (
    echo config.json is missing. Run install.bat first, then start the web remote.
    pause
    exit /b 1
)

echo Starting WashCall Web Remote...
"%PY_EXE%" web_app.py %*
echo.
echo Web server stopped.
pause
