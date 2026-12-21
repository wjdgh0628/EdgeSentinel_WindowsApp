"""Virtual line crossing detector and cumulative counter (stdlib-only)."""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .geometry import EPS, segments_intersect, side, to_pixels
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
    """Detects directional line crossings using track bottom-center history."""

    def __init__(
        self,
        lines: Sequence[LineConfig],
        default_classes: Optional[Iterable[str]] = None,
        rearm_sec: float = 2.0,
        max_gap_sec: float = 0.5,
    ) -> None:
        self.lines: List[LineConfig] = list(lines)
        self.default_classes = set(default_classes) if default_classes else None
        self.rearm_sec = max(0.0, float(rearm_sec))
        self.max_gap_sec = max(0.0, float(max_gap_sec))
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
        line_geom = {}
        for ln in self.lines:
            p1, p2 = to_pixels(ln.points, width, height)
            in_px = to_pixels([ln.in_point], width, height)[0]
            s_in = side((float(in_px[0]), float(in_px[1])), (float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1])))
            line_geom[ln.id] = ((float(p1[0]), float(p1[1])), (float(p2[0]), float(p2[1])), s_in)

        events: List[LineEvent] = []
        for tr in tracks:
            if not tr.confirmed or len(tr.history) < 2:
                continue
            t_prev, px, py = tr.history[-2]
            t_curr, cx, cy = tr.history[-1]
            if self.max_gap_sec > 0.0 and (t_curr - t_prev) > self.max_gap_sec:
                continue

            l_meta = tr.meta.setdefault("lines", {})
            for ln in self.lines:
                if not self._allowed_for_line(ln, tr.class_name):
                    continue
                la, lb, s_in = line_geom[ln.id]
                if abs(s_in) <= EPS:
                    continue
                s_prev = side((px, py), la, lb)
                s_curr = side((cx, cy), la, lb)
                # Require actual side sign change across the line segment
                if not ((s_prev > EPS and s_curr < -EPS) or (s_prev < -EPS and s_curr > EPS)):
                    continue
                if not segments_intersect((px, py), (cx, cy), la, lb):
                    continue

                prev_state = l_meta.get(ln.id)
                if prev_state is not None:
                    last_at = prev_state.get("last_cross_at")
                    if last_at is not None and (t - float(last_at)) < self.rearm_sec:
                        continue

                direction = "in" if ((s_curr > 0.0) == (s_in > 0.0)) else "out"
                l_meta[ln.id] = {"last_cross_at": t, "last_direction": direction}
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
