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
| GET | `/api/events` | 이벤트 목록 (커서 페이지네이션 + 필터 + 기간) | `limit`(1~200, 기본 50), `event_type`, `class_name`, `source`(`camera`/`sensor`), `zone_id`, `line_id`, `track_id`, `before`, `from`/`to`(지정 시 최대 31일) |
| GET | `/api/events/types` | 기간 내 유형·클래스·출처별 이벤트 건수 집계 | `from`/`to` (기본 최근 24시간, 최대 31일) |
| GET | `/api/events/{event_id}` | 단건 이벤트 상세 (`details`, `snapshot_available`, `published`, `uplinked` 포함) | 없으면 `404` |
| GET | `/api/events/{event_id}/snapshot` | 이벤트 스냅샷 JPEG (`image/jpeg`) | 경로 탈출 차단; 없거나 삭제됨 `404` |
| GET | `/api/sensors` | 센서별 최신 측정값(`MAX(measured_at)`) + `sensors.json` `stale`/`last_seen` + `alert_state` | `sensors.json` 미존재 시 `stale: null`, 옛 DB면 `alert_state: null` |
| GET | `/api/sensors/{sensor_id}/readings` | 센서 측정값 시계열 (시간 오름차순) | `from`/`to`(기본 1시간, 최대 7일), `limit`(1~5000, 기본 1000), `truncated` 반환 |
| GET | `/api/sensors/{sensor_id}/summary` | 차트용 구간 집계(`min`/`max`/`avg`/`count`) | `bucket`(`1m`/`5m`/`1h`), `from`/`to`(기본 1시간, 최대 7일), 버킷 1,500개·행 50,000건 초과 시 `400` |
| GET | `/api/stats` | 특정 날짜(KST) 일일 요약 통계 (`sensor_alerts`, `sensor_alerts_cleared`, 구역·라인 건수, 72시간 기준 `uplink_backlog`·`uplink_expired` 분리) | `date=YYYY-MM-DD` (기본 오늘) |
| GET | `/api/analytics/live` | 실시간 추적·구역·라인 상태 (`analytics.json`) | 파일이 없으면 `200` + `{"available": false}` |
| GET | `/api/analytics/config` | 현재 설정의 이벤트 모드, 구역, 라인 | - |
| GET | `/api/analytics/lines` | 라인 통과 집계 | `from`/`to`(기본 24시간, 최대 31일), `bucket`(`hour`/`day`, `hour`는 최대 7일), `line_id` |
| GET | `/api/analytics/zones` | 구역별 진입·체류·이탈 집계 | `from`/`to`(기본 24시간, 최대 31일), `zone_id` |
| GET | `/api/analytics/preview` | 구역·라인·트랙을 그린 최근 화면 JPEG. `after`를 붙이면 실시간 | 없으면 `404`, 새 화면이 없으면 `204` |

분석 API의 응답 예시는 7절에 있습니다.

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
| `404` | 존재하지 않는 `event_id` 또는 스냅샷 파일 없음/보존 삭제됨/경로 거부, 미리보기 이미지 없음 |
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

## 7. 분석 API (추적·구역·라인)

모든 분석 엔드포인트는 기존 읽기 전용 원칙(`connect_ro`)과 LAN 모드 Bearer 인증을 그대로 따릅니다.

### `GET /api/analytics/live`
`/dev/shm/edgesentinel/analytics.json`을 읽어 실시간 추적·구역·라인 상태를 반환합니다. 파일이 없거나 파싱 불가한 경우 `{"available": false}`(HTTP 200)를 반환합니다.

```json
{
  "available": true,
  "updated_at": "2026-12-21T17:57:24.268+09:00",
  "instance_id": "4b2006d7fbde",
  "mode": "track",
  "fps": 13.9,
  "infer_ms_avg": 57.9,
  "analytics_ms_avg": 0.37,
  "preview_ms": 3.34,
  "tracks": {"person": 2, "car": 0},
  "zones": {"entrance": {"name": "출입구", "occupancy": 0}},
  "lines": {"door": {"name": "출입문", "in": 9, "out": 4}},
  "since": "2026-12-21T17:07:47.319+09:00",
  "stale": false,
  "age_sec": 0.4
}
```

### `GET /api/analytics/config`
현재 백엔드 설정에 로드된 `events.mode`, `analytics.zones`, `analytics.lines`(정규화 좌표 0~1)를 반환합니다.

