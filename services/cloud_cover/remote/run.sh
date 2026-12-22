#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PYTHONUTF8=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1
export TMPDIR="$1"
exec env/bin/python runner.py "$1" "$2"
