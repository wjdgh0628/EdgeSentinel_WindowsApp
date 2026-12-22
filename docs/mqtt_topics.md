# EdgeSentinel MQTT 토픽 규칙

로컬 Mosquitto 브로커(`127.0.0.1:1883`)를 기본으로 사용합니다.  
*(QoS 1 및 재시작 시 `_acked_unmarked` 유실로 중복 수신이 발생할 수 있으므로, 구독자는 반드시 `event_id`로 중복을 제거해야 합니다.)*

| 토픽 | 주기 | QoS / retain | 발행 주체 |
| --- | --- | --- | --- |
| `edgesentinel/ai/detection` | 0.5초 간격 | 1 / 아니오 | `ai_engine` |
| `edgesentinel/ai/event` | 이벤트 발생 시 | 1 / 아니오 (PUBACK 후 DB 갱신) | `event_manager` |
| `edgesentinel/system/metrics` | 5초 | 0 / 아니오 | `system_monitor` |
| `edgesentinel/system/health` | 5초 | 1 / **예 (retain, LWT 설정)** | `system_monitor` |
| `edgesentinel/system/recovery` | 복구 감지/실행 시 | 1 / 아니오 | `recovery_manager` |
| `edgesentinel/gateway/status` | 5초 | 1 / **예 (retain, LWT 설정)** | `system_monitor` (`iot_gateway`) |
| `edgesentinel/system/status` | 5초 | 1 / **예 (retain)** | `system_monitor` |
| `edgesentinel/sensor/{sensor_id}/data` | 센서마다 다름 | 1 / 아니오 | 외부 센서 (`iot_gateway`가 구독) |
| `edgesentinel/{device_id}/ai/event` | 이벤트 발생 시(업링크 사용 시) | 1 / 아니오 | `iot_gateway` → 상위 브로커 |

## 1. 실시간 탐지 JSON (`edgesentinel/ai/detection`)

```json
{
  "device_id": "orangepi-01",
  "event_type": "person_detected",
  "timestamp": "2026-12-17T09:32:53+09:00",
  "inference_ms": 60.3,
  "detections": [
    {
      "class_name": "person",
      "confidence": 0.8534,
      "bbox": [735, 52, 981, 372]
    }
  ]
}
```

- `event_type` 매핑(우선순위 `person > vehicle > object`): `person` → `person_detected`, `bicycle`/`car`/`motorcycle`/`bus`/`truck` → `vehicle_detected`, 나머지 → `object_detected`, 미탐지 → `no_detection`.

## 2. 이벤트 JSON (`edgesentinel/ai/event`)

```json
{
  "schema_version": 1,
  "device_id": "orangepi-01",
  "event_id": "628af9d6-ec98-436c-b706-e372ed10d1bc",
  "event_type": "person_detected",
  "class_name": "person",
  "confidence": 0.8189,
  "bbox": [735, 52, 981, 372],
  "camera_id": "cam-01",
  "captured_at": "2026-12-17T10:05:07.878+09:00",
  "inference_ms": 59.8,
  "snapshot_path": "data/events/2026/12/17/628af9d6-ec98-436c-b706-e372ed10d1bc.jpg",
  "status": "new",
  "source": "camera"
}
```

## 3. 시스템 지표 JSON (`edgesentinel/system/metrics`)

```json
{
  "timestamp": "2026-12-17T11:57:22+09:00",
  "cpu_percent": 15.5,
  "memory_percent": 15.8,
  "disk_percent": 30.2,
  "disk_free_mb": 39942,
  "temperature_c": 42.538
}
```

*(참고: `temperature_c`는 `/sys/class/thermal/thermal_zone*/temp` 중 SoC 최댓값이며 DX-M1 NPU 온도가 아닙니다.)*

## 4. 서비스 상태 JSON (`edgesentinel/system/health`, retain=true)

정상 동작 시:

```json
{
  "timestamp": "2026-12-17T14:46:15+09:00",
  "monitor": "online",
  "status": "ok",
  "ai_engine": "ok",
  "instance_id": "e809e7207ffc",
  "components": {
    "npu": {"status": "ok", "device_present": true, "cli_ok": true, "detail": "DX-M1 ready"},
    "camera": {"status": "ok", "device": "/dev/video0", "present": true, "name": "ABKO APC925 QHD WEBCAM: ABKO AP", "frames_fresh": true},
    "disk": {"status": "ok", "percent": 30.4},
    "mqtt": {"status": "ok", "connected": true}
  }
}
```

