"""Virtual line crossing detector with committed-side + distance hysteresis band (stdlib-only)."""

from dataclasses import dataclass
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .geometry import EPS, anchor_point, segments_intersect, side, to_pixels
from .tracker import Track


@dataclass
class LineConfig:
    id: str
    name: str
    points: Tuple[Tuple[float, float], Tuple[float, float]]
    in_point: Tuple[float, float]
    classes: Optional[List[str]] = None


@dataclass
class LineEvent:
    line: LineConfig
    track: Track
    direction: str  # "in" | "out"


def load_lines(raw_lines: Optional[Sequence[Dict[str, Any]]]) -> List[LineConfig]:
    out: List[LineConfig] = []
    for ln in raw_lines or []:
        if not isinstance(ln, dict):
            continue
        pts = ln.get("points") or []
        inp = ln.get("in_point") or []
        if len(pts) != 2 or len(inp) != 2:
            continue
        raw_cls = ln.get("classes")
        cls_list = [str(c) for c in raw_cls] if raw_cls is not None else None
        out.append(
            LineConfig(
                id=str(ln["id"]),
                name=str(ln.get("name") or ln["id"]),
                points=((float(pts[0][0]), float(pts[0][1])), (float(pts[1][0]), float(pts[1][1]))),
                in_point=(float(inp[0]), float(inp[1])),
                classes=cls_list,
            )
        )
    return out


class LineCounter:
    """Detects directional line crossings using committed side + signed-distance hysteresis band."""

    def __init__(
        self,
        lines: Sequence[LineConfig],
        default_classes: Optional[Iterable[str]] = None,
        rearm_sec: float = 2.0,
        max_gap_sec: float = 0.5,
        hysteresis: float = 0.02,
    ) -> None:
        self.lines: List[LineConfig] = list(lines)
        self.default_classes = set(default_classes) if default_classes else None
        self.rearm_sec = max(0.0, float(rearm_sec))
        self.max_gap_sec = max(0.0, float(max_gap_sec))
        self.hysteresis = max(0.0, float(hysteresis))
        self.counts: Dict[str, Dict[str, Dict[str, int]]] = {
            ln.id: {"in": {}, "out": {}} for ln in self.lines
        }

    def _allowed_for_line(self, line: LineConfig, class_name: str) -> bool:
        if line.classes is not None:
            return class_name in line.classes
        if self.default_classes is not None:
            return class_name in self.default_classes
        return True

    def update(
        self,
        tracks: Sequence[Track],
        frame_size: Tuple[int, int],
        now: float,
    ) -> List[LineEvent]:
        if not self.lines:
            return []

        width, height = int(frame_size[0]), int(frame_size[1])
        t = float(now)
        band_px = self.hysteresis * math.hypot(width, height)

        line_geom = {}
        for ln in self.lines:
            p1, p2 = to_pixels(ln.points, width, height)
            in_px = to_pixels([ln.in_point], width, height)[0]
            la = (float(p1[0]), float(p1[1]))
            lb = (float(p2[0]), float(p2[1]))
            seg_len = math.hypot(lb[0] - la[0], lb[1] - la[1])
            s_in = side((float(in_px[0]), float(in_px[1])), la, lb)
            line_geom[ln.id] = (la, lb, seg_len, s_in)

        events: List[LineEvent] = []
        for tr in tracks:
            if not tr.confirmed:
                continue
            if tr.history:
                t_curr, cx, cy = tr.history[-1]
                pt = (float(cx), float(cy))
                is_gap = (
                    len(tr.history) >= 2
                    and self.max_gap_sec > 0.0
                    and (float(t_curr) - float(tr.history[-2][0])) > self.max_gap_sec
                )
            else:
                pt = anchor_point(tr.bbox)
                is_gap = False

            l_meta = tr.meta.setdefault("lines", {})
            for ln in self.lines:
                if not self._allowed_for_line(ln, tr.class_name):
                    continue
                la, lb, seg_len, s_in = line_geom[ln.id]
                if seg_len <= EPS or abs(s_in) <= EPS:
                    continue

                st = l_meta.get(ln.id)
                if st is None:
                    st = {
                        "side": None,
                        "side_point": None,
                        "last_cross_at": None,
                        "last_direction": None,
                    }
                    l_meta[ln.id] = st

                dist = side(pt, la, lb) / seg_len
                in_band = abs(dist) < band_px or abs(dist) <= EPS
                cur_side = None if in_band else (1 if dist > 0.0 else -1)

                # After occlusion jump (> max_gap_sec), re-anchor committed side without counting
                if is_gap:
                    st["side"] = cur_side
                    st["side_point"] = pt if cur_side is not None else None
                    continue

                if cur_side is None:
                    # Inside hysteresis band: keep committed side unchanged
                    continue

                if st["side"] is None:
                    st["side"] = cur_side
                    st["side_point"] = pt
                    continue

                if cur_side == st["side"]:
                    st["side_point"] = pt
                    continue

                # Opposite side outside hysteresis band -> crossing candidate
                prev_pt = st["side_point"]
                # Always update committed side/point even if blocked by rearm_sec so direction stays consistent
                st["side"] = cur_side
                st["side_point"] = pt

                if prev_pt is None or not segments_intersect(prev_pt, pt, la, lb):
                    continue

                last_at = st.get("last_cross_at")
                if last_at is not None and (t - float(last_at)) < self.rearm_sec:
                    continue

                direction = "in" if ((cur_side > 0) == (s_in > 0.0)) else "out"
                st["last_cross_at"] = t
                st["last_direction"] = direction
                bucket = self.counts[ln.id][direction]
                bucket[tr.class_name] = bucket.get(tr.class_name, 0) + 1
                events.append(LineEvent(line=ln, track=tr, direction=direction))

        return events

    def summary_counts(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for ln in self.lines:
            c = self.counts.get(ln.id, {"in": {}, "out": {}})
            out[ln.id] = {
                "name": ln.name,
                "in": sum(c["in"].values()),
                "out": sum(c["out"].values()),
            }
        return out
