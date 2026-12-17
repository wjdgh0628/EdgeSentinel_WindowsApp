# EdgeSentinel 4주차 개발 및 검증 결과

## Day 1: 스키마 마이그레이션 (2026-12-17)

- **변경 요약:**
  - `database/db.py`: `connect(db_path, timeout=5.0)` 기본값 5초로 상향, 멱등 `migrate(conn)` 추가 (`events.uplink_forwarded_at`, `events.source DEFAULT 'camera'`, `idx_events_uplink`, `sensor_readings` 테이블 및 `idx_sensor_time`)
  - `config/config.yaml`: `storage.busy_timeout_sec: 5.0` 추가 및 `ai_engine`/`system_monitor`에서 `EventRepository`에 전달
  - `database/models.py`, `database/event_repository.py`: `Event.source`, `pending_uplink()`, `mark_uplinked()`, `uplink_stats()`(KST ISO 8601) 추가
  - `scripts/inspect_events.py`: `source` 및 업링크 상태(`uplinked`/`pending_uplink`) 출력 및 `--pending-uplink` 옵션 추가
  - 문서 정리: `README.md`, `docs/model_card.md`, `docs/mqtt_topics.md` 갱신
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py -v`
  - 결과: **45/45 통과 (`0.134s`)** *(실기기 통합 테스트 `tests/test_hardware_integration.py` 2개 별도)*
- **Orange Pi 실기기 확인 (`2026-12-17 14:58:02 ~ 14:58:42 KST`):**
  - 서비스 3종(`edgesentinel-ai`, `edgesentinel-monitor`, `edgesentinel-recovery`) 재시작 후 모두 `active`
  - 테이블 확인: `events`, `sensor_readings` 생성 및 인덱스 `idx_events_uplink`, `idx_sensor_time` 확인
  - 기존 DB 행 보존 + 재시작 후 신규 이벤트 3건(`14:58:08`, `14:58:17`, `14:58:21 KST`) 정상 저장 → 총 `798`건 전부 `source='camera'`, 최신 5건 모두 `mqtt_published_at` 기록 및 `uplink_forwarded_at=NULL` 확인
  - `scripts/inspect_events.py --limit 3`: `source` 및 `pending_uplink` 정상 출력
  - `journalctl -u edgesentinel-ai -u edgesentinel-monitor --since "1 minute ago"`: DB 오류 없음 (`NO_DB_ERRORS`)

## Day 2~3: 업링크 브리지 (2026-12-17)

- **구현 요약:**
  - `database/db.py`: 동시 시작 시 `ALTER TABLE`의 `duplicate column name` 무시 처리 (`_safe_add_column`)
  - `iot_gateway/mqtt_client.py`: 선택 인자 `clean_session`, `username`, `password`, `tls`, `ca_certs`, `max_inflight` 추가
  - `iot_gateway/uplink.py`: `UplinkBridge` (PUBACK 추적, `acked_unmarked` 재시도, `ack_timeout_sec` 재전송, `max_per_sec` 토큰 버킷, `edgesentinel/{device_id}/ai/event`)
  - `iot_gateway/main.py`, `deploy/edgesentinel-gateway.service`: 업링크 프로세스 (`uplink.enabled: false` 시 대기 모드, `/dev/shm/edgesentinel/uplink.json` 원자적 기록, `EnvironmentFile=-/etc/edgesentinel/uplink.env`)
  - `iot_gateway/status.py`: `gateway/status`에 `uplink_enabled`, `uplink_connected`, `uplink_backlog`, `last_uplinked_at` 추가 (30초 stale 판정 포함)
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py -v`
  - 결과: **53/53 통과 (`0.174s`)**
- **Orange Pi 실기기 확인 (2번 Mosquitto `127.0.0.1:1884` 상위 브로커, `2026-12-17 15:09:45 ~ 15:12:39 KST`):**
  1. **Backlog 소진 (`15:09:45 ~ 15:11:33 KST`):** 초기 backlog `827`건(+소진 중 신규 8건 = 총 `835`건) → 약 `100초` 만에 backlog `0` 소진, 상위 수신 **`835`줄 == DB 업링크 `835`건**, 중복 `event_id` **`0`건**
  2. **상위 브로커 단절/복구 (`15:11:33 ~ 15:12:23 KST`):** 상위 중지 중 로컬 `gateway/status`에서 `uplink_connected: false`, `uplink_backlog: 4` 확인 → 상위 재시작 후 **`5`건 순서대로(`ordered=True`) 수신**, backlog `0`, `uplink_connected: true` 복귀
  3. **게이트웨이 재시작 (`15:12:23 ~ 15:12:37 KST`):** 상위 중지 상태에서 backlog `1`건 적재 후 `systemctl restart edgesentinel-gateway` → 상위 재시작 시 잔여 **`1`건만 전달** 및 backlog `0` 확인
  4. **로컬 MQTT 및 `ai_engine` 무영향:** 최근 4분간 `edgesentinel-ai` 오류 **`0`건**, 서비스 4종(`ai`, `monitor`, `recovery`, `gateway`) 모두 `active` 확인 후 `config.yaml` 기본값(`uplink.enabled: false`) 복원

## Day 2 보완: 업링크 브리지 안정화 (2026-12-17)

