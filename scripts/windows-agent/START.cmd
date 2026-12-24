@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
if not exist "runtime\python.exe" (
  echo Cannot locate runtime. Extract the whole ZIP to a local folder first.
  pause
  exit /b 1
)
chcp 65001 >nul
set "PYTHONHOME="
set "PYTHONPATH=%CD%\src"
set "PYTHONNOUSERSITE=1"
set "PYTHONLEGACYWINDOWSSTDIO=1"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONIOENCODING=utf-8"
set "TCL_LIBRARY=%CD%\runtime\tcl\tcl8.6"
set "TK_LIBRARY=%CD%\runtime\tcl\tk8.6"
set "ECHO_EVAL_AGENT_RUNTIME_ROOT=%CD%"
set "ECHO_EVAL_AGENT_DESKTOP_SESSION="
set "ECHO_EVAL_DIALOGUE_DEBUG_TIMING="
if /i "%~1"=="--debug-timing" (
  set "ECHO_EVAL_DIALOGUE_DEBUG_TIMING=1"
  echo Temporary device logging for authorized test speech is enabled.
)
title S50 Agent - @VERSION@
echo S50 Agent @VERSION@   -   close the Agent window to exit.
"runtime\python.exe" -B "scripts\agent_desktop_entry.py" <NUL >"startup.log" 2>&1
set "result=%errorlevel%"
if not "%result%"=="0" (
  echo Startup failed. Check startup.log in this folder.
  type "startup.log"
  pause
)
exit /b %result%
