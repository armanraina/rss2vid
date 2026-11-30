@echo off
setlocal
"%~dp0runtime\python.exe" "%~dp0studio.py" setup
if errorlevel 1 (
  echo Setup did not finish. See the message above.
  pause
  exit /b 1
)
