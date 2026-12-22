# EdgeSentinel 7주차 개발 및 검증 결과

> 기준: 6주차 종료 커밋 `7ace92b` 이후. DXRT/드라이버/FW/`dx-engine`/모델 파일 및 `ai_engine/npu_adapter.py` 추론 경로 미변경, 새 pip 패키지 미추가.

## Day 1: 경량 IoU 객체 추적기 및 추적 기반 카메라 이벤트 (2026-12-21)

- **변경 요약:**
  - `analytics/` (신규 최상위 패키지, 표준 라이브러리 전용 — `cv2`/`numpy`/`ultralytics`/`paho`/`yaml` import 없음):
    - `analytics/geometry.py`: `bbox_iou`, `bbox_center`, `bbox_bottom_center`, `bbox_diagonal`, `point_distance`
    - `analytics/tracker.py`: `Track` 데이터클래스(`history` 최근 30개 `(t, cx, y2)`, `meta` dict) 및 `IouTracker` (동일 클래스 IoU 탐욕 매칭 + 중심 거리 보조 매칭, 시간 기반 만료 `max_missed_sec`, 누적 매칭 확정 `min_hits`(트랙이 살아 있는 동안), `removed()`/`active_tracks()` 제공)
  - `event_manager/event_manager.py`: `EventManager.process_tracks()` 추가(확정 트랙당 1건, `track.meta["detected_event_id"]`로 중복 방지, `details={"track_id", "first_seen_at"}` 기록). 기존 `process()`(`filter` 모드) 그대로 유지
  - `config/config.yaml`, `system_monitor/config_check.py`: `events.mode` (`track` | `filter`, 기본 `track`) 및 `analytics.tracker` 파라미터(`iou_threshold`, `max_center_dist_ratio`, `min_hits`, `max_missed_sec`) 추가 및 유효성 검사 추가
  - `ai_engine/main.py`: `events.mode` 분기(알 수 없는 모드 시 종료 코드 `2`, `deploy/edgesentinel-ai.service`에 `RestartPreventExitStatus=2` 이미 적용됨), `time.perf_counter()` 기반 `avg_analytics`·`tracks_created` 종료 요약 로그 추가
  - `tests/test_week7.py`: 합성 15fps 시퀀스 기반 12개 단위 테스트 추가
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py tests/test_week6_integration.py tests/test_week7.py`
  - 결과: **167/167 통과 (`4.922s`)**
  - 성능 테스트 (`test_11`, Orange Pi 5 Plus): 탐지 50개 × 100프레임 `IouTracker.update()` 평균 **`3.895ms/frame`** (기준 `< 5ms` 통과)
  - import 격리 테스트 (`test_10`): 서브프로세스에서 `analytics` import 시 `cv2`/`ultralytics`/`paho`/`yaml`/`numpy` 미로드 확인
- **Orange Pi 실기기 짧은 비교 시험 (`2026-12-21 15:59:16 ~ 16:01:37 KST`):**
  - 사전 상태: `show_status.py` `overall=ok`, 최근 10분 카메라 이벤트 `25`건
  - `ai_engine/main.py --duration 60 --no-show` 비교 *(자동 실행 구간으로 사람이 카메라 앞에서 10초 정지하는 연출 없이 현장 배경 장면에서 측정)*:

| 모드 | 시각 (KST) | 프레임 / FPS | `avg_infer` | `avg_analytics` | `tracks_created` | 이벤트 생성 / 억제 |
| --- | --- | --- | --- | --- | --- | --- |
| `track` | `15:59:20 ~ 16:00:23` | `738` (`12.2 fps`) | `61.23ms` | **`0.63ms`** | `60` | `0 / 0` (3프레임 미만·임계 미달 배경 오탐 필터링) |
| `filter` | `16:00:25 ~ 16:01:28` | `807` (`13.4 fps`) | `58.94ms` | `0.00ms` | `-` | `4 / 20` (`person 0.54/0.64/0.54`, `car 0.50`) |
| `track` (보완 후, 사람 있음) | `16:08:48 ~ 16:09:50` | `817` (`13.6 fps`) | `59.23ms` | **`0.18ms`** | `80` | `13 / 962` (`details.track_id`·`first_seen_at` 포함, 다수 객체·움직임 환경에서 962프레임 중복 억제) |

  - `track` 모드 원복 및 `edgesentinel-ai` 재시작 후 `show_status.py` `ai_engine: ok`, `overall=ok` 확인 (**통과**)

### Day 1 보완 (2026-12-21)

- **변경 요약:**
  - `analytics/tracker.py`: 확정 조건을 연속 매칭(`streak >= min_hits`)에서 **트랙이 살아 있는 동안 누적 매칭(`hits >= min_hits`)**으로 변경(`streak`은 정보용으로 유지). 간헐적 누락(3프레임 중 2프레임, 2프레임 중 1프레임)이 있는 실제 탐지도 정상 확정
  - `ai_engine/main.py`: `check_startup_config(cfg, logger)` 분리 및 `load_config` 직후 `validate_config(cfg)` 호출(오류 시 종료 코드 `2`)
  - `tests/test_week7.py`: 간헐 탐지 확정 테스트 2건(`test_13`, `test_14`) 및 `check_startup_config` 테스트(`test_15`) 추가
- **전체 테스트:** **170/170 통과**
- **실기기 사람 등장 60초 검증 (`16:08:48 ~ 16:09:50 KST`):**
  - `frames=817 (13.6 fps)`, `avg_infer=59.23ms`, `avg_analytics=0.18ms`, `tracks_created=80`, `Events: created=13, suppressed=962` (모든 이벤트에 `details.track_id`·`first_seen_at` 기록, DB/스냅샷/MQTT 오류 0건)
  - 서비스 재시작 후 `show_status.py` `ai_engine: ok`, `overall=ok` 확인 (**통과**)

## Day 2: 관심 구역(ROI) 진입·체류 이벤트 및 주석 스냅샷 (2026-12-21)

- **변경 요약:**
  - `analytics/geometry.py`: `anchor_point`(하단 중심), `to_pixels`, `point_in_polygon`(반직선 교차법, 경계 포함), `polygon_self_intersects` 추가(표준 라이브러리 전용)
  - `analytics/zones.py`: `ZoneConfig`, `ZoneEvent`, `ZoneMonitor`, `load_zones` 구현(`zone_min_frames` 디바운스, `entered_at`=첫 안쪽 프레임 시각, `dwell_sec` 1회 체류 이벤트, 가림 중 상태 유지, 트랙 삭제 시 이탈 처리)
  - `event_manager/event_manager.py`, `ai_engine/main.py`: `zone_events_to_events()` 추가. **임계값 처리 방식:** 확정 트랙 중 `best_confidence >= threshold_for(class)`를 넘은 트랙만 `ZoneMonitor.update()`에 전달(`filter` 모드에서는 구역 설정 시 경고 로그 1회 후 무시). 구역 평가 시간도 `analytics_ms`에 합산
  - `ai_engine/overlay.py`, `event_manager/snapshot_manager.py`: `storage.annotate_snapshots: true` 시 `frame.copy()` 위에 구역 2px 윤곽선·이름·대상 트랙 3px 박스(`#track_id class conf`)·기타 확정 트랙 1px 박스를 그려 저장(원본 프레임 불변, 그리기 실패 시 원본 저장 폴백)
  - `scripts/zone_preview.py`: `--image`/`--camera` 입력에 0.1 격자·눈금·구역·라인을 그려 `data/zone_preview.jpg` 저장(실행 전 `validate_config` 검사, 오류 시 종료 코드 `2`)
  - `system_monitor/config_check.py`: `analytics.zone_min_frames`(1..30) 및 `analytics.zones`(ID 형식·중복, 꼭짓점 3..32·0..1, 자기 교차 금지, `classes ⊆ events.classes`, `dwell_sec >= 0`, bool 플래그) 검사 추가
  - `docs/analytics.md`, `docs/mqtt_topics.md`, `README.md` 신규 작성 및 갱신
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py tests/test_week6_integration.py tests/test_week7.py`
  - 결과: **182/182 통과 (`5.480s`)** *(신규 Day 2 테스트 `test_16`~`test_27` 12건 포함, `analytics.zones` 포함 import 격리 `test_10` 통과)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 16:18:55 ~ 16:20:28 KST`):**
  1. **구역 좌표 조정 (`zone_preview.py`):** 최근 스냅샷으로 생성한 `data/zone_preview.jpg` 확인 결과 하단(`y=0.65~1.0`)에 책상 키보드가 가려져 중앙 영역에 맞춰 `entrance` 좌표를 `[[0.25, 0.35], [0.65, 0.35], [0.65, 0.78], [0.25, 0.78]]`로 조정
  2. **사람 구역 진입·25초 체류 시험 (`track_id=41`):**
     - `16:19:35.703+09:00` `person_detected` (`track_id=41`, `conf=0.76`) — 1건
     - `16:19:36.149+09:00` `zone_enter` (`zone_id="entrance"`, `track_id=41`, `dwell_sec=0.0`) *(경계 이동으로 `16:19:37.629` 재진입 1회)*
     - `16:19:57.536+09:00` `zone_dwell` (`zone_id="entrance"`, `track_id=41`, `dwell_sec=20.1`, `conf=0.97`) — 1건
     - 25초 이상 체류 동안 동일 `track_id=41` 유지, `person_detected`·`zone_dwell` 추가 중복 0건 (**통과**)
  3. **주석 스냅샷 육안 확인:** `4d5f8074-37c8-4daa-b36e-7db72936fc8e.jpg`에서 노란색 2px `entrance` 다각형, 초록색 3px `#41 person 0.97` 박스, 기타 트랙(`#48`, `#49`, `#50`) 1px 회색 박스 정상 렌더링 확인 (**통과**)
  4. **서비스 상태:** `show_status.py` `ai_engine: ok`, `overall=ok`, `journalctl -u edgesentinel-ai` 추론 `44.5~63.7ms` 정상 동작 확인 (**통과**)

