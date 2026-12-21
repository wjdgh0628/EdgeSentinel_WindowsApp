# EdgeSentinel 5주차 개발 및 검증 결과

> **5주차 마무리 요약**
> - **완료:** 통합 상태 JSON(`system_status.json` + `edgesentinel/system/status` + `show_status.py`), 읽기 전용 FastAPI 백엔드(`connect_ro`, 이벤트·스냅샷·센서·기간·통계 API, LAN Bearer 토큰 인증, `edgesentinel-backend.service`), 무의존 오프라인 단일 파일 대시보드(`backend/static/index.html`) 구현 완료.
> - **검증:** 자동 단위+통합 테스트 **111/111 통과(`2.924s`)** 및 Orange Pi 실기기 7개 통합 시나리오(카메라·센서·상위/로컬 브로커 장애·서비스 재시작·`kill -9`·재부팅) **전 항목 통과**.
> - **남은 한계:** 대시보드는 읽기 전용(원격 제어 미포함), 스냅샷 업링크 및 상위 중앙 서버 수신 서비스 미구현, 기본 운영 모드는 로컬 전용(`127.0.0.1:8000`, LAN 개방 시 수동 토큰 설정 필요).

## Day 1: 통합 상태 JSON 및 `edgesentinel/system/status` (2026-12-21)

- **변경 요약:**
  - `system_monitor/system_status.py`: 표준 라이브러리만 사용하는 `read_shm_sources()`, `build_system_status()`, `ServiceChecker`(30초 캐시) 구현. 흩어진 `/dev/shm/edgesentinel/{health,gateway_status,uplink,sensors}.json`과 systemd 서비스 상태를 하나의 JSON으로 통합 (`VALID_STATUSES` 고정, `overall`은 `health.status` 유지, 업링크/센서/서비스 이상은 `warnings`로 분리)
  - `iot_gateway/mqtt_client.py`: `TOPICS["system_status"] = "edgesentinel/system/status"` 추가
  - `system_monitor/main.py`: 5초마다 `/dev/shm/edgesentinel/system_status.json` 원자적 기록 및 `edgesentinel/system/status`(QoS 1, retain) 발행 (기존 `health`, `gateway/status` 토픽 유지)
  - `scripts/show_status.py`: 모니터 종료 상태에서도 `/dev/shm` 원본 파일을 직접 합산해 표 또는 `--json`으로 출력하는 CLI 추가
  - 문서 갱신: `docs/mqtt_topics.md`, `README.md`
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py -v`
  - 결과: **80/80 통과 (`0.278s`)** *(신규 `tests/test_week5.py` 9건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 11:21:05 ~ 11:22:22 KST`):**
  1. **모니터 재시작 후 상태 생성 (`11:21:05 ~ 11:21:15 KST`):** `systemctl restart edgesentinel-monitor` 10초 후 `show_status.py` 및 `/dev/shm/edgesentinel/system_status.json` 정상 출력 (`overall=ok`, 4개 source 모두 `stale=False`) (**통과**)
  2. **MQTT retain 수신 (`11:21:15 KST`):** `mosquitto_sub -t edgesentinel/system/status -C 1 -v`로 retain 통합 JSON 1건 수신 확인 (**통과**)
  3. **gateway 중지 후 40초 (`11:21:15 ~ 11:21:57 KST`):** `edgesentinel-gateway` 중지 40초 후 `show_status.py`에서 `uplink: unknown (source_stale)`, `warnings: [source_stale:uplink, sensors_stale, service_inactive:edgesentinel-gateway]`, `overall: ok` 유지 확인 *(참고: `sensors`는 `sensors_stale_sec=90초` 기준이므로 40초 시점에는 아직 `source_stale` 미도달)* → 재시작 복구 (**통과**)
  4. **로컬 mosquitto 중지 (`11:22:02 ~ 11:22:22 KST`):** `systemctl stop mosquitto` 10초 후 `/dev/shm/edgesentinel/system_status.json`에서 `overall: degraded`, `mqtt: {status: disconnected, broker_connected: false}` 확인 → `mosquitto` 재시작 후 `overall: ok`, `mqtt: {status: ok, broker_connected: true}` 복귀 확인 (**통과**)
  5. **서비스 4종 확인 (`11:22:22 KST`):** `edgesentinel-ai`, `edgesentinel-monitor`, `edgesentinel-recovery`, `edgesentinel-gateway` 모두 `active` (**통과**)