`system_monitor` 비정상 종료 시 브로커 LWT:

```json
{
  "monitor": "offline",
  "ai_engine": "unknown"
}
```

- **`status` vs `ai_engine` 차이:**
  - `ai_engine`: heartbeat 기반 `evaluate()` 결과 그대로(`starting`/`ok`/`degraded`/`stalled`/`unknown`)를 나타냅니다.
  - `status`: `ai_engine`과 `components`(`npu`, `camera`, `disk`, `mqtt`)를 종합한 전체 장치 상태입니다. `components.sensors`(`none` / `ok` / `stale` / `gateway_stale`)는 정보용이며 `stale`·`gateway_stale`이어도 전체 `status`를 `degraded`로 올리지 않습니다. `npu.status`가 `"unknown"`(CLI 미설치)인 경우에는 `degraded`로 올리지 않으며, 장치 노드 부재 또는 CLI 실패 시에만 `degraded`가 됩니다.
- `recovery_manager`는 `ai_engine` 루프 정지(`stalled`)이거나 추론이 30초 넘게 계속 실패할 때만 재시작합니다. 추론이 계속 실패해도 `ai_engine` 값은 `degraded`입니다. 그 밖의 `npu`/`camera`/`disk`/`mqtt` 장애로 인한 `degraded` 상태에서는 재시작하지 않습니다.
- 브로커 장애 시 상태는 `/dev/shm` 파일(`/dev/shm/edgesentinel/health.json`, `/dev/shm/edgesentinel/gateway_status.json`)과 journal로 확인합니다.

## 5. 복구 이벤트 JSON (`edgesentinel/system/recovery`)

```json
{
  "service": "edgesentinel-ai.service",
  "pid": 11653,
  "instance_id": "d7885865cac7",
  "reason": "loop_stalled",
  "action": "kill_for_restart",
  "time": 1797476351.6421902
}
```

- `reason`: `loop_stalled`(루프 정지) / `inference_failing`(추론 연속 실패)
- `action`: `dry_run_would_kill` / `kill_for_restart` / `kill_failed` / `limit_reached`

## 6. 게이트웨이 상태 JSON (`edgesentinel/gateway/status`, retain=true)

`gateway/status`는 `system_monitor` 프로세스가 발행한다. LWT `offline`은 모니터 프로세스 종료를 뜻한다.

정상 동작 시 (5초 주기 발행):

```json
{
  "timestamp": "2026-12-17T15:12:20+09:00",
  "status": "online",
  "broker_connected": true,
  "unpublished_count": 0,
  "spool_count": 0,
  "last_published_at": "2026-12-17T15:12:09+09:00",
  "uplink_enabled": true,
  "uplink_connected": true,
  "uplink_backlog": 0,
  "expired": 0,
  "last_uplinked_at": "2026-12-17T15:12:20+09:00"
}
```

비정상 종료 시 브로커 LWT:

```json
{
  "status": "offline",
  "broker_connected": false
}
```

- `last_published_at`: SQLite `CURRENT_TIMESTAMP`(UTC)를 KST ISO 8601(`+09:00`)로 변환해 발행합니다.

## 7. 상위 업링크 토픽 (`edgesentinel/{device_id}/ai/event`, QoS 1)

- 로컬 SQLite(`uplink_forwarded_at IS NULL`)에서 읽은 이벤트를 `iot_gateway/main.py` (`UplinkBridge`)가 상위 MQTT 브로커로 전송합니다.
- 토픽 매핑: `edgesentinel/{device_id}/ai/event` (예: `edgesentinel/orangepi-01/ai/event`)
- 페이로드: 2절 `edgesentinel/ai/event` JSON과 동일 (`event_id`, `source` 포함)
- **중복 처리 전제:** QoS 1 및 `ack_timeout_sec` 재전송으로 동일 이벤트가 재전송될 수 있으므로 **상위 시스템에서 `event_id` 기준 멱등 처리(중복 제거)를 전제**합니다.

