# EdgeSentinel Read-Only REST API 명세

`backend/`는 SQLite DB를 **읽기 전용(`?mode=ro`)**으로 열어 상태·이벤트·스냅샷·센서·통계를 조회하는 FastAPI 서비스입니다. DB 스키마 변경이나 쓰기는 수행하지 않습니다.

## 1. 접근 제어 및 인증

- **기본 바인딩:** `config/config.yaml`의 `backend.host: "127.0.0.1"`, `port: 8000` (로컬 전용, 인증 없음)
- **LAN 개방 모드 (`host != 127.0.0.1/localhost`):**
  - 환경변수 `EDGESENTINEL_BACKEND_TOKEN` (`backend.token_env`)이 **16자 이상** 설정되어 있어야 기동됩니다(미설정/16자 미만 시 종료 코드 2).
  - `/api/*` 모든 경로(`/api/health` 포함)에 `Authorization: Bearer <token>` 헤더가 필요합니다(`/` 및 정적 파일 경로는 예외).
  - 인증 실패 시 `401 Unauthorized` + `WWW-Authenticate: Bearer`를 반환합니다.

## 2. 공통 규칙

- **시각 형식:** 모든 응답 시각은 KST ISO 8601(`+09:00`)입니다.
  - `events.captured_at`, `sensor_readings.measured_at`: KST ISO 밀리초 (`2026-12-21T11:48:25.676+09:00`)
  - `created_at`, `mqtt_published_at`, `uplink_forwarded_at`, `received_at`: DB의 SQLite UTC `CURRENT_TIMESTAMP`를 KST ISO 초 단위로 변환
- **기간 파라미터 (`from`, `to`):**
  - 반열린 구간 `[from, to)` (`from <= x < to`)으로 비교합니다.
  - 입력 형식: ISO 8601(오프셋 있으면 KST 변환, 없으면 KST 간주) 또는 `YYYY-MM-DD`(`from`은 해당일 `00:00:00.000+09:00`, `to`는 다음날 `00:00:00.000+09:00`).
  - `from >= to`, 최대 기간 초과, 파싱 실패 시 `400 Bad Request`.
- **커서 페이지네이션 (`before`):**
  - 형식: `<captured_at>|<event_id>` (`ORDER BY captured_at DESC, event_id DESC`).
  - 커서에 `+09:00`의 `+` 문자가 포함되므로 **URL 인코딩(`%2B`)해서 전달하는 것을 권장**합니다(서버도 미인코딩 공백→`+` 복원을 보조 지원).

## 3. 엔드포인트 목록

| 메서드 | 경로 | 설명 | 주요 파라미터 / 제한 |
| --- | --- | --- | --- |
| GET | `/` | 오프라인 단일 파일 대시보드 HTML (`backend/static/index.html`) | LAN 토큰 모드에서도 인증 불필요 |
| GET | `/static/*` | 대시보드 정적 파일 서빙 | LAN 토큰 모드에서도 인증 불필요 |
| GET | `/api/health` | 백엔드 생존 및 읽기 전용 DB 연결 여부 | DB 없어도 `200` (`db: "unavailable"`) |
| GET | `/api/status` | 통합 시스템 상태 JSON (`system_status.json` 우선, stale 시 원본 합산) | MQTT 브로커 장애 시에도 동작 |
| GET | `/api/events` | 이벤트 목록 (커서 페이지네이션 + 필터 + 기간) | `limit`(1~200, 기본 50), `event_type`, `class_name`, `source`(`camera`/`sensor`), `before`, `from`/`to`(지정 시 최대 31일) |
| GET | `/api/events/types` | 기간 내 유형·클래스·출처별 이벤트 건수 집계 | `from`/`to` (기본 최근 24시간, 최대 31일) |
| GET | `/api/events/{event_id}` | 단건 이벤트 상세 (`details`, `snapshot_available`, `published`, `uplinked` 포함) | 없으면 `404` |
| GET | `/api/events/{event_id}/snapshot` | 이벤트 스냅샷 JPEG (`image/jpeg`) | 경로 탈출 차단; 없거나 삭제됨 `404` |
| GET | `/api/sensors` | 센서별 최신 측정값(`MAX(measured_at)`) + `sensors.json` `stale`/`last_seen` + `alert_state` | `sensors.json` 미존재 시 `stale: null`, 옛 DB면 `alert_state: null` |
| GET | `/api/sensors/{sensor_id}/readings` | 센서 측정값 시계열 (시간 오름차순) | `from`/`to`(기본 1시간, 최대 7일), `limit`(1~5000, 기본 1000), `truncated` 반환 |
| GET | `/api/sensors/{sensor_id}/summary` | 차트용 구간 집계(`min`/`max`/`avg`/`count`) | `bucket`(`1m`/`5m`/`1h`), `from`/`to`(기본 1시간, 최대 7일), 버킷 1,500개·행 50,000건 초과 시 `400` |
| GET | `/api/stats` | 특정 날짜(KST) 일일 요약 통계 (`sensor_alerts`, `sensor_alerts_cleared`, 72시간 기준 `uplink_backlog`·`uplink_expired` 분리) | `date=YYYY-MM-DD` (기본 오늘) |

