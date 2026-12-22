# EdgeSentinel 객체 추적 및 관심 구역(ROI) 분석 가이드

## 1. 좌표계 및 판정 기준점

- **정규화 좌표계 (`0.0 ~ 1.0`):**
  - `config/config.yaml`의 구역(`analytics.zones[].polygon`) 좌표는 프레임 해상도에 독립적인 `[x, y]` 비율(`0.0 ~ 1.0`)로 지정합니다.
  - `x=0.0`은 왼쪽 끝, `x=1.0`은 오른쪽 끝, `y=0.0`은 위쪽 끝, **`y=1.0`은 아래쪽 끝(`y`는 아래로 증가)**입니다.
  - 매 프레임 `frame.shape`로 픽셀 좌표로 변환하므로 카메라 해상도가 바뀌어도 설정을 고칠 필요가 없습니다.
- **판정 기준점 (`anchor_point`):**
  - 바운딩 박스의 **하단 중심점** `((x1 + x2) / 2, y2)`을 사용합니다(사람 발 위치 기준).
  - 점-다각형 판정(`point_in_polygon`)은 반직선 교차법(ray casting)이며, 다각형 변·꼭짓점 위는 안쪽으로 취급합니다.

## 2. 객체 추적기 (`analytics/tracker.py`)

- `IouTracker`는 표준 라이브러리만 사용하는 경량 추적기입니다(`cv2`/`numpy`/`ultralytics`/`paho`/`yaml` 미사용).
- 동일 클래스끼리 IoU 탐욕 매칭(`iou_threshold: 0.3`) 후, 남은 객체는 중심 거리 보조 매칭(`max_center_dist_ratio: 0.5` × 대각선 길이)을 수행합니다.
- 트랙이 살아 있는 동안(`now - last_seen <= max_missed_sec`) **누적 매칭 수 `hits >= min_hits`(기본 3)**에 도달하면 확정(`confirmed=True`)됩니다.
- `events.mode: "track"`일 때 확정 객체당 `person_detected`/`vehicle_detected` 1건을 생성하며, `filter` 모드로 되돌리면 기존 `EventFilter`로 동작합니다(`filter` 모드에서는 `analytics.zones`를 경고 로그 1회 후 무시).

## 3. 관심 구역(ROI) 진입·체류·이탈 규칙 (`analytics/zones.py`)

- **임계값 적용 방식:** 확정 트랙 중 `best_confidence >= threshold_for(class)`를 충족한 트랙만 `ZoneMonitor.update()`에 전달합니다.
- **진입 (`zone_enter`):** 기준점이 구역 안쪽에 `analytics.zone_min_frames`(기본 3) 프레임 연속 위치하면 `inside`로 확정하고 `zone_enter` 1건을 생성합니다(`entered_at`은 확정 시각이 아니라 **처음 안쪽에 들어온 프레임 시각**). 서비스 시작 시 이미 구역 안에 서 있는 트랙도 동일하게 진입으로 처리합니다.
- **체류 (`zone_dwell`):** `inside` 상태에서 `now - entered_at >= dwell_sec`에 도달하면 트랙·구역당 1회 `zone_dwell`을 생성합니다(`dwell_sec: 0`이면 비활성).
- **이탈 (`zone_exit`, 시간 기준 유예):** 진입 디바운스는 `zone_min_frames`(기본 3프레임 연속)를 유지하고, 이탈은 fps 변화와 경계 흔들림에 강한 시간 기준 `analytics.zone_exit_grace_sec`(기본 `2.0`초)을 사용합니다. `inside` 상태에서 처음 바깥으로 판정된 시각(`outside_since`) 이후 안쪽 판정 없이 `zone_exit_grace_sec` 이상 경과하면 `outside`로 전환하며, 유예 중에는 계속 `inside`로 취급해 체류 타이머(`zone_dwell`)를 끊지 않습니다. 이탈 시 `dwell_sec`은 `outside_since - entered_at`(트랙 만료 삭제 시에는 `last_seen - entered_at`)으로 계산합니다. `exit_event: true`일 때만 `zone_exit`을 생성합니다.
- **가림 유지:** 매칭되지 않은(가려진) 프레임에서는 구역 상태를 바꾸지 않으며, `max_missed_sec`를 넘어 트랙이 삭제될 때 비로소 이탈로 처리합니다.

