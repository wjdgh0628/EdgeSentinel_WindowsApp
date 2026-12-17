# EdgeSentinel 2주차 실측 및 검증 결과

- **측정 일시:** 2026-12-17
- **측정 장비:** Orange Pi 5 Plus (RK3588, Ubuntu 22.04, Python 3.10.12) + DEEPX DX-M1 + ABKO APC925 QHD WEBCAM (`/dev/video0`, `1280×720 MJPG @ 30fps`)
- **최종 채택 모델:** `/home/orangepi/models/yolo26n_w2_deepx_model` (`yolo26n.dxnn`, SHA256 `c5eeaee4...`, x86-64 `dx-com 2.5.0` / `ultralytics 8.4.115` 신규 INT8 양자화, 캘리브레이션 32장 — 현장 24장 + COCO8 8장, 계획한 약 100장보다 적음)

## 1. 테스트 통과 현황

| 구분 | 명령 | 결과 |
| --- | --- | --- |
| 단위 테스트 (Mock) | `python3 -m unittest tests/test_resilience.py tests/test_event_filter.py tests/test_event_manager.py tests/test_event_repository.py -v` | **16/16 통과 (`0.106s`)** *(이후 중복 이벤트 버그 수정 테스트 2건 추가)* |
| 실기기 통합 테스트 (신규 `yolo26n_w2`) | `python3 -m unittest tests/test_hardware_integration.py -v` | **2/2 통과 (`3.973s`)** |
| 신규 모델 50회 벤치마크 | `python3 scripts/verify_npu_detector.py --camera --runs 50` | **통과 (평균 `75.02 ms`, 최소 `63.84 ms`, 최대 `86.73 ms`, `using_dx_m1_npu=true`)** |
| 정확도 비교 (`coco128.yaml`) | `yolo val task=detect model=... data=coco128.yaml imgsz=640` | **신규 INT8 채택** (`person` AP `0.518 → 0.531`, 표본 61장으로 비슷한 수준; `yolo val` 추론 `60.3 ms → 56.2 ms`) |
| 브로커 장애·재전송 테스트 | `mosquitto` 중단 → `main.py --duration 16 --no-show` → 6초 후 재시작 | **통과 (미발행 3건 → 복구 후 0건)** |

## 2. 실측 성능표

| 지표 | 수집 방법 | 실측 결과 |
| --- | --- | --- |
| 신규 모델 단독 추론 (50회, 전·후처리 포함) | `verify_npu_detector.py --camera --runs 50` | **평균 `75.02 ms`** (최소 `63.84 ms`, 최대 `86.73 ms`) *(1주차 기존 모델 20회 `71.88 ms`와 실행 횟수·장면·온도 등 조건이 같지 않을 수 있음)* |
| 신규 모델 `yolo val` 추론 (`coco128.yaml`) | `yolo val` | **`56.2 ms`** (전처리 `4.0 ms`, 후처리 `0.7 ms`; 기존 INT8 `60.3 ms` 대비 `yolo val` 기준 속도 개선) |
| 파이프라인 평균 추론 / FPS (16.3초 실행) | 종료 요약 `avg_infer` / FPS | **`59.80 ms` / `12.9 fps`** (`209 frames`, `1280×720 MJPG`) |
| NPU 사용 여부 | `get_backend_info()` | **`using_dx_m1_npu=True`, `cpu_fallback=False`** (`DeepXBackend`, `InferenceEngine`, `/dev/dxrt0`, `dxcli -s` NPU `36~37°C`) |
| 이벤트 생성 / 억제 | `EventManager` 카운터 | **`3` 생성 / `256` 억제** |
| 스냅샷 성공 / 실패 | `SnapshotManager` 카운터 | **`3` 성공 / `0` 실패** (`data/events/2026/12/17/<uuid>.jpg`) |
| DB 성공 / 실패 | `EventRepository` 카운터 | **`3` 성공 / `0` 실패** (`data/edgesentinel.db`, WAL 모드) |
| MQTT PUBACK 확인 / 초기 적재 실패 | `EventPublisher` 카운터 | **`3` 확인 / `3` 초기 실패** (복구 후 `--unpublished` `0건`) |
| CPU 사용률 | `ps -o %cpu= -p <PID>` | **`97.4%`** (8코어 RK3588 기준) |
| 메모리 (RSS) | `ps -o rss= -p <PID>` | **`681.3 MB`** (`697,648 KB`) |

> 참고: `inference_ms`는 `self._model(...)` 호출 전체 시간으로, 이미지 전처리·DX-M1 NPU 추론·후처리가 모두 포함됩니다.

