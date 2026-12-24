"""Stdlib-only configuration validator for EdgeSentinel config.yaml dicts."""

import re
from pathlib import Path
from typing import Any, Dict, List

from analytics.geometry import polygon_self_intersects, side
from database.sensor_rules import VALID_RULE_OPS, make_rule_key

DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
ZONE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_valid_port(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 65535


def validate_config(cfg: Any) -> List[str]:
    """Validate a parsed config.yaml dict and return a list of human-readable error strings."""
    errors: List[str] = []
    if not isinstance(cfg, dict):
        return ["config root must be a mapping"]

    # 1. device_id
    device_id = cfg.get("device_id")
    if not isinstance(device_id, str) or not DEVICE_ID_RE.match(device_id):
        errors.append(f"device_id invalid: {device_id!r} (expected ^[A-Za-z0-9_.-]{{1,64}}$)")

    # 1b. Camera API (Windows uses dshow or msmf)
    cam_cfg = cfg.get("camera") if isinstance(cfg.get("camera"), dict) else {}
    cam_api = cam_cfg.get("api", "v4l2")
    if cam_api not in ("v4l2", "dshow", "msmf"):
        errors.append(f"camera.api invalid: {cam_api!r} (allowed: 'v4l2', 'dshow', 'msmf')")
    if not isinstance(cam_cfg.get("flip_horizontal", False), bool):
        errors.append("camera.flip_horizontal must be true or false")

    # 2. Ports
    for section in ("mqtt", "uplink", "backend"):
        sec = cfg.get(section)
        if isinstance(sec, dict) and "port" in sec:
            port = sec.get("port")
            if not _is_valid_port(port):
                errors.append(f"{section}.port invalid: {port!r} (expected integer 1..65535)")

    # 3. Storage & retention
    st_cfg = cfg.get("storage") if isinstance(cfg.get("storage"), dict) else {}
    ev_days = st_cfg.get("event_retention_days", 30)
    snap_days = st_cfg.get("snapshot_retention_days", 7)
    if not _is_number(ev_days) or ev_days < 1:
        errors.append(f"storage.event_retention_days invalid: {ev_days!r} (expected >= 1)")
    if not _is_number(snap_days) or snap_days < 1:
        errors.append(f"storage.snapshot_retention_days invalid: {snap_days!r} (expected >= 1)")
    if _is_number(ev_days) and _is_number(snap_days) and ev_days < snap_days:
        errors.append(
            f"storage.event_retention_days ({ev_days}) must be >= storage.snapshot_retention_days ({snap_days})"
        )

    # 4. Sensors & rules
    sen_cfg = cfg.get("sensors") if isinstance(cfg.get("sensors"), dict) else {}
    sen_ret = sen_cfg.get("retention_days", 30)
    if not _is_number(sen_ret) or sen_ret < 1:
        errors.append(f"sensors.retention_days invalid: {sen_ret!r} (expected >= 1)")

    sensor_ports = {}
    for key in ("local_port", "lan_port"):  # PC version only
        if key in sen_cfg:
            sensor_ports[key] = sen_cfg[key]
            if not _is_valid_port(sen_cfg[key]):
                errors.append(f"sensors.{key} invalid: {sen_cfg[key]!r} (expected integer 1..65535)")
    if len(sensor_ports) == 2 and sensor_ports["local_port"] == sensor_ports["lan_port"]:
        errors.append("sensors.local_port and sensors.lan_port must differ")
    rec_cfg = cfg.get("recovery")
    if rec_cfg is not None and (not isinstance(rec_cfg, dict) or not isinstance(rec_cfg.get("enabled", True), bool)):
        errors.append("recovery.enabled must be a boolean")

    allowed_types = sen_cfg.get("allowed_types") if isinstance(sen_cfg.get("allowed_types"), dict) else {}
    rules = sen_cfg.get("rules")
    if rules is not None:
        if not isinstance(rules, list):
            errors.append("sensors.rules must be a list")
        else:
            seen_keys = set()
            for idx, r in enumerate(rules):
                prefix = f"sensors.rules[{idx}]"
                if not isinstance(r, dict):
                    errors.append(f"{prefix} must be a mapping")
                    continue
                rtype = r.get("type")
                op = r.get("op")
                val = r.get("value")
                hyst = r.get("hysteresis", 0)
                cd = r.get("cooldown_sec", 0)
                rep = r.get("repeat_sec", 0)

                type_spec = None
                if not isinstance(rtype, str) or rtype not in allowed_types:
                    errors.append(f"{prefix}.type {rtype!r} not in sensors.allowed_types")
                else:
                    type_spec = allowed_types.get(rtype) if isinstance(allowed_types.get(rtype), dict) else {}

                if not isinstance(op, str) or op not in VALID_RULE_OPS:
                    errors.append(f"{prefix}.op {op!r} unsupported (allowed: >, >=, <, <=)")

                if not _is_number(val):
                    errors.append(f"{prefix}.value {val!r} must be a number")
                elif type_spec is not None:
                    tmin = type_spec.get("min")
                    tmax = type_spec.get("max")
                    if _is_number(tmin) and val < tmin:
                        errors.append(f"{prefix}.value {val} below {rtype} min ({tmin})")
                    if _is_number(tmax) and val > tmax:
                        errors.append(f"{prefix}.value {val} above {rtype} max ({tmax})")

                if not _is_number(hyst) or hyst < 0:
                    errors.append(f"{prefix}.hysteresis {hyst!r} must be >= 0")
                if not _is_number(cd) or cd < 0:
                    errors.append(f"{prefix}.cooldown_sec {cd!r} must be >= 0")
                if not _is_number(rep) or (rep != 0 and rep < 60):
                    errors.append(f"{prefix}.repeat_sec {rep!r} must be 0 or >= 60")

                if isinstance(rtype, str) and isinstance(op, str) and op in VALID_RULE_OPS and _is_number(val):
                    rkey = make_rule_key(rtype, op, float(val))
                    if rkey in seen_keys:
                        errors.append(f"{prefix} duplicate rule_key: {rkey}")
                    else:
                        seen_keys.add(rkey)

    # 5. Uplink
    up_cfg = cfg.get("uplink") if isinstance(cfg.get("uplink"), dict) else {}
    max_age = up_cfg.get("max_backlog_age_hours", 72)
    if not _is_number(max_age) or max_age < 1:
        errors.append(f"uplink.max_backlog_age_hours invalid: {max_age!r} (expected >= 1)")
    if bool(up_cfg.get("enabled", False)):
        up_host = up_cfg.get("host")
        if not isinstance(up_host, str) or not up_host.strip():
            errors.append("uplink.host must be non-empty when uplink.enabled is true")
        if bool(up_cfg.get("tls", False)):
            ca_certs = up_cfg.get("ca_certs")
            if not isinstance(ca_certs, str) or not ca_certs.strip() or not Path(ca_certs).is_file():
                errors.append(f"uplink.ca_certs file not found: {ca_certs!r}")

    # 6. Backend
    be_cfg = cfg.get("backend") if isinstance(cfg.get("backend"), dict) else {}
    be_host = str(be_cfg.get("host", "127.0.0.1")).strip()
    if be_host not in LOCAL_HOSTS:
        token_env = be_cfg.get("token_env")
        if not isinstance(token_env, str) or not token_env.strip():
            errors.append(f"backend.token_env must be non-empty when backend.host is non-local ({be_host!r})")


    # 7. Events mode & analytics.tracker
    ev_cfg = cfg.get("events") if isinstance(cfg.get("events"), dict) else {}
    ev_mode = ev_cfg.get("mode", "track")
    if ev_mode not in ("track", "filter"):
        errors.append(f"events.mode invalid: {ev_mode!r} (allowed: 'track', 'filter')")

    an_cfg = cfg.get("analytics") if isinstance(cfg.get("analytics"), dict) else {}
    tr_cfg = an_cfg.get("tracker") if isinstance(an_cfg.get("tracker"), dict) else {}
    iou_th = tr_cfg.get("iou_threshold", 0.3)
    if not _is_number(iou_th) or not (0.0 <= iou_th <= 1.0):
        errors.append(f"analytics.tracker.iou_threshold invalid: {iou_th!r} (expected 0..1)")
    dist_ratio = tr_cfg.get("max_center_dist_ratio", 0.5)
    if not _is_number(dist_ratio) or dist_ratio <= 0:
        errors.append(f"analytics.tracker.max_center_dist_ratio invalid: {dist_ratio!r} (expected > 0)")
    min_hits = tr_cfg.get("min_hits", 3)
    if not (isinstance(min_hits, int) and not isinstance(min_hits, bool) and min_hits >= 1):
        errors.append(f"analytics.tracker.min_hits invalid: {min_hits!r} (expected integer >= 1)")
    max_missed = tr_cfg.get("max_missed_sec", 1.0)
    if not _is_number(max_missed) or max_missed <= 0:
        errors.append(f"analytics.tracker.max_missed_sec invalid: {max_missed!r} (expected > 0)")


    # 8. Analytics zones
    z_min_frames = an_cfg.get("zone_min_frames", 3)
    if not (isinstance(z_min_frames, int) and not isinstance(z_min_frames, bool) and 1 <= z_min_frames <= 30):
        errors.append(f"analytics.zone_min_frames invalid: {z_min_frames!r} (expected integer 1..30)")
    z_exit_grace = an_cfg.get("zone_exit_grace_sec", 2.0)
    if not _is_number(z_exit_grace) or not (0.0 <= z_exit_grace <= 30.0):
        errors.append(f"analytics.zone_exit_grace_sec invalid: {z_exit_grace!r} (expected 0..30)")

    ev_classes = ev_cfg.get("classes")
    allowed_ev_classes = set(ev_classes) if isinstance(ev_classes, list) else None
    zones = an_cfg.get("zones")
    if zones is not None:
        if not isinstance(zones, list):
            errors.append("analytics.zones must be a list")
        else:
            seen_zids = set()
            for idx, z in enumerate(zones):
                prefix = f"analytics.zones[{idx}]"
                if not isinstance(z, dict):
                    errors.append(f"{prefix} must be a mapping")
                    continue
                zid = z.get("id")
                if not isinstance(zid, str) or not ZONE_ID_RE.match(zid):
                    errors.append(f"{prefix}.id invalid: {zid!r} (expected ^[A-Za-z0-9_-]{{1,32}}$)")
                elif zid in seen_zids:
                    errors.append(f"{prefix}.id duplicate: {zid!r}")
                else:
                    seen_zids.add(zid)

                poly = z.get("polygon")
                valid_poly = True
                if not isinstance(poly, list) or not (3 <= len(poly) <= 32):
                    errors.append(f"{prefix}.polygon must be a list of 3..32 [x, y] points")
                    valid_poly = False
                else:
                    for pi, pt in enumerate(poly):
                        if (
                            not isinstance(pt, (list, tuple))
                            or len(pt) != 2
                            or not _is_number(pt[0])
                            or not _is_number(pt[1])
                            or not (0.0 <= pt[0] <= 1.0)
                            or not (0.0 <= pt[1] <= 1.0)
                        ):
                            errors.append(f"{prefix}.polygon[{pi}] invalid: {pt!r} (expected [0..1, 0..1])")
                            valid_poly = False
                if valid_poly and polygon_self_intersects(poly):
                    errors.append(f"{prefix}.polygon must not self-intersect")

                z_cls = z.get("classes")
                if z_cls is not None:
                    if not isinstance(z_cls, list):
                        errors.append(f"{prefix}.classes must be a list")
                    elif allowed_ev_classes is not None:
                        bad_cls = [c for c in z_cls if c not in allowed_ev_classes]
                        if bad_cls:
                            errors.append(f"{prefix}.classes {bad_cls!r} must be a subset of events.classes")

                dwell = z.get("dwell_sec", 20)
                if not _is_number(dwell) or dwell < 0:
                    errors.append(f"{prefix}.dwell_sec invalid: {dwell!r} (expected >= 0)")
                if "enter_event" in z and not isinstance(z["enter_event"], bool):
                    errors.append(f"{prefix}.enter_event must be a boolean")
                if "exit_event" in z and not isinstance(z["exit_event"], bool):
                    errors.append(f"{prefix}.exit_event must be a boolean")


    # 9. Analytics lines & status interval
    l_rearm = an_cfg.get("line_rearm_sec", 2.0)
    if not _is_number(l_rearm) or l_rearm < 0:
        errors.append(f"analytics.line_rearm_sec invalid: {l_rearm!r} (expected >= 0)")
    l_gap = an_cfg.get("line_max_gap_sec", 0.5)
    if not _is_number(l_gap) or l_gap <= 0:
        errors.append(f"analytics.line_max_gap_sec invalid: {l_gap!r} (expected > 0)")
    l_hyst = an_cfg.get("line_hysteresis", 0.02)
    if not _is_number(l_hyst) or not (0.0 <= l_hyst <= 0.2):
        errors.append(f"analytics.line_hysteresis invalid: {l_hyst!r} (expected 0..0.2)")
    st_int = an_cfg.get("status_interval_sec", 1.0)
    if not _is_number(st_int) or not (0.2 <= st_int <= 10.0):
        errors.append(f"analytics.status_interval_sec invalid: {st_int!r} (expected 0.2..10)")

    zone_ids_used = set()
    if isinstance(zones, list):
        for z in zones:
            if isinstance(z, dict) and isinstance(z.get("id"), str):
                zone_ids_used.add(z["id"])

    lines = an_cfg.get("lines")
    if lines is not None:
        if not isinstance(lines, list):
            errors.append("analytics.lines must be a list")
        else:
            seen_lids = set()
            for idx, ln in enumerate(lines):
                prefix = f"analytics.lines[{idx}]"
                if not isinstance(ln, dict):
                    errors.append(f"{prefix} must be a mapping")
                    continue
                lid = ln.get("id")
                if not isinstance(lid, str) or not ZONE_ID_RE.match(lid):
                    errors.append(f"{prefix}.id invalid: {lid!r} (expected ^[A-Za-z0-9_-]{{1,32}}$)")
                elif lid in seen_lids or lid in zone_ids_used:
                    errors.append(f"{prefix}.id duplicate (conflicts with existing line or zone): {lid!r}")
                else:
                    seen_lids.add(lid)

                pts = ln.get("points")
                valid_pts = True
                if not isinstance(pts, list) or len(pts) != 2:
                    errors.append(f"{prefix}.points must be a list of 2 [x, y] points")
                    valid_pts = False
                else:
                    for pi, pt in enumerate(pts):
                        if (
                            not isinstance(pt, (list, tuple))
                            or len(pt) != 2
                            or not _is_number(pt[0])
                            or not _is_number(pt[1])
                            or not (0.0 <= pt[0] <= 1.0)
                            or not (0.0 <= pt[1] <= 1.0)
                        ):
                            errors.append(f"{prefix}.points[{pi}] invalid: {pt!r} (expected [0..1, 0..1])")
                            valid_pts = False
                    if valid_pts and abs(pts[0][0] - pts[1][0]) < 1e-9 and abs(pts[0][1] - pts[1][1]) < 1e-9:
                        errors.append(f"{prefix}.points must be two distinct points")
                        valid_pts = False

                inp = ln.get("in_point")
                valid_in = (
                    isinstance(inp, (list, tuple))
                    and len(inp) == 2
                    and _is_number(inp[0])
                    and _is_number(inp[1])
                    and 0.0 <= inp[0] <= 1.0
                    and 0.0 <= inp[1] <= 1.0
                )
                if not valid_in:
                    errors.append(f"{prefix}.in_point invalid: {inp!r} (expected [0..1, 0..1])")
                elif valid_pts:
                    s_val = side((float(inp[0]), float(inp[1])), (float(pts[0][0]), float(pts[0][1])), (float(pts[1][0]), float(pts[1][1])))
                    if abs(s_val) < 1e-6:
                        errors.append(f"{prefix}.in_point must not lie on the line segment")

                l_cls = ln.get("classes")
                if l_cls is not None:
                    if not isinstance(l_cls, list):
                        errors.append(f"{prefix}.classes must be a list")
                    elif allowed_ev_classes is not None:
                        bad_cls = [c for c in l_cls if c not in allowed_ev_classes]
                        if bad_cls:
                            errors.append(f"{prefix}.classes {bad_cls!r} must be a subset of events.classes")


    # 10. Analytics preview
    pv_cfg = an_cfg.get("preview")
    if pv_cfg is not None:
        if not isinstance(pv_cfg, dict):
            errors.append("analytics.preview must be a mapping")
        else:
            if "enabled" in pv_cfg and not isinstance(pv_cfg["enabled"], bool):
                errors.append("analytics.preview.enabled must be a boolean")
            pv_int = pv_cfg.get("interval_sec", 2.0)
            if not _is_number(pv_int) or not (0.2 <= pv_int <= 60.0):
                errors.append(f"analytics.preview.interval_sec invalid: {pv_int!r} (expected 0.2..60)")
            pv_live = pv_cfg.get("live_fps", 10)
            if not _is_number(pv_live) or not (0 <= pv_live <= 30):
                errors.append(f"analytics.preview.live_fps invalid: {pv_live!r} (expected 0..30, 0 = off)")
            pv_w = pv_cfg.get("width", 640)
            if not (isinstance(pv_w, int) and not isinstance(pv_w, bool) and 160 <= pv_w <= 1920):
                errors.append(f"analytics.preview.width invalid: {pv_w!r} (expected integer 160..1920)")
            pv_q = pv_cfg.get("jpeg_quality", 70)
            if not (isinstance(pv_q, int) and not isinstance(pv_q, bool) and 10 <= pv_q <= 100):
                errors.append(f"analytics.preview.jpeg_quality invalid: {pv_q!r} (expected integer 10..100)")

    return errors
