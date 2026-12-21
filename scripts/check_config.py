#!/usr/bin/env python3
"""Validate EdgeSentinel config.yaml and exit 0 (OK) or 2 (invalid)."""

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from system_monitor.config_check import validate_config


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate EdgeSentinel configuration file.")
    parser.add_argument(
        "--config",
        default=str(ROOT / "config" / "config.yaml"),
        help="Path to config.yaml",
    )
    args = parser.parse_args(argv)
    cfg_path = Path(args.config)
    if not cfg_path.is_file():
        print(f"ERROR: Config file not found: {cfg_path}", file=sys.stderr)
        return 2
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(f"ERROR: Failed to parse {cfg_path}: {exc}", file=sys.stderr)
        return 2

    errors = validate_config(cfg)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 2

    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