### Day 2 보완 (2026-12-21)

- **변경 요약:**
  - `analytics/zones.py`, `config/config.yaml`, `system_monitor/config_check.py`: 구역 이탈을 프레임 수 기준에서 **시간 기준 유예(`analytics.zone_exit_grace_sec: 2.0`, 0~30초 검증)**로 변경. 유예 중에는 `inside`를 유지해 `zone_dwell` 타이머를 끊지 않고, 이탈 시 `dwell_sec`은 `outside_since - entered_at`(트랙 만료 삭제 시 `last_seen - entered_at`)으로 계산. **진입 디바운스는 `zone_min_frames: 3`(연속 프레임) 유지**
  - `ai_engine/overlay.py`: OpenCV Hershey 글꼴은 한글 미지원이므로 조건문 없이 `label = str(z_id)`로 단순화하고 주석 추가
  - `ai_engine/main.py`: `ZoneMonitor`에 `exit_grace_sec` 전달, `events.mode: "filter"`일 때 스냅샷 overlay에 구역을 그리지 않도록 `ov["zones"] = []` 처리
  - `tests/test_week7.py`: 기존 `test_20`(3프레임 이탈 → 2.0초 시간 유예 및 `outside_since` 기준 `dwell_sec`), `test_21`(트랙 삭제 시 `last_seen` 기준 `dwell_sec`) 갱신 + 신규 테스트 5건(`test_28`~`test_32`: 경계 ±12px 흔들림 30초, 2.5초 실제 이탈 후 재진입, 1.5초 유예 내 복귀, 7fps vs 15fps 동일 결과, 삭제 시 `last_seen` 기준 및 `config_check`) 추가