## 3. 30분(1800초) 연속 실행 안정성 테스트 (2026-12-17 `10:56 ~ 11:26 KST`)

- **실행 명령:** `python3 ai_engine/main.py --duration 1800 --no-show`
- **적용 모델:** `/home/orangepi/models/yolo26n_w2_deepx_model` (`yolo26n.dxnn`, SHA256 `c5eeaee4...`)
- **종료 코드:** `0` (정상 종료, 카메라 `/dev/video0` 정상 해제)

### 종합 결과

| 지표 | 실측 결과 |
| --- | --- |
| 실행 시간 | **`1800.3 s`** (30분) |
| 처리 프레임 / 평균 FPS | **`24,508 frames` / `13.6 fps`** (`1280×720 MJPG`) |
| 평균 추론 시간 (전·후처리 포함) | **`59.44 ms`** |
| 전체 에러 / 카메라 재연결 | **`0` / `0`** (`frame_read_failures=0`) |
| 이벤트 생성 / 중복 억제 | **`146` 생성 / `30,566` 억제** (억제율 `99.5%`) |
| 스냅샷 성공 / 실패 | **`146` / `0`** |
| SQLite DB 성공 / 실패 | **`146` / `0`** |
| MQTT 이벤트 PUBACK 확인 / 실패 | **`146` / `0`** (종료 후 `--unpublished`: `0 event(s)`) |
| 실시간 탐지 MQTT 발행 | `3,345건` |

### 5분 간격 메모리(RSS)·CPU·NPU 온도 추이

| 경과 시점 | RSS (MB) | CPU (%) | 미발행 이벤트 | NPU 0/1/2 온도 |
| --- | --- | --- | --- | --- |
| 시작 직후 (+10초) | `666.0 MB` (`682,020 KB`) | `113%` | `0` | `37°C` |
| +5분 | `685.3 MB` (`701,792 KB`) | `113%` | `0` | `40°C` |
| +10분 | `699.5 MB` (`716,272 KB`) | `113%` | `0` | `42°C` |
| +15분 | `699.8 MB` (`716,620 KB`) | `113%` | `0` | `42°C` |
| +20분 | `699.8 MB` (`716,588 KB`) | `113%` | `0` | `43°C` |
| +25분 | `699.9 MB` (`716,708 KB`) | `113%` | `0` | `44°C` |

- 10분 이후부터 종료 시점까지 RSS가 **`~700 MB`**에서 완전히 수렴해 메모리 누수 없음 확인.
- 30분 연속 NPU 추론 동안 DX-M1 온도 `37°C → 44°C` 범위에서 안정 유지.

## 4. 수정 후 재시험 (커밋 `8d1b5cc`, 2026-12-17 `13:00 ~ 13:30 KST`)

- **실행 명령:** 서비스 3종 중지 후 `python3 ai_engine/main.py --duration 1800 --no-show` (종료 후 서비스 재시작)
- **목적:** 낮은 신뢰도 구간을 걸친 중복 이벤트 억제 버그 수정(`3349221`~`8d1b5cc`) 이후 30분 연속 실행 비교

| 지표 | 수정 전 (`10:56 ~ 11:26 KST`) | 수정 후 (`13:00 ~ 13:30 KST`) |
| --- | --- | --- |
| 실행 시간 / 종료 코드 | `1800.3 s` / `0` | `1800.2 s` / `0` |
| 처리 프레임 / 평균 FPS | `24,508 frames` / `13.6 fps` | `24,145 frames` / `13.4 fps` |
| 평균 추론 시간 (전·후처리 포함) | `59.44 ms` | `60.51 ms` |
| 이벤트 생성 / 중복 억제 | `146` 생성 / `30,566` 억제 | **`29` 생성 / `11,811` 억제** |
| 스냅샷 / DB / MQTT PUBACK | `146/0` / `146/0` / `146/0` | **`29/0` / `29/0` / `29/0`** (`--unpublished`: `0건`) |
| 에러 / 프레임 읽기 실패 | `0` / `0` | `1` / `1` (재연결 `0`, 정상 지속) |

- *(참고: 두 30분 시험은 서로 다른 시간대·실내 인원/장면 조건에서 측정되었으므로, 생성 이벤트 수 감소(`146 → 29`)에는 중복 이벤트 버그 수정뿐 아니라 장면 조건 차이도 함께 반영되어 있습니다.)*
- *(프레임 읽기 실패 1건 원인: `13:00:22` 서비스 중지 직후 `/dev/video0` 해제가 끝나기 전에 초기 오픈이 1회 실패한 뒤 3초 후 자동 복구되었으며, 이후 30분 실행 중 프레임 읽기 실패는 0건이었습니다.)*
