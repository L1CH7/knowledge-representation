"""Точка входа веб-приложения: асинхронный FastAPI REST API + SPA (Cytoscape.js)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def main() -> None:
    parser = argparse.ArgumentParser(description="Traffic Core Knowledge Base (FastAPI + SPA)")
    parser.add_argument("--port", type=int, default=8501, help="Порт веб-сервера (по умолчанию 8501)")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Хост веб-сервера")
    args = parser.parse_args()

    uvicorn.run(
        "api.server:app",
        host=args.host,
        port=args.port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