### Day 1 보완 (2026-12-21)

- `system_monitor/system_status.py`: `VALID_STATUSES`에 `error`(NPU 점검 실패), `missing`(카메라 장치 없음)을 추가하고, 미등록 상태는 `status: "unknown"`으로 정규화하되 원래 값을 `raw_status` 필드에 보존하도록 수정. `ServiceChecker`의 `systemctl` 타임아웃/오류 실패 결과(`None`)도 `interval_sec`(30초) 동안 캐시해 모니터 루프 블로킹을 방지.
- 단위 테스트: **82/82 통과** (`tests/test_week5.py`에 `error`/`missing`/`raw_status` 보존 및 `ServiceChecker` 실패 캐시 테스트 2건 추가).
- 실기기 확인: `edgesentinel-monitor` 재시작 후 `python3 scripts/show_status.py` 정상 출력 확인.

## Day 2: FastAPI 읽기 전용 백엔드 (상태·이벤트·스냅샷 API) (2026-12-21)

- **변경 요약:**
  - `requirements.txt`: Orange Pi(Ubuntu 22.04, Python 3.10, aarch64)에 설치된 `fastapi==0.162.5`, `uvicorn==0.54.0`, `httpx==0.29.0` 고정
  - `config/config.yaml`: `backend` 설정 블록 추가 (`host: 127.0.0.1`, `port: 8000`, `token_env`, `shm_dir`, `status_stale_sec: 30`, `max_page_size: 200`)
  - `backend/`: `settings.py`, `db.py`(`?mode=ro` 읽기 전용 연결, `EventRepository` 미사용), `timeutil.py`(`iot_gateway/status.py`의 `utc_sqlite_to_kst_iso()` 재사용), `queries.py`(커서 페이지네이션 `captured_at DESC, event_id DESC`, 필터 파라미터 바인딩, `resolve_snapshot()` 경로 탈출·심볼릭 링크 차단), `app.py`(`/api/health`, `/api/status`, `/api/events`, `/api/events/{event_id}`, `/api/events/{event_id}/snapshot`), `main.py`(`127.0.0.1` 외 바인딩 차단)
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py -v`
  - 결과: **91/91 통과 (`0.836s`)** *(신규 `tests/test_week5_backend.py` 9건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 11:33:20 ~ 11:33:54 KST`):**
  1. 서비스 4종 `active` 상태에서 `python3 backend/main.py` 기동 후 `/api/health` → `200 {"status":"ok","db":"ok","time":"2026-12-21T11:33:23+09:00"}` (**통과**)
  2. `/api/status` → `200`, `overall: "ok"`, `served_from: "system_status"` 확인 (**통과**)
  3. `/api/events?limit=3` → 최근 3건 + `next_before` 반환, 스냅샷 이벤트(`f19f4496-b9b6-45c6-b896-071368fc9b00`) 상세 `snapshot_available: true` 및 `/snapshot` → `HTTP 200 image/jpeg 188533B` (`file`: `JPEG image data, 1280x720`) 확인 (**통과**)
  4. 백엔드 실행 중 신규 이벤트(`sensor_alert` 및 카메라 `person_detected`) 즉시 조회 반영, `journalctl -u edgesentinel-ai` `database is locked` 오류 **0건** 확인 후 백엔드 정상 종료 (**통과**)

### Day 2 보완 (2026-12-21)

- `backend/timeutil.py`: `iot_gateway` import를 제거하고 `utc_sqlite_to_kst_iso()`를 직접 구현해 백엔드 import 시 `paho-mqtt`가 로드되지 않도록 분리.
- `backend/queries.py`: `parse_before_cursor()`에서 URL 미인코딩으로 공백이 된 `+`를 복원(`cap_ts.replace(" ", "+")`).
- 단위 테스트: **93/93 통과** (`tests/test_week5_backend.py`에 `subprocess` paho 미로드 검증 및 미인코딩 커서 `+` 검증 2건 추가).
- 실기기 확인: `curl -s '127.0.0.1:8000/api/events?limit=1'`의 `next_before` 원문을 인코딩 없이 붙여 다음 페이지 200 응답 확인.

