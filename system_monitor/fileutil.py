"""Atomic file replacement that also works on Windows (stdlib-only)."""

import os
import time
from pathlib import Path

WINDOWS_RETRY_SEC = 0.5
WINDOWS_RETRY_STEP_SEC = 0.005


def replace_file(src: Path, dst: Path) -> None:
    """``os.replace``, retried briefly on Windows.

    Windows refuses to replace a file while another process has it open for reading. The dashboard
    reads status files and preview images all the time, so such a clash is normal and very short.
    """
    if os.name != "nt":
        os.replace(src, dst)
        return
    deadline = time.monotonic() + WINDOWS_RETRY_SEC
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(WINDOWS_RETRY_STEP_SEC)
