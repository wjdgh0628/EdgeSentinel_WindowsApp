# EdgeSentinel 설치·백업·운영 가이드

이 문서는 Orange Pi 5 Plus(Ubuntu 22.04, Python 3.10, DEEPX DX-M1)에 EdgeSentinel을 새로 설치하거나 업데이트·백업·복원·장애 대응하는 표준 절차를 정리합니다.

> **주의:** DX-RT, NPU 드라이버, 펌웨어, `dx-engine` 패키지는 검증된 버전을 유지하고 임의로 업그레이드하지 마세요.

---

## 1. 처음 설치

1. **시스템 패키지 확인:** `mosquitto`, `mosquitto-clients`, `python3-pip`, `python3-yaml`이 설치되어 있어야 합니다.
2. **Python 의존성 설치 (고정 버전):**
   ```bash
   python3 -m pip install -r requirements.txt
   ```
   *(DX-M1 런타임 `dx-engine`은 사전 설치 버전을 유지합니다. `paho-mqtt==1.5.1` pip 빌드가 실패하는 환경에서는 sdist를 풀어 `PYTHONPATH`에 추가해 사용할 수 있습니다.)*
3. **모델 경로 확인:** `config/config.yaml`의 `detector.model_path`에 DXNN 모델 디렉터리가 존재하는지 확인합니다.
4. **설치 스크립트 실행:**
   ```bash
   # 사전 시뮬레이션
   sudo scripts/install.sh --dry-run --with-mosquitto --with-journald

   # 실제 설치 (멱등, 기존 /etc/edgesentinel/*.env는 절대 덮어쓰지 않음)
   sudo scripts/install.sh --with-mosquitto --with-journald
   ```
5. **비밀 환경변수 채우기 (필요 시):**
   - `/etc/edgesentinel/uplink.env` (`600`): `uplink.enabled: true`일 때 `EDGESENTINEL_UPLINK_PASSWORD=...`
   - `/etc/edgesentinel/backend.env` (`600`): `backend.host`를 LAN(`0.0.0.0`)으로 개방할 때 `EDGESENTINEL_BACKEND_TOKEN=<16자 이상>`
   - Mosquitto/journald 옵션을 적용했다면 수동 재시작:
     ```bash
     sudo systemctl restart mosquitto
     sudo systemctl restart systemd-journald
     ```
6. **서비스 시작 및 확인:**
   ```bash
   sudo systemctl start edgesentinel-gateway edgesentinel-backend edgesentinel-monitor edgesentinel-ai edgesentinel-recovery edgesentinel-backup.timer
   python3 scripts/show_status.py
   ```

---

## 2. 업데이트 절차

```bash
cd /home/orangepi/EdgeSentinel
git pull
python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py tests/test_week5_backend.py tests/test_week5_integration.py tests/test_week6.py
python3 scripts/check_config.py
sudo scripts/install.sh
```

서비스는 의존 관계를 고려해 아래 순서대로 재시작합니다(`recovery`를 마지막에 재시작해 재시작 도중 오동작을 방지):
```bash
sudo systemctl restart edgesentinel-gateway
sudo systemctl restart edgesentinel-backend
sudo systemctl restart edgesentinel-monitor
sudo systemctl restart edgesentinel-ai
sudo systemctl restart edgesentinel-recovery
```

---

## 3. DB 백업 및 복원

### 3.1 자동·수동 백업
- **백업 위치:** `data/backups/edgesentinel-YYYYMMDD-HHMMSS.db` (기본 최근 7개 유지)
- **자동 스케줄:** `edgesentinel-backup.timer` (매일 `03:30` + 최대 300초 랜덤 지연, `Persistent=true`)
- **수동 실행:**
  ```bash
  sudo systemctl start edgesentinel-backup.service
  journalctl -u edgesentinel-backup -n 5 --no-pager
  # 또는 직접 실행:
  python3 scripts/backup_db.py --keep 7
  ```
- 백업 스크립트는 원본 DB를 읽기 전용(`mode=ro`)으로 열어 SQLite 온라인 backup API(`src.backup(dst)`)로 복사하고, `PRAGMA integrity_check`가 `ok`인 경우에만 보관합니다. 디스크 여유 공간이 DB 크기의 2배 미만이면 백업을 중단하고 종료 코드 `1`을 반환합니다.

### 3.2 복원 절차
1. 서비스 5종을 모두 정지합니다:
   ```bash
   sudo systemctl stop edgesentinel-recovery edgesentinel-ai edgesentinel-monitor edgesentinel-backend edgesentinel-gateway
   ```
2. 현재 DB와 WAL/SHM 파일을 옆으로 옮깁니다(덮어쓰기 금지):
   ```bash
   mkdir -p data/corrupted
   mv data/edgesentinel.db* data/corrupted/
   ```
