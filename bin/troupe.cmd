@echo off
rem troupe launcher for Windows: runs bin\troupe with the Python launcher (py) or python on PATH.
setlocal
where py >nul 2>nul && goto launcher
where python >nul 2>nul && goto python
echo troupe: Python 3.9 or newer is required. Install it from https://www.python.org/downloads/ 1>&2
exit /b 1

:launcher
py -3 "%~dp0troupe" %*
exit /b %ERRORLEVEL%

:python
python "%~dp0troupe" %*
exit /b %ERRORLEVEL%
