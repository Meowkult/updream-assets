@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "entry=%~dp0scripts\center.py"
if not exist "%entry%" goto missing
set "action=run"
if /i "%~1"=="--check" set "action=check"
where.exe py.exe >nul 2>&1
if errorlevel 1 goto python
py -3.13 -I -B "%entry%" %action%
goto result
:python
where.exe python.exe >nul 2>&1
if errorlevel 1 goto missing
python -I -B "%entry%" %action%
:result
if not errorlevel 1 exit /b 0
:missing
echo Check Python 3.13, Tk, Pillow, and the installation folder. See README.md.
if /i "%~1"=="--check" exit /b 1
pause
exit /b 1
