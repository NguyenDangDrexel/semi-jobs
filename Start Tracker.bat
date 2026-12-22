@echo off
rem Start the job application tracker on Windows: double-click this file.
rem Uses this folder's .venv when there is one, opens the browser, and keeps
rem the window open when something goes wrong. Close it with Quit in the page
rem or Ctrl+C here. No labels or goto: works with LF or CRLF line endings.
setlocal
cd /d "%~dp0"
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python 3.11 or newer was not found.
  echo Install it from https://www.python.org/downloads/ and then, in this folder, run:
  echo   py -m venv .venv
  echo   .venv\Scripts\python -m pip install -r requirements.txt -r requirements-tracker.txt
  echo.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo The tracker needs Python 3.11 or newer; %PY% is older or does not start.
  echo Install a newer Python from https://www.python.org/downloads/ and then, in this folder, run:
  echo   py -m venv .venv
  echo   .venv\Scripts\python -m pip install -r requirements.txt -r requirements-tracker.txt
  echo.
  pause
  exit /b 1
)
%PY% -c "import fastapi, uvicorn, platformdirs, markdownify, bs4, pypdf, requests, yaml; import importlib.util as u; assert u.find_spec('python_multipart') or u.find_spec('multipart')" >nul 2>nul
if errorlevel 1 (
  echo The tracker requirements are missing. In this folder, run:
  echo   %PY% -m pip install -r requirements.txt -r requirements-tracker.txt
  echo and then start the tracker again.
  echo.
  pause
  exit /b 1
)
echo Starting the job application tracker...
%PY% -m apptracker %*
if errorlevel 1 (
  echo.
  echo The tracker stopped with an error; see the messages above.
  pause
  exit /b 1
)
endlocal