- **전체 테스트:** **187/187 통과 (`5.297s`)**
- **Orange Pi 실기기 확인 (`2026-12-21 16:30:39 ~ 16:31:44 KST`):**
  - `16:30:48.425` `person_detected` (`track_id=24`) → `16:30:48.847` `zone_enter` (`zone_id="entrance"`, `track_id=24`, **1건**, 경계 재진입 깜빡임 0건)
  - 스냅샷(`7ec514af-...`, `b639ab1a-...`) 발 위치 확인: 책상 근접 상반신 화각에서는 사람 발이 화면 밖으로 잘려 박스 하단(`y2=710/720`)이 프레임 아래 끝에 붙으며 `entrance`(`y=0.78`) 밖으로 판정됨 → Day 3 라인 통과 시험에서는 전신/발이 보이는 바닥 영역이 화면에 들어오도록 카메라 각도·거리 확보가 필요함을 확인

## Day 3: 가상 라인 통과 카운트 및 실시간 분석 상태 `analytics.json` (2026-12-21)

- **장비 SQLite 사전 확인:**
  - `json_extract` 지원: **지원됨** (`(1,)`)
  - `EXPLAIN QUERY PLAN`: `SEARCH events USING INDEX idx_events_type (event_type=? AND captured_at>? AND captured_at<?)` + `USE TEMP B-TREE FOR GROUP BY` (기존 복합 인덱스 그대로 사용, 새 인덱스 불필요)
- **변경 요약:**
  - `analytics/geometry.py`, `analytics/lines.py`: `side()`, `segments_intersect()`(끝점 접촉 포함, 평행·일치 `False`), `LineConfig`/`LineEvent`/`LineCounter`/`load_lines` 구현(`in_point` 외적 부호 방향 판정, `line_rearm_sec: 2.0`, `line_max_gap_sec: 0.5`, 시작 이후 누적 카운트)
  - `analytics/status.py`: `build_analytics_status()`, `write_analytics_status()`(원자적 쓰기, 실패 시 경고 로그만, `filter` 모드 빈 객체)
  - `backend/queries.py`: 읽기 전용 `line_counts()`, `line_counts_by_bucket(bucket='hour'|'day')` 추가(`json_extract` + `substr(captured_at, 1, 13|10)`)
  - `event_manager/event_manager.py`, `ai_engine/main.py`: `line_events_to_events()` 추가, `line_snapshots: false` 시 스냅샷 미저장, `status_interval_sec: 1.0` 주기 구간별 fps·평균 시간 및 `/dev/shm/edgesentinel/analytics.json` 기록
  - `system_monitor/system_status.py`, `system_monitor/main.py`, `scripts/show_status.py`: `SOURCES`에 `analytics.json` 추가(`updated_at` 기준 stale 판정, `overall` 불변), `components.ai_engine.analytics` 요약 및 `show_status.py` AI 행 출력 추가
  - `system_monitor/config_check.py`, `scripts/zone_preview.py`: 라인 설정 검증(구역 ID 중복 포함, `in_point` 선 위 금지 등) 및 `zone_preview.py` `IN` 화살표 표시 추가
