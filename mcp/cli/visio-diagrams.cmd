@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "py=%~dp0engine\runtime\windows-x64\python.exe"
if not exist "%py%" goto broken
if not exist "%~dp0cli.py" goto broken
"%py%" -I -B -S -X utf8 "%~dp0cli.py" %*
exit /b %errorlevel%
:broken
echo {"schema":"visio.cli/1","command":"unknown","ok":false,"exit_code":5,"request_id":"boot-%random%-%random%-%random%","elapsed_ms":0,"data":{},"error":{"code":"RUNTIME","stage":"bootstrap","message":"Re-extract complete ZIP"}}
exit /b 5
