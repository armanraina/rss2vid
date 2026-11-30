@echo off
setlocal
"%~dp0runtime\python.exe" "%~dp0studio.py" start %*
if errorlevel 1 (
  echo Studio did not exit normally. See the message above.
  pause
  exit /b 1
)