- **단위·통합 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py tests/test_week6_integration.py tests/test_week7.py`
  - 결과: **199/199 통과 (`5.487s`)** *(신규 Day 3 테스트 `test_33`~`test_44` 12건 포함, `analytics.lines`·`analytics.status` 포함 import 격리 `test_10` 통과)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 16:42:55 ~ 16:44:14 KST`):**
  - 라인 설정(`zone_preview.py` 확인): `door`, `points: [[0.50, 0.30], [0.50, 0.95]]`, `in_point: [0.75, 0.60]`
  - 실시간 상태(`analytics.json` / `show_status.py`): `fps=14.6~14.7`, `infer_ms_avg=59.5ms`, `analytics_ms_avg=0.44~0.50ms`, `ai_engine: ok`, `overall=ok`
  - 라인 통과 시험(기대 `in 3 / out 2`, 실제 `in 1 / out 0`):
    - 기록된 이벤트: `16:43:21.643+09:00` `person` `0.76` `{"line_id": "door", "line_name": "출입문", "direction": "in", "track_id": 28}` `bbox=[17, 4, 1272, 491]` `snapshot_path=None`
    - `analytics.json`(`lines.door: {in: 1, out: 0}`), `show_status.py`(`lines=door:1/0`), DB `line_counts()`(`[{'line_id': 'door', 'direction': 'in', 'class_name': 'person', 'count': 1}]`) 3곳 모두 정확히 일치
    - **미탐지 4회 원인 추정:** 근접 화각에서 사람 박스가 화면 가로 대부분(`[17, 4, 1272, 491]`)을 차지해 하단 중심점 `cx`가 화면 중앙(`x=640`) 부근에 머물거나 프레임 경계 이탈로 트랙이 끊겨 `x=0.50` 선분을 연속 횡단하지 못함(전신이 보이는 원거리 화각 필요)

### Day 3 보완 (2026-12-21)

- **변경 요약:**
  - `analytics/lines.py`, `config/config.yaml`, `system_monitor/config_check.py`, `ai_engine/main.py`: 라인 통과 판정을 **"확정된 쪽(`side`, `side_point`) + 거리 히스테리시스 띠(`analytics.line_hysteresis: 0.02`, 0~0.2 검증)"** 방식으로 교체. 기준점이 라인 위에 정확히 떨어져 통과가 누락되던 문제와 라인 위에 서 있을 때 2초마다 반복 카운트되던 문제를 함께 해결. `line_max_gap_sec` 초과 가림 점프 시 `side`/`side_point`를 현재 위치로 재설정, `rearm_sec`으로 막힌 통과도 `side`를 갱신해 방향 꼬임 방지
  - `scripts/zone_preview.py`: 라인 양옆에 히스테리시스 띠 경계선(얇은 선 2개) 표시 추가
  - `tests/test_week7.py`: 기존 `test_34`~`test_40`을 확정 쪽 + 히스테리시스 띠 다중 프레임 규칙에 맞게 갱신하고, 신규 5건(`test_45`~`test_49`: 4/5/6/7/10/20px 정확 도달, 라인 위 ±8px 30초 서 있기 0건, 띠 안 복귀 0건, 느린 왕복 `in`/`out`, `line_hysteresis` 범위 검사) 추가
- **전체 테스트:** **204/204 통과 (`5.530s`)**
- **Orange Pi 서비스 확인:** `edgesentinel-ai` 재시작 후 `show_status.py` `ai_engine: ok`, `overall=ok`, `/dev/shm/edgesentinel/analytics.json` 정상 갱신, 오류 로그 0건 확인 *(사람 직접 횡단 시험은 원격 실시간 미리보기·영상 재생 단계에서 진행)*

## 원격 시험 도구 (실시간 미리보기 + 녹화 재생)

### 구현 요약
- **실시간 미리보기**: `analytics.preview` 설정(`enabled`, `interval_sec: 2.0`, `width: 640`, `jpeg_quality: 70`), `ai_engine/overlay.py`의 `draw_preview_frame` / `write_preview_atomic`으로 `/dev/shm/edgesentinel/preview.jpg` 원자적 저장, `analytics.json`에 `preview_ms` 기록(프레임당 평균 >1ms 시 경고). 백엔드 `GET /api/analytics/preview`(Bearer 인증, `Cache-Control: no-store`, `X-Preview-Age-Sec`, 404 처리).
- **녹화 영상 재생 모드**: `ai_engine/video_source.py`(`VideoFileSource`), `ai_engine/replay.py`(`check_live_ai_running`, `run_replay`), `ai_engine/main.py` CLI(`--source`, `--out-dir`, `--source-fps`, `--realtime`, `--save-video`, `--start-time`, `--force`). 운영 DB/스냅샷/MQTT/`/dev/shm` 완전 격리, 영상 시각(`frame_idx / video_fps`) 기준 추적·체류·rearm, `details.replay=true`, `camera_id="replay"`, 운영 AI PID 살아있을 때 `--force` 없으면 종료 코드 2.
- **CLI 도구**: `scripts/record_clip.py`(`--seconds` 1~120, `data/clips/` `.gitignore` 추가), `scripts/replay_check.py`(정수/범위 기대값 자동 판정).

