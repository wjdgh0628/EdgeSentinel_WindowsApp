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

## Day 2: 데이터 수명 관리·업링크 backlog 상한·로그 회전·DB 크기 보고 (2026-12-21)

- **변경 요약:**
  - `config/config.yaml`: `storage.{event_retention_days: 30, snapshot_retention_days: 7, snapshot_max_total_mb: 2000, db_warn_mb: 1024}`, `uplink.max_backlog_age_hours: 72`, `logging.{max_bytes: 10485760, backup_count: 5}` 추가
  - `database/event_repository.py`: `delete_events_before(cutoff_kst_iso, batch=5000)` 추가(열린 알림 `sensor_alert_state.alert_event_id` 보호, 배치별 짧은 트랜잭션, `snapshot_paths` 반환만 수행), `wal_checkpoint_truncate()` 추가, `pending_uplink(limit, min_captured_at)` 및 `uplink_stats(min_captured_at)`에 72시간 상한(`uplink_backlog` / `uplink_expired`) 반영
    - `EXPLAIN QUERY PLAN` 확인: `SEARCH events USING INDEX idx_events_uplink (uplink_forwarded_at=? AND captured_at>?)`
  - `system_monitor/retention.py`, `system_monitor/main.py`, `system_monitor/system_status.py`: `resolve_storage_retention()`(`event_retention_days < snapshot_retention_days` 보정), `remove_snapshot_files()`(커밋 후 안전 삭제, 프로젝트 루트 밖 경로 건너뜀), `db_size_mb()`(DB+WAL 합), 10분 정리 주기에서 이벤트 행 삭제·1,000행 이상 삭제 시 `PRAGMA wal_checkpoint(TRUNCATE)`, `storage.{db_size_mb, last_cleanup}`·`uplink.expired`·경고(`db_size_high`, `uplink_backlog_expired`) 노출
  - `iot_gateway/uplink.py`, `iot_gateway/main.py`, `iot_gateway/status.py`: 업링크 72시간 나이 상한 및 `expired` 필드 반영
  - `ai_engine/main.py`, `deploy/journald/edgesentinel.conf`: `setup_logging()`을 `RotatingFileHandler`(10MB × 5)로 교체, journald 용량·보존 예시 파일 추가
  - `backend/settings.py`, `backend/queries.py`, `backend/app.py`, `backend/static/index.html`, `scripts/show_status.py`: `/api/stats`에 `uplink_backlog`/`uplink_expired` 반영(읽기 전용), 대시보드 저장 카드 DB 크기 및 경고 문구 2종 추가, `show_status.py`에 `db`, `expired` 출력 추가
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py`
  - 결과: **138/138 통과** *(신규 Day 2 테스트 `test_17`~`test_26` 10건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 14:52:06 ~ 14:52:21 KST`):**
  1. 시작 전 상태: `events` **2,756건**(`MIN=2026-12-17T10:05:07.878+09:00`), `data/edgesentinel.db` `2,166,784` bytes (`2.1 MB`)
  2. 사본 DB(`/tmp/es_copy.db`) 1일 기준(`2026-12-20T14:52:06.322+09:00`) `delete_events_before()` 호출: `deleted=1282`, `deleted_unforwarded=0`, `deleted_unpublished=0`, `snapshot_paths=1274` 반환, 사본 잔존 **1,474건** 확인 후 사본 삭제(원본 DB·스냅샷 무손상) (**통과**)
  3. 기본값(30일)으로 서비스 재시작 후 5종 `active`, `edgesentinel-monitor` 정리 주기 오류 0건 확인 (**통과**)
  4. `show_status.py`: `storage` `disk=31.9% db=2.1MB unpub=0 spool=0`, `uplink` `enabled=False backlog=392 expired=0` (`uplink_backlog_expired` 경고 미발생), `/api/stats` `uplink_backlog=392`, `uplink_expired=0` 일치 (**통과**)
  5. `logs/edgesentinel.log`(`979,903` bytes): `RotatingFileHandler` 교체·재시작 후 정상 로그 기록 지속 확인 (**통과**)
  6. 종료 후 상태: `events` **2,759건**(30일 이내 보존 + 신규 3건), `data/edgesentinel.db` `2,170,880` bytes (`2.1 MB`, WAL `0` bytes)

