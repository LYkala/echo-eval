@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
set "ECHO_EVAL_REPLY_RECOGNIZER=windows-zh"
set "ECHO_EVAL_REPLY_WHISPER_MODEL="
set "ECHO_EVAL_SCORE_LOCAL_REPLY="
echo Windows offline Chinese transcription enabled. Transcripts will be included in task reports.
call START.cmd
exit /b %errorlevel%