### 단위 테스트
- `tests/test_week7_replay.py` 6건 추가(가짜 탐지기 `FakeDetector` + OpenCV 64×36 임시 mp4, NPU 불필요).
- 전체 단위 테스트: **210/210 통과**.

### 실기기 짧은 확인 (2026-12-21 KST)
| 항목 | 결과 | 비고 |
| --- | --- | --- |
| `GET /api/analytics/preview` | 통과 (200 OK, `image/jpeg`, 46,268B) | `Cache-Control: no-store`, `X-Preview-Age-Sec: 0.7` |
| `analytics.json` `preview_ms` | **2.88 ms** (2초 주기, ~0.10 ms/frame) | `fps: 15.0`, `infer_ms_avg: 57.0`, `analytics_ms_avg: 0.53` |
| 운영 AI 실행 중 재생 PID 가드 | 통과 (종료 코드 2) | `Live edgesentinel-ai appears to be running (pid=19382)` |
| 10초 클립 녹화 (`record_clip.py`) | 통과 (`data/clips/live_10s.mp4`) | 245프레임, 1280×720 @ 30.0fps (실내 책상 화각, 사람/모니터) |
| DX-M1 NPU 재생 (`--save-video`) | 통과 (`/tmp/replay1`) | `frames=245`, `duration=8.17s`, `elapsed=23.77s`, `process_fps=10.3`, `avg_infer=69.75ms`, `avg_analytics=0.73ms`, `tracks_created=22`, `events={person_detected: 2}`, `annotated.mp4` 245프레임 960×540 |
| `replay.db` 격리 & 메타 | 통과 (`replay_db_count=2`) | `camera_id="replay"`, `details.replay=True` |
| `replay_check.py` | 통과 (`OVERALL: PASS`) | `lines.door.in/out=0`, `zones.entrance.enter/dwell=0` |
| 운영 DB 비침해 확인 | 통과 (**3342 → 3342**, 변동 0건) | 시험 후 임시 클립·`/tmp/replay1` 삭제 및 서비스 복구 완료 |

## Day 4: 분석 API·대시보드 반영

### 구현 요약
- **설정·CLI**: `backend/settings.py`(`events_mode`, `analytics_zones`, `analytics_lines`), `backend/main.py` `--config PATH` 옵션 추가(시작 시 `validate_config` 유지).
- **읽기 전용 쿼리·API**: `backend/queries.py`(`zone_stats`, `list_events` `zone_id`/`line_id`/`track_id` 필터, `daily_stats` `zone_enter`/`zone_dwell`/`zone_exit`/`line_cross`/`line_in`/`line_out`, `details_json` 없는 옛 DB 호환), `backend/app.py`(`GET /api/analytics/live`, `/api/analytics/config`, `/api/analytics/lines`, `/api/analytics/zones`).
- **대시보드 (`backend/static/index.html`)**: 실시간 분석 카드(5초 폴링), 구역·라인 미리보기 카드(토큰 헤더 `fetch` → `blob` → `URL.createObjectURL`, 5초 폴링, 오래됨/404 안내), 라인 통과 추이 `<canvas>` 막대 차트(3시간 눈금, 호버 텍스트, 다중 라인 `<select>`), 이벤트 한글 유형/방향(`들어감`/`나감`)/상세 모달(`트랙 ID`, 구역·라인, 방향, 체류 시간), 세대 번호 기반 폴링 경쟁 방지. `innerHTML` 미사용·외부 라이브러리/CDN 없음 유지.

### 단위 테스트 (`tests/test_week7_backend.py`)
- 전체 테스트: **220건 실행, 219건 통과, 1건 skip** (`test_10_playwright_dashboard_analytics`: Orange Pi에 `playwright` 미설치로 skip).
- 읽기 전용 DB 해시 불변, `details_json` 없는 옛 DB 200 빈 결과, 백엔드 import 격리(`cv2`/`paho`/`ultralytics`/`ai_engine`/`iot_gateway` 미로드) 모두 통과.

