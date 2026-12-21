"""Stdlib-only analytics package (tracking, ROI geometry, line crossing, live status)."""

from .lines import LineConfig, LineCounter, LineEvent, load_lines
from .status import build_analytics_status, write_analytics_status
from .tracker import IouTracker, Track
from .zones import ZoneConfig, ZoneEvent, ZoneMonitor, load_zones

__all__ = [
    "IouTracker",
    "Track",
    "ZoneConfig",
    "ZoneEvent",
    "ZoneMonitor",
    "load_zones",
    "LineConfig",
    "LineCounter",
    "LineEvent",
    "load_lines",
    "build_analytics_status",
    "write_analytics_status",
]