## 8. 외부 센서 수집 토픽 (`edgesentinel/sensor/+/data`, QoS 1)

외부 센서(또는 `scripts/sim_sensor.py`)는 로컬 MQTT 브로커의 `edgesentinel/sensor/{sensor_id}/data`로 JSON을 발행하고, `edgesentinel-gateway` 프로세스의 `SensorIngestor`가 이를 구독·검증·저장합니다. (`uplink.enabled: false`여도 수집은 항상 동작합니다.)

### 입력 페이로드 예시

```json
{
  "schema_version": 1,
  "sensor_id": "env-01",
  "type": "temperature",
  "value": 24.3,
  "unit": "C",
  "ts": "2026-12-21T10:00:00+09:00"
}
```

### 검증 규칙 (`config.yaml`의 `sensors` 설정 기준)
- `schema_version == 1` (bool 불가)
- `sensor_id`: 영숫자·`-`·`_` 1~32자이며 토픽의 `+` 세그먼트와 일치
- `type`: `allowed_types`에 등록된 항목(`temperature`, `humidity`)
- `value`: 유한 숫자(bool·NaN·inf 제외), `min <= value <= max` 범위
- `unit`: `allowed_types[type].unit`과 정확히 일치
- `ts`: 누락·파싱 실패·게이트웨이 수신 시각과 `max_clock_skew_sec`(300초) 초과 차이 시 거부하지 않고 수신 시각(KST ISO 밀리초)으로 대체(`ts_replaced` 카운트 증가)
- 거부 시 DB에 저장하지 않고 이유별 `rejected` 카운트를 증가시키며, 경고 로그는 센서별 1분에 1회만 기록

### 임계값 초과 이벤트 (`sensor_alert`, 상위 업링크 대상)

규칙(예: `temperature > 40`, `humidity > 85`, `cooldown_sec: 60`)을 초과하면 SQLite `events`에 `source="sensor"`로 저장되어 상위 `edgesentinel/{device_id}/ai/event`로 전달됩니다(로컬 `edgesentinel/ai/event` 및 `unpublished_count` 대상에서는 제외).

```json
{
  "schema_version": 1,
  "device_id": "orangepi-01",
  "event_id": "e707b17e-f431-4a11-a861-b2f4c148c83c",
  "event_type": "sensor_alert",
  "class_name": "temperature",
  "confidence": 1.0,
  "bbox": [],
  "camera_id": "env-03",
  "captured_at": "2026-12-17T15:32:17.932+09:00",
  "inference_ms": null,
  "snapshot_path": null,
  "status": "new",
  "source": "sensor"
}
```

### `edgesentinel/system/health`의 `components.sensors` 예시

- 수집된 센서 없음: `{"status": "none"}`
- 정상 수신 중: `{"status": "ok", "count": 2}`
- `stale_sec`(60초) 초과 미수신: `{"status": "stale", "stale": ["env-01", "env-02"]}` *(전체 `status`는 `"ok"` 유지)*

### 중복 정책 및 `ts` 필수 권장
- **중복 기준:** `(sensor_id, type, measured_at)` 복합 유니크 인덱스(`ux_sensor_reading`) + `INSERT OR IGNORE`로 동일 측정값의 중복 저장 및 중복 알림을 방지합니다.
- **`ts` 고유성 및 밀리초 정밀도 권장:** `ts`는 리딩마다 고유해야 하며(밀리초 정밀도 권장, 예: `2026-12-21T10:00:00.123+09:00`), 같은 센서·`type`·`ts`는 재전송 중복으로 보고 저장하지 않습니다. 초 단위 `ts`가 유입되면 거부하지 않고 `stats.ts_second_precision` 카운터를 증가시켜 운영 중 탐지할 수 있습니다. `ts`가 누락되거나 `max_clock_skew_sec`(300초)를 초과해 게이트웨이 수신 시각으로 대체된 메시지는 재전송 시 수신 시각이 달라져 중복을 거르지 못하므로 **모든 외부 센서는 정확한 밀리초 `ts`를 포함해 발행해야 합니다.**

