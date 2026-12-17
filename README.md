# EdgeSentinel

Orange Pi 5 Plus + DEEPX DX-M1 NPU 기반 엣지 AI 객체 탐지 및 MQTT 이벤트 전송 시스템(1주차 MVP + 보완판)입니다.

```text
USB Camera (/dev/video0, MJPG 1280x720 @ 30fps)
    -> CameraManager (OpenCV V4L2, 요청/실제 설정 검증 및 자동 재연결)
    -> NpuDetector (Ultralytics YOLO26n INT8 .dxnn / DEEPX DX-M1, require_npu 검증)
    -> Event JSON
    -> MqttClient (Mosquitto 127.0.0.1:1883, QoS 1, 초기 연결 재시도 및 브로커 복구)
```

---

## 1. 하드웨어 구성

| 항목 | 사양 |
| --- | --- |
| 보드 | Orange Pi 5 Plus (RK3588, `aarch64`) |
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

> **주의:** 현재 정상 동작 중인 DX-RT / `dx-engine` 패키지는 불필요하게 업그레이드하거나 재설치하지 않습니다. Python 의존성 버전은 `requirements.txt`에 기록되어 있습니다.

## 3. 프로젝트 디렉터리 구조

```text
EdgeSentinel/
├── ai_engine/
│   ├── __init__.py
│   ├── camera.py          # V4L2 USB 카메라 관리, 요청/실제 설정 비교, 장애 통계 및 재연결
│   ├── detector.py        # BaseDetector 공통 인터페이스 및 표준 탐지 결과 포맷
│   ├── npu_adapter.py     # DX-M1 YOLO(.dxnn) 어댑터 및 다중 근거 NPU 검증
│   └── main.py            # 카메라 -> NPU 추론 -> MQTT 통합 파이프라인 (require_npu, --allow-cpu)
├── iot_gateway/
│   ├── __init__.py
│   └── mqtt_client.py     # Paho MQTT 래퍼 (초기 연결 실패 재시도, 브로커 복구, QoS 1)
├── config/
│   └── config.yaml        # 단일 설정 파일 (YOLO26n 모델 경로, 카메라, MQTT, 로깅)
├── docs/
│   └── mqtt_topics.md     # EdgeSentinel MQTT 토픽 규칙 및 실제 JSON 스키마
├── scripts/
│   ├── verify_npu_detector.py  # --image / --camera 기반 NPU 검증 및 지연시간 벤치마크
│   └── verify_mqtt.py          # config.yaml 연동 MQTT Pub/Sub 자가 검증
├── tests/
│   ├── test_resilience.py           # Mock 기반 예외 처리 단위 테스트 (9개)
│   └── test_hardware_integration.py # 실기기(카메라 + DX-M1 + Mosquitto) 통합 테스트
├── requirements.txt
└── README.md
```

## 4. YOLO26n 모델 구성 및 DX-M1 NPU 검증

- **모델 경로 (`config/config.yaml` 단일 관리):** `/home/orangepi/models/yolo26n_deepx_model`
  - 구성: `yolo26n.dxnn` (INT8, 약 3.5 MB), `config.json`, `metadata.yaml` (COCO 80개 클래스, 입력 `640x640`)
  - Ultralytics `YOLO(model_path, task="detect")`는 모델 **디렉터리 경로**를 입력으로 사용합니다.
- **커스텀 데이터셋으로 재양자화할 경우:** DX-COM 컴파일/INT8 양자화는 반드시 **x86-64 Linux 호스트**에서 수행(`yolo export model=yolo26n.pt format=deepx imgsz=640 data=<data.yaml>`)한 뒤 산출물 폴더를 Orange Pi의 `~/models/yolo26n_deepx_model`로 복사합니다.
- **NPU 사용 강제 (`require_npu: true`):**
  - `format == "deepx"`, `DeepXBackend`, `dx_engine.inference_engine.InferenceEngine`, `dxcli -s` 장치 상태 및 `/dev/dxrt0` FD를 함께 검증합니다.
  - NPU가 확인되지 않으면 파이프라인 시작을 중단(exit code `2`)하며, 디버깅 시 `--allow-cpu` 옵션으로 CPU fallback을 허용할 수 있습니다.

```bash
# DX-M1 하드웨어 상태 확인
dxcli -s

# 라이브 카메라 프레임으로 YOLO26n 20회 벤치마크 및 NPU 검증
python3 scripts/verify_npu_detector.py --camera --runs 20

# 특정 테스트 이미지로 검증
python3 scripts/verify_npu_detector.py --image /path/to/test.jpg
```

## 5. MQTT 실행 및 테스트

```bash
# 브로커 상태 확인
sudo systemctl status mosquitto

# 실시간 탐지 이벤트 구독
mosquitto_sub -h 127.0.0.1 -t edgesentinel/ai/detection -v

# Python Paho MQTT 자가 검증 (config/config.yaml 설정 사용)
python3 scripts/verify_mqtt.py
```

## 6. 통합 프로그램 실행

```bash
# 헤드리스(SSH) 실행
python3 ai_engine/main.py --no-show

# 모니터 화면에 바운딩 박스 창과 함께 실행
python3 ai_engine/main.py --show

# 시간 제한 테스트 실행 (예: 60초)
python3 ai_engine/main.py --duration 60 --no-show
```

## 7. 테스트 구분 및 실측 결과

### A. 단위 테스트 (Mock 기반 — 하드웨어 불필요)
```bash
python3 -m unittest tests/test_resilience.py -v
```
- **결과:** **9/9 통과 (`0.076s`)**
  - 카메라 오픈 실패 / 연속 프레임 실패 재연결 / 컨텍스트 매니저 해제 / 요청 vs 실제 설정 불일치 경고
  - 모델 경로 누락·빈 프레임 예외 / `require_npu` 강제 중단 및 CPU 허용 모드
  - MQTT 초기 연결 실패 재시도 / 미연결 발행 방어 / 이벤트 JSON 스키마

### B. 실기기 통합 테스트 (Orange Pi 5 Plus + USB 카메라 + DX-M1 + Mosquitto)
```bash
python3 -m unittest tests/test_hardware_integration.py -v
```
- **결과:** **1/1 통과 (`2.146s`)** — 실제 `/dev/video0` 프레임(`1280x720 MJPG 30fps`) → `YOLO26n` DX-M1 NPU 추론(`using_dx_m1_npu=True`, `cpu_fallback=False`) → Mosquitto QoS 1 발행 및 구독 수신 검증 완료

### C. 성능 및 복구 실측 결과 (2026-12-17, Orange Pi 5 Plus)
- **단독 추론 벤치마크** (`python3 scripts/verify_npu_detector.py --camera --runs 20`, `1280x720 MJPG`, `imgsz=640`, `conf=0.25`, 워밍업 1회 제외):
  - 평균 **`71.88 ms`** (최소 `63.74 ms`, 최대 `78.89 ms`)
  - NPU 온도 `27~28°C`, `DXRT v3.5.0`, `RT Driver v2.7.0`, `FW v2.7.6`
- **MQTT 초기 연결 실패 및 브로커 복구 테스트** (`mosquitto` 중단 상태에서 `python3 ai_engine/main.py --duration 10 --no-show` 실행 → 4초 후 `mosquitto` 재시작):
  - 초기 `Connection refused` 발생 시 크래시 없이 카메라/NPU 루프 유지 → 브로커 재시작 직후 자동 연결 및 `13건` 이벤트 발행 재개 (`123 frames`, `12.3 fps`, 평균 추론 `61.30 ms`, 종료 코드 `0`)