## 4. 설정 예시 (`config/config.yaml`)

```yaml
events:
  mode: "track"
  classes: ["person", "bicycle", "car"]

storage:
  annotate_snapshots: true

analytics:
  tracker:
    iou_threshold: 0.3
    max_center_dist_ratio: 0.5
    min_hits: 3
    max_missed_sec: 2.0
  zone_min_frames: 3
  zone_exit_grace_sec: 2.0
  zones:
    - id: "entrance"
      name: "출입구"
      polygon: [[0.25, 0.35], [0.65, 0.35], [0.65, 0.78], [0.25, 0.78]]
      classes: ["person"]
      enter_event: true
      dwell_sec: 20
      exit_event: false
```

- `scripts/check_config.py`가 구역 ID 형식·중복, 꼭짓점 3~32개·0~1 범위, 자기 교차 금지, `classes ⊆ events.classes`, `dwell_sec >= 0`, `zone_min_frames` 1~30을 자동 검증합니다.

## 5. 구역 좌표 미리보기 도구 (`scripts/zone_preview.py`)

헤드리스 장비에서 0.1 간격 격자·눈금과 설정된 구역·라인을 겹쳐 그려 좌표를 맞춥니다:
```bash
# 권장: 저장된 스냅샷 사용 (AI 서비스 중단 불필요)
python3 scripts/zone_preview.py --image data/events/2026/12/21/<event_id>.jpg --out data/zone_preview.jpg

# 카메라에서 직접 1장 캡처할 경우 (AI 서비스 중지 필요)
sudo systemctl stop edgesentinel-ai
python3 scripts/zone_preview.py --camera --out data/zone_preview.jpg
sudo systemctl start edgesentinel-ai
```

## 6. 가상 라인 통과 감지 (`analytics/lines.py`)

### 방향 정의 및 히스테리시스 띠 (`in_point` + `line_hysteresis`)
선분 양 끝(`p1`, `p2`)과 `"in"` 쪽의 임의의 한 점(`in_point`)으로 방향을 정의하고, 라인 양옆에 프레임 대각선 대비 `analytics.line_hysteresis`(기본 `0.02`, 1280×720 기준 약 29px) 폭의 히스테리시스 띠를 둡니다:

```text
          p1 (0.50, 0.30)
            :  |  :
   OUT 쪽   :  |  :   IN 쪽
  (|d|>=띠) :띠|띠:  * in_point (0.75, 0.60)
  --------->:  |  :--------->  in  (띠를 완전히 건너 반대쪽 확정 시)
  <---------:  |  :<---------  out (반대 방향)
            :  |  :
          p2 (0.50, 0.95)
```

- **확정된 쪽(`side`, `side_point`) 판정:**
  - 현재 하단 중심점의 부호 있는 거리 `|d| < line_hysteresis × 대각선`이면(띠 안) 상태를 바꾸지 않습니다. 이로써 기준점이 라인 위에 정확히 떨어져도 통과를 놓치지 않으며, 라인 위에 서서 흔들려도 반복 카운트되지 않습니다.
  - 띠 밖에서 반대쪽 부호로 확정되고 `side_point → 현재 점` 선분이 라인 선분과 교차할 때만 통과로 인정합니다(라인 끝점 밖으로 돌아간 경우 제외).
- **재무장 시간 (`line_rearm_sec`, 기본 `2.0`초):** 히스테리시스를 통과한 뒤 같은 트랙·같은 라인의 `2.0`초 내 재통과는 무시하되, 확정 쪽(`side`)은 항상 갱신해 방향이 꼬이지 않게 유지합니다.
- **가림 점프 방지 (`line_max_gap_sec`, 기본 `0.5`초):** 직전 프레임과의 시각 차이가 `0.5`초를 넘으면 통과로 세지 않고 현재 위치 기준으로 `side`/`side_point`를 재설정합니다.
- **스냅샷 (`line_snapshots`, 기본 `false`):** 통과 건수가 많을 수 있어 기본은 `snapshot_path: null`로 저장합니다.

## 7. 실시간 분석 상태 (`/dev/shm/edgesentinel/analytics.json`)