### `/dev/shm/edgesentinel/sensors.json`의 `stats` 필드
```json
{
  "received": 10,
  "saved": 10,
  "rejected": {},
  "rejected_total": 0,
  "duplicate": 0,
  "db_failed": 0,
  "queue_dropped": 0,
  "alerts_created": 0,
  "ts_replaced": 0,
  "ts_second_precision": 0,
  "inbox_backlog": 0
}
```

### `gateway_stale` 상태
- `system_monitor`가 `/dev/shm/edgesentinel/sensors.json`의 `timestamp`를 확인해 `stale_sec + 30초`(기본 90초) 이상 갱신되지 않았으면 `components.sensors`를 `{"status": "gateway_stale"}`로 발행합니다. (전체 `status`는 기존처럼 변경하지 않음)

## 9. 통합 시스템 상태 JSON (`edgesentinel/system/status`, QoS 1, retain=true)

`system_monitor`가 5초마다 `/dev/shm/edgesentinel/`의 상태 원본(`health`, `gateway_status`, `uplink`, `sensors`, `analytics`)과 30초 캐시된 systemd 서비스 상태를 하나의 JSON으로 합쳐 `/dev/shm/edgesentinel/system_status.json`에 원자적으로 기록하고, 로컬 브로커 연결 시 `edgesentinel/system/status`(QoS 1, retain)로 발행합니다. 기존 `edgesentinel/system/health`와 `edgesentinel/gateway/status`는 하위 호환을 위해 그대로 유지합니다.

### 페이로드 예시

```json
{
  "schema_version": 1,
  "device_id": "orangepi-01",
  "timestamp": "2026-12-21T11:21:10+09:00",
  "overall": "ok",
  "warnings": ["sensors_stale"],
  "components": {
    "ai_engine": {"status": "ok", "instance_id": "9679b8f17454"},
    "npu": {"status": "ok", "device_present": true, "cli_ok": true, "detail": "DX-M1 ready"},
    "camera": {"status": "ok", "device": "/dev/video0", "present": true, "frames_fresh": true},
    "mqtt": {"status": "ok", "broker_connected": true},
    "uplink": {"status": "disabled", "enabled": false, "connected": false, "backlog": 0, "last_uplinked_at": null, "inflight": 0},
    "sensors": {"status": "stale", "count": 1, "stale": ["env-01"], "items": {}, "stats": {}},
    "storage": {"status": "ok", "disk_percent": 30.8, "unpublished_count": 0, "spool_count": 0, "last_published_at": "2026-12-21T11:21:05+09:00"},
    "services": {"status": "ok", "units": {"edgesentinel-ai": "active", "edgesentinel-monitor": "active", "edgesentinel-recovery": "active", "edgesentinel-gateway": "active", "edgesentinel-backend": "active"}}
  },
  "sources": {
    "health": {"age_sec": 0.6, "stale": false, "missing": false},
    "gateway_status": {"age_sec": 0.6, "stale": false, "missing": false},
    "uplink": {"age_sec": 2.6, "stale": false, "missing": false},
    "sensors": {"age_sec": 0.6, "stale": false, "missing": false}
  }
}
```

### 상태 문자열 및 집계 규칙
- **허용 상태 집합:** `ok`, `degraded`, `stalled`, `starting`, `unknown`, `connected`, `disconnected`, `disabled`, `stale`, `none`, `error`(NPU 점검 실패, 대시보드 색: 빨강), `missing`(카메라 장치 없음, 대시보드 색: 주황)
  - 집합에 없는 예상 외 상태 값이 들어오면 `status`는 `unknown`으로 정규화하되 원래 값을 `raw_status` 필드에 보존합니다.
