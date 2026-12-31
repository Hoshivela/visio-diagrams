@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PATH=%SystemRoot%\System32"
set "PY=%~dp0runtime\windows-x64"
set "RC=9"
for %%V in (PYTHONHOME PYTHONPATH PYTHONUSERBASE PYTHONSTARTUP VD07_PIL VD07_NO_SAMPLE VD07_READER_TIMEOUT_MS VIRTUAL_ENV) do set "%%V="
for %%F in (python.exe python314.dll python314._pth Lib\encodings\__init__.pyc Lib\os.pyc) do if not exist "%PY%\%%F" (
  echo FAIL bootstrap missing runtime\windows-x64\%%F
  goto finish
)
for %%F in ("%PY%\python314._pth") do if not "%%~zF"=="11" goto badpath
for %%F in (Lib DLLs) do (
  "%SystemRoot%\System32\findstr.exe" /x /l "%%F" "%PY%\python314._pth" >nul
  if errorlevel 1 goto badpath
)
if not exist "%~dp0app\draw.py" (
  echo FAIL bootstrap missing app\draw.py
  goto finish
)
"%PY%\python.exe" -I -B -S -X utf8 "%~dp0app\draw.py" %*
set "RC=%ERRORLEVEL%"
goto finish
:badpath
echo FAIL bootstrap invalid python314._pth
:finish
if not "%RC%"=="0" echo Check failed. Exit %RC%. Verify SHA256SUMS.txt or re-extract the complete ZIP.

exit /b %RC%