- AI 엔진이 `analytics.status_interval_sec`(기본 `1.0`초)마다 원자적으로(`tmp` + `os.replace`) 기록합니다.
- 주요 필드: `updated_at`, `instance_id`, `mode`, `fps`(최근 구간), `infer_ms_avg`, `analytics_ms_avg`, `tracks`(클래스별 확정 트랙 수), `zones.{id}.occupancy`(현재 `inside` 트랙 수, 가림 중 포함), `lines.{id}.{in, out}`(프로세스 시작 이후 누적), `since`.
- **누적 카운트 vs DB 집계 차이:** `analytics.json`의 `lines`는 `ai_engine` 프로세스 시작(`since`) 이후 메모리 누적값이라 재시작 시 `0`으로 초기화됩니다. 하루·기간 단위 통계는 SQLite `events` 테이블의 `line_counts()`/`line_counts_by_bucket()` 집계 결과를 사용하세요.

## 8. 원격 시험 방법

Orange Pi 앞에 직접 있지 않아도 원격(PC/SSH)에서 화각을 확인하고, 녹화 영상으로 추적·구역·라인 설정을 반복 검증할 수 있습니다.

### 8.1 실시간 미리보기로 화각 확인
AI 엔진은 `analytics.preview.interval_sec`(기본 2.0초)마다 구역·라인(히스테리시스 띠 포함)·확정 트랙 박스·하단 중심점·시각/FPS를 그린 640px JPEG를 `/dev/shm/edgesentinel/preview.jpg`에 원자적으로 저장합니다. 대시보드를 보고 있는 동안에는 `analytics.preview.live_fps`(기본 초당 10장, `0`이면 끔)로 더 자주 저장합니다. 실제 장수는 AI 처리 속도를 넘지 못합니다.

```bash
# 방법 A: 백엔드 API (Bearer 토큰 인증, Cache-Control: no-store)
curl -H "Authorization: Bearer $TOKEN" http://<Pi_IP>:8000/api/analytics/preview -o preview.jpg

# 방법 B: SSH로 직접 복사
scp orangepi@<Pi_IP>:/dev/shm/edgesentinel/preview.jpg .
```

미리보기에서 구역 다각형과 라인 위치(`IN` 표시 및 히스테리시스 띠)를 보면서 `config/config.yaml`의 정규화 좌표(`0.0~1.0`)를 조정합니다.

### 8.2 테스트 영상 녹화 또는 업로드
NPU와 카메라 충돌을 피하기 위해 먼저 운영 AI 서비스를 중지합니다.

```bash
sudo systemctl stop edgesentinel-ai
python3 scripts/record_clip.py --seconds 20 --out data/clips/test_walk.mp4
```

또는 PC·휴대폰으로 촬영한 영상(사람 전신이 지나가는 20~60초 장면)을 `scp`로 `data/clips/`에 올려 사용할 수 있습니다. 구역·라인 좌표가 0~1 정규화 비율이므로 해상도가 달라도 그대로 동작합니다.

> **프라이버시 주의**: `data/clips/`는 `.gitignore`에 포함되어 있으나, 사람 얼굴이 담긴 테스트 영상은 시험이 끝난 뒤 즉시 삭제하세요.

### 8.3 녹화 영상 재생 시험 (`--source`)
재생 모드는 운영 DB(`data/edgesentinel.db`), 운영 스냅샷(`data/events`), MQTT, `/dev/shm/edgesentinel/`을 일절 건드리지 않고 `--out-dir` 내부에만 결과를 기록합니다. 시간 기준은 벽시계가 아닌 **영상 시각(`frame_idx / video_fps`)**이므로 최대 속도로 재생해도 체류 시간(`dwell_sec`)과 라인 `rearm_sec`가 실제 시간과 동일하게 동작합니다.

```bash
# 운영 AI 서비스가 실행 중이면 PID 가드가 종료 코드 2로 차단합니다(--force로 우회 가능)
sudo systemctl stop edgesentinel-ai

python3 ai_engine/main.py \
  --source data/clips/test_walk.mp4 \
  --out-dir /tmp/replay1 \
  --save-video \
  --config config/config.yaml

# 재생 완료 후 운영 서비스 재시작
sudo systemctl start edgesentinel-ai
```

결과물(`/tmp/replay1/`):
- `summary.json`: 프레임 수, 영상 길이, 평균 FPS·추론·분석 시간, 이벤트/라인/구역 집계
- `annotated.mp4`: 주석이 그려진 결과 영상(가로 960px, `--save-video` 지정 시)
- `replay.db`, `snapshots/`, `analytics.json`, `preview.jpg`

