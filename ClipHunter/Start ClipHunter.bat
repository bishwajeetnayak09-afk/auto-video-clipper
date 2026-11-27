@echo off
setlocal
cd /d "%~dp0"
title ClipHunter
if not exist ".ready" (
  echo.
  echo  First start: installing ClipHunter parts. This takes a few minutes and only happens once.
  echo.
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo  Install failed. Check your internet and that Python is installed, then try again.
    pause
    exit /b 1
  )
  echo ok> .ready
)
where pythonw >nul 2>&1
if errorlevel 1 (
  python app.py %*
) else (
  start "" pythonw app.py %*
)