## Day 3: 센서·기간별 조회, 통계, 토큰 인증 및 백엔드 서비스 (2026-12-21)

- **변경 요약:**
  - `database/db.py`: `migrate()`에 `idx_events_type ON events(event_type, captured_at)` 추가 (멱등)
  - `backend/timeutil.py`: 반열린 구간 `[from, to)` KST ISO 밀리초 정규화 `parse_range()` 및 일일 범위 `parse_kst_date_range()` 구현
  - `backend/queries.py`, `backend/app.py`: `/api/events?from=&to=`, `/api/events/types`, `/api/sensors`(`MAX(measured_at)` 기준 + `sensors.json` 신선도 결합), `/api/sensors/{sensor_id}/readings`, `/api/sensors/{sensor_id}/summary`(Python 버킷팅 `1m`/`5m`/`1h`, 행·버킷 상한), `/api/stats?date=` 추가
  - `backend/app.py`, `backend/main.py`: LAN 개방 시 16자 이상 Bearer 토큰 필수(`hmac.compare_digest`, 실패 시 401 + `WWW-Authenticate: Bearer`, 미설정 시 종료 코드 2)
  - `deploy/edgesentinel-backend.service`: systemd 서비스 추가 (`Restart=on-failure`, `EnvironmentFile=-/etc/edgesentinel/backend.env`)
  - `system_monitor/system_status.py`: `edgesentinel-backend` 경고 제외 예외 제거 (서비스 5종 모두 동일 감시)
  - 문서: `docs/api.md` 신규 작성 (`EXPLAIN QUERY PLAN` 결과 포함), `README.md` 갱신
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py -v`
  - 결과: **103/103 통과 (`2.232s`)** *(Day 3 신규 10건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 11:48:16 ~ 11:48:30 KST`):**
  1. `edgesentinel-backend.service` 설치·활성화 후 서비스 5종(`ai`, `monitor`, `recovery`, `gateway`, `backend`) 모두 `active` 확인 (**통과**)
  2. `/api/events/types` (`person_detected: 944, vehicle_detected: 3, sensor_alert: 1`) 및 `/api/stats` (`unpublished_count: 0, uplink_backlog: 1273, readings_count: 2071`) 정상 응답 (**통과**)
  3. `sim_sensor.py --count 5 --interval 1 --sensor-id env-01 --base 24 --spike-at 5 --spike-value 45` 실행 → `/api/sensors`(`env-01 value=45.0, stale=false`), `/readings`(`count=5, truncated=false`), `/summary?bucket=1m`(`min=24.0, max=45.0, avg=28.2, count=5`), `/api/events?source=sensor&limit=3`(신규 `sensor_alert` 즉시 반영) 확인 (**통과**)
  4. `python3 scripts/show_status.py`에서 `services: ok (ai=active monitor=active recovery=active gateway=active backend=active)` 확인 (**통과**) *(참고: 백엔드 설정은 기본 로컬 전용 `127.0.0.1:8000` 유지; LAN 토큰 인증은 단위 테스트 20번에서 기동 거부·401·200 검증 완료)*

### Day 3 보완 (2026-12-21)

- `deploy/edgesentinel-backend.service`: `RestartPreventExitStatus=2`를 추가해 토큰 미설정 등 설정 오류(종료 코드 2) 시 무한 재시작 대신 `failed` 상태로 멈추도록 수정.
- `backend/app.py`: `_bearer_auth_middleware`에서 `hmac.compare_digest`를 UTF-8 바이트 비교 + `try/except (TypeError, UnicodeError)`로 감싸 비ASCII `Authorization` 헤더가 500 대신 401을 반환하도록 수정.
- 단위 테스트: **104/104 통과** (`tests/test_week5_backend.py`에 비ASCII 토큰·스킴 누락·소문자 `bearer` 테스트 추가).
- 실기기 확인: 서비스 파일 재복사 → `daemon-reload` → `systemctl restart edgesentinel-backend` → `active` 및 `curl -s 127.0.0.1:8000/api/health` 200 확인.

## Day 4: 단일 파일 대시보드 (`backend/static/index.html`) (2026-12-21)

