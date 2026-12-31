@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONHOME="
set "PYTHONPATH=%~dp0src"
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "ECHO_EVAL_AGENT_RUNTIME_ROOT=%~dp0."
if not defined ECHO_EVAL_REPLY_RECOGNIZER if not defined ECHO_EVAL_REPLY_WHISPER_MODEL set "ECHO_EVAL_REPLY_RECOGNIZER=windows-zh"
"%~dp0runtime\python.exe" -B -m echo_eval.judge.dialogue_audio_batch %*
exit /b %errorlevel%
