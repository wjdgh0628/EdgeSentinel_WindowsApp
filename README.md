# EdgeSentinel

Orange Pi 5 Plus + DEEPX DX-M1 NPU 기반 엣지 AI 객체 탐지 및 MQTT 이벤트 전송 시스템(1주차 MVP)입니다.

```text
USB Camera (/dev/video0, MJPG 1280x720)
    -> CameraManager (OpenCV V4L2)
    -> NpuDetector (Ultralytics YOLO11n .dxnn / DEEPX DX-M1)
    -> Event JSON
    -> MqttClient (Mosquitto localhost:1883, edgesentinel/ai/detection)
```

---

## 1. 하드웨어 구성

| 항목 | 사양 |
| --- | --- |
| 보드 | Orange Pi 5 Plus (RK3588, aarch64) |
| AI 가속기 | DEEPX DX-M1 (M.2 Rev 1.0, LPDDR5 3.92GiB, PCIe Gen3 x4, `1ff4:0000`, 3x NPU @ 1000 MHz) |
| 카메라 | ABKO APC925 QHD WEBCAM (`/dev/video0`) |

## 2. 운영체제 및 소프트웨어 버전

| 항목 | 버전 |
| --- | --- |
| OS | Orange Pi 1.2.0 Jammy (Ubuntu 22.04) |
| 커널 | `6.1.43-rockchip-rk3588` |
| Python | `3.10.12` (`/usr/bin/python3`) |
| DXRT / `libdxrt-bin` | `3.5.0` |
| 드라이버 (`dxrt-driver-dkms`) | `2.7.0` (`2.7.0-2`) |
| NPU 펌웨어 | `v2.7.6` |
| `dx-engine` | `3.5.0` |
| `ultralytics` / `opencv-python` | `8.4.215` / `5.0.0.93` |
| `paho-mqtt` / `mosquitto` | `1.5.1` / `2.0.11` |

## 3. 프로젝트 디렉터리 구조

```text
EdgeSentinel/
├── ai_engine/
│   ├── __init__.py
│   ├── camera.py          # V4L2 USB 카메라 관리 및 자동 재연결
│   ├── detector.py        # BaseDetector 공통 인터페이스 및 표준 탐지 결과 포맷
│   ├── npu_adapter.py     # DX-M1 YOLO(.dxnn) 어댑터 및 NPU 사용 검증
│   └── main.py            # 카메라 -> NPU 추론 -> MQTT 통합 실행 진입점
├── iot_gateway/
│   ├── __init__.py
│   └── mqtt_client.py     # Paho MQTT 래퍼 (자동 재연결, JSON 발행)
├── config/
│   └── config.yaml        # 장치 ID, 카메라, 모델, MQTT, 로깅 설정
├── docs/
│   └── mqtt_topics.md     # EdgeSentinel MQTT 토픽 규칙
├── scripts/
│   ├── verify_npu_detector.py
│   └── verify_mqtt.py
├── tests/
│   └── test_resilience.py # 예외 처리 및 복구 단위 테스트
├── event_manager/         # 2주차 예정
├── system_monitor/cpp/    # 추후 예정
├── recovery_manager/      # 추후 예정
├── backend/               # 추후 예정
├── database/              # 추후 예정
└── README.md
```

## 4. 카메라 연결 확인

USB 카메라(`/dev/video0`)는 `MJPG` 포맷에서 `640x480` ~ `2592x1944`까지 30 fps를 지원합니다.

```bash
v4l2-ctl --list-devices
v4l2-ctl -d /dev/video0 --list-formats-ext
```

## 5. YOLO 모델 및 NPU 사용 확인

- 기본 모델: **Ultralytics YOLO11n** 양자화 모델 (`/home/orangepi/workspace/Nov19/yolo11n_deepx_model/yolo11n.dxnn`, COCO 80개 클래스, 입력 `640x640`)
- 모델 경로 변경은 `config/config.yaml`의 `detector.model_path`에서 설정합니다.

```bash
# DX-M1 하드웨어 상태 확인
dxcli -s

# NpuDetector 및 실제 DX-M1 NPU 사용 검증
python3 scripts/verify_npu_detector.py
```

실행 시 다음 근거로 실제 DX-M1 NPU 실행 여부를 확인합니다:
- `format`: `"deepx"`
- `backend`: `ultralytics.nn.backends.deepx.DeepXBackend`
- `engine`: `dx_engine.inference_engine.InferenceEngine`
- 프로세스 오픈 장치 FD: `/dev/dxrt0`

## 6. MQTT 실행 및 테스트

```bash
# 브로커 상태 확인
sudo systemctl status mosquitto

# 구독 테스트
mosquitto_sub -h localhost -t edgesentinel/ai/detection -v

# Python Paho MQTT 자가 검증
python3 scripts/verify_mqtt.py
```

토픽 규칙과 페이로드 형식은 [docs/mqtt_topics.md](docs/mqtt_topics.md)를 참고하세요.

## 7. 통합 프로그램 실행 및 테스트

```bash
# 헤드리스(SSH 등) 실행
python3 ai_engine/main.py --no-show

# 모니터 화면에 바운딩 박스 창과 함께 실행
python3 ai_engine/main.py --show

# 시간 제한 테스트 실행 (예: 60초)
python3 ai_engine/main.py --duration 60 --no-show

# 예외 처리 단위 테스트
python3 -m unittest discover -s tests -v
```

## 8. 1주차 검증 결과 요약

- **추론 속도:** 정상 상태 기준 약 `42 ~ 78 ms` (평균 약 `55 ~ 65 ms`, 첫 프레임은 모델 워밍업 포함)
- **예외 처리 단위 테스트 (`tests/test_resilience.py`):** `6/6` 통과 (카메라 오픈/프레임 실패 재연결, 모델 누락/빈 프레임 예외, MQTT 끊김 처리, 자원 해제)
- **통합 및 연속 실행 테스트:** 카메라(`/dev/video0`) 일시 점유 실패 시 3초 간격 자동 재연결 확인, MQTT `edgesentinel/ai/detection` 토픽으로 `420건+` 연속 `person_detected` 이벤트 발행 확인

## 9. 알려진 문제 및 해결 방법

- **SSH 환경에서 OpenCV 창 오류:** `DISPLAY` 환경 변수가 없으면 자동으로 헤드리스 모드로 전환되며, `--no-show` 옵션으로 명시적으로 창을 끌 수 있습니다.
- **카메라 장치 일시 점유(`/dev/video0` open 실패):** `CameraManager`가 크래시하지 않고 `reconnect_interval_sec`(기본 3초) 간격으로 자동 재시도합니다.
- **기존 DX-M1 환경 보존:** 드라이버(`2.7.0`)와 런타임(`DXRT 3.5.0`)은 재설치·업그레이드하지 않고 현 상태를 기준으로 구성했습니다.