- **원본 누락·stale:** 원본 파일이 없거나 `stale`(기본 30초, `sensors`는 `sensors.stale_sec + 30`초)이면 해당 컴포넌트는 `{"status": "unknown", "reason": "source_missing|source_stale"}`로 표시됩니다.
- **`overall`:** `health.status`를 그대로 따릅니다. `health.json`이 없거나 stale이면 `"unknown"`입니다.
- **`warnings` 전용 항목 (`overall` 불변):** `uplink_disconnected`, `uplink_backlog_high`(업링크 활성 시 ≥100), `uplink_backlog_expired`(업링크 활성 시 만료 미전달 >0), `db_size_high`(`db_size_mb > storage.db_warn_mb`), `sensors_stale`, `sensor_inbox_backlog`, `sensor_db_failed`, `sensor_queue_dropped`, `spool_pending`, `source_stale:<name>`, `sensor_alert_active:<sensor_id>`(10절), `service_inactive:<unit>` (서비스 5종 모두 대상).
- **센서 상태:** `health.components.sensors` 대신 `sensors.json` 원본에서 직접 계산(`ok` / `stale` / `none` / `unknown`).
- **브로커 장애 시 확인:** 로컬 MQTT 브로커가 죽어 있어도 `/dev/shm/edgesentinel/system_status.json`과 `python3 scripts/show_status.py`로 최신 통합 상태를 확인할 수 있습니다.

## 10. 센서 알림과 해제 이벤트 (`sensor_alert`, `sensor_alert_cleared`)

센서 이벤트는 상세값을 `details`에 담습니다(`schema_version: 1`). 카메라 이벤트의 `details`는 12~14절을 참고하세요.

- **규칙 설정 키 (`config.yaml` `sensors.rules`):**
  - `op`: `>`, `>=`, `<`, `<=`만 지원 (`==`는 부동소수점 비교 무의미로 로드 시 경고 후 무시)
  - `hysteresis`: 해제 여유폭 (`>`/`>=`는 `value <= 임계 - hysteresis`, `<`/`<=`는 `value >= 임계 + hysteresis`에서 해제)
  - `cooldown_sec`: 해제 후 재진입 최소 간격(측정 시각 `measured_at` 기준). 쿨다운 내 재초과 시 `state="alert"`, `suppressed=1`로 기록하고 이벤트 미발행
  - `repeat_sec`: `alert` 유지 중 리마인더 발행 간격(기본 `0`=끔, 양수면 `details.reminder=true`로 재발행)

| 현재 상태 | 이번 측정 | 결과 |
| --- | --- | --- |
| `normal` | 조건 충족 (쿨다운 경과) | `sensor_alert` 1건 + `state="alert"` |
| `normal` | 조건 충족 (쿨다운 내) | 이벤트 없음 + `state="alert"`, `suppressed=1` |
| `alert` (`suppressed=0`) | 조건 계속 충족 | 이벤트 없음 (`repeat_sec > 0`이고 경과 시 `reminder: true` 1건) |
| `alert` (`suppressed=1`) | 조건이 `cooldown_sec` 이상 지속 | `sensor_alert` 1건(`details.after_suppression: true`, `reminder: false`) + `suppressed=0` (`since` 유지) |
| `alert` | 해제 조건 충족 | `suppressed=0`이면 `sensor_alert_cleared` 1건 + `state="normal"` (`suppressed=1`이면 이벤트 없이 `normal`) |
| `alert` | 히스테리시스 구간 | 변화 없음 |

- 규칙 변경 시 옛 규칙의 상태는 무시되며, 새 규칙은 `normal`부터 시작합니다.

- **`sensor_alert` 예시:**
```json
{
  "schema_version": 1,
  "device_id": "orangepi-01",
  "event_id": "de7d5bed-15e0-4f40-8d8d-db2827d7ef84",
  "event_type": "sensor_alert",
  "class_name": "temperature",
  "confidence": 1.0,
  "bbox": [],
  "camera_id": "env-w6d1b",
  "captured_at": "2026-12-21T14:08:14.010+09:00",
  "inference_ms": null,
  "snapshot_path": null,
  "status": "new",
  "source": "sensor",
  "details": {
    "state": "alert",
    "value": 43.0,
    "unit": "C",
    "rule": {"op": ">", "value": 40.0, "hysteresis": 1.0},
    "measured_at": "2026-12-21T14:08:14.006+09:00",
    "reminder": false
  }
}
```

- **`sensor_alert_cleared` 예시:**
```json
{
  "event_type": "sensor_alert_cleared",
  "details": {
    "state": "normal",
    "value": 24.0,
    "unit": "C",
    "rule": {"op": ">", "value": 40.0, "hysteresis": 1.0},
    "measured_at": "2026-12-21T14:08:36.636+09:00",
    "reminder": false,
    "alert_event_id": "de7d5bed-15e0-4f40-8d8d-db2827d7ef84",
    "alert_since": "2026-12-21T14:08:14.006+09:00",
    "duration_sec": 22.63
  }
}
```

