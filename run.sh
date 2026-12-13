#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1
[ -x .venv/bin/python ] || { echo "Run ./setup.sh first"; exit 1; }
exec .venv/bin/python app.py
