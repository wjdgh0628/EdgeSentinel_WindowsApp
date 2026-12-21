"""Polygon ROI zone enter / dwell / exit monitor (stdlib-only)."""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .geometry import anchor_point, point_in_polygon, to_pixels
from .tracker import Track


@dataclass
class ZoneConfig:
    id: str
    name: str
    polygon: List[Tuple[float, float]]
    classes: Optional[List[str]] = None
    enter_event: bool = True
    dwell_sec: float = 20.0
    exit_event: bool = False


@dataclass
class ZoneEvent:
    kind: str  # "enter" | "dwell" | "exit"
    zone: ZoneConfig
    track: Track
    dwell_sec: float


def load_zones(raw_zones: Optional[Sequence[Dict[str, Any]]]) -> List[ZoneConfig]:
    out: List[ZoneConfig] = []
    for z in raw_zones or []:
        if not isinstance(z, dict):
            continue
        poly = [(float(p[0]), float(p[1])) for p in (z.get("polygon") or [])]
        raw_cls = z.get("classes")
        cls_list = [str(c) for c in raw_cls] if raw_cls is not None else None
        out.append(
            ZoneConfig(
                id=str(z["id"]),
                name=str(z.get("name") or z["id"]),
                polygon=poly,
                classes=cls_list,
                enter_event=bool(z.get("enter_event", True)),
                dwell_sec=float(z.get("dwell_sec", 20.0)),
                exit_event=bool(z.get("exit_event", False)),
            )
        )
    return out


class ZoneMonitor:
    """Tracks per-track polygon zone entry (frame debounce), dwell, and time-based exit grace."""

    def __init__(
        self,
        zones: Sequence[ZoneConfig],
        default_classes: Optional[Iterable[str]] = None,
        min_frames: int = 3,
        exit_grace_sec: float = 2.0,
    ) -> None:
        self.zones: List[ZoneConfig] = list(zones)
        self.default_classes = set(default_classes) if default_classes else None
        self.min_frames = max(1, int(min_frames))
        self.exit_grace_sec = max(0.0, float(exit_grace_sec))

    def _allowed_for_zone(self, zone: ZoneConfig, class_name: str) -> bool:
        if zone.classes is not None:
            return class_name in zone.classes
        if self.default_classes is not None:
            return class_name in self.default_classes
        return True

    def update(
        self,
        tracks: Sequence[Track],
        removed: Sequence[Track],
        frame_size: Tuple[int, int],
        now: float,
    ) -> List[ZoneEvent]:
        """Evaluate matched confirmed tracks and removed tracks.

        frame_size: (width, height) in pixels.
        Tracks that are occluded (neither in tracks nor in removed) keep their state unchanged.
        """
        if not self.zones:
            return []

        width, height = int(frame_size[0]), int(frame_size[1])
        t = float(now)
        pixel_polys = {z.id: to_pixels(z.polygon, width, height) for z in self.zones}
        events: List[ZoneEvent] = []

        for tr in tracks:
            if not tr.confirmed:
                continue
            pt = anchor_point(tr.bbox)
            zstates = tr.meta.setdefault("zones", {})
            for z in self.zones:
                if not self._allowed_for_zone(z, tr.class_name):
                    continue
                st = zstates.get(z.id)
                if st is None:
                    st = {
                        "state": "outside",
                        "count": 0,
                        "first_in_ts": None,
                        "entered_at": None,
                        "outside_since": None,
                        "dwell_fired": False,
                    }
                    zstates[z.id] = st

                inside = point_in_polygon(pt, pixel_polys[z.id])
                if st["state"] == "outside":
                    if inside:
                        if st["count"] == 0:
                            st["first_in_ts"] = t
                        st["count"] += 1
                        if st["count"] >= self.min_frames:
                            entered_at = float(st["first_in_ts"] if st["first_in_ts"] is not None else t)
                            st["state"] = "inside"
                            st["count"] = 0
                            st["entered_at"] = entered_at
                            st["outside_since"] = None
                            st["dwell_fired"] = False
                            if z.enter_event:
                                events.append(ZoneEvent(kind="enter", zone=z, track=tr, dwell_sec=0.0))
                            if z.dwell_sec > 0.0 and (t - entered_at) >= z.dwell_sec:
                                st["dwell_fired"] = True
                                events.append(
                                    ZoneEvent(
                                        kind="dwell",
                                        zone=z,
                                        track=tr,
                                        dwell_sec=round(max(0.0, t - entered_at), 1),
                                    )
                                )
                    else:
                        st["count"] = 0
                        st["first_in_ts"] = None
                else:  # state == "inside"
                    entered_at = float(st["entered_at"] if st["entered_at"] is not None else t)
                    if inside:
                        st["outside_since"] = None
                        if z.dwell_sec > 0.0 and not st["dwell_fired"] and (t - entered_at) >= z.dwell_sec:
                            st["dwell_fired"] = True
                            events.append(
                                ZoneEvent(
                                    kind="dwell",
                                    zone=z,
                                    track=tr,
                                    dwell_sec=round(max(0.0, t - entered_at), 1),
                                )
                            )
                    else:
                        if st["outside_since"] is None:
                            st["outside_since"] = t
                        outside_since = float(st["outside_since"])
                        if (t - outside_since) >= self.exit_grace_sec:
                            dwell = round(max(0.0, outside_since - entered_at), 1)
                            st["state"] = "outside"
                            st["count"] = 0
                            st["first_in_ts"] = None
                            st["entered_at"] = None
                            st["outside_since"] = None
                            st["dwell_fired"] = False
                            if z.exit_event:
                                events.append(ZoneEvent(kind="exit", zone=z, track=tr, dwell_sec=dwell))
                        else:
                            # Still within exit grace period: remain inside and keep dwell timer running
                            if z.dwell_sec > 0.0 and not st["dwell_fired"] and (t - entered_at) >= z.dwell_sec:
                                st["dwell_fired"] = True
                                events.append(
                                    ZoneEvent(
                                        kind="dwell",
                                        zone=z,
                                        track=tr,
                                        dwell_sec=round(max(0.0, t - entered_at), 1),
                                    )
                                )

        # Handle removed tracks: exit any zone where state == "inside" (dwell based on last_seen / outside_since)
        for tr in removed:
            zstates = tr.meta.get("zones")
            if not isinstance(zstates, dict):
                continue
            for z in self.zones:
                st = zstates.get(z.id)
                if st is not None and st.get("state") == "inside":
                    entered_at = float(st["entered_at"] if st.get("entered_at") is not None else tr.last_seen)
                    ref_exit = float(st["outside_since"]) if st.get("outside_since") is not None else float(tr.last_seen)
                    dwell = round(max(0.0, ref_exit - entered_at), 1)
                    st["state"] = "outside"
                    st["count"] = 0
                    st["first_in_ts"] = None
                    st["entered_at"] = None
                    st["outside_since"] = None
                    st["dwell_fired"] = False
                    if z.exit_event:
                        events.append(ZoneEvent(kind="exit", zone=z, track=tr, dwell_sec=dwell))

        return events
