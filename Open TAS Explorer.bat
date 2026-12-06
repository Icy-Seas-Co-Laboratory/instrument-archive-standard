@echo off
where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if not errorlevel 1 goto use_python
echo TAS Explorer needs Python 3.11 or newer.
echo Install Python from https://www.python.org/downloads/, then open this file again.
pause
exit /b 1
:use_py
py -3 "%~dp0scripts\launch_explorer.py" --pause-on-error %*
exit /b %errorlevel%
:use_python
python "%~dp0scripts\launch_explorer.py" --pause-on-error %*
exit /b %errorlevel%