### 8.4 기대값 파일로 자동 판정 (`scripts/replay_check.py`)
PC로 `annotated.mp4`를 가져와 실제 통과/체류 횟수를 확인한 뒤 기대값 YAML을 작성합니다.

```yaml
# clip.expect.yaml
lines:
  door: {in: 3, out: 2}
zones:
  entrance: {enter: 1, dwell: 1}
events:
  person_detected: {min: 1, max: 3}
```

```bash
python3 scripts/replay_check.py --summary /tmp/replay1/summary.json --expect clip.expect.yaml
```

정수는 정확 일치, `{min, max}`는 범위 판정이며 하나라도 불일치하면 종료 코드 `1`을 반환합니다. 설정을 바꿀 때마다 같은 영상으로 재생 후 재검증할 수 있습니다.

### 8.5 공개 보행 영상(`vtest.avi`) 재현 시험
사람이 전신으로 걸어다니는 OpenCV 샘플 영상(`vtest.avi`, 768×576, 10fps, 795프레임 = 79.5초)으로 구역·라인을 반복 검증할 수 있습니다.

```bash
mkdir -p data/clips
curl -L -o data/clips/vtest.avi https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/vtest.avi
sudo systemctl stop edgesentinel-ai
python3 ai_engine/main.py --config config/replay_vtest.yaml --source data/clips/vtest.avi --out-dir /tmp/vtest --save-video
sudo systemctl start edgesentinel-ai
python3 scripts/replay_check.py --summary /tmp/vtest/summary.json --expect config/replay_vtest.expect.yaml
rm -rf /tmp/vtest
```

`replay_check.py`는 현재 종료 코드 1(FAIL)로 끝나는 것이 알려진 결과입니다. 라인 통과는 눈으로 센 범위 안이지만 사람 수와 구역 건수가 범위를 넘습니다(10절). `config/replay_vtest.yaml`의 추적 설정은 이 영상에 맞춘 값(`max_missed_sec: 3.0`, `max_center_dist_ratio: 1.0`)이라 운영 설정과 다릅니다.

### 8.6 추적 설정을 빠르게 비교하기
NPU 탐지 결과를 한 번 저장해 두면 NPU·DB·스냅샷 없이 설정만 바꿔 가며 비교할 수 있습니다. 저장소에 `vtest.avi`의 탐지 기록이 들어 있습니다.

```bash
python3 scripts/tune_tracker.py --dets tests/fixtures/vtest_dets_yolo26n_w3.jsonl --config config/replay_vtest.yaml --grid
```

다른 영상의 기록은 8.3절 명령에 `--dump-detections <경로.jsonl>`을 붙여 만듭니다.

### 8.7 운영과 재생이 같은 코드를 쓰는 구조
운영 실행(`ai_engine/main.py`)과 녹화 영상 재생(`ai_engine/replay.py`)은 모두 `ai_engine/pipeline.py`의 `FramePipeline` 클래스를 공유합니다. 추적 → 카메라 이벤트 → 임계 통과 트랙 → 구역 → 라인 → 스냅샷(라인 제외) → DB 저장/스풀 → MQTT 발행과 `analytics.json`/미리보기 렌더링이 한 곳에서 실행되므로, 재생 시험 결과가 운영 경로와 동일한 로직을 검증합니다. 재생 모드에서는 `clock`에 영상 시각을 주입해 `filter` 모드의 쿨다운까지 영상 시간 기준으로 동작합니다.

## 9. 대시보드에서 보는 법

대시보드(`http://<Pi_IP>:8000`) 상단 분석 영역에서 실시간 상태와 누적 추이를 한눈에 확인할 수 있습니다.

