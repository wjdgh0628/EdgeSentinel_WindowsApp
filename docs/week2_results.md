# EdgeSentinel 2주차 실측 및 검증 결과

- **측정 일시:** 2026-12-17
- **측정 장비:** Orange Pi 5 Plus (RK3588, Ubuntu 22.04, Python 3.10.12) + DEEPX DX-M1 + ABKO APC925 QHD WEBCAM (`/dev/video0`, `1280×720 MJPG @ 30fps`)
- **적용 모델:** `/home/orangepi/models/yolo26n_deepx_model` (`yolo26n.dxnn`, SHA256 `f8cbd440...`)

## 1. 테스트 통과 현황

| 구분 | 명령 | 결과 |
| --- | --- | --- |
| 단위 테스트 (Mock) | `python3 -m unittest tests/test_resilience.py tests/test_event_filter.py tests/test_event_manager.py tests/test_event_repository.py -v` | **16/16 통과 (`0.106s`)** |
| 실기기 통합 테스트 | `python3 -m unittest tests/test_hardware_integration.py -v` | **2/2 통과 (`4.076s`)** |
| 브로커 장애·재전송 테스트 | `mosquitto` 중단 → `main.py --duration 16 --no-show` 실행 → 6초 후 `mosquitto` 재시작 | **통과 (미발행 3건 → 복구 후 0건)** |

## 2. 실측 성능표 (16.3초 브로커 장애·복구 포함 파이프라인 실행)

| 지표 | 수집 방법 | 실측 결과 |
| --- | --- | --- |
| 평균 추론 시간 (ms, 전·후처리 포함) | 종료 요약 `avg_infer` | **`59.80 ms`** (`209 frames`) |
| NPU 사용 여부 | `get_backend_info()` | **`using_dx_m1_npu=True`, `cpu_fallback=False`** (`DeepXBackend`, `InferenceEngine`, `/dev/dxrt0`) |
| 파이프라인 FPS | 종료 요약 | **`12.9 fps`** (`1280×720 MJPG`) |
| 이벤트 생성 / 억제 | `EventManager` 카운터 | **`3` 생성 / `256` 억제** |
| 스냅샷 성공 / 실패 | `SnapshotManager` 카운터 | **`3` 성공 / `0` 실패** (`data/events/2026/12/17/<uuid>.jpg`) |
| DB 성공 / 실패 | `EventRepository` 카운터 | **`3` 성공 / `0` 실패** (`data/edgesentinel.db`, WAL 모드) |
| MQTT PUBACK 확인 / 초기 적재 실패 | `EventPublisher` 카운터 | **`3` 확인 / `3` 초기 실패** (브로커 중단 중 3건 실패 → 복구 후 3건 모두 PUBACK 완료, `--unpublished` 0건) |
| CPU 사용률 | `ps -o %cpu= -p <PID>` | **`97.4%`** (8코어 RK3588 기준 약 1코어 수준) |
| 메모리 (RSS) | `ps -o rss= -p <PID>` | **`681.3 MB`** (`697,648 KB`) |

> 참고: `inference_ms`는 `self._model(...)` 호출 전체 시간으로, 이미지 전처리·DX-M1 NPU 추론·후처리가 모두 포함됩니다.
