# EdgeSentinel

Orange Pi 5 Plus + DEEPX DX-M1 NPU 기반 오프라인 엣지 AI IoT 게이트웨이입니다.  
USB 카메라 입력 → DX-M1 YOLO26n 추론 → 중복 억제 이벤트·스냅샷·SQLite(WAL) 저장(실패 시 Spool 폴백) → QoS 1 MQTT 발행(PUBACK 확인 및 재전송) → 시스템 모니터링·자동 복구(systemd + Recovery Manager)까지 지원합니다.

```text
USB Camera (/dev/video0, MJPG 1280x720 @ 30fps)
    -> ai_engine (CameraManager -> NpuDetector DX-M1 -> EventManager / Snapshot / SQLite + EventSpool)
         ├──> /dev/shm/edgesentinel/heartbeat.json (pid, instance_id, loop, frame)
         │       ├──> system_monitor   -> edgesentinel/system/metrics, edgesentinel/system/health
         │       │                        + 스냅샷 보존 정리 (DB NULL 선갱신 -> 파일 삭제)
         │       └──> recovery_manager -> edgesentinel/system/recovery (stalled 감지 -> SIGKILL -> systemd 재시작)
         ├──> MQTT (로컬): edgesentinel/ai/detection, edgesentinel/ai/event (QoS 1 PUBACK)
         └──> edgesentinel-gateway (UplinkBridge) -> 상위 MQTT: edgesentinel/{device_id}/ai/event (DB outbox store-and-forward)
External Sensors / sim_sensor.py -> 로컬 MQTT (edgesentinel/sensor/+/data)
    -> edgesentinel-gateway (SensorInboxProcessor -> SQLite sensor_inbox / sensor_readings + sensor_alert -> 상위 업링크)
SQLite (WAL, mode=ro) + /dev/shm/edgesentinel/*.json
    -> edgesentinel-backend (FastAPI 읽기 전용 REST API + 단일 파일 대시보드 /)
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
├── ai_engine/             # camera.py, detector.py, npu_adapter.py, main.py
├── event_manager/         # event_filter.py, event_manager.py, snapshot_manager.py, publisher.py, spool.py
├── database/              # models.py, db.py, event_repository.py
├── system_monitor/        # metrics.py, health.py, diagnostics.py, retention.py, system_status.py, main.py
├── recovery_manager/      # policy.py, main.py
├── backend/               # app.py, settings.py, db.py(mode=ro), queries.py, timeutil.py, main.py, static/index.html
├── iot_gateway/           # mqtt_client.py, shm.py, status.py, uplink.py, sensors.py, main.py
├── deploy/                # edgesentinel-{ai,monitor,recovery,gateway,backend}.service
├── config/config.yaml     # 단일 설정 파일
├── scripts/               # init_db, inspect_events, collect_calib, verify_npu_detector, verify_mqtt, sim_sensor, show_status
├── tests/                 # 단위·통합 테스트(143개) + 실기기 통합 테스트(2개)
├── docs/                  # api.md, mqtt_topics.md, model_card.md, week2~5_results.md
└── requirements.txt
```

## 3. systemd 서비스 설치 및 운영

```bash
# 서비스 파일 설치 및 자동 시작 등록
sudo cp deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edgesentinel-ai edgesentinel-monitor edgesentinel-recovery edgesentinel-gateway edgesentinel-backend

# 상태 및 로그 확인
systemctl status edgesentinel-ai edgesentinel-monitor edgesentinel-recovery edgesentinel-gateway edgesentinel-backend
journalctl -u edgesentinel-ai -f

# 통합 시스템 상태 확인 (브로커/모니터 무관하게 /dev/shm에서 직접 합산)
python3 scripts/show_status.py
python3 scripts/show_status.py --json

# 시스템 지표·상태·복구 이벤트 구독
mosquitto_sub -h 127.0.0.1 -t 'edgesentinel/system/#' -v

# 재시작 한도 초과 시 리셋
sudo systemctl reset-failed edgesentinel-ai && sudo systemctl start edgesentinel-ai
```

*(참고: 수동으로 `python3 ai_engine/main.py`를 실행할 때는 카메라 충돌 방지를 위해 먼저 `sudo systemctl stop edgesentinel-ai`로 서비스를 중지하세요.)*

### 업링크 인증 환경변수 (`/etc/edgesentinel/uplink.env`)

