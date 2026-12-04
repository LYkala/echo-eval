@echo off
setlocal
cd /d "%~dp0" || goto :failed
set "ECHO_EVAL_ROOT=%CD%"
set "ECHO_EVAL_START_URL=http://127.0.0.1:59371"
set "ECHO_EVAL_WEB_MODE=start"
if /I "%~1"=="--dev" set "ECHO_EVAL_WEB_MODE=dev"
if not "%~1"=="" if /I not "%~1"=="--dev" goto :usage
if not "%~2"=="" goto :usage

where.exe npm.cmd >nul 2>&1
if errorlevel 1 (
    echo Node.js and npm are required. See docs\SETUP_WINDOWS.md.
    goto :failed
)

if not defined ECHO_EVAL_PYTHON if exist ".venv\Scripts\python.exe" set "ECHO_EVAL_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined ECHO_EVAL_PYTHON set "ECHO_EVAL_PYTHON=python"
"%ECHO_EVAL_PYTHON%" --version >nul 2>&1
if errorlevel 1 (
    echo Could not start Python: "%ECHO_EVAL_PYTHON%".
    echo Check the virtual environment or ECHO_EVAL_PYTHON.
    goto :failed
)

cd /d "%ECHO_EVAL_ROOT%\web" || goto :failed
if not exist "node_modules\.bin\next.cmd" (
    echo Installing Web dependencies from package-lock.json...
    call npm.cmd ci
    if errorlevel 1 goto :failed
)

rem Stop this checkout's Next.js supervisor as well as its listener before restarting.
powershell.exe -NoLogo -NoProfile -Command ^
    "$ErrorActionPreference = 'Stop'; $url = [uri]$env:ECHO_EVAL_START_URL;" ^
    "$owners = @(Get-NetTCPConnection -LocalPort $url.Port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique);" ^
    "if (!$owners.Count) { exit 0 }; if ($owners.Count -ne 1) { throw ('Multiple processes are listening on port ' + $url.Port) };" ^
    "$worker = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $owners[0]); if (!$worker) { throw 'The listening process disappeared. Please retry.' };" ^
    "$nextWorker = Join-Path $env:ECHO_EVAL_ROOT 'web\node_modules\next\dist\server\lib\start-server.js';" ^
    "$devWorker = $worker.Name -eq 'node.exe' -and $worker.CommandLine -and $worker.CommandLine.IndexOf($nextWorker, [StringComparison]::OrdinalIgnoreCase) -ge 0;" ^
    "if (!$devWorker) { $ping = $null; try { $ping = Invoke-RestMethod -Uri ($env:ECHO_EVAL_START_URL + '/api/ping') -TimeoutSec 3 } catch {}; if ($worker.Name -ne 'node.exe' -or !$ping.ok -or !$ping.hasEnvDoctor -or $ping.repoRoot -ne $env:ECHO_EVAL_ROOT) { throw ('Port ' + $url.Port + ' is in use by another program (PID ' + $worker.ProcessId + ').') } };" ^
    "$target = $worker; if ($devWorker) { $parent = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $worker.ParentProcessId); if ($parent -and $parent.Name -eq 'node.exe' -and $parent.CreationDate -le $worker.CreationDate -and $parent.CommandLine -match 'next\x22?\s+dev\b') { $target = $parent } };" ^
    "Write-Output ('Stopping Echo Eval (PID ' + $target.ProcessId + ')...'); taskkill.exe /PID $target.ProcessId /T /F; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE };" ^
    "for ($i = 0; $i -lt 20; $i++) { if (!(Get-NetTCPConnection -LocalPort $url.Port -State Listen -ErrorAction SilentlyContinue)) { exit 0 }; Start-Sleep -Milliseconds 250 }; throw ('Port ' + $url.Port + ' was not released.');"
if errorlevel 1 goto :failed

if "%ECHO_EVAL_WEB_MODE%"=="start" (
    echo Building the web console...
    call npm.cmd run build
    if errorlevel 1 goto :failed
)

echo Starting Echo Eval at %ECHO_EVAL_START_URL%
echo Press Ctrl+C to stop the server.
call npm.cmd run %ECHO_EVAL_WEB_MODE%
exit /b %ERRORLEVEL%

:usage
echo Usage: start.cmd [--dev]
exit /b 2

:failed
echo Echo Eval could not start. See the message above.
pause
exit /b 1