- **수정 요약 (커밋 `67c53ad`):**
  - `iot_gateway/uplink.py`: 상위 브로커 단절(`is_connected == False`) 중에는 `_pending` ACK 타임아웃을 세지 않고, 재연결 시 `sent_ts`를 재연결 시각으로 갱신해 paho 세션 재전송과 중복 발행을 방지
  - `database/event_repository.py`: `mark_uplinked()`에서 `rowcount == 0`이면 `SELECT uplink_forwarded_at IS NOT NULL`로 이미 표시 여부를 확인해 이미 표시된 경우 `True`(DEBUG 로그) 반환, DB 예외 시에만 `False` 반환
  - `iot_gateway/main.py`: 대기 모드 `/dev/shm/edgesentinel/uplink.json` 기록 주기를 60초 → 10초로 단축해 `gateway/status`의 30초 stale 판정 오탐 방지
  - `iot_gateway/shm.py`: `write_json_atomic()` 공용 모듈로 분리(`system_monitor/main.py`, `iot_gateway/main.py` 공용 사용)
  - 단위 테스트: **54/54 통과 (`0.185s`)**

## Day 4: 외부 센서 수집 (2026-12-17)

- **구현 요약:**
  - `iot_gateway/mqtt_client.py`: 구독 목록 저장 및 `_on_connect(rc=0)` 자동 재구독 추가, `ensure_connected()`에서 `loop_start()` 이후 중복 `connect()` 호출 방지(재연결 소켓 경합 수정)
  - `database/event_repository.py`: `unpublished()`/`publish_stats()`를 `source='camera'`로 한정, `save_reading()`·`latest_readings()`·`readings()`·`delete_readings_before()` 추가
  - `config/config.yaml`: `sensors` 설정 블록(`topic`, `stale_sec: 60`, `retention_days: 30`, `max_clock_skew_sec: 300`, `allowed_types`, `rules`) 추가
  - `iot_gateway/sensors.py`: `validate_reading()`, `SensorIngestor`(유효성 검증, 시계 오차/누락 시 수신 시각 대체, 센서별 1분 1회 거부 경고, 임계 초과 `sensor_alert` 이벤트 생성 및 쿨다운, `snapshot_status()` stale 추적) 구현
  - `iot_gateway/main.py`: 로컬 MQTT 센서 구독(`queue.Queue` 분리, 메인 루프에서 DB 저장 및 `/dev/shm/edgesentinel/sensors.json` 기록) + 선택적 `UplinkBridge` 통합(`uplink.enabled: false`여도 센서 수집 상시 동작)
  - `system_monitor/diagnostics.py`, `system_monitor/main.py`: `check_sensors()` 추가 및 `health.components.sensors` 반영(stale이 전체 `status`를 `degraded`로 올리지 않음), 600초 보존 주기에 `delete_readings_before()` 추가
  - `scripts/sim_sensor.py`: 정상/스파이크/불량 페이로드/시계 오차 시뮬레이터 구현
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py -v`
  - 결과: **61/61 통과 (`0.208s`)**
- **Orange Pi 실기기 짧은 검증 (`2026-12-17 15:29:16 ~ 15:42:33 KST`):**
  1. **업링크 비활성 상태 정상 수집 (`15:29:16 ~ 15:29:28 KST`):** `uplink.enabled: false`에서 `sim_sensor.py --count 10 --interval 1 --sensor-id env-01` 실행 → `sensor_readings` `3 → 13`건(+10건 저장), `/dev/shm/edgesentinel/sensors.json` 갱신 확인 (**통과**)
  2. **임계 초과 및 쿨다운 (`15:29:28 ~ 15:29:43 KST`):** `--spike-at 5 --spike-value 45`로 6회 연속 임계 초과 발행 → `sensor_alert` 이벤트 **1건만 생성**(`01540269-c314-45b8-8204-7c7ab259d681`, `source='sensor'`), `gateway/status`의 `unpublished_count: 0` 유지 확인 (**통과**)
  3. **불량 페이로드 거부 및 로그 제한 (`15:29:46 ~ 15:29:57 KST`):** `env-02`에 `--count 9 --interval 1 --bad-every 3` (`good=6, bad=3`) → `env-02` `sensor_readings` `1 → 7`건(+6건만 저장, 불량 3건 미저장), `sensors.json` `rejected: {"out_of_range": 1, "unit_mismatch": 1, "invalid_json": 1}`, `journalctl -u edgesentinel-gateway` 경고 로그 **1회만 기록** 확인 (**통과**)
  4. **Stale 감지 및 전체 health 유지 (`15:30:27 ~ 15:31:34 KST`):** 시뮬레이터 종료 후 60초 초과 경과 → `edgesentinel/system/health`에서 `components.sensors: {"status": "stale", "stale": ["env-01", "env-02"]}`, 전체 `status: "ok"`·`ai_engine: "ok"` 유지 확인 (**통과**)
  5. **상위 업링크 전달 (`15:32:08 ~ 15:32:23 KST`):** 2번 Mosquitto(`127.0.0.1:1884`) + `uplink.enabled: true`에서 `env-03` 스파이크 발행 → `edgesentinel/orangepi-01/ai/event`로 `event_type: "sensor_alert"`, `source: "sensor"` 수신, DB `mqtt_published_at=None`·`uplink_forwarded_at` 기록, `unpublished_count: 0` 확인 (**통과**)
  6. **Part 1 상위 브로커 45초+ 단절/복구 (`15:41:01 ~ 15:42:33 KST`):** `127.0.0.1:1884`를 50초간 중지(`15:41:09 ~ 15:41:59`)하는 동안 `env-08`·`env-09` 알림 적재 후 재시작 → 재연결 및 backlog `0` 소진, 수신 총 `28`건 / 고유 `28`건 / **중복 `event_id` 0건**, 게이트웨이 로그에 `PUBACK timeout` 경고 **0건** 확인 후 `uplink.enabled: false` 복원 (**통과**)