`config/config.yaml`에는 비밀번호를 평문으로 적지 않고 `password_env` 이름만 지정합니다. 상위 브로커 인증이 필요하면 아래 파일을 생성해 권한을 제한하세요:

```bash
sudo mkdir -p /etc/edgesentinel
echo 'EDGESENTINEL_UPLINK_PASSWORD=your-secret' | sudo tee /etc/edgesentinel/uplink.env >/dev/null
sudo chmod 600 /etc/edgesentinel/uplink.env
sudo systemctl restart edgesentinel-gateway
```

*(참고: 업링크를 처음 켜면 그동안 쌓인 이벤트가 `max_per_sec`(기본 10건/초) 속도로 순차 전송됩니다.)*


### 외부 센서 시뮬레이터 (`scripts/sim_sensor.py`)

```bash
# 정상 데이터 10건 발행 (1초 간격)
python3 scripts/sim_sensor.py --count 10 --interval 1 --sensor-id env-01 --type temperature --base 24

# 5번째부터 임계 초과(45°C) 발생 (쿨다운 검증)
python3 scripts/sim_sensor.py --count 10 --interval 1 --sensor-id env-01 --spike-at 5 --spike-value 45

# 3번째마다 잘못된 페이로드(범위 초과·단위 불일치·깨진 JSON 순환) 발행
python3 scripts/sim_sensor.py --count 9 --interval 1 --sensor-id env-02 --bad-every 3
```


> **센서 세션 유지 권장:** `edgesentinel-gateway`는 로컬 MQTT에 고정 client_id(`edgesentinel-gateway-local`, `clean_session=False`)로 구독합니다. gateway 재시작 중 메시지를 브로커가 보관하려면 **센서 발행 측도 QoS 1**을 사용해야 하며, 브로커 재시작까지 대비하려면 Mosquitto 설정에 `persistence true`를 권장합니다.


### 백엔드 API 토큰 환경변수 (`/etc/edgesentinel/backend.env`)

`config/config.yaml`의 `backend.host`가 기본값(`127.0.0.1`)이면 로컬 전용으로 인증 없이 동작합니다. LAN 개방(`0.0.0.0`) 시에는 16자 이상의 토큰이 필수입니다:

```bash
sudo mkdir -p /etc/edgesentinel
echo 'EDGESENTINEL_BACKEND_TOKEN=change-this-to-a-strong-16plus-token' | sudo tee /etc/edgesentinel/backend.env >/dev/null
sudo chmod 600 /etc/edgesentinel/backend.env
sudo systemctl restart edgesentinel-backend
```

*(참고: 토큰 없이 LAN 모드로 설정하면 서비스가 `failed`로 멈춘다(`RestartPreventExitStatus=2`). `journalctl -u edgesentinel-backend`로 원인 확인 후 `/etc/edgesentinel/backend.env`를 고치고 `sudo systemctl restart edgesentinel-backend`로 다시 시작한다.)*


### 대시보드 접속 (`http://127.0.0.1:8000/`)

기본 로컬 전용 모드에서는 PC에서 SSH 포트 포워딩 후 브라우저로 접속할 수 있습니다:

```bash
ssh -L 8000:127.0.0.1:8000 orangepi@<ORANGEPI_IP>
# 브라우저에서 http://127.0.0.1:8000/ 접속
```

## 4. 테스트 실행

```bash
# 단위·통합 테스트 (Mock 기반 — 143/143 통과)
python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py -v

# 실기기 통합 테스트 (서비스 중지 상태에서 실행)
python3 -m unittest tests/test_hardware_integration.py -v
```

## 5. 상세 문서

- Read-Only REST API 명세: [docs/api.md · [네트워크/센서 보안](docs/security.md)](docs/api.md)
- MQTT 토픽 및 JSON 스키마: [docs/mqtt_topics.md](docs/mqtt_topics.md)
- YOLO26n 모델 카드 및 양자화 비교: [docs/model_card.md](docs/model_card.md)
- 2주차 실측 결과 (30분 연속 실행 포함): [docs/week2_results.md](docs/week2_results.md)
- 3주차 실측 및 장애 복구 결과: [docs/week3_results.md](docs/week3_results.md)
- 4주차 진행 및 검증 결과: [docs/week4_results.md](docs/week4_results.md)
- 5주차 통합 운영 및 검증 결과: [docs/week5_results.md](docs/week5_results.md)
- 6주차 운영·보안 마무리 결과: [docs/week6_results.md](docs/week6_results.md)