- **변경 요약:**
  - `backend/static/index.html`: 빌드 도구·외부 CDN·`innerHTML` 없이 순수 HTML/CSS/바닐라 JS로 작성한 한국어 오프라인 대시보드 구현
    - 상단 상태 바(`/api/status`, 5초 폴링): `overall` 배지, 9개 상태 카드(AI 엔진, NPU, 카메라, 로컬 MQTT, 업링크, 센서, 저장, 서비스, 데이터 출처), `warnings` 한국어 풀이, 색+텍스트 병행 표시(`ok/connected`=초록, `degraded/stale/disconnected/starting/missing`=주황, `stalled/error`=빨강, `unknown/disabled/none`=회색)
    - 오늘 통계(`/api/stats`, 60초), 최근 이벤트 표(`/api/events`, 5초, 유형/출처 필터, `next_before` 더 보기 + 새 이벤트 상단 추가·3초 강조, 클릭 시 상세 모달 + `fetch`→`blob` 스냅샷 및 닫을 때 `URL.revokeObjectURL`)
    - 외부 센서 카드(`/api/sensors`, 5초) + 선택 센서 최근 1시간 1분 요약 inline SVG 꺾은선(avg + min~max 음영, 30초)
    - 중복 폴링 방지, 8초 `AbortController` 타임아웃, `document.hidden` 일시중지/복귀 즉시 갱신, 연결 끊김 빨간 배너, 401 Bearer 토큰 입력 모달(`localStorage`), 800px 이하 반응형 레이아웃
  - `backend/app.py`: `GET /` → `index.html`, `/static` → `StaticFiles` 마운트 (LAN 토큰 개방 모드에서도 인증 없이 접근 가능)
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py -v`
  - 결과: **106/106 통과 (`2.453s`)** *(신규 대시보드 서빙·토큰 우회·외부 URL 없음·`innerHTML` 미사용 검증 추가)*
- **Orange Pi 실기기 브라우저 확인 (`2026-12-21 12:03 ~ 12:04 KST`, SSH 포트 포워딩 `127.0.0.1:8000`):**
  1. `edgesentinel-backend` 재시작 후 `GET /` (`200 text/html`), `GET /static/index.html` (`200`) 확인 (**통과**)
  2. `sim_sensor.py --count 4 --interval 1 --sensor-id env-01 --base 24 --spike-at 4 --spike-value 43` 발행 후 실제 브라우저(1280×900)에서 확인:
     - `overall: OK`, 상태 카드 9개, 오늘 통계(`car 3, person 1031, temperature 3 / 센서 알림 3 / 측정값 2080`), 최근 이벤트 20건, 센서 카드 16개(`env-01 43 C`), `env-01` inline SVG 차트 정상 렌더링, 콘솔 오류 **0건** (**통과**)
     - 카메라 이벤트(`f02571f3-01ad-45a9-a9d7-174a377494f9`) 클릭 시 상세 모달 및 스냅샷 이미지(`blob:` URL) 정상 표시 확인 (**통과**)
  3. 대시보드 스크린샷 저장: `docs/images/week5_dashboard.png`

![EdgeSentinel 대시보드](images/week5_dashboard.png)

### Day 4 보완 (2026-12-21)

- `backend/static/index.html`:
  - `state.filterGen` 세대 카운터와 `state.pendingReset`을 도입해 필터 변경 시 진행 중인 구 요청 응답을 폐기하고 즉시 `"불러오는 중..."` 표시 후 최신 필터로 재조회하도록 수정.
  - `apiFetch`가 요청 시 보낸 토큰(`sentTok`)과 현재 `localStorage` 값이 일치할 때만 401에서 토큰을 삭제하도록 수정하고, 토큰 입력창 표시 중 폴링을 멈추는 `state.authPending` 플래그 및 Enter 키 저장 추가.
  - 상태 카드 본문의 `source_stale`/`source_missing`을 한국어("상태 파일 지연"/"상태 파일 없음")로 표시.
- 단위 테스트: **106/106 통과 (`2.465s`)** (외부 URL 없음·`innerHTML` 미사용 포함).
- 실기기 브라우저 확인: SSH 포트 포워딩 대시보드에서 `#sourceFilter` 연속 전환(`전체 → 카메라 → 센서`) 후 표 11건 전부 `센서` 행만 표시, 콘솔 오류 0건 확인.

## Day 5: 통합 테스트 및 최종 검증 (2026-12-21)