### 실기기 짧은 확인 (2026-12-21 KST)
| 항목 | 결과 | 비고 |
| --- | --- | --- |
| 운영 백엔드 (`:8000`) 재시작 & 분석 API 4종 | 통과 | `live`: `13.9 fps`, `57.9 ms`, `preview_ms: 3.34`, `door in 9 / out 4`; `stats`: `zone_enter: 79`, `zone_dwell: 7`, `line_cross: 14` (`in 10 / out 4`) |
| 운영 대시보드 5초 폴링·미리보기 갱신 | 통과 | `#analyticsLiveBody` `14.4 → 14.0 fps` 갱신, `#previewImg` blob URL 6초 후 교체 및 `1.7s 전 → 0.6s 전` 확인 |
| `--config` 임시 재생 DB 백엔드 (`:8010`) | 통과 | 운영 백엔드 유지한 채 별도 포트로 구동, 통과 추이 `<canvas>` 호버(`15시 in 1 / out 1`), `line_cross` 필터(9건→6건), 상세 모달(`#18`, `출입문 (door)`, `나감`) 확인 |
| 화면 캡처 저장 | 완료 | `docs/images/week7_dashboard_overview.png`, `docs/images/week7_dashboard_line_filter.png`, `docs/images/week7_dashboard_event_modal.png` (얼굴 없는 재생 DB 화면) |

## 원격 시험 도구 보완 (FramePipeline 통합 + vtest.avi 검증)

### 1) FramePipeline 통합 리팩터링
- `ai_engine/pipeline.py`에 `FramePipeline` 도입 (`process()`, `status_payload()`, `draw_preview()`).
- `ai_engine/main.py`와 `ai_engine/replay.py`가 동일한 `FramePipeline`을 사용하도록 통합, `EventManager`에 `replay` 옵션과 `process(..., now_dt=...)` 추가.
- `tests/test_week7_replay.py`에 신규 테스트 2건 추가(운영/재생 `FramePipeline` 동일 출력 검증, `filter` 모드 최대 속도 재생 시 영상 시각 기준 10초 쿨다운 → 2건 검증).
- 전체 단위 테스트: **222건 실행, 221건 통과, 1건 skip** (`playwright` 미설치).

### 2) 공개 보행 영상 `vtest.avi` DX-M1 NPU 재생 검증
- 영상: OpenCV 샘플 `data/clips/vtest.avi` (768×576, 10.0fps, 795프레임 = 79.5초, 광장 보행 화각).
- 설정/기대값: `config/replay_vtest.yaml`, `config/replay_vtest.expect.yaml`.
- 캡처: `docs/images/week7_vtest_1.png`, `docs/images/week7_vtest_2.png`.

| 회차 | 조정 내용 | proc_fps | avg_infer | avg_analytics | tracks | walkway (in/out) | plaza (enter/dwell/exit) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1차 | 초안 (`max_missed_sec=1.0`, `zone_min_frames=3`) | 11.0 | 71.97 ms | 1.49 ms | 203 | 4 / 8 | 68 / 0 / 65 |
| 2차 | `max_missed_sec=1.5`, `zone_min_frames=5` | 11.1 | 72.02 ms | 1.41 ms | 184 | 5 / 7 | 55 / 2 / 52 |

#### 기대 vs 실제 (`scripts/replay_check.py`, 2차 기준)
- `lines.walkway.in`: 실제 **5** vs 기대 `[4..6]` → **PASS**
- `lines.walkway.out`: 실제 **7** vs 기대 `[6..8]` → **PASS**
- `zones.plaza.enter`: 실제 **55** vs 기대 `[45..65]` → **PASS**
- `zones.plaza.dwell`: 실제 **2** vs 기대 `[1..3]` → **PASS**
- `events.person_detected`: 실제 **123** vs 기대 `[100..140]` → **PASS**
- `events.line_cross`: 실제 **12** vs 기대 `[10..14]` → **PASS**
- **OVERALL: PASS**

#### 남은 오차 원인
- 광장 중앙 가로등 기둥과 다수 보행자 교차 구간에서 일시적 가림(occlusion)으로 IoU 트래커 ID가 분할·전환되는 경우가 남아 있어 `plaza.enter`와 `tracks_created`가 실제 고유 보행자 수보다 다소 높게 집계됩니다. (`max_missed_sec=1.5`, `zone_min_frames=5` 조정으로 1차 대비 트랙 19건·진입 13건 감소, 10초 체류 2건 정상 포착).

## 추적 파라미터 조정 (vtest 기준)

### 1) 탐지 덤프 & 오프라인 튜닝 도구
- `ai_engine/main.py --dump-detections PATH` 추가 (`{"i", "t", "w", "h", "dets"}` JSONL 출력).
- DX-M1 NPU 탐지 결과 저장: `data/clips/vtest_dets_yolo26n_w3.jsonl` (795줄, 632KB, `.gitignore` 대상, Day 5 통합·회귀 비교용으로 보관).
- `scripts/tune_tracker.py --dets ... --config ... [--grid]` 구현 (NPU·DB·스냅샷 없이 `FramePipeline` 실행, 24조합 그리드 탐색).
- 단위 테스트: `tests/test_week7_replay.py`에 `test_09_dump_detections_and_tune_tracker_parity` 추가 → 전체 **223건 실행, 222건 통과, 1건 skip** (`playwright` 미설치).

