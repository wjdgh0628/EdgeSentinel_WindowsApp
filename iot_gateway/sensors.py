import json
import logging
import math
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from database.models import Event
from database.sensor_rules import VALID_RULE_OPS, make_rule_key

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
SENSOR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _extract_topic_sensor_id(topic: str, topic_pattern: str = "edgesentinel/sensor/+/data") -> Optional[str]:
    t_parts = topic.split("/")
    p_parts = topic_pattern.split("/")
    if len(t_parts) != len(p_parts):
        return None
    for tp, pp in zip(t_parts, p_parts):
        if pp == "+":
            return tp
        if tp != pp:
            return None
    return None


def _compare(val: float, op: str, threshold: float) -> bool:
    if op == ">":
        return val > threshold
    if op == ">=":
        return val >= threshold
    if op == "<":
        return val < threshold
    if op == "<=":
        return val <= threshold
    return False


def _is_cleared(val: float, op: str, threshold: float, hysteresis: float) -> bool:
    h = max(0.0, float(hysteresis))
    if op in (">", ">="):
        return val <= (threshold - h)
    if op in ("<", "<="):
        return val >= (threshold + h)
    return False


def _parse_kst_iso(raw: Optional[str]) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except ValueError:
        return None


def validate_reading(
    topic: str,
    payload: str,
    cfg: Dict[str, Any],
    now_dt: Optional[datetime] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate sensor MQTT message. Returns (reading_dict, None) or (None, reason)."""
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None, "invalid_json"

    if not isinstance(data, dict):
        return None, "invalid_payload"

    schema_ver = data.get("schema_version")
    if isinstance(schema_ver, bool) or schema_ver != 1:
        return None, "invalid_schema_version"

    sensor_id = data.get("sensor_id")
    if not isinstance(sensor_id, str) or not SENSOR_ID_RE.match(sensor_id):
        return None, "invalid_sensor_id"

    topic_pattern = cfg.get("topic", "edgesentinel/sensor/+/data")
    topic_sid = _extract_topic_sensor_id(topic, topic_pattern)
    if topic_sid is None or topic_sid != sensor_id:
        return None, "sensor_id_mismatch"

    allowed_types = cfg.get("allowed_types", {})
    sensor_type = data.get("type")
    if not isinstance(sensor_type, str) or sensor_type not in allowed_types:
        return None, "disallowed_type"

    spec = allowed_types[sensor_type]
    val = data.get("value")
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None, "invalid_value"
    val_f = float(val)
    if val_f < float(spec["min"]) or val_f > float(spec["max"]):
        return None, "out_of_range"

    unit = data.get("unit")
    if unit != spec.get("unit"):
        return None, "unit_mismatch"

    ref = now_dt if now_dt is not None else datetime.now(KST)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=KST)
    ref_kst = ref.astimezone(KST)

    max_skew = float(cfg.get("max_clock_skew_sec", 300))
    ts_raw = data.get("ts")
    ts_replaced = False
    ts_second_precision = False
    measured_dt = ref_kst
    if isinstance(ts_raw, str) and ts_raw.strip():
        ts_clean = ts_raw.strip()
        try:
            parsed = datetime.fromisoformat(ts_clean)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=KST)
            parsed_kst = parsed.astimezone(KST)
            if abs((parsed_kst - ref_kst).total_seconds()) > max_skew:
                ts_replaced = True
                measured_dt = ref_kst
            else:
                measured_dt = parsed_kst
                ts_second_precision = "." not in ts_clean
        except ValueError:
            ts_replaced = True
            measured_dt = ref_kst
    else:
        ts_replaced = True
        measured_dt = ref_kst

    return {
        "sensor_id": sensor_id,
        "type": sensor_type,
        "value": val_f,
        "unit": str(unit),
        "measured_at": measured_dt.isoformat(timespec="milliseconds"),
        "ts_replaced": ts_replaced,
        "ts_second_precision": ts_second_precision,
    }, None


class SensorIngestor:
    """Validates, stores, tracks staleness, and runs stateful threshold alerts for MQTT sensors."""

    def __init__(
        self,
        repository,
        cfg: Dict[str, Any],
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(KST),
    ) -> None:
        self.repo = repository
        self.cfg = cfg
        self._clock = clock
        self._wall_clock = wall_clock
        self.stale_sec = float(cfg.get("stale_sec", 60))
        self.rules: List[Dict[str, Any]] = self._load_rules(cfg.get("rules", []))

        self.rejected: Dict[str, int] = {}
        self.ts_replaced: int = 0
        self.ts_second_precision: int = 0
        self.saved: int = 0
        self.duplicate: int = 0
        self.db_failed: int = 0
        self.alerts_created: int = 0
        self.alerts_cleared: int = 0

        self._sensors: Dict[str, Dict[str, Any]] = {}
        # Persistent alert states keyed by (sensor_id, rule_key).
        # DB UPSERT runs only on state transitions and reminders to avoid extra writes on every reading;
        # last_value/last_measured_at are updated in memory on non-transition readings.
        self._alert_states: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._reject_log_ts: Dict[str, float] = {}
        self._restore_sensors()
        self._restore_alert_state()

    @staticmethod
    def _load_rules(raw_rules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        loaded: List[Dict[str, Any]] = []
        for r in raw_rules or []:
            if not isinstance(r, dict):
                continue
            op = str(r.get("op", "")).strip()
            if op not in VALID_RULE_OPS:
                logger.warning("Ignoring sensor rule with unsupported op=%r: %s", op, r)
                continue
            rtype = str(r.get("type", "")).strip()
            if not rtype:
                logger.warning("Ignoring sensor rule with empty type: %s", r)
                continue
            try:
                thr = float(r["value"])
                hyst = max(0.0, float(r.get("hysteresis", 0.0)))
                cooldown = max(0.0, float(r.get("cooldown_sec", 60.0)))
                repeat_sec = max(0.0, float(r.get("repeat_sec", 0.0)))
            except (KeyError, TypeError, ValueError):
                logger.warning("Ignoring malformed sensor rule: %s", r)
                continue
            loaded.append({
                "type": rtype,
                "op": op,
                "value": thr,
                "hysteresis": hyst,
                "cooldown_sec": cooldown,
                "repeat_sec": repeat_sec,
                "rule_key": make_rule_key(rtype, op, thr),
            })
        return loaded

    def _restore_sensors(self) -> None:
        if not hasattr(self.repo, "latest_readings"):
            return
        rows = self.repo.latest_readings()
        if not rows:
            return
        now_mono = self._clock()
        now_dt = self._wall_clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        now_utc = now_dt.astimezone(timezone.utc)
        for r in rows:
            sid = r.get("sensor_id")
            if not sid:
                continue
            recv_raw = r.get("received_at")
            recv_utc = None
            if isinstance(recv_raw, str) and recv_raw.strip():
                s = recv_raw.strip()
                try:
                    recv_utc = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                except ValueError:
                    try:
                        parsed = datetime.fromisoformat(s)
                        recv_utc = (
                            parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                        ).astimezone(timezone.utc)
                    except ValueError:
                        recv_utc = None
            if recv_utc is not None:
                age = max(0.0, (now_utc - recv_utc).total_seconds())
                last_seen_str = recv_utc.astimezone(KST).isoformat(timespec="seconds")
            else:
                age = self.stale_sec + 1.0
                last_seen_str = str(recv_raw or "")
            self._sensors[sid] = {
                "type": r.get("type"),
                "value": float(r.get("value", 0.0)),
                "unit": r.get("unit"),
                "measured_at": r.get("measured_at"),
                "last_seen": last_seen_str,
                "_last_seen_mono": now_mono - age,
            }

    def _restore_alert_state(self) -> None:
        if not hasattr(self.repo, "load_alert_states"):
            return
        for row in self.repo.load_alert_states():
            sid = row.get("sensor_id")
            rkey = row.get("rule_key")
            if not sid or not rkey:
                continue
            self._alert_states[(sid, rkey)] = {
                "sensor_id": sid,
                "rule_key": rkey,
                "state": row.get("state", "normal"),
                "since": row.get("since", ""),
                "alert_event_id": row.get("alert_event_id"),
                "suppressed": int(bool(row.get("suppressed", 0))),
                "last_value": row.get("last_value"),
                "last_measured_at": row.get("last_measured_at"),
                "last_reminder_at": row.get("last_reminder_at"),
            }

    def _log_reject(self, topic: str, reason: str, now_mono: float) -> None:
        key = _extract_topic_sensor_id(topic, self.cfg.get("topic", "edgesentinel/sensor/+/data")) or topic
        last = self._reject_log_ts.get(key)
        if last is None or (now_mono - last) >= 60.0:
            self._reject_log_ts[key] = now_mono
            logger.warning("Rejected sensor payload on %s (reason=%s, total=%d)", topic, reason, self.rejected[reason])

    def _evaluate_rule(
        self,
        sid: str,
        reading: Dict[str, Any],
        rule: Dict[str, Any],
        captured_at: str,
    ) -> Optional[Event]:
        rkey = rule["rule_key"]
        state_key = (sid, rkey)
        cur = self._alert_states.get(state_key)
        measured_at = reading["measured_at"]
        measured_dt = _parse_kst_iso(measured_at)
        val = reading["value"]
        unit = reading["unit"]
        op = rule["op"]
        thr = rule["value"]
        hyst = rule["hysteresis"]
        cooldown = rule["cooldown_sec"]
        repeat_sec = rule["repeat_sec"]

        # Ignore out-of-order / late readings for state evaluation (already stored in sensor_readings)
        if cur is not None and cur.get("last_measured_at"):
            last_dt = _parse_kst_iso(cur["last_measured_at"])
            if measured_dt is not None and last_dt is not None and measured_dt < last_dt:
                return None

        cur_state = cur["state"] if cur is not None else "normal"
        rule_detail = {"op": op, "value": thr, "hysteresis": hyst}

        if cur_state != "alert":
            # normal (or no prior state)
            if not _compare(val, op, thr):
                if cur is not None:
                    cur["last_value"] = val
                    cur["last_measured_at"] = measured_at
                return None

            # Condition breached: check cooldown since last clear (if previously cleared)
            in_cooldown = False
            if cur is not None and cur.get("since") and cooldown > 0.0:
                since_dt = _parse_kst_iso(cur["since"])
                if measured_dt is not None and since_dt is not None:
                    if (measured_dt - since_dt).total_seconds() < cooldown:
                        in_cooldown = True

            if in_cooldown:
                next_state = {
                    "sensor_id": sid,
                    "rule_key": rkey,
                    "state": "alert",
                    "since": measured_at,
                    "alert_event_id": None,
                    "suppressed": 1,
                    "last_value": val,
                    "last_measured_at": measured_at,
                    "last_reminder_at": None,
                }
                if self.repo.save_sensor_transition(None, next_state):
                    self._alert_states[state_key] = next_state
                return None

            ev = Event(
                event_id=str(uuid.uuid4()),
                event_type="sensor_alert",
                class_name=reading["type"],
                confidence=1.0,
                bbox=[],
                camera_id=sid,
                captured_at=captured_at,
                inference_ms=None,
                snapshot_path=None,
                status="new",
                source="sensor",
                details={
                    "state": "alert",
                    "value": val,
                    "unit": unit,
                    "rule": rule_detail,
                    "measured_at": measured_at,
                    "reminder": False,
                },
            )
            next_state = {
                "sensor_id": sid,
                "rule_key": rkey,
                "state": "alert",
                "since": measured_at,
                "alert_event_id": ev.event_id,
                "suppressed": 0,
                "last_value": val,
                "last_measured_at": measured_at,
                "last_reminder_at": None,
            }
            if self.repo.save_sensor_transition(ev, next_state):
                self._alert_states[state_key] = next_state
                self.alerts_created += 1
                logger.info(
                    "Sensor alert opened %s (%s %s=%s%s %s %s)",
                    ev.event_id,
                    sid,
                    reading["type"],
                    val,
                    unit,
                    op,
                    thr,
                )
                return ev
            return None

        # Currently in "alert" state
        if _is_cleared(val, op, thr, hyst):
            suppressed = int(bool(cur.get("suppressed", 0))) if cur is not None else 0
            next_state = {
                "sensor_id": sid,
                "rule_key": rkey,
                "state": "normal",
                "since": measured_at,
                "alert_event_id": None,
                "suppressed": 0,
                "last_value": val,
                "last_measured_at": measured_at,
                "last_reminder_at": None,
            }
            if suppressed:
                if self.repo.save_sensor_transition(None, next_state):
                    self._alert_states[state_key] = next_state
                return None

            alert_since = cur.get("since") if cur is not None else measured_at
            alert_since_dt = _parse_kst_iso(alert_since)
            duration_sec = 0.0
            if measured_dt is not None and alert_since_dt is not None:
                duration_sec = round(max(0.0, (measured_dt - alert_since_dt).total_seconds()), 3)

            ev = Event(
                event_id=str(uuid.uuid4()),
                event_type="sensor_alert_cleared",
                class_name=reading["type"],
                confidence=1.0,
                bbox=[],
                camera_id=sid,
                captured_at=captured_at,
                inference_ms=None,
                snapshot_path=None,
                status="new",
                source="sensor",
                details={
                    "state": "normal",
                    "value": val,
                    "unit": unit,
                    "rule": rule_detail,
                    "measured_at": measured_at,
                    "reminder": False,
                    "alert_event_id": cur.get("alert_event_id") if cur is not None else None,
                    "alert_since": alert_since,
                    "duration_sec": duration_sec,
                },
            )
            if self.repo.save_sensor_transition(ev, next_state):
                self._alert_states[state_key] = next_state
                self.alerts_cleared += 1
                logger.info(
                    "Sensor alert cleared %s (%s %s=%s%s, duration=%.1fs)",
                    ev.event_id,
                    sid,
                    reading["type"],
                    val,
                    unit,
                    duration_sec,
                )
                return ev
            return None

        # Still breached while suppressed -> emit alert once cooldown_sec has elapsed since suppressed start
        if _compare(val, op, thr) and cur is not None and cur.get("suppressed"):
            since_dt = _parse_kst_iso(cur.get("since"))
            if measured_dt is not None and since_dt is not None and (measured_dt - since_dt).total_seconds() >= cooldown:
                ev = Event(
                    event_id=str(uuid.uuid4()),
                    event_type="sensor_alert",
                    class_name=reading["type"],
                    confidence=1.0,
                    bbox=[],
                    camera_id=sid,
                    captured_at=captured_at,
                    inference_ms=None,
                    snapshot_path=None,
                    status="new",
                    source="sensor",
                    details={
                        "state": "alert",
                        "value": val,
                        "unit": unit,
                        "rule": rule_detail,
                        "measured_at": measured_at,
                        "reminder": False,
                        "after_suppression": True,
                    },
                )
                next_state = {
                    "sensor_id": sid,
                    "rule_key": rkey,
                    "state": "alert",
                    "since": cur["since"],
                    "alert_event_id": ev.event_id,
                    "suppressed": 0,
                    "last_value": val,
                    "last_measured_at": measured_at,
                    "last_reminder_at": measured_at,
                }
                if self.repo.save_sensor_transition(ev, next_state):
                    self._alert_states[state_key] = next_state
                    self.alerts_created += 1
                    logger.info(
                        "Sensor alert opened after suppression %s (%s %s=%s%s)",
                        ev.event_id,
                        sid,
                        reading["type"],
                        val,
                        unit,
                    )
                    return ev
                return None

        # Still breached -> optional reminder if repeat_sec > 0 and not suppressed
        if _compare(val, op, thr) and repeat_sec > 0.0 and cur is not None and not cur.get("suppressed"):
            ref_ts = cur.get("last_reminder_at") or cur.get("since")
            ref_dt = _parse_kst_iso(ref_ts)
            if measured_dt is not None and ref_dt is not None and (measured_dt - ref_dt).total_seconds() >= repeat_sec:
                ev = Event(
                    event_id=str(uuid.uuid4()),
                    event_type="sensor_alert",
                    class_name=reading["type"],
                    confidence=1.0,
                    bbox=[],
                    camera_id=sid,
                    captured_at=captured_at,
                    inference_ms=None,
                    snapshot_path=None,
                    status="new",
                    source="sensor",
                    details={
                        "state": "alert",
                        "value": val,
                        "unit": unit,
                        "rule": rule_detail,
                        "measured_at": measured_at,
                        "reminder": True,
                    },
                )
                next_state = dict(cur)
                next_state["last_value"] = val
                next_state["last_measured_at"] = measured_at
                next_state["last_reminder_at"] = measured_at
                if self.repo.save_sensor_transition(ev, next_state):
                    self._alert_states[state_key] = next_state
                    self.alerts_created += 1
                    logger.info("Sensor alert reminder %s (%s %s=%s%s)", ev.event_id, sid, reading["type"], val, unit)
                    return ev
                return None

        # Hysteresis band or continuing alert without reminder: update memory-only last_*
        if cur is not None:
            cur["last_value"] = val
            cur["last_measured_at"] = measured_at
        return None

    def handle_message(
        self,
        topic: str,
        payload: str,
        received_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_mono = self._clock()
        if received_at:
            try:
                now_dt = datetime.fromisoformat(received_at)
            except ValueError:
                now_dt = self._wall_clock()
        else:
            now_dt = self._wall_clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        now_kst = now_dt.astimezone(KST)

        reading, reason = validate_reading(topic, payload, self.cfg, now_dt=now_kst)
        if reading is None:
            self.rejected[reason] = self.rejected.get(reason, 0) + 1
            self._log_reject(topic, reason, now_mono)
            return {"accepted": False, "reason": reason, "alerts": []}

        save_result = self.repo.save_reading(
            reading["sensor_id"],
            reading["type"],
            reading["value"],
            reading["unit"],
            reading["measured_at"],
        )
        if save_result == "error":
            self.db_failed += 1
            return {"accepted": False, "reason": "database_error", "alerts": []}
        if save_result == "duplicate":
            self.duplicate += 1
            return {"accepted": False, "reason": "duplicate", "alerts": []}

        if reading["ts_replaced"]:
            self.ts_replaced += 1
        if reading.get("ts_second_precision"):
            self.ts_second_precision += 1
        self.saved += 1

        sid = reading["sensor_id"]
        self._sensors[sid] = {
            "type": reading["type"],
            "value": reading["value"],
            "unit": reading["unit"],
            "measured_at": reading["measured_at"],
            "last_seen": now_kst.isoformat(timespec="seconds"),
            "_last_seen_mono": now_mono,
        }

        alerts: List[Event] = []
        captured_at = now_kst.isoformat(timespec="milliseconds")
        for rule in self.rules:
            if rule["type"] != reading["type"]:
                continue
            ev = self._evaluate_rule(sid, reading, rule, captured_at)
            if ev is not None:
                alerts.append(ev)

        return {"accepted": True, "reading": reading, "alerts": alerts}

    def active_alerts(self) -> List[Dict[str, Any]]:
        active_rule_keys = {r["rule_key"]: r["type"] for r in self.rules}
        out: List[Dict[str, Any]] = []
        for (sid, rkey), st in sorted(self._alert_states.items()):
            if st.get("state") != "alert":
                continue
            if rkey not in active_rule_keys:
                continue
            out.append({
                "sensor_id": sid,
                "type": active_rule_keys[rkey],
                "rule_key": rkey,
                "since": st.get("since"),
                "value": st.get("last_value"),
                "suppressed": bool(st.get("suppressed", 0)),
            })
        return out

    def snapshot_status(
        self,
        received: int = 0,
        queue_dropped: int = 0,
        inbox_backlog: Optional[int] = None,
    ) -> Dict[str, Any]:
        now_mono = self._clock()
        now_dt = self._wall_clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=KST)
        sensors_out: Dict[str, Dict[str, Any]] = {}
        for sid, info in self._sensors.items():
            stale = (now_mono - info["_last_seen_mono"]) > self.stale_sec
            sensors_out[sid] = {
                "type": info["type"],
                "value": info["value"],
                "unit": info["unit"],
                "measured_at": info["measured_at"],
                "last_seen": info["last_seen"],
                "stale": stale,
            }
        if inbox_backlog is None:
            inbox_backlog = self.repo.inbox_count() if hasattr(self.repo, "inbox_count") else 0
        rejected_copy = dict(self.rejected)
        rejected_total = sum(rejected_copy.values())
        return {
            "timestamp": now_dt.astimezone(KST).isoformat(timespec="seconds"),
            "sensors": sensors_out,
            "active_alerts": self.active_alerts(),
            "rejected": rejected_copy,
            "ts_replaced": self.ts_replaced,
            "stats": {
                "received": int(received),
                "saved": self.saved,
                "rejected": rejected_copy,
                "rejected_total": int(rejected_total),
                "duplicate": self.duplicate,
                "db_failed": self.db_failed,
                "queue_dropped": int(queue_dropped),
                "alerts_created": self.alerts_created,
                "alerts_cleared": self.alerts_cleared,
                "ts_replaced": self.ts_replaced,
                "ts_second_precision": self.ts_second_precision,
                "inbox_backlog": int(inbox_backlog),
            },
        }
