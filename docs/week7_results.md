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