## 4. 예시 요청 및 응답 (`curl`)

```bash
# 헬스 체크
curl -s http://127.0.0.1:8000/api/health
# {"status":"ok","db":"ok","time":"2026-12-21T11:33:23+09:00"}

# 최근 이벤트 2건 조회
curl -s 'http://127.0.0.1:8000/api/events?limit=2&source=camera'

# 유형별 건수 (최근 24시간)
curl -s 'http://127.0.0.1:8000/api/events/types'

# 센서 최신 목록 및 1분 요약
curl -s 'http://127.0.0.1:8000/api/sensors'
curl -s 'http://127.0.0.1:8000/api/sensors/env-01/summary?bucket=1m'

# 일일 통계
curl -s 'http://127.0.0.1:8000/api/stats?date=2026-12-21'

# LAN 개방 모드 인증 예시
curl -s -H 'Authorization: Bearer <YOUR_16+_CHAR_TOKEN>' http://<ORANGEPI_IP>:8000/api/status
```

## 5. 오류 코드

| HTTP 상태 | 원인 |
| --- | --- |
| `400` | 잘못된 `before` 커서, 잘못된 `from`/`to`/`date`, 기간 초과, `sensor_id` 형식 위반, 버킷/행 상한 초과 |
| `401` | LAN 개방 모드에서 Bearer 토큰 누락 또는 불일치 |
| `404` | 존재하지 않는 `event_id` 또는 스냅샷 파일 없음/보존 삭제됨/경로 거부 |
| `422` | FastAPI 쿼리 타입·범위 검증 실패 (`limit` 범위 밖, 허용되지 않은 `source` 등) |
| `500` | 예기치 않은 내부 오류 (`{"error": "internal"}`, 상세는 서버 로그에만 기록) |
| `503` | SQLite DB 파일 미존재 또는 읽기 전용 열기 실패 (`{"error": "database_unavailable"}`) |

## 6. SQLite `EXPLAIN QUERY PLAN` 점검 결과

`database/db.py`의 `migrate()`가 생성하는 인덱스로 주요 조회 쿼리가 모두 인덱스를 사용합니다:

| 쿼리 | `EXPLAIN QUERY PLAN` |
| --- | --- |
| 기간 + `event_type` 이벤트 목록 | `SEARCH events USING INDEX idx_events_type (event_type=? AND captured_at>? AND captured_at<?)` |
| 센서별 기간 측정값 조회 | `SEARCH sensor_readings USING INDEX idx_sensor_time (sensor_id=? AND measured_at>? AND measured_at<?)` |
| 날짜별 이벤트 통계 | `SEARCH events USING INDEX idx_events_captured (captured_at>? AND captured_at<?)` |
| 날짜별 센서 리딩 건수 | `SEARCH sensor_readings USING COVERING INDEX idx_sensor_measured (measured_at>? AND measured_at<?)` |