- **`sensors.json`의 `active_alerts` 및 `system/status` 경고:**
  - `sensors.json`에 `active_alerts: [{"sensor_id", "type", "rule_key", "since", "value", "suppressed"}]`와 `stats.alerts_cleared`가 들어 있습니다.
  - `active_alerts`가 있으면 `edgesentinel/system/status`의 `warnings`에 `sensor_alert_active:<sensor_id>`가 추가됩니다(`overall`은 변경하지 않음).

## 11. 데이터 보존과 업링크 나이 상한

- **업링크 backlog 나이 상한 (`uplink.max_backlog_age_hours`, 기본 `72`시간):**
  - `pending_uplink`는 `captured_at >= now - max_backlog_age_hours` 범위의 미전달 이벤트만 상위 브로커로 전송합니다.
  - 상한을 넘긴 미전달 이벤트는 상위로 전송하지 않고 `expired` 건수로만 분리 집계하며, 실제 행 삭제는 30일 보존 정리(`delete_events_before`)가 담당합니다.
  - `uplink.json`, `gateway_status.json`, `system_status.components.uplink`에 `expired` 필드가 포함되며, `uplink_backlog_expired` 경고는 업링크 `enabled: true`일 때만 발생합니다.
- **저장소·정리 상태 (`health.json` / `system_status.components.storage`):**
  - `storage.db_size_mb`: SQLite DB 파일과 `-wal` 파일 크기 합(MB, 소수 1자리). `storage.db_warn_mb`(기본 `1024`) 초과 시 `warnings`에 `db_size_high` 추가(`overall` 불변).
  - `storage.last_cleanup`: 최근 10분 정리 주기 결과 `{"at", "events_deleted", "readings_deleted", "snapshots_deleted"}`.

## 12. 카메라 이벤트의 추적 정보 (`details`, `events.mode`)

- `config/config.yaml`의 `events.mode`가 `"track"`(기본값)이면 `IouTracker`로 확정된 객체당 1회만 `person_detected`/`vehicle_detected`/`object_detected` 이벤트를 생성합니다(`schema_version: 1` 유지).
- `"track"` 모드의 카메라 이벤트는 `details`에 아래 필드를 포함합니다(`"filter"` 모드는 기존처럼 `details: null`):
```json
{
  "details": {
    "track_id": 1,
    "first_seen_at": "2026-12-21T16:00:00.123+09:00"
  }
}
```

## 13. 관심 구역 이벤트 (`zone_enter`, `zone_dwell`, `zone_exit`)

- `events.mode: "track"`에서 `analytics.zones`에 정의된 구역에 대해 `zone_enter`, `zone_dwell`, `zone_exit`(선택) 이벤트를 발행합니다(`schema_version: 1` 유지).
- `details` 예시:
```json
{
  "event_type": "zone_dwell",
  "class_name": "person",
  "confidence": 0.97,
  "details": {
    "zone_id": "entrance",
    "zone_name": "출입구",
    "track_id": 41,
    "dwell_sec": 20.1
  }
}
```

## 14. 라인 통과 이벤트 (`line_cross`)와 분석 요약

- `line_cross` 예시 (`line_snapshots: false`이면 `snapshot_path: null`, `schema_version: 1` 유지):
```json
{
  "event_type": "line_cross",
  "class_name": "person",
  "confidence": 0.76,
  "snapshot_path": null,
  "details": {
    "line_id": "door",
    "line_name": "출입문",
    "direction": "in",
    "track_id": 28
  }
}
```
- `edgesentinel/system/status`의 `components.ai_engine`에 `analytics` 요약이 들어 있습니다(`analytics.json` 미존재 시 `null`, 오래되면 `stale: true`, `overall` 불변):
```json
"analytics": {
  "mode": "track",
  "fps": 14.7,
  "tracks_total": 8,
  "zones_occupied": {"entrance": 0},
  "lines": {"door": {"name": "출입문", "in": 1, "out": 0}},
  "stale": false
}
```
