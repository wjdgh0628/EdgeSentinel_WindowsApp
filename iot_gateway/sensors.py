import json
import logging
import math
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from database.models import Event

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
    if op == "==":
        return val == threshold
    return False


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
    """Validates, stores, tracks staleness, and generates threshold Event alerts for MQTT sensors."""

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
        self.rules: List[Dict[str, Any]] = list(cfg.get("rules", []))

        self.rejected: Dict[str, int] = {}
        self.ts_replaced: int = 0
        self.ts_second_precision: int = 0
        self.saved: int = 0
        self.duplicate: int = 0
        self.db_failed: int = 0
        self.alerts_created: int = 0

        self._sensors: Dict[str, Dict[str, Any]] = {}
        self._rule_last_fired: Dict[Tuple[str, int], float] = {}
        self._reject_log_ts: Dict[str, float] = {}
        self._restore_sensors()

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
                        recv_utc = (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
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

    def _log_reject(self, topic: str, reason: str, now_mono: float) -> None:
        key = _extract_topic_sensor_id(topic, self.cfg.get("topic", "edgesentinel/sensor/+/data")) or topic
        last = self._reject_log_ts.get(key)
        if last is None or (now_mono - last) >= 60.0:
            self._reject_log_ts[key] = now_mono
            logger.warning("Rejected sensor payload on %s (reason=%s, total=%d)", topic, reason, self.rejected[reason])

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
        for idx, rule in enumerate(self.rules):
            if rule.get("type") != reading["type"]:
                continue
            if _compare(reading["value"], str(rule.get("op", ">")), float(rule.get("value", 0.0))):
                cooldown = float(rule.get("cooldown_sec", 60.0))
                rkey = (sid, idx)
                last_fired = self._rule_last_fired.get(rkey)
                if last_fired is None or (now_mono - last_fired) >= cooldown:
                    event = Event(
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
                    )
                    if self.repo.save(event):
                        self._rule_last_fired[rkey] = now_mono
                        self.alerts_created += 1
                        alerts.append(event)
                        logger.info(
                            "Sensor alert created %s (%s %s=%s%s)",
                            event.event_id,
                            sid,
                            reading["type"],
                            reading["value"],
                            reading["unit"],
                        )

        return {"accepted": True, "reading": reading, "alerts": alerts}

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
                "ts_replaced": self.ts_replaced,
                "ts_second_precision": self.ts_second_precision,
                "inbox_backlog": int(inbox_backlog),
            },
        }
