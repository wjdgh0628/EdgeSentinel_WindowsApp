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
External LAN Sensors (:1885 비밀번호+ACL) / sim_sensor.py -> Mosquitto (:1883 루프백, edgesentinel/sensor/+/data)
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
├── deploy/                # 서비스 5종 + backup.{service,timer}, mosquitto/, journald/
├── config/config.yaml     # 단일 설정 파일
├── scripts/               # install.sh, check_config.py, backup_db.py, sensor_user.sh, sim_sensor.py, show_status.py 등
├── tests/                 # 단위·통합 테스트(220개) + 실기기 통합 테스트(2개)
├── docs/                  # operations.md, security.md, api.md, mqtt_topics.md, model_card.md, week2~7_results.md
└── requirements.txt
```

## 3. 설치 및 실행

상세한 처음 설치·업데이트·백업·복원·장애 대응 절차는 [docs/operations.md](docs/operations.md)를 참고하세요.

```bash
# 1. 설정 검사 및 서비스·타이머·환경변수 템플릿 설치 (멱등)
python3 scripts/check_config.py
sudo scripts/install.sh --with-mosquitto --with-journald

# 2. 서비스 시작 및 통합 상태 확인
sudo systemctl start edgesentinel-gateway edgesentinel-backend edgesentinel-monitor edgesentinel-ai edgesentinel-recovery edgesentinel-backup.timer
python3 scripts/show_status.py
```

*(참고: 업링크·백엔드 LAN 개방 시 `/etc/edgesentinel/uplink.env`, `/etc/edgesentinel/backend.env`(권한 `600`)를 채운 뒤 해당 서비스를 재시작하세요. 수동으로 `python3 ai_engine/main.py`를 실행할 때는 먼저 `sudo systemctl stop edgesentinel-ai`로 중지하세요.)*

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
# 단위·통합 테스트 (Mock 기반 — 204/204 통과)
python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py tests/test_week6_integration.py tests/test_week7.py tests/test_week7_replay.py tests/test_week7_backend.py -v

# 실기기 통합 테스트 (서비스 중지 상태에서 실행)
python3 -m unittest tests/test_hardware_integration.py -v
```

*(팁: `paho-mqtt==1.5.1` pip 빌드가 실패하는 환경에서는 sdist 압축을 푼 뒤 `PYTHONPATH=/path/to/paho-mqtt-1.5.1/src python3 -m unittest ...`로 실행할 수 있습니다.)*

## 5. 상세 문서

- 설치·백업·운영 가이드: [docs/operations.md](docs/operations.md)
- 네트워크 및 LAN 센서 보안: [docs/security.md](docs/security.md)
- Read-Only REST API 명세: [docs/api.md](docs/api.md)
- MQTT 토픽 및 JSON 스키마: [docs/mqtt_topics.md](docs/mqtt_topics.md)
- YOLO26n 모델 카드 및 양자화 비교: [docs/model_card.md](docs/model_card.md)
- 2주차 실측 결과 (30분 연속 실행 포함): [docs/week2_results.md](docs/week2_results.md)
- 3주차 실측 및 장애 복구 결과: [docs/week3_results.md](docs/week3_results.md)
- 4주차 진행 및 검증 결과: [docs/week4_results.md](docs/week4_results.md)
- 5주차 통합 운영 및 검증 결과: [docs/week5_results.md](docs/week5_results.md)
- 6주차 운영·보안 마무리 결과: [docs/week6_results.md](docs/week6_results.md)
- 객체 추적 및 관심 구역(ROI) 가이드: [docs/analytics.md](docs/analytics.md)
- 7주차 객체 추적·구역·라인 분석 결과: [docs/week7_results.md](docs/week7_results.md)
