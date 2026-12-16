#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PORT="${PORT:-8501}"
HOST="${HOST:-0.0.0.0}"

if command -v uv >/dev/null 2>&1; then
    if [ ! -d ".venv" ]; then
        echo "Создание виртуального окружения и установка зависимостей через uv..."
        uv sync
    fi
    exec uv run python project/src/main.py --host "$HOST" --port "$PORT" "$@"
else
    if [ ! -d ".venv" ]; then
        echo "Создание виртуального окружения через python3 -m venv..."
        python3 -m venv .venv
        .venv/bin/pip install "rdflib>=7.0.0" "owlrl>=6.0.2" "pyshacl>=0.25.0" "fastapi>=0.115.0" "uvicorn>=0.30.0" "pytest>=8.0.0"
    fi
    PYTHONPATH="$SCRIPT_DIR/project/src" exec .venv/bin/python project/src/main.py --host "$HOST" --port "$PORT" "$@"
fi
