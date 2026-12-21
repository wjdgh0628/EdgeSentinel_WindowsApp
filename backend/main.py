"""Entry point for running the EdgeSentinel read-only FastAPI backend."""

import logging
import sys
from pathlib import Path
from typing import Mapping, Optional

import uvicorn
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app, resolve_auth_token
from backend.settings import BackendSettings, load_settings
from system_monitor.config_check import validate_config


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


def main(config_path: Path = ROOT / "config" / "config.yaml") -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logger = logging.getLogger("edgesentinel.backend")
    try:
        raw_cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        logger.error("Failed to load config %s: %s", config_path, exc)
        return 2
    cfg_errors = validate_config(raw_cfg)
    if cfg_errors:
        for err in cfg_errors:
            logger.error("Invalid config: %s", err)
        return 2
    settings = load_settings(Path(config_path), ROOT)
    return run_server(settings)


if __name__ == "__main__":
    raise SystemExit(main())