3. 검증된 백업 파일을 복사합니다:
   ```bash
   cp data/backups/edgesentinel-YYYYMMDD-HHMMSS.db data/edgesentinel.db
   ```
4. 서비스를 다시 시작하고 건수를 확인합니다:
   ```bash
   sudo systemctl start edgesentinel-gateway edgesentinel-backend edgesentinel-monitor edgesentinel-ai edgesentinel-recovery
   python3 -c 'import sqlite3; c=sqlite3.connect("data/edgesentinel.db"); print(c.execute("SELECT COUNT(*) FROM events").fetchone()); c.close()'
   python3 scripts/show_status.py
   ```

---

## 4. 수동 VACUUM (디스크 공간 회수)

10분 보존 정리에서는 `PRAGMA wal_checkpoint(TRUNCATE)`만 수행하고 `VACUUM`은 실행하지 않습니다. 대량 삭제 후 DB 파일 크기를 줄이려면 아래 조건을 확인한 뒤 수동 실행하세요:
- **사전 조건:** 디스크 여유 공간이 현재 `data/edgesentinel.db` 크기의 **2배 이상** 확보되어 있어야 합니다(`df -h data/`).
- **절차:**
  ```bash
  sudo systemctl stop edgesentinel-recovery edgesentinel-ai edgesentinel-monitor edgesentinel-backend edgesentinel-gateway
  python3 -c 'import sqlite3; c=sqlite3.connect("data/edgesentinel.db"); c.execute("VACUUM"); c.close()'
  sudo systemctl start edgesentinel-gateway edgesentinel-backend edgesentinel-monitor edgesentinel-ai edgesentinel-recovery
  ```

---

## 5. 로그 확인

- **systemd 서비스 로그:**
  ```bash
  journalctl -u edgesentinel-gateway -n 100 --no-pager
  journalctl -u edgesentinel-monitor -n 100 --no-pager
  journalctl -u edgesentinel-backend -n 100 --no-pager
  journalctl -u edgesentinel-backup -n 20 --no-pager
  ```
- **AI 엔진 회전 파일 로그:** `logs/edgesentinel.log` (기본 `10MB × 5` 회전, `ls -lh logs/edgesentinel.log*`)

---

## 6. 장애 대응 표

| 증상 | 확인 명령 | 조치 |
| --- | --- | --- |
| `overall: unknown` (모니터 정지 또는 `health.json` stale) | `systemctl status edgesentinel-monitor`<br>`ls -l /dev/shm/edgesentinel/` | `journalctl -u edgesentinel-monitor -n 50` 확인 후 `sudo systemctl restart edgesentinel-monitor` |
| `mqtt: disconnected`, `spool_pending` 증가 | `systemctl status mosquitto`<br>`ls -la data/spool/` | `sudo systemctl restart mosquitto` 후 spool 자동 복구 대기 (`data/spool/bad/`에 격리된 파일이 있으면 원인 확인) |
| `uplink_disconnected`, `uplink_backlog_high`, `uplink_backlog_expired` | `journalctl -u edgesentinel-gateway -n 50`<br>`python3 scripts/show_status.py` | 상위 브로커 네트워크·인증(`/etc/edgesentinel/uplink.env`) 확인. 72시간 초과 만료분은 상위로 재전송하지 않으며 30일 후 보존 정리로 삭제 |
| `sensors: stale`, `sensor_alert_active:<id>` | `curl -s http://127.0.0.1:8000/api/sensors \| python3 -m json.tool` | 센서 전원·네트워크·배터리 확인, 임계 초과 현장 점검 후 정상화 확인 |
| `db_size_high` 또는 디스크 부족 | `df -h .`<br>`ls -lh data/edgesentinel.db* data/backups/` | 보존 일수(`config/config.yaml`) 확인, 오래된 백업/스냅샷 점검, 필요 시 4절 수동 `VACUUM` 수행 |
| 서비스 `failed` (종료 코드 `2`: 설정 오류) | `python3 scripts/check_config.py`<br>`journalctl -u <service> -n 30` | `config/config.yaml` 또는 `/etc/edgesentinel/*.env` 수정 후 `sudo systemctl reset-failed <service> && sudo systemctl start <service>` |
| 대시보드/API `401 Unauthorized` | `sudo cat /etc/edgesentinel/backend.env` | LAN 개방 모드(`0.0.0.0`)에서 `Authorization: Bearer <TOKEN>` 헤더 또는 대시보드 토큰 입력란에 동일 토큰 입력 |

---

## 7. LAN 센서 계정 추가·삭제

LAN 센서용 Mosquitto 포트(`1885`), 계정 추가·삭제(`scripts/sensor_user.sh`), 방화벽 예시는 [docs/security.md](security.md)를 참고하세요.
