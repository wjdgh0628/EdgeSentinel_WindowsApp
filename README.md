# EdgeSentinel

Orange Pi 5 Plus + DEEPX DX-M1 NPU 기반 오프라인 엣지 AI IoT 게이트웨이입니다.  
USB 카메라 입력부터 DX-M1 YOLO26n 추론, 중복 억제 이벤트 생성, JPEG 스냅샷·SQLite 로컬 영속 저장, QoS 1 MQTT 발행 및 브로커 장애 복구 재전송까지 지원합니다.

```text
USB Camera (/dev/video0, MJPG 1280x720 @ 30fps)
    -> CameraManager (OpenCV V4L2, 요청/실제 설정 검증 및 자동 재연결)
    -> NpuDetector (Ultralytics YOLO26n INT8 .dxnn / DEEPX DX-M1, require_npu 검증)
          ├──> edgesentinel/ai/detection (실시간 탐지, 0.5초 간격)
          └──> EventManager + EventFilter (IoU 기반 중복 억제, UUID v4)
                    ├──> SnapshotManager -> data/events/YYYY/MM/DD/<event_id>.jpg
                    ├──> EventRepository -> data/edgesentinel.db (SQLite WAL)
                    └──> EventPublisher  -> edgesentinel/ai/event (QoS 1 + PUBACK 추적 & 미발행분 재전송)
```

---

## 1. 하드웨어 및 소프트웨어 환경

| 항목 | 구성 / 버전 |
| --- | --- |
| 보드 / AI 가속기 | Orange Pi 5 Plus (RK3588, `aarch64`) / DEEPX DX-M1 (PCIe Gen3 x4, `1ff4:0000`) |
| 카메라 | ABKO APC925 QHD WEBCAM (`/dev/video0`, `1280×720 MJPG @ 30fps`) |
| OS / 커널 / Python | Ubuntu 22.04 Jammy / `6.1.43-rockchip-rk3588` / `Python 3.10.12` |
| DEEPX 런타임 | `DXRT 3.5.0`, `dxrt-driver-dkms 2.7.0`, `FW v2.7.6`, `dx-engine 3.5.0` |
| 주요 패키지 | `ultralytics 8.4.215`, `opencv-python 5.0.0.93`, `paho-mqtt 1.5.1`, `mosquitto 2.0.11` |

> **주의:** 현재 정상 동작 중인 DX-RT / 드라이버 / 펌웨어 / `dx-engine` 패키지는 업그레이드하거나 재설치하지 않습니다.

## 2. 디렉터리 구조

```text
EdgeSentinel/
├── ai_engine/
│   ├── camera.py          # V4L2 카메라 관리, 요청/실제 설정 비교, 자동 재연결
│   ├── detector.py        # BaseDetector 인터페이스 및 표준 탐지 결과 포맷
│   ├── npu_adapter.py     # DX-M1 YOLO26n 어댑터 및 다중 근거 NPU 검증
│   └── main.py            # 통합 실행 파이프라인
├── event_manager/
│   ├── event_filter.py    # IoU + cooldown 기반 중복 억제 필터
│   ├── event_manager.py   # 신뢰도/클래스 필터 및 UUID v4 이벤트 생성
│   ├── snapshot_manager.py# 날짜별 JPEG 스냅샷 원자적 저장
│   └── publisher.py       # QoS 1 PUBACK 추적 및 미발행 이벤트 재전송
├── database/
│   ├── models.py          # Event dataclass 및 MQTT payload 변환
│   ├── db.py              # SQLite WAL 연결 및 스키마 초기화
│   └── event_repository.py# 이벤트 CRUD, 날짜/클래스/미발행 조회
├── iot_gateway/
│   └── mqtt_client.py     # Paho MQTT 래퍼 (초기 연결 재시도, publish_tracked)
├── config/config.yaml     # 단일 설정 파일
├── scripts/               # init_db, inspect_events, collect_calib, verify_npu_detector, verify_mqtt
├── tests/                 # 단위 테스트(16개) + 실기기 통합 테스트(2개)
├── docs/                  # mqtt_topics.md, model_card.md, week2_results.md
└── requirements.txt
```

## 3. 빠른 실행 명령어

```bash
# 1. DB 초기화
python3 scripts/init_db.py

# 2. NPU 및 MQTT 단독 검증
python3 scripts/verify_npu_detector.py --camera --runs 20
python3 scripts/verify_mqtt.py

# 3. 통합 파이프라인 실행 (SSH 환경은 --no-show, 모니터 출력은 --show)
python3 ai_engine/main.py --no-show

# 4. 저장된 이벤트 조회
python3 scripts/inspect_events.py --limit 10
python3 scripts/inspect_events.py --date 2026-12-17
python3 scripts/inspect_events.py --class-name person
python3 scripts/inspect_events.py --unpublished

# 5. 이벤트 토픽 실시간 구독
mosquitto_sub -h 127.0.0.1 -t edgesentinel/ai/event -q 1 -v
```

## 4. 테스트 실행

```bash
# 단위 테스트 (Mock 기반 — 16/16 통과)
python3 -m unittest tests/test_resilience.py tests/test_event_filter.py tests/test_event_manager.py tests/test_event_repository.py -v

# 실기기 통합 테스트 (Orange Pi + USB 카메라 + DX-M1 + Mosquitto — 2/2 통과)
python3 -m unittest tests/test_hardware_integration.py -v
```

## 5. 상세 문서

- MQTT 토픽 및 JSON 스키마: [docs/mqtt_topics.md](docs/mqtt_topics.md)
- YOLO26n 모델 해시 및 x86-64 재양자화 절차: [docs/model_card.md](docs/model_card.md)
- 2주차 실측 성능 및 브로커 복구 테스트 결과: [docs/week2_results.md](docs/week2_results.md)
