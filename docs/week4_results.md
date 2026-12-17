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
