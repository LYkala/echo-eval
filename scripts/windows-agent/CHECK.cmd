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
"runtime\python.exe" -B "check_agent.py" <NUL >"check-result.txt" 2>&1
set "result=%errorlevel%"
type "check-result.txt"
if /i not "%~1"=="--quiet" pause
exit /b %result%