## Day 3: LAN 센서 보안 (Mosquitto 리스너·비밀번호·ACL) (2026-12-21)

- **장비 사전 확인:**
  - `mosquitto` 버전: **2.0.11** (`per_listener_settings true` 지원)
  - `/etc/mosquitto/conf.d/`: 기존 `.conf` 없음 (`README`만 존재), `/etc/mosquitto/mosquitto.conf`에 `include_dir /etc/mosquitto/conf.d` 포함 → 충돌 없이 `edgesentinel.conf` 배치 가능
  - 변경 전 리스너: `127.0.0.1:1883`, `[::1]:1883`
- **변경 요약:**
  - `deploy/mosquitto/edgesentinel.conf`: `per_listener_settings true`, 전역 `max_inflight_messages 20`, `max_queued_messages 1000`, `127.0.0.1:1883` 익명(로컬 서비스 유지), `0.0.0.0:1885` 비밀번호+ACL 리스너 정의
  - `deploy/mosquitto/edgesentinel.acl`: `pattern write edgesentinel/sensor/%u/data` (쓰기 전용, `read`/`readwrite` 미허용)
  - `scripts/sensor_user.sh`: `add`/`del`/`list`/`validate` 서브커맨드, 게이트웨이 규칙(`^[A-Za-z0-9_-]{1,32}$`) 검증, `640 root:mosquitto` 권한 유지, `systemctl reload mosquitto`
  - `scripts/sim_sensor.py`, `iot_gateway/mqtt_client.py`: `--username`, `--password-env`(기본 `EDGESENTINEL_SENSOR_PASSWORD`, 환경변수 전용), 접속 거부 사유(`rc=5` 등) 출력 및 종료 코드 1 반환
  - `.gitignore`: `*.passwd` 추가
  - `docs/security.md`, `README.md`: 포트 표, ACL+`sensor_id_mismatch` 이중 보호, 센서 추가 절차, 비밀 파일 권한, ufw 예시, TLS 한계 문서화
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py`
  - 결과: **143/143 통과** *(신규 Day 3 테스트 `test_27`~`test_31` 5건 포함)*
- **Orange Pi + LAN PC 실기기 짧은 검증 (`2026-12-21 15:00:16 ~ 15:00:35 KST`):**
  1. 설정 설치 및 `env-lan-01` 생성(`/etc/mosquitto/edgesentinel.passwd` 권한 `-rw-r----- root mosquitto`), `systemctl restart mosquitto` 후 `ss -ltnp`에서 `127.0.0.1:1883` 및 `0.0.0.0:1885`/`*:1885` 리스너 확인 (**통과**)
  2. 로컬 서비스 영향 없음: `edgesentinel-gateway` 3초 내 `127.0.0.1:1883` 자동 재접속 확인, `show_status.py`에서 `mqtt: ok`, `overall=ok` 확인 (**통과**)
  3. 익명 발행(`mosquitto_pub -h 10.1.204.165 -p 1885`) 및 오답 비밀번호 → `Connection Refused: not authorised (rc=5)` 거부 (**통과**)
  4. 외부 LAN PC에서 `10.1.204.165:1883` 접속 불가(타임아웃), `10.1.204.165:1885` TCP 연결 후 익명 `CONNECT` → `CONNACK rc=5` 거부 (**통과**)
  5. 정상 계정 `sim_sensor.py --host 10.1.204.165 --port 1885 --username env-lan-01 --count 3` → `/api/sensors`에 `env-lan-01` 노출 및 `sensor_readings` **3건** 저장 확인 (**통과**)
  6. 정상 계정 `env-lan-01`로 타 센서 토픽(`edgesentinel/sensor/env-01/data`) 2건 발행 → ACL 차단으로 `env-01` `sensor_readings` 건수 불변(`39` → `39`) 확인 (**통과**)

## Day 4: 의존성 고정·설정 검사·설치 스크립트·DB 백업·운영 문서 (2026-12-21)

- **변경 요약:**
  - `requirements.txt`: Orange Pi `pip freeze` 기준 백엔드 런타임(`starlette==1.7.0`, `pydantic==2.14.3`, `pydantic_core==2.50.4`, `anyio==4.16.0`, `h11==0.16.0` 등) 및 테스트 전용(`httpx==0.29.0`, `httpcore==1.0.9`, `certifi==2026.10.23`) 간접 의존성 고정
  - `system_monitor/config_check.py`, `scripts/check_config.py`: 표준 라이브러리 전용 `validate_config(cfg)` 및 CLI(`0`/`2`) 구현 (`device_id`, 포트, 규칙 `op`/`min..max`/`hysteresis`/`cooldown_sec`/`repeat_sec`/중복 `rule_key`, 보존 일수 역전, LAN 개방 시 `token_env`, 업링크 `host`/`ca_certs` 검사)
  - `iot_gateway/main.py`, `backend/main.py`, `system_monitor/main.py`, `deploy/edgesentinel-{gateway,monitor}.service`: 시작 시 `validate_config` 실패하면 종료 코드 `2` + `RestartPreventExitStatus=2` 적용 (Day 2 retention 자동 보정 제거)
  - `scripts/backup_db.py`, `deploy/edgesentinel-backup.{service,timer}`: `mode=ro` + 온라인 `src.backup(dst)` + `PRAGMA integrity_check` + 2배 여유 공간 검사 + `--keep 7` 회전 + 1줄 JSON 출력, 매일 `03:30` 타이머 추가
  - `scripts/install.sh`: 멱등 설치 스크립트(`--dry-run`, `--with-mosquitto`, `--with-journald`, `--no-enable`, `DESTDIR` 테스트 지원, 기존 `/etc/edgesentinel/*.env` 절대 보존)
  - `docs/operations.md`, `README.md`: 처음 설치·업데이트·백업/복원·수동 `VACUUM`·로그·장애 대응 표 문서화 및 `README.md` 3장 간소화
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py`
  - 결과: **149/149 통과** *(신규 Day 4 테스트 `test_32`~`test_37` 6건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 15:09:12 ~ 15:09:15 KST`):**
  1. `python3 scripts/check_config.py` → `OK` (종료 코드 `0`) (**통과**)
  2. `sudo scripts/install.sh --dry-run` → `1차 실행`(유닛 백업·복사, `/etc/edgesentinel/` `700` 및 `uplink.env`/`backend.env` `600` 생성, `daemon-reload`, `enable`) → `2차 실행`(전 유닛 "변경 없음", `.env` 보존) (**통과**)
  3. `sudo systemctl start edgesentinel-backup.service` → `data/backups/edgesentinel-20261221-150914.db` (`2,187,264` bytes, `141.2ms`, `pruned=0`) 생성 및 journald JSON 로그 확인, `systemctl list-timers`에 `edgesentinel-backup.timer` 활성 확인 (**통과**)
  4. 설정 오류 복사본(`/tmp/bad_cfg.yaml`, `op: ==`) → `check_config.py` 종료 코드 `2` 확인 후 복사본 삭제 (**통과**)

## Day 5: 통합 테스트 및 실기기 7개 시나리오 최종 검증 (2026-12-21)

- **자동 통합 테스트 (`tests/test_week6_integration.py`, 6건):**
  1. `test_01_sensor_alert_full_lifecycle_uplink_status_and_api`: 정상→초과→히스테리시스→정상 전체 흐름, `sensor_alert`/`sensor_alert_cleared` 1건씩, `details.alert_event_id` 연결, 가짜 업링크 중복 0, `sensor_alert_active:<id>` 경고 생성·해제, `/api/events`·`/api/sensors` 확인
  2. `test_02_alert_state_persists_across_gateway_restart`: 초과 상태에서 게이트웨이 구성요소 재생성 후 추가 알림 0, 정상값에서 `cleared` 1건
  3. `test_03_retention_cleanup_preserves_open_alert_and_api_consistency`: 100일 전 일반 이벤트·스냅샷 삭제, 100일 전 열린 알림 원본 보호, `/api/events` 커서 페이지네이션 및 `/api/stats` 정합성 확인
  4. `test_04_uplink_age_limit_filters_expired_and_emits_warning`: 100시간 전 미전달 이벤트 제외, 1시간 전 이벤트만 전달, `expired=1` 및 `uplink_backlog_expired` 경고 확인
  5. `test_05_backup_file_readable_by_backend_app`: `backup_database()` 사본을 백엔드 `db_path`로 열어 `/api/events`·`/api/sensors` 정상 조회 확인
  6. `test_06_gateway_config_check_rejects_bad_and_allows_good`: 잘못된 규칙 설정 시 게이트웨이 `main()` 종료 코드 `2`, 정상 설정 시 초기화 진행 확인
- **전체 단위·통합 테스트 결과:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py tests/test_week6_integration.py`
  - 결과: **155/155 통과 (`4.522s`)**

### 실기기 7개 시나리오 짧은 검증 결과 (`2026-12-21 15:14:29 ~ 15:42:00 KST`)

- **사전 상태 (`15:14:29 KST`):** 5종 서비스 `active`, `overall=ok`, `events=2,802`, `sensor_readings=2,237`, `data/edgesentinel.db` `2,191,360` bytes (`2.1 MB`), `uplink.backlog=435`, `uplink.expired=0`

| # | 시나리오 | 시각 (KST) | 핵심 명령 / 관찰 결과 | 판정 |
| --- | --- | --- | --- | --- |
| 1 | 센서 알림 진입·유지·해제 | `15:14:29 ~ 15:14:35` | `sim_sensor.py --sensor-id env-w6d5a --count 8 --spike-at 3 --spike-count 4 --spike-value 43` → `sensor_alert` 1건(`f25ebad9-...`, `43.0°C`) + `sensor_alert_cleared` 1건(`7fbd1486-...`, `alert_event_id=f25ebad9-...`), 유지 중 추가 0건 | **통과** |
| 2 | 알림 중 게이트웨이 재시작 | `15:14:36 ~ 15:14:53` | `env-w6d5b` 초과 진입(`sensor_alert_active:env-w6d5b` 경고 확인) → `systemctl restart edgesentinel-gateway` → `45°C` 3건 추가 시 알림 0건 → `24°C` 2건 시 `cleared` 1건(`d81847b4-...`) | **통과** |
| 3 | 알림 업링크 (1884) | `15:15:44 ~ 15:16:43` | 임시 1884 브로커 + `uplink.enabled: true` → `env-w6d5u` 스파이크·해제 → 49초 만에 444건 소진(중복 **0건**), `env-w6d5u` `sensor_alert`/`sensor_alert_cleared` 모두 `details` 포함 수신 확인 후 `uplink.enabled: false` 원복 | **통과** |
| 4 | LAN 인증 (PC → 1885) | `15:15:00 ~ 15:15:44` | 외부 PC에서 `10.1.204.165:1885`: 익명(`rc=5`)·오답 비밀번호(`rc=5`) 거부, 타 센서 토픽(`env-01`) ACL 차단(`39`→`39` 불변), 정상 계정(`env-lan-01`) 저장(`3`→`4`) | **통과** |
| 5 | 백업·복원 리허설 | `15:14:54` | `systemctl start edgesentinel-backup.service` → `edgesentinel-20261221-151454.db` (`2,195,456` bytes, `130.3ms`), `/tmp` 사본 `PRAGMA integrity_check=[('ok',)]`, `events=2,806` (백업 직전 라이브 `2,806`과 정확히 일치) | **통과** |
| 6 | 설치 멱등성 | `15:14:54 ~ 15:14:56` | `sudo scripts/install.sh` 2회 연속 실행 → 2회차 전 유닛 `변경 없음`, `/etc/edgesentinel/*.env` 보존, 5종 서비스 모두 `active` 유지 | **통과** |
| 7 | 재부팅 1회 | `15:39:34 ~ 15:42:00` | `env-w6d5boot` `alert` 상태로 `sudo reboot`(`15:39:38`, `uptime -s=15:39:53`) → 5종 서비스 + `backup.timer` 모두 `active`, `127.0.0.1:1883`·`0.0.0.0:1885` 리스너, `env-w6d5boot` `alert` 상태 및 `sensor_alert_active` 경고 유지, DB `events=2,856`/`readings=2,260` 무손실 보존 확인 후 정상값으로 해제 | **통과** |

- **발견한 문제 및 조치:**
  - 없음 (7개 실기기 시나리오 및 155개 자동 테스트 전 항목 통과; Orange Pi에 `sqlite3` CLI가 미설치되어 있어 `docs/operations.md`의 복원·VACUUM 확인 명령을 Python `sqlite3` 모듈 기준으로 기재함).