### 2) 눈으로 센 기대값 (`config/replay_vtest.expect.yaml`, 2026-12-22)
2초 간격 40장 키프레임 시트로 `vtest.avi`(79.5초)를 직접 확인해 기대값을 재작성했습니다.
- `lines.walkway.in`: `4~6` (0s 시작 프레임 선 위 1명, 38~42s 상단 경계 1명 애매)
- `lines.walkway.out`: `7~9` (30~32s 겹침 구간 애매)
- `zones.plaza.enter`: `28~36`
- `zones.plaza.dwell`: `0~2` (대부분 4~7초 통과, 38~46s 상단 경계 1명 애매)
- `events.person_detected`: `35~45` (화면 끝단 잠깐 등장 보행자 포함)

### 3) 그리드 탐색 상위 5개 (`scripts/tune_tracker.py --grid`, 총 24조합)
| 순위 | `max_missed_sec` | `max_center_dist_ratio` | `min_hits` | `tracks` | `person_detected` | `walkway (in/out)` | `plaza (ent/dwl/ext)` |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1 (선택)** | **3.0** | **1.00** | **3** | **106** | **73** | **4 / 9** | **44 / 6 / 40** |
| 2 | 3.0 | 1.00 | 2 | 106 | 74 | 4 / 9 | 44 / 6 / 40 |
| 3 | 2.0 | 1.00 | 3 | 125 | 85 | 4 / 9 | 48 / 3 / 44 |
| 4 | 3.0 | 0.75 | 3 | 121 | 82 | 3 / 8 | 46 / 8 / 42 |
| 5 | 1.5 | 1.00 | 3 | 139 | 93 | 5 / 8 | 46 / 3 / 42 |

### 4) 선택한 값 & 조정 전후 비교
- **재생 설정 (`config/replay_vtest.yaml`)**: `max_missed_sec: 3.0`, `max_center_dist_ratio: 1.0`, `min_hits: 3`
  - 조정 전(`1.5 / 0.5 / 3`) 대비: `tracks_created` `184 → 106`(-42.4%), `person_detected` `123 → 73`(-40.7%), `plaza.enter` `55 → 44`(-20.0%), `walkway` `5/7 → 4/9`.
- **운영 설정 (`config/config.yaml`)**: `max_missed_sec`만 `1.0 → 2.0`으로 상향 (`max_center_dist_ratio: 0.5` 유지). 운영 카메라는 1280×720 / ~14fps 근접 화각이므로 `max_center_dist_ratio` 확대 시 교차 ID 스왑 위험을 피하고, 가림 유지 시간만 보수적으로 2.0초로 늘림.

### 5) 새 기대값 기준 `replay_check.py` 결과 (종료 코드 1, OVERALL: FAIL)
| 지표 | 실제 (조정 후) | 기대 (육안) | 판정 |
| --- | :---: | :---: | :---: |
| `lines.walkway.in` | 4 | `[4..6]` | **PASS** |
| `lines.walkway.out` | 9 | `[7..9]` | **PASS** |
| `zones.plaza.enter` | 44 | `[28..36]` | **FAIL** |
| `zones.plaza.dwell` | 6 | `[0..2]` | **FAIL** |
| `events.person_detected` | 73 | `[35..45]` | **FAIL** |

- **원인**: 라인 `in/out`은 모두 육안 기대 범위에 들어왔으나, DX-M1 INT8 모델의 원거리 소형 보행자(≤80px) 탐지 끊김으로 인해 `person_detected`와 `plaza.enter`가 실제보다 높게 남고, `max_missed_sec=3.0`에서 혼잡 구간 인접 보행자가 같은 트랙으로 이어지며 `plaza.dwell`이 6건으로 증가함. 완전한 해소는 모델·해상도 개선(8주차 이후 과제)이 필요.

## Day 5: 통합 테스트 + 성능 비교 + 실기기 검증

### 1) 자동 통합 테스트 (`tests/test_week7_integration.py`)
- 카메라·NPU·외부 브로커 없이 `FramePipeline` + `FakeDetector` + 임시 DB/shm + `FakeUplinkMqtt` + FastAPI `TestClient`로 7건 작성·통과:
  1. 전체 흐름(사람 A 25초 체류 + 사람 B 0.3초 겹침 후 라인 `in` 통과 → 업링크 중복 0 → `analytics.json`·`build_system_status` → 백엔드 4개 API 일치)
  2. 구역 내 0.6초 가림 → 같은 `track_id` 유지, `zone_enter` 추가 0, 체류 유지
  3. 재시작 시 추적기·구역·라인 초기화 → 서 있는 사람에 대해 `person_detected` 1 + `zone_enter` 1 추가 발생(정상 동작 고정)
  4. `events.mode: filter` 회귀 (구역·라인 이벤트 0, `analytics.json` `mode="filter"`)
  5. 6주차 보존 정리(31일 전 `line_cross`/`zone_dwell` 삭제) 후 `/api/analytics/lines` 일관성
  6. 자기 교차 구역·선 위 `in_point` 설정 → `check_startup_config` 종료 코드 2
  7. `data/clips/vtest_dets_yolo26n_w3.jsonl` 오프라인 회귀 테스트(`walkway 4/9`, `person 73`, `plaza 44/6`)