- **자동 통합 테스트 (`tests/test_week5_integration.py`, 커밋 `c03df7b`):**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py -v`
  - 결과: **111/111 통과 (`2.924s`)** *(신규 5개 시나리오: 카메라 탐지→DB→API/스냅샷/보존, 센서→알림/stale/중복/통계, 상위 브로커 단절·복구, 상태 원본 장애, 재시작 시 Inbox/센서/업링크 보존)*
- **Orange Pi 실기기 통합 시험 (`2026-12-21 12:22:52 ~ 12:29:35 KST`):**
  - 사전 확인(`12:22:52 KST`): 서비스 5종(`ai`, `monitor`, `recovery`, `gateway`, `backend`) `active`, `events=2361`, `sensor_readings=2117`, `uplink_backlog=1404`

| # | 시나리오 | 시각 (KST) | 주요 확인 명령 / 절차 | 결과 수치 | 판정 |
| --- | --- | --- | --- | --- | --- |
| 1 | 카메라 탐지 → DB → API/스냅샷 | `12:22:52` | `/api/events?source=camera&limit=1`, `/snapshot`, `file` | 최신 `person_detected`(`f284fced-...`, `mqtt_published_at` 기록), 스냅샷 `HTTP 200 image/jpeg 156288B` (`1280×720`) | **합격** |
| 2 | 센서 → 알림 | `12:25:44 ~ 12:25:57` | 2번 mosquitto(`1884`) + `sim_sensor.py --count 8 --spike-at 6 --spike-value 45` | `sensor_readings` `+8`, `sensor_alert` `+1`(쿨다운), 상위 수신 `1`건 | **합격** |
| 3 | 상위 브로커 단절·복구 | `12:25:57 ~ 12:26:23` | `1884` 중지 → 센서 알림 2건+카메라 1건 적재 → 재시작 후 `uplink.enabled: false` 복원 | 중지 중 `uplink: disconnected`, `backlog: 3`, `overall: ok` 유지 → 복구 9초 소진, 상위 수신 `3`건, 중복 `0`건 | **합격** |
| 4 | 로컬 브로커 장애 | `12:26:50 ~ 12:27:25` | `systemctl stop mosquitto` 20초 → `start` | 중지 중 `/api/status` 200 `mqtt: disconnected`, `overall: degraded` → 복구 후 `overall: ok`, `spool_count: 0`, `unpublished_count: 0` | **합격** |
| 5 | 서비스 재시작 | `12:27:25 ~ 12:27:46` | `gateway`, `backend`, `monitor` 순차 `systemctl restart` | 각 4초 내 `active`, `show_status.py` 5종 `active`, DB `(2367, 2127) → (2367, 2127)` 감소 없음 | **합격** |
| 6 | `ai_engine` 강제 종료 | `12:27:46 ~ 12:27:56` | `sudo kill -9 1509` 1회 | 10초 만에 새 PID(`26101`)·새 `instance_id`(`9679b8f17454 → 59fb2601d8c4`)로 `overall: ok` 복구 | **합격** |
| 7 | 재부팅 | `12:27:56 ~ 12:29:35` | `sudo reboot` 1회 (`uptime -s`: `12:28:31`) | 부팅 1분 내 5종 `active`, `GET /` 200, `overall: ok`(`61bbcaa52b34`), DB 보존(`events=2372`, 이전 마지막 행 확인, `sensor_readings=2127`), `env-reboot` `+2` 수집 재개 | **합격** |

- **발견한 문제 및 조치:** 실기기 7개 시나리오 모두 1회 실행으로 통과(추가 코드 수정 불필요).

### 마무리 보완 (2026-12-21)

- `system_monitor/system_status.py`: `uplink_backlog_high` 경고는 `uplink.enabled == true`일 때만 추가하도록 수정(`disabled` 상태에서도 `backlog` 숫자는 정보용으로 그대로 유지).
- 단위·통합 테스트: **112/112 통과** (`tests/test_week5.py`에 `disabled + backlog 1404` 무경고 및 `enabled + backlog 150` 경고 검증 추가).
- 실기기 확인: `edgesentinel-monitor` 재시작 후 `python3 scripts/show_status.py`에서 `uplink_backlog_high` 경고가 사라진 것 확인.
