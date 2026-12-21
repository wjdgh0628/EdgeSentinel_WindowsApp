# EdgeSentinel 6주차 개발 및 검증 결과

## Day 1: 센서 알림 상태 기반 전환 및 상세값 `details` (2026-12-21)

- **변경 요약:**
  - `database/db.py`: `migrate()`에 `events.details_json TEXT` 컬럼 및 `sensor_alert_state` 테이블(PK: `(sensor_id, rule_key)`) 멱등 추가
  - `database/models.py`, `database/event_repository.py`: `Event.details` 필드 추가, `save()`/`_select()`의 `details_json` 직렬화·역직렬화, `load_alert_states()` 및 단일 트랜잭션 `save_sensor_transition(event, state)` 추가
  - `iot_gateway/sensors.py`, `config/config.yaml`: `_rule_last_fired` 제거 후 DB 영속 상태 기반 전이(`normal ↔ alert`), 히스테리시스 해제(`hysteresis`), 해제 후 재진입 쿨다운 억제(`suppressed`), 선택 리마인더(`repeat_sec`), 늦은 측정값(`measured_at < last_measured_at`) 상태 평가 제외, `==` 규칙 로드 거부 구현. `sensors.json`에 `active_alerts` 및 `stats.alerts_cleared` 추가 *(일반 비전이 측정의 `last_value`/`last_measured_at`은 메모리에서만 갱신하고 상태 전이·리마인더 시에만 DB UPSERT)*
  - `system_monitor/system_status.py`: `active_alerts` 존재 시 `warnings`에 `sensor_alert_active:<sensor_id>` 추가(`overall` 불변), `components.sensors.active_alerts` 건수 노출
  - `backend/queries.py`, `backend/app.py`, `backend/static/index.html`: 이벤트 `details`, `/api/sensors` `alert_state`(옛 DB 호환 `null`), `/api/stats` `sensor_alerts_cleared` 노출, 대시보드 모달 측정 상세·지속 시간 및 센서 카드 빨간 "알림 중" 배지 추가(`innerHTML` 미사용 유지)
  - `scripts/sim_sensor.py`: `--spike-count` 옵션 추가
  - 기존 테스트 조정: `tests/test_week4.py`의 `test_threshold_alert_and_cooldown`을 새 상태 기반 쿨다운 의미(해제 이벤트 확인 → 쿨다운 내 재초과·해제 억제 → 쿨다운 경과 후 2번째 알림)에 맞게 갱신
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py -v`
  - 결과: **125/125 통과 (`3.178s`)** *(신규 `tests/test_week6.py` 13건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 14:08:11 ~ 14:08:45 KST`):**
  1. `edgesentinel-{gateway,backend,monitor}` 재시작 후 5종 `active` 확인 (**통과**)
  2. `sim_sensor.py --sensor-id env-w6d1b --count 8 --interval 1 --base 24 --spike-at 3 --spike-value 43` (정상 2 + 초과 6) → `sensor_alert` **1건**(`details.value=43.0`, `rule={op: ">", value: 40.0, hysteresis: 1.0}`), `/api/sensors` `alert_state.state="alert"`, `show_status.py` `WARNINGS: ..., sensor_alert_active:env-w6d1b` (`overall=ok` 유지) (**통과**)
  3. 초과 상태에서 `systemctl restart edgesentinel-gateway` → `43.5°C` 3건 추가 발행 → `sensor_alert` 추가 **0건** 확인 (**통과**)
  4. 정상값 `24.0°C` 3건 발행 → `sensor_alert_cleared` **1건**(`alert_event_id=de7d5bed-...`, `duration_sec=22.63`), `/api/sensors` `alert_state.state="normal"`, `show_status.py`에서 `sensor_alert_active:env-w6d1b` 경고 해제 확인 (**통과**)

### Day 1 보완 (2026-12-21)

- **변경 요약:**
  - `database/sensor_rules.py` (신규): 표준 라이브러리 전용 `VALID_RULE_OPS`, `make_rule_key()`, `extract_rule_keys()` 분리 (백엔드가 `iot_gateway`·`paho`를 import하지 않도록 유지)
  - `iot_gateway/sensors.py`: `state="alert"`, `suppressed=1` 상태에서 초과가 `cooldown_sec` 이상 지속되면 `sensor_alert` 1건(`details.after_suppression=True`, `details.reminder=False`) 발행, `suppressed=0`·`alert_event_id`·`last_reminder_at` 갱신(`since` 유지, 단일 트랜잭션)
  - `backend/settings.py`, `backend/queries.py`, `backend/app.py`: `BackendSettings.sensor_rule_keys` 추가, `get_sensor_alert_states()`가 현재 설정에 등록된 `rule_key`만 조회하도록 필터링(규칙 변경 후 옛 상태 무시)
  - `backend/static/index.html`: `renderSensors()` 내 불필요한 dead code(`if (false)`) 제거
  - `tests/test_week6.py`: 억제 후 지속 초과 발행·리마인더 기준 시각·규칙 변경 후 옛 상태 무시 테스트 3건 추가 (`test_14`~`test_16`)
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py`
  - 결과: **128/128 통과** (`test_10_backend_import_does_not_load_paho` 포함)
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 14:32:49 ~ 14:34:15 KST`):**
  1. `edgesentinel-{gateway,backend}` 재시작 후 `active` 확인 (**통과**)
  2. `sim_sensor.py --sensor-id env-w6fix --count 4 --interval 1 --base 24 --spike-at 1 --spike-count 1 --spike-value 43` → `sensor_alert`(`71a9adf8-...`, `43.0°C`) → `sensor_alert_cleared`(`eaf8989c-...`, `24.0°C`, `duration_sec=1.023`) (**통과**)
  3. 쿨다운(60초) 내 `sim_sensor.py --sensor-id env-w6fix --count 68 --interval 1 --base 50` 실행 → 진입 시(`14:32:58.780`) 억제 후 약 60초 지속 시점(`14:33:59.063`)에 `sensor_alert` **1건**(`586354cb-...`, `details.after_suppression=true`, `details.reminder=false`) 발행 확인 (**통과**)
  4. `sim_sensor.py --sensor-id env-w6fix --count 3 --interval 1 --base 24` → `sensor_alert_cleared` **1건**(`1627b859-...`, `alert_event_id=586354cb-...`, `alert_since=14:32:58.780`, `duration_sec=71.761`), `/api/sensors`에서 `env-w6fix`의 `alert_state.state="normal"` 확인 (**통과**)
