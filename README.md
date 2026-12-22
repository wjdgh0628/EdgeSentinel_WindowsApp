# EdgeSentinel

카메라 영상 분석, 센서 수집, 장애 자가 복구를 한 대에서 처리하는 오프라인 엣지 장치입니다. Orange Pi 5 Plus와 DEEPX DX-M1 NPU에서 동작합니다.

[![Tests](https://github.com/wjdgh0628/sideproject_EdgeSentinel/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/wjdgh0628/sideproject_EdgeSentinel/actions/workflows/tests.yml)

> **English summary.** EdgeSentinel is an offline-first edge device built on an Orange Pi 5 Plus and a DEEPX DX-M1 NPU. It runs YOLO26n on a USB camera, tracks people through zones and across lines, collects MQTT sensor data, and stores everything in local SQLite. Events wait on the device while the upstream server is unreachable, and a stalled AI process is killed and restarted automatically. You can try the dashboard on a PC without an NPU or camera. Known limits, including over-counting of small, distant people, are listed below.

![vtest 영상의 추적·구역·라인 분석](docs/images/demo_tracking.gif)

*영상 출처: OpenCV 샘플 [`vtest.avi`](https://github.com/opencv/opencv/blob/4.x/samples/data/vtest.avi). DX-M1으로 기록한 탐지 결과에 추적·구역·라인을 그린 화면입니다.*

![운영 중인 장치의 대시보드 상태 카드](docs/images/dashboard_live.png)

## 무엇을 해결하나

- **네트워크가 끊겨도 동작합니다.** 추론, 저장, 대시보드가 모두 장치 안에서 돌고, 상위 서버로 보낼 이벤트는 DB에 남았다가 연결되면 나갑니다.
- **멈추면 스스로 복구합니다.** AI 프로세스가 죽거나 응답하지 않으면 사람이 접속하지 않아도 다시 시작합니다.
- **영상과 센서를 한 장치에서 처리합니다.** 카메라 이벤트와 센서 알림이 같은 DB, 같은 대시보드에 모입니다.

## 주요 기능

**AI 영상 분석** ([자세히](docs/analytics.md))
- DX-M1 NPU로 YOLO26n(INT8)을 실행하고 사람·자전거·자동차를 추적
- 관심 구역의 진입·체류·이탈, 가상 라인의 방향별 통과 집계
- 이벤트마다 주석을 그린 스냅샷 저장(라인 통과는 기본 제외)

**자가 진단·복구** ([자세히](docs/architecture.md))
- NPU, 카메라, 디스크, MQTT, 서비스 상태를 5초마다 점검
- 30초 넘게 멈추거나 추론이 계속 실패하는 AI를 강제 종료하고 systemd가 재시작(횟수 제한 있음)
- DB 저장 실패 시 파일로 임시 보관, 매일 DB 백업

**오프라인 게이트웨이** ([자세히](docs/mqtt_topics.md))
- MQTT 센서 수집, 값 검증, 임계값 알림과 해제
- 상위 서버 단절 중 이벤트 보관, 복구 후 재전송(기본 꺼짐, 최대 72시간)
- LAN 센서는 비밀번호와 센서별 토픽 권한으로 제한

## 측정 결과

| 항목 | 값 | 조건 | 근거 |
| --- | --- | --- | --- |
| 30분 연속 실행 | 24,508프레임, 13.6fps, 오류 0 | 2주차 모델, 추적 기능 추가 전 | [2주차 3절](docs/week2_results.md) |
| 모델 정확도 (mAP50-95) | 전체 0.498, 사람 0.566 | INT8, COCO128 중 86장 | [모델 카드 2절](docs/model_card.md) |
| 장애 후 프레임 처리 재개 | 강제 종료 9.4초, 멈춤 41.0초 | 각 1회 | [8주차 Day 3](docs/week8_results.md) |
| 상위 서버 전달 | 835건, 중복 0 | 같은 장치의 시험용 브로커 | [4주차 Day 2~3](docs/week4_results.md) |
| 분석 기능 부하 | fps -3.2%, 프레임당 1.65ms | `vtest.avi` 재생 | [7주차 Day 5](docs/week7_results.md) |
| 영상 속 집계 | 라인 통과 in 4 / out 9(눈으로 센 범위 안), **사람 73건(눈으로 센 35~45명보다 많음)** | `vtest.avi` 재생 | [7주차](docs/week7_results.md) |

## 구조

```mermaid
flowchart LR
    CAM["USB 카메라"] --> AI["ai_engine<br/>NPU 추론·추적·분석"]
    SEN["MQTT 센서"] --> MQ["로컬 Mosquitto"]
    MQ --> GW["iot_gateway<br/>센서 수집·업링크"]
    AI --> DB[("SQLite")]
    GW <--> DB
    AI --> SHM["/dev/shm<br/>상태 파일"]
    SHM --> OPS["system_monitor<br/>recovery_manager"]
    OPS -. "멈추면 강제 종료" .-> AI
    DB --> BE["backend<br/>읽기 전용 API·대시보드"]
    SHM --> BE
    GW -. "연결되면 전달" .-> UP["상위 MQTT 브로커"]
```

프로세스별 역할, 데이터 흐름, 장애별 동작, 설계 이유는 [docs/architecture.md](docs/architecture.md)에 있습니다.

## 빠른 시작

### PC에서 데모 보기

NPU와 카메라가 없어도 됩니다. Python 3.10과 첫 실행 때 인터넷 연결이 필요합니다. Windows 명령과 옵션은 [docs/demo.md](docs/demo.md)를 참고하세요.

```bash
git clone https://github.com/wjdgh0628/sideproject_EdgeSentinel.git
cd sideproject_EdgeSentinel
python3.10 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/demo.py --download    # http://127.0.0.1:8010/
```

### Orange Pi에 설치

DX-RT 런타임과 변환된 모델이 미리 있어야 합니다. 모델 파일은 저장소에 없으며 변환 방법은 [모델 카드](docs/model_card.md)에 있습니다. 서비스 파일이 `/home/orangepi/EdgeSentinel` 경로를 사용합니다.

```bash
git clone https://github.com/wjdgh0628/sideproject_EdgeSentinel.git /home/orangepi/EdgeSentinel
cd /home/orangepi/EdgeSentinel
python3 -m pip install -r requirements.txt
sudo scripts/install.sh --with-mosquitto --with-journald
sudo systemctl restart mosquitto systemd-journald
sudo systemctl start edgesentinel-{gateway,backend,monitor,ai,recovery}.service edgesentinel-backup.timer
python3 scripts/show_status.py
```

설정, 업데이트, 백업, 장애 대응은 [docs/operations.md](docs/operations.md)를 참고하세요.

## 테스트

```bash
python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week*.py
```

Linux에서 실행합니다(Python 3.10, NPU와 카메라는 필요 없음). 일부 시험이 POSIX 신호와 bash를 사용해 Windows에서는 실패합니다. 257건 중 1건(Playwright 화면 시험)은 Playwright가 없으면 건너뜁니다. 실기기 시험 `tests/test_hardware_integration.py`는 AI 서비스를 멈춘 Orange Pi에서 따로 실행합니다.

## 하드웨어와 소프트웨어

| 항목 | 구성 |
| --- | --- |
| 보드 / NPU | Orange Pi 5 Plus (RK3588) / DEEPX DX-M1 (PCIe Gen3 x4) |
| 카메라 | ABKO APC925 QHD, 1280×720 MJPG 30fps로 사용 |
| OS / Python | Ubuntu 22.04, 커널 `6.1.43-rockchip-rk3588` / Python 3.10.12 |
| DEEPX | DXRT 3.5.0, 드라이버 2.7.0, 펌웨어 2.7.6, `dx-engine` 3.5.0 |
| 주요 패키지 | `ultralytics` 8.4.215, `opencv-python` 5.0.0.93, `paho-mqtt` 1.5.1, `fastapi` 0.162.5, Mosquitto 2.0.11 |

DX-RT, 드라이버, 펌웨어, `dx-engine`은 서로 맞춰 확인한 버전이므로 따로 올리지 마세요.

## 한계

- 멀리 있는 작은 사람은 탐지가 끊겨 같은 사람을 여러 번 셉니다. 인원수를 정확히 세는 용도로는 맞지 않습니다.
- 자전거·자동차는 실제 도로 영상으로 확인하지 않았습니다.
- LAN 센서 구간은 비밀번호를 쓰지만 암호화(TLS)하지 않습니다.
- 가장 긴 연속 실행 기록은 30분이고, 카메라 1대로만 시험했습니다.
- 센서는 시뮬레이터로, 상위 서버는 같은 장치에 띄운 시험용 브로커로 확인했습니다.

## 문서

- **사용 문서**: [데모](docs/demo.md) · [설치·운영](docs/operations.md) · [보안](docs/security.md) · [영상 분석](docs/analytics.md) · [REST API](docs/api.md) · [MQTT 토픽](docs/mqtt_topics.md) · [모델 카드](docs/model_card.md)
- **설계와 결과**: [구조](docs/architecture.md) · [최종 보고서](docs/final_report.md) · [변경 기록](CHANGELOG.md)
- **개발 기록**: [2주차](docs/week2_results.md) · [3주차](docs/week3_results.md) · [4주차](docs/week4_results.md) · [5주차](docs/week5_results.md) · [6주차](docs/week6_results.md) · [7주차](docs/week7_results.md) · [8주차](docs/week8_results.md)

## 라이선스

이 저장소의 코드는 [GNU AGPL-3.0](LICENSE)을 따릅니다. 추론에 쓰는 `ultralytics`도 AGPL-3.0입니다.

- DEEPX 런타임과 모델 파일은 저장소에 없으며 각자의 조건을 따릅니다.
- `vtest.avi`는 OpenCV 샘플 영상입니다. 저장소에 넣지 않고 데모를 처음 실행할 때 내려받습니다.
