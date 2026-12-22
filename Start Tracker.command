#!/bin/bash
# Start the job application tracker on macOS: double-click this file in Finder.
# Once, after cloning or downloading:  chmod +x "Start Tracker.command"
# Uses this folder's .venv when there is one, opens the browser, and keeps
# the window open when something goes wrong. Stop it with Quit in the page
# or Ctrl+C here.
cd "$(dirname "$0")" || exit 1

fail() {
  echo
  printf '%s\n' "$@"
  echo
  read -r -p "Press Return to close this window. " _
  exit 1
}

SETUP="  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt -r requirements-tracker.txt"

if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  fail "Python 3.11 or newer was not found." \
       "Install it from https://www.python.org/downloads/ and then, in this folder, run:" "$SETUP"
fi

"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1 ||
  fail "The tracker needs Python 3.11 or newer; $PY is older or does not start." \
       "Install a newer Python from https://www.python.org/downloads/ and then, in this folder, run:" \
       "$SETUP"

"$PY" -c 'import fastapi, uvicorn, platformdirs, markdownify, bs4, pypdf, requests, yaml; import importlib.util as u; assert u.find_spec("python_multipart") or u.find_spec("multipart")' >/dev/null 2>&1 ||
  fail "The tracker requirements are missing. In this folder, run:" \
       "  $PY -m pip install -r requirements.txt -r requirements-tracker.txt" \
       "and then start the tracker again."

echo "Starting the job application tracker..."
"$PY" -m apptracker "$@" || fail "The tracker stopped with an error; see the messages above."
