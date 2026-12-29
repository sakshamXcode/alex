@echo off
rem alex launcher for Windows: runs bin\alex.py with the Python launcher (py) or python on PATH.
setlocal
where py >nul 2>nul && goto launcher
where python >nul 2>nul && goto python
echo alex: Python 3.9 or newer is required. Install it from https://www.python.org/downloads/ 1>&2
exit /b 1

:launcher
py -3 "%~dp0alex.py" %*
exit /b %ERRORLEVEL%

:python
python "%~dp0alex.py" %*
exit /b %ERRORLEVEL%