- **실시간 분석 카드**: 5초마다 `/api/analytics/live`를 조회해 `fps`, `infer_ms_avg`, 현재 `person`/`car` 수, 구역별 인원, 시작 이후 라인 `들어감`/`나감` 누적치를 표시합니다. `stale`이면 회색("분석 상태 오래됨"), 파일이 없으면 "분석 정보 없음(filter 모드이거나 AI 엔진 중지)"을 안내합니다.
- **구역·라인 미리보기 카드**: Bearer 토큰 헤더와 함께 `/api/analytics/preview?after=<이전 이미지>`를 이어서 요청해 새 이미지가 생기는 대로 `blob` object URL로 표시합니다(이전 URL은 `revokeObjectURL`로 해제). 탭을 숨기면 요청을 멈춥니다. `X-Preview-Age-Sec`가 `status_stale_sec`을 넘거나 404면 "미리보기 없음/오래됨"을 표시하며, 하단에 `/api/analytics/config`의 구역·라인 목록이 함께 표시됩니다.
- **라인 통과 추이 카드**: 최근 24시간 `/api/analytics/lines?bucket=hour` 데이터를 `<canvas>` 막대 차트(3시간 눈금, 0은 빈 칸)로 그립니다. 막대에 마우스를 올리면 캔버스 하단에 `"14시 in 5 / out 3"` 형식으로 수치가 표시되며, 라인이 여러 개면 드롭다운으로 전환할 수 있습니다.
- **이벤트 목록 & 상세 모달**: 유형 필터에 `구역 진입`/`구역 체류`/`구역 이탈`/`라인 통과` 한글 이름이 표시되고, 목록 행에는 구역·라인 이름과 방향(`들어감`/`나감`)이 함께 나옵니다. 행을 클릭하면 상세 모달에서 `트랙 ID`, 구역/라인 이름, 통과 방향, 체류 시간(초)을 확인할 수 있습니다.
- **재생 결과 보기**: `python3 scripts/demo.py`를 사용합니다. 기록된 탐지와 영상을 재생하면서 8010 포트에 별도 대시보드를 띄우고, `--video`·`--dets`·`--config`로 다른 영상과 설정을 지정할 수 있습니다([demo.md](demo.md) 1부). `backend/main.py --config`에 재생 DB 경로만 바꾼 설정을 주는 방법도 되지만, 스냅샷을 저장소 폴더 기준으로 찾기 때문에 **이벤트 상세 창에 스냅샷이 보이지 않습니다.**

## 10. 한계

- **멀리 있는 작은 사람의 중복 집계:** 화면에서 높이 약 80px 이하인 사람은 INT8 모델의 탐지가 자주 끊겨 같은 보행자가 여러 트랙으로 나뉩니다. `vtest.avi`에서 추적 설정을 조정해 `person_detected`를 123건에서 73건으로 줄였지만 눈으로 센 35~45명보다 많고, 구역 진입도 44건으로 28~36건을 넘습니다([week7_results.md](week7_results.md)). 완전히 없애려면 모델이나 입력 해상도를 개선해야 합니다.
- **가림:** 2초(`max_missed_sec`) 넘게 가려졌다 나타나면 새 `track_id`가 붙어 `person_detected`와 `zone_enter`가 다시 생길 수 있습니다. 0.5초(`line_max_gap_sec`) 넘게 가려진 사이에 라인을 넘으면 통과로 세지 않습니다.
- **혼잡·원근:** IoU와 중심 거리만 사용하므로 여러 사람이 가까이 엇갈리거나 박스 크기가 급히 변하면 번호가 바뀌거나 두 사람이 한 트랙으로 이어질 수 있습니다.
- **발이 보이지 않는 화각:** 발이 화면 밖으로 잘리거나 책상에 가려지면 하단 중심점이 실제 발 위치가 아닙니다. 박스가 화면 대부분을 차지하는 근접 화각에서는 기준점이 거의 움직이지 않아 라인 통과를 셀 수 없습니다. 구역과 라인은 발이 보이는 바닥에 그리고, 전신이 들어오는 거리(3m 이상)에 카메라를 두세요.
- **먼 구역의 크기:** 먼 곳은 화면에서 작게 보이므로 구역 다각형을 실제 바닥 면적에 맞춰 더 작게, 위쪽에 그려야 합니다.
- **재시작 시 초기화:** 추적·구역·라인 상태는 메모리에만 있습니다. 구역 안에 사람이 있을 때 AI 엔진이 재시작하면 `person_detected`와 `zone_enter`가 1건씩 다시 생기고 `analytics.json`의 누적 라인 수는 0부터 시작합니다. DB 이력은 유지됩니다.
- **차량 미검증:** `bicycle`과 `car`는 단위 테스트와 설정만 확인했고 실외 차량 영상으로 시험하지 않았습니다.
