"""Entry point for running the EdgeSentinel read-only FastAPI backend."""

import logging
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.settings import load_settings


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger = logging.getLogger("edgesentinel.backend")

    settings = load_settings(ROOT / "config" / "config.yaml", ROOT)
    if settings.host != "127.0.0.1":
        logger.error("Day 3 토큰 기능 전에는 LAN 개방 불가 (host=%s)", settings.host)
        return 2

    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,
        log_level="info",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
