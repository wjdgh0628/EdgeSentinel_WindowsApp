# EdgeSentinel 2주차 실측 및 검증 결과

- **측정 일시:** 2026-12-17
- **측정 장비:** Orange Pi 5 Plus (RK3588, Ubuntu 22.04, Python 3.10.12) + DEEPX DX-M1 + ABKO APC925 QHD WEBCAM (`/dev/video0`, `1280×720 MJPG @ 30fps`)
- **최종 채택 모델:** `/home/orangepi/models/yolo26n_w2_deepx_model` (`yolo26n.dxnn`, SHA256 `c5eeaee4...`, x86-64 `dx-com 2.5.0` 신규 INT8 양자화)

## 1. 테스트 통과 현황

| 구분 | 명령 | 결과 |
| --- | --- | --- |
| 단위 테스트 (Mock) | `python3 -m unittest tests/test_resilience.py tests/test_event_filter.py tests/test_event_manager.py tests/test_event_repository.py -v` | **16/16 통과 (`0.106s`)** |
| 실기기 통합 테스트 (신규 `yolo26n_w2`) | `python3 -m unittest tests/test_hardware_integration.py -v` | **2/2 통과 (`3.973s`)** |
| 신규 모델 50회 벤치마크 | `python3 scripts/verify_npu_detector.py --camera --runs 50` | **통과 (평균 `75.02 ms`, 최소 `63.84 ms`, 최대 `86.73 ms`, `using_dx_m1_npu=true`)** |
| 정확도 비교 (`coco128.yaml`) | `yolo val task=detect model=... data=coco128.yaml imgsz=640` | **신규 INT8 채택 (`person` AP `0.518 → 0.531`, 속도 `60.3ms → 56.2ms`)** |
| 브로커 장애·재전송 테스트 | `mosquitto` 중단 → `main.py --duration 16 --no-show` → 6초 후 재시작 | **통과 (미발행 3건 → 복구 후 0건)** |

## 2. 실측 성능표

| 지표 | 수집 방법 | 실측 결과 |
| --- | --- | --- |
| 신규 모델 단독 추론 (50회, 전·후처리 포함) | `verify_npu_detector.py --camera --runs 50` | **평균 `75.02 ms`** (최소 `63.84 ms`, 최대 `86.73 ms`) |
| 신규 모델 `yolo val` 추론 (`coco128.yaml`) | `yolo val` | **`56.2 ms`** (전처리 `4.0 ms`, 후처리 `0.7 ms`) |
| 파이프라인 평균 추론 / FPS (16.3초 실행) | 종료 요약 `avg_infer` / FPS | **`59.80 ms` / `12.9 fps`** (`209 frames`, `1280×720 MJPG`) |
| NPU 사용 여부 | `get_backend_info()` | **`using_dx_m1_npu=True`, `cpu_fallback=False`** (`DeepXBackend`, `InferenceEngine`, `/dev/dxrt0`, `dxcli -s` NPU `36~37°C`) |
| 이벤트 생성 / 억제 | `EventManager` 카운터 | **`3` 생성 / `256` 억제** |
| 스냅샷 성공 / 실패 | `SnapshotManager` 카운터 | **`3` 성공 / `0` 실패** (`data/events/2026/12/17/<uuid>.jpg`) |
| DB 성공 / 실패 | `EventRepository` 카운터 | **`3` 성공 / `0` 실패** (`data/edgesentinel.db`, WAL 모드) |
| MQTT PUBACK 확인 / 초기 적재 실패 | `EventPublisher` 카운터 | **`3` 확인 / `3` 초기 실패** (복구 후 `--unpublished` `0건`) |
| CPU 사용률 | `ps -o %cpu= -p <PID>` | **`97.4%`** (8코어 RK3588 기준) |
| 메모리 (RSS) | `ps -o rss= -p <PID>` | **`681.3 MB`** (`697,648 KB`) |

> 참고: `inference_ms`는 `self._model(...)` 호출 전체 시간으로, 이미지 전처리·DX-M1 NPU 추론·후처리가 모두 포함됩니다.