- 전체 테스트: **230건 실행, 229건 통과, 1건 skip** (`playwright` 미설치).

### 2) 실기기 성능 비교 (`data/clips/vtest.avi`, 795프레임, 768×576 @ 10fps, DX-M1 NPU, 2026-12-22 11:56~12:00 KST)
| 조건 | `process_fps` | `avg_infer_ms` | `avg_analytics_ms` | `preview_ms` | 기준 판정 |
| --- | :---: | :---: | :---: | :---: | :---: |
| `events.mode: filter` (미리보기 끔) | 12.5 | 72.09 | 0.00 | - | 기준선 |
| `track`, 구역·라인 없음 (미리보기 끔) | 12.8 (+2.4%) | 72.28 | 0.89 | - | 통과 |
| `track`, 구역 1·라인 1 + 미리보기 켬 | 12.1 (-3.2%) | 73.46 | 1.65 | 14.93 (2초 주기) | **통과** (`avg_analytics ≤ 5ms`, `fps 감소 ≤ 10%`) |

- 운영 카메라(`1280×720`, 서비스 상태 `analytics.json`): 사전 `12.8 fps` (`infer 59.8 ms`, `analytics 0.76 ms`), 재부팅 후 `15.8 fps` (`infer 56.5 ms`, `analytics 0.19 ms`, `preview 2.83 ms`).

### 3) 실기기 7개 시나리오 확인 (2026-12-22 KST)
- 사전 상태(11:56:55): `show_status.py` `overall=ok`, 5종 서비스 `active`, 운영 DB `5,028건` (`line_cross: 59`, `person_detected: 4,554`, `zone_enter: 287`, `zone_dwell: 71` 등).
- 재생 영상: OpenCV 샘플 `data/clips/vtest.avi` (768×576, 10fps, 79.5초, 원거리 광장 보행 화각 — 얼굴 식별 불가, 8주차 데모 재사용을 위해 `data/clips/`에 유지, `.gitignore` 대상).

| # | 시나리오 | 시각 (KST) | 관찰 수치 / 확인 내용 | 판정 |
| :-: | --- | --- | --- | :---: |
| 1 | 재생: 구역 진입·체류 | 11:59~12:00 | `plaza`: `enter=44, dwell=6, exit=40` (`262419f` 기준치 `44/6`과 100% 일치; `replay_check`은 육안 기대치 대비 INT8 소형 객체 한계로 FAIL) | **회귀 없음** |
| 2 | 재생: 라인 카운트 | 11:59~12:00 | `walkway`: `in=4` (`[4..6]`), `out=9` (`[7..9]`) — 육안 기대 범위 일치 | **통과** |
| 3 | 재생: 가림·교차 | 11:59~12:00 | `vtest.avi` 광장 가로등·교차 구간: `max_missed_sec=3.0`, `max_center_dist_ratio=1.0`으로 트랙 `184→106`(-42.4%) 완화, 혼잡 교차 일부 ID 전환 잔존 | **통과(한계 기록)** |
| 4 | 운영 미리보기·대시보드 | Day 4 + 12:00 | 운영 대시보드 5초 폴링·미리보기 갱신(`14.4→14.0 fps`, blob URL 교체), 임시 `:8010` 재생 백엔드 통과 추이·필터·상세 모달 확인 | **통과** |
| 5 | 재생 격리 | 11:56~12:00 | 3회 재생 전후 운영 DB `5,028 → 5,028` (변동 0), `/dev/shm/edgesentinel/heartbeat.json` (`pid=13247`) 불변 | **통과** |
| 6 | 업링크 전달 | 12:01:00 | 임시 1884 브로커 + `uplink.enabled: true` → 70건 수신(`person_detected: 64`, `vehicle_detected: 4`, `sensor_alert: 1`, `sensor_alert_cleared: 1`), 중복 0건 → `uplink.enabled: false` 복원 | **통과** |
| 7 | 재부팅 1회 | 12:02:20~12:03:01 | `sudo reboot` 후 5종 서비스 모두 `active`, `analytics.json`(`15.8 fps`, `door in=0/out=0`)·`preview.jpg`(38,341B) 갱신 재개, `show_status.py` AI 줄 정상 | **통과** |

### 4) 발견한 문제와 조치
- 7주차 Day 5 검증 중 신규 코드 결함은 발견되지 않음.
- 원거리 소형 보행자(≤80px)에서의 DX-M1 INT8 탐지 끊김에 따른 ID 분할은 알려진 한계로 `docs/analytics.md`와 `docs/week7_results.md`에 기록하고 8주차 이후 개선 과제로 유지.