```json
{
  "mode": "track",
  "zones": [{"id": "entrance", "name": "출입구", "polygon": [[0.25,0.35],[0.65,0.35],[0.65,0.78],[0.25,0.78]], "classes": ["person"], "dwell_sec": 20}],
  "lines": [{"id": "door", "name": "출입문", "points": [[0.5,0.3],[0.5,0.95]], "in_point": [0.75,0.6], "classes": ["person","bicycle"]}]
}
```

### `GET /api/analytics/lines`
- 쿼리: `from`, `to`(기본 최근 24시간, 최대 31일), `bucket=hour|day`(`hour`는 최대 7일, 초과·오류 시 400), `line_id`(선택, 최대 32자).
- 설정에서 삭제된 라인 ID가 DB에 남아 있는 경우 그대로 반환하되 `"known": false`로 표시합니다.
- `details_json` 컬럼이 없는 옛 DB에서는 빈 `totals`/`series`를 200으로 반환합니다.

```json
{
  "from": "2026-12-20T17:57:24.713+09:00",
  "to": "2026-12-21T17:57:24.713+09:00",
  "bucket": "hour",
  "totals": [{"line_id": "door", "direction": "in", "class_name": "person", "count": 10, "known": true}],
  "series": [{"bucket": "2026-12-21T17", "line_id": "door", "in": 9, "out": 4, "known": true}]
}
```

### `GET /api/analytics/zones`
- 쿼리: `from`, `to`(기본 최근 24시간, 최대 31일), `zone_id`(선택, 최대 32자).
- 구역별 `enter`/`dwell`/`exit` 건수와 `zone_exit` 이벤트 기준 `avg_dwell_sec`/`max_dwell_sec`(exit 없으면 `null`)을 반환합니다.

```json
{
  "from": "2026-12-20T17:57:24.745+09:00",
  "to": "2026-12-21T17:57:24.745+09:00",
  "items": [{"zone_id": "entrance", "enter": 79, "dwell": 7, "exit": 0, "avg_dwell_sec": null, "max_dwell_sec": null, "known": true}]
}
```

### `GET /api/analytics/preview`
AI 엔진이 `analytics.preview.interval_sec`(기본 2초)마다 `/dev/shm/edgesentinel/preview.jpg`에 쓰는 화면을 그대로 반환합니다.

- 성공: `200`, `Content-Type: image/jpeg`
- `Cache-Control: no-store`: 브라우저와 중간 서버가 저장하지 않게 함
- `X-Preview-Age-Sec`: 이미지가 만들어진 뒤 지난 시간(초, 소수 1자리). AI 엔진이 멈추면 오래된 이미지가 그대로 나오므로 이 값으로 판단합니다.
- `X-Preview-Id`: 이미지마다 다른 값. 아래 `after`에 넣습니다.
- 이미지가 없으면(미리보기 꺼짐, AI 엔진이 아직 쓰지 않음) `404`

**실시간으로 보기 (`?after=<X-Preview-Id>`)**: 대시보드가 쓰는 방식입니다. 처음에는 `after=0`, 그다음부터는 방금 받은 `X-Preview-Id`를 넣어 이어서 요청합니다.

- `after`와 다른 새 이미지가 생길 때까지 최대 1초 기다렸다가 `200`으로 반환합니다. 그동안 새 이미지가 없으면 본문 없이 `204`입니다.
- 요청이 들어오면 백엔드가 `/dev/shm/edgesentinel/preview.viewer`의 수정 시각을 1초에 한 번까지 갱신합니다. AI 엔진은 이 시각이 5초 이내일 때만 `analytics.preview.live_fps`(기본 초당 10장)로 저장하고, 그 뒤에는 `interval_sec`로 돌아갑니다.
- `after`가 없는 요청은 이 표시를 남기지 않습니다.

```bash
curl -s -D - -o preview.jpg http://127.0.0.1:8000/api/analytics/preview
```

### 이벤트 필터와 통계의 분석 필드
- `GET /api/events`: `zone_id`(문자열, 최대 32자), `line_id`(문자열, 최대 32자), `track_id`(양의 정수)로 거를 수 있습니다. `json_extract(details_json, ...)` 조건으로 필터링하며 기존 커서 페이지네이션(`before`)과 동일하게 동작합니다.
- `GET /api/stats`: `zone_enter`, `zone_dwell`, `zone_exit`, `line_cross`, `line_in`, `line_out` 필드를 포함합니다.
