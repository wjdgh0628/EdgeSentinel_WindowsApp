"""Stdlib-only analytics package (tracking, ROI geometry, line crossing)."""

from .tracker import IouTracker, Track

__all__ = ["IouTracker", "Track"]
