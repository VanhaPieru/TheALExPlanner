@echo off
rem  Start The ALEX Planner (Windows). Double-click this file.
rem  First run: creates a private Python environment and installs the libraries (needs the internet, once).
rem  The environment lives OUTSIDE this folder (default: %LOCALAPPDATA%\ALEX Planner\venv) so OneDrive doesn't sync
rem  thousands of files. Set ALEX_PLANNER_VENV to put it somewhere else. No admin rights are needed.
rem  Extra arguments are passed to app.py (for example --no-browser or --port 8123).
setlocal EnableExtensions
title The ALEX Planner
cd /d "%~dp0"

if defined ALEX_PLANNER_VENV goto venv_override
set "VENV=%LOCALAPPDATA%\ALEX Planner\venv"
goto venv_set
:venv_override
set "VENV=%ALEX_PLANNER_VENV%"
:venv_set
set "VPY=%VENV%\Scripts\python.exe"
set "STAMP=%VENV%\requirements.installed.txt"

if exist "%VPY%" goto have_venv

call :find_python
if not defined PYCMD goto no_python
echo First run: creating the Python environment in
echo   %VENV%
%PYCMD% -m venv "%VENV%"
if errorlevel 1 goto venv_failed
if not exist "%VPY%" goto venv_failed

:have_venv
fc /b "requirements.txt" "%STAMP%" >nul 2>nul
if not errorlevel 1 goto run
echo Installing the libraries. This needs the internet and takes a minute, once.
"%VPY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto pip_failed
copy /y "requirements.txt" "%STAMP%" >nul

:run
"%VPY%" app.py %*
if errorlevel 1 goto failed
goto end

:find_python
set "PYCMD="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3" & goto :eof
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=python" & goto :eof
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=python3" & goto :eof
goto :eof

:no_python
echo.
echo Python 3.12 or later was not found.
echo Install it from https://www.python.org/downloads/ (choose "Install for me only", no admin rights needed),
echo then double-click this file again.
goto failed

:venv_failed
echo.
echo Could not create the Python environment in "%VENV%".
goto failed

:pip_failed
echo.
echo Could not install the libraries. Check the internet connection and double-click this file again.
goto failed

:failed
echo.
echo The ALEX Planner did not start. Read the message above.
pause
exit /b 1

:end
endlocal
