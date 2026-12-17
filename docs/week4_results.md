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
