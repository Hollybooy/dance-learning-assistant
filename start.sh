#!/usr/bin/env bash
# DanceMate one-click launcher for macOS / Linux.
#   chmod +x start.sh && ./start.sh
set -euo pipefail

cd "$(dirname "$0")"

PY="backend/.venv/bin/python"
MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"

if [ ! -x "$PY" ]; then
  echo "[1/3] Creating virtual environment..."
  python3 -m venv backend/.venv
  "$PY" -m pip install --upgrade pip -q
fi

if ! "$PY" -c "import fastapi" >/dev/null 2>&1; then
  echo "[2/3] Installing requirements (first run, several minutes)..."
  "$PY" -m pip install -r backend/requirements.txt -i "$MIRROR" \
    || "$PY" -m pip install -r backend/requirements.txt
fi

echo "[3/3] Starting http://127.0.0.1:8000  (Ctrl+C to stop)"
cd backend
exec "$(pwd)/.venv/bin/python" run.py
