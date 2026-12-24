@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
chcp 65001 >nul
set "TCL_LIBRARY=%CD%\runtime\tcl\tcl8.6"
set "TK_LIBRARY=%CD%\runtime\tcl\tk8.6"
"runtime\python.exe" -I -B -X utf8 scripts\update_agent.py --import-settings "%~1"
set "RESULT=%ERRORLEVEL%"
if /i not "%~2"=="--quiet" pause
exit /b %RESULT%
