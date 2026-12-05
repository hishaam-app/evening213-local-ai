#!/usr/bin/env sh
# evening213 local — macOS / Linux desktop app launcher
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "First start: setting things up..."
  python3 -m venv .venv && .venv/bin/python -m pip install -q -r requirements.txt || exit 1
fi
exec .venv/bin/python app/desktop.py "$@"
