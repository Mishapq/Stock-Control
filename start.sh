#!/bin/sh
set -e
cd "$(dirname "$0")"
if [ ! -f .venv/ready ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/ready
fi
exec .venv/bin/python -m backend
