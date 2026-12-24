@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
call START.cmd --debug-timing
exit /b %errorlevel%
