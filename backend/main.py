"""Entry point for running the EdgeSentinel read-only FastAPI backend."""

import logging
import sys
from pathlib import Path
from typing import Mapping, Optional

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app, resolve_auth_token
from backend.settings import BackendSettings, load_settings


def run_server(
    settings: BackendSettings,
    environ: Optional[Mapping[str, str]] = None,
    runner=uvicorn.run,
) -> int:
    logger = logging.getLogger("edgesentinel.backend")
    try:
        token = resolve_auth_token(settings, environ=environ)
    except ValueError as exc:
        logger.error("Backend startup refused: %s", exc)
        return 2

    if token is not None:
        logger.info("Backend LAN mode enabled on %s:%d (Bearer auth active)", settings.host, settings.port)
    else:
        logger.info("Backend localhost mode on %s:%d (auth disabled)", settings.host, settings.port)

    app = create_app(settings, auth_token=token)
    runner(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,
        log_level="info",
        access_log=False,
    )
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    settings = load_settings(ROOT / "config" / "config.yaml", ROOT)
    return run_server(settings)


if __name__ == "__main__":
    raise SystemExit(main())
