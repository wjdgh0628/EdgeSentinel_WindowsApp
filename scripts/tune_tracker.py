#!/usr/bin/env python3
"""Offline tracker/zone/line tuning from a dumped detections JSONL (no NPU, no DB/snapshots)."""

import argparse
import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_engine.pipeline import FramePipeline

KST = timezone(timedelta(hours=9))

GRID_MAX_MISSED = (1.0, 1.5, 2.0, 3.0)
GRID_CENTER_DIST = (0.5, 0.75, 1.0)
GRID_MIN_HITS = (2, 3)


class _NullRepo:
    def save(self, event: Any) -> bool:
        return True


class _NullSnapshots:
    def save(self, frame: Any, event_id: str, captured_at: str, overlay: Any = None) -> Optional[str]:
        return None


def load_detections_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            rows.append(json.loads(s))
    return rows


def run_from_dump(
    records: Sequence[Dict[str, Any]],
    cfg: Dict[str, Any],
    frame_size: Optional[Tuple[int, int]] = None,
    start_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Run FramePipeline analytics on dumped detections without DB or snapshot writes."""
    ref_start = start_dt if start_dt is not None else datetime(2026, 12, 22, 9, 0, 0, tzinfo=KST)
    if ref_start.tzinfo is None:
        ref_start = ref_start.replace(tzinfo=KST)

    if frame_size is not None:
        fw, fh = int(frame_size[0]), int(frame_size[1])
    elif records and "w" in records[0] and "h" in records[0]:
        fw, fh = int(records[0]["w"]), int(records[0]["h"])
    else:
        cam = cfg.get("camera") if isinstance(cfg.get("camera"), dict) else {}
        fw, fh = int(cam.get("width", 768)), int(cam.get("height", 576))

    dummy_frame = np.zeros((fh, fw, 3), dtype=np.uint8)
    now_box = [0.0]
    pipe = FramePipeline(
        cfg=cfg,
        camera_id="replay",
        repo=_NullRepo(),
        snapshots=_NullSnapshots(),
        publisher=None,
        clock=lambda: now_box[0],
        spool=None,
        replay=True,
    )

    events_by_type: Dict[str, int] = {}
    zones_counts: Dict[str, Dict[str, int]] = {
        z.id: {"enter": 0, "dwell": 0, "exit": 0} for z in pipe.zones_cfg
    }

    for rec in records:
        t = float(rec.get("t", 0.0))
        now_box[0] = t
        cur_dt = ref_start + timedelta(seconds=t)
        dets = rec.get("dets") or []
        evs = pipe.process(dummy_frame, dets, 0.0, now_mono=t, now_dt=cur_dt)
        for ev in evs:
            events_by_type[ev.event_type] = events_by_type.get(ev.event_type, 0) + 1
            if ev.event_type in ("zone_enter", "zone_dwell", "zone_exit"):
                zid = (ev.details or {}).get("zone_id")
                kind = ev.event_type.split("_", 1)[1]
                if zid in zones_counts and kind in zones_counts[zid]:
                    zones_counts[zid][kind] += 1

    lines_summary: Dict[str, Dict[str, Any]] = {}
    if pipe.line_counter is not None:
        for ln in pipe.lines_cfg:
            c = pipe.line_counter.counts.get(ln.id, {"in": {}, "out": {}})
            lines_summary[ln.id] = {
                "in": sum(c["in"].values()),
                "out": sum(c["out"].values()),
                "by_class": {"in": dict(c["in"]), "out": dict(c["out"])},
            }

    return {
        "frames": len(records),
        "tracks_created": pipe.tracker.tracks_created if pipe.tracker is not None else 0,
        "events": events_by_type,
        "lines": lines_summary,
        "zones": zones_counts,
    }


def run_grid(
    records: Sequence[Dict[str, Any]],
    base_cfg: Dict[str, Any],
    frame_size: Optional[Tuple[int, int]] = None,
    max_missed_values: Iterable[float] = GRID_MAX_MISSED,
    center_dist_values: Iterable[float] = GRID_CENTER_DIST,
    min_hits_values: Iterable[int] = GRID_MIN_HITS,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for mm in max_missed_values:
        for cd in center_dist_values:
            for mh in min_hits_values:
                cfg = copy.deepcopy(base_cfg)
                cfg.setdefault("analytics", {}).setdefault("tracker", {})
                cfg["analytics"]["tracker"]["max_missed_sec"] = float(mm)
                cfg["analytics"]["tracker"]["max_center_dist_ratio"] = float(cd)
                cfg["analytics"]["tracker"]["min_hits"] = int(mh)
                res = run_from_dump(records, cfg, frame_size=frame_size)
                results.append(
                    {
                        "max_missed_sec": float(mm),
                        "max_center_dist_ratio": float(cd),
                        "min_hits": int(mh),
                        **res,
                    }
                )
    return results


def _fmt_lines(lines: Dict[str, Any]) -> str:
    if not lines:
        return "-"
    return ",".join(f"{k}:{v['in']}/{v['out']}" for k, v in lines.items())


def _fmt_zones(zones: Dict[str, Any]) -> str:
    if not zones:
        return "-"
    return ",".join(f"{k}:{v['enter']}/{v['dwell']}/{v['exit']}" for k, v in zones.items())


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Offline tracker tuning from dumped detections JSONL")
    p.add_argument("--dets", required=True, help="Path to detections JSONL file")
    p.add_argument("--config", required=True, help="Path to YAML config file")
    p.add_argument("--grid", action="store_true", help="Run parameter grid search")
    p.add_argument("--frame-size", default=None, help="Optional WxH override (e.g. 768x576)")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    records = load_detections_jsonl(Path(args.dets))
    fsize = None
    if args.frame_size:
        w_s, h_s = args.frame_size.lower().split("x", 1)
        fsize = (int(w_s), int(h_s))

    if not args.grid:
        res = run_from_dump(records, cfg, frame_size=fsize)
        print(
            f"frames={res['frames']} tracks={res['tracks_created']} "
            f"person_detected={res['events'].get('person_detected', 0)} "
            f"lines=[{_fmt_lines(res['lines'])}] zones=[{_fmt_zones(res['zones'])}]"
        )
        return 0

    rows = run_grid(records, cfg, frame_size=fsize)
    hdr = f"{'missed':>6} {'cdist':>6} {'hits':>4} | {'tracks':>6} {'person':>6} | {'lines(in/out)':<18} | {'zones(ent/dwl/ext)'}"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r['max_missed_sec']:6.1f} {r['max_center_dist_ratio']:6.2f} {r['min_hits']:4d} | "
            f"{r['tracks_created']:6d} {r['events'].get('person_detected', 0):6d} | "
            f"{_fmt_lines(r['lines']):<18} | {_fmt_zones(r['zones'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
