@echo off
setlocal DisableDelayedExpansion
set "CLI_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%CLI_PY%" (
    echo Run setup.ps1 in the extracted tool folder first. 1>&2
    set "CLI_EXIT=1"
    goto done
)
"%CLI_PY%" -X utf8 -B "%~dp0scripts\publish_cut.py" %*
set "CLI_EXIT=%errorlevel%"
:done
if "%~1"=="" exit /b %CLI_EXIT%
if not "%~2"=="" exit /b %CLI_EXIT%
if not exist "%~1" exit /b %CLI_EXIT%
rem Explorer opens its own console for a dropped file. Keep that console visible.
%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "$me = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $PID); $cmd = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $me.ParentProcessId); if ((Get-Process -Id $cmd.ParentProcessId -ErrorAction SilentlyContinue).ProcessName -eq 'explorer') { exit 83 }" 2>nul
if %errorlevel% equ 83 pause
exit /b %CLI_EXIT%
