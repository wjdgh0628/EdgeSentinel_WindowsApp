# EdgeSentinel 네트워크 및 센서 보안 가이드

## 1. 노출 포트 요약

| 포트 | 용도 | 바인딩 | 인증 |
| --- | --- | --- | --- |
| `1883` | 로컬 서비스 MQTT (`ai_engine`, `monitor`, `recovery`, `gateway`) | `127.0.0.1` | 없음(루프백 전용) |
| `1884` | 시험용 상위 브로커 | (시험 시에만 실행) | 시험용 |
| `1885` | LAN 센서 MQTT | `0.0.0.0` | 비밀번호 + 센서별 ACL |
| `8000` | 백엔드/대시보드 | 기본 `127.0.0.1`, LAN 개방 시 토큰 필수 | Bearer 토큰 (`>=16`자) |

## 2. 이중 보호 구조 (ACL + 게이트웨이 검증)

- **브로커 ACL (`deploy/mosquitto/edgesentinel.acl`):**
  - `pattern write edgesentinel/sensor/%u/data` 규칙만 허용하며, `read`/`readwrite` 권한은 부여하지 않습니다.
  - 사용자명(`%u`)은 곧 `sensor_id`이며, 인증된 센서는 자기 토픽에만 발행할 수 있고 다른 센서의 토픽이나 제어/상태 토픽에는 접근할 수 없습니다.
  - Mosquitto는 ACL로 거부된 `PUBLISH`를 에러 없이 조용히 버립니다(클라이언트는 PUBACK을 받을 수 있으나 브로커가 구독자에게 전달하지 않음).
- **게이트웨이 검증 (`iot_gateway/sensors.py`):**
  - `edgesentinel-gateway`는 `127.0.0.1:1883`으로 `edgesentinel/sensor/+/data`를 구독하며, 토픽의 `sensor_id`와 JSON 페이로드 내부 `sensor_id`가 일치하는지 검증(`sensor_id_mismatch`)합니다.
  - 따라서 브로커 ACL과 게이트웨이 검증이 결합되어, **인증된 센서는 자기 ID로만 DB에 데이터를 적재**할 수 있습니다.
  - 거부 사유별 카운터(`sensor_id_mismatch`, `invalid_sensor_id` 등)는 `/dev/shm/edgesentinel/sensors.json`의 `stats.rejected`에 기록됩니다.

## 3. LAN 센서 추가 절차

### 3.1 브로커 설정 설치 (최초 1회)
```bash
sudo cp deploy/mosquitto/edgesentinel.conf /etc/mosquitto/conf.d/edgesentinel.conf
sudo cp deploy/mosquitto/edgesentinel.acl /etc/mosquitto/edgesentinel.acl
```

### 3.2 센서 계정 생성·관리 (`scripts/sensor_user.sh`)
`sensor_id`는 게이트웨이 규칙(`^[A-Za-z0-9_-]{1,32}$`)만 허용합니다(`+`, `#`, `/`, `.` 불가).
```bash
# 계정 추가 (비밀번호는 대화식 입력, 파일 권한 640 / root:mosquitto 자동 설정)
sudo scripts/sensor_user.sh add env-lan-01

# 등록된 계정 목록 조회
sudo scripts/sensor_user.sh list

# 계정 삭제
sudo scripts/sensor_user.sh del env-lan-01

# ID 형식 검증 (root 불필요)
scripts/sensor_user.sh validate env-lan-01
```
계정 변경 후 `systemctl reload mosquitto`를 자동 시도합니다. 최초 리스너 추가 시에만 `sudo systemctl restart mosquitto`를 수동으로 실행하세요(로컬 서비스는 몇 초 내 자동 재접속).

### 3.3 센서 펌웨어 / 클라이언트 설정 예시
- **Host:** `<ORANGEPI_LAN_IP>`
- **Port:** `1885`
- **Username:** `env-lan-01` (반드시 `sensor_id`와 동일)
- **Password:** `sensor_user.sh add`에서 설정한 비밀번호
- **Topic:** `edgesentinel/sensor/env-lan-01/data`
- **QoS:** `1`
- **Payload 예시 (`ts`는 밀리초 정밀도 KST ISO 8601 권장):**
```json
{
  "schema_version": 1,
  "sensor_id": "env-lan-01",
  "type": "temperature",
  "value": 24.3,
  "unit": "C",
  "ts": "2026-12-21T15:00:00.123+09:00"
}
```

### 3.4 시뮬레이터로 동작 확인
```bash
export EDGESENTINEL_SENSOR_PASSWORD='<비밀번호>'
python3 scripts/sim_sensor.py --host '<ORANGEPI_LAN_IP>' --port 1885 --username env-lan-01 --count 3
```
비밀번호는 CLI 인자가 아니라 환경변수(`--password-env`, 기본 `EDGESENTINEL_SENSOR_PASSWORD`)로만 전달합니다.

## 4. 비밀 파일 위치와 권한

| 파일 | 용도 | 권장 소유·권한 |
| --- | --- | --- |
| `/etc/edgesentinel/*.env` | 업링크·백엔드 토큰 등 환경변수 | `root:root` 또는 서비스 사용자, `600` |
| `/etc/mosquitto/edgesentinel.passwd` | LAN 센서 MQTT 계정 해시 | `root:mosquitto`, `640` |

비밀번호 파일(`*.passwd`)은 `.gitignore`에 포함되어 저장소에 커밋되지 않습니다.

## 5. 방화벽(ufw) 예시 (선택 사항, 자동 적용 안 함)

LAN 대역에서만 접근을 허용하려면 필요에 따라 수동 적용합니다:
```bash
sudo ufw allow from 192.168.0.0/24 to any port 1885 proto tcp
# 백엔드 대시보드를 LAN에 개방한 경우에만:
sudo ufw allow from 192.168.0.0/24 to any port 8000 proto tcp
```

## 6. 백엔드 LAN 개방과 토큰

`backend.host`가 기본값(`127.0.0.1`)이면 인증 없이 장치 안에서만 동작합니다. LAN에 열려면 16자 이상의 토큰이 필수입니다.

1. 토큰을 만들고 `/etc/edgesentinel/backend.env`에 적습니다. `scripts/install.sh`가 만든 템플릿의 주석을 풀고 값을 바꾸면 됩니다.
   ```bash
   python3 -c 'import secrets; print(secrets.token_urlsafe(24))'
   sudoedit /etc/edgesentinel/backend.env     # EDGESENTINEL_BACKEND_TOKEN=<만든 토큰>
   sudo chmod 600 /etc/edgesentinel/backend.env
   ```
2. `config/config.yaml`의 `backend.host`를 `"0.0.0.0"`으로 바꾸고 다시 시작합니다.
   ```bash
   sudo systemctl restart edgesentinel-backend
   ```
3. 대시보드의 토큰 입력란에 같은 값을 넣습니다. API는 `Authorization: Bearer <토큰>` 헤더를 사용합니다([api.md](api.md) 1절).

토큰 없이 LAN 모드로 설정하면 서비스가 `failed`로 멈추고 재시작하지 않습니다(`RestartPreventExitStatus=2`). `journalctl -u edgesentinel-backend`로 원인을 확인하고 토큰을 넣은 뒤 다시 시작하세요.

## 7. 실시간 미리보기 이미지 프라이버시

- AI 엔진이 생성하는 미리보기 이미지(`/dev/shm/edgesentinel/preview.jpg`)는 메모리 파일시스템(`/dev/shm`)에만 원자적으로 기록되며 디스크에 저장되지 않습니다(재부팅 시 자동 소멸).
- 미리보기 이미지는 읽기 전용 API(`GET /api/analytics/preview`, `Cache-Control: no-store`)를 통해서만 외부에 노출됩니다. LAN에 개방하면 이 API에도 6절의 토큰이 필요합니다.
- 대시보드를 보는 동안에는 이미지가 초당 10장까지 나가므로 사실상 실시간 영상입니다. `analytics.preview.live_fps: 0`이면 2초 간격 사진으로만 보입니다.
- `config/config.yaml`에서 `analytics.preview.enabled: false`로 설정하면 미리보기 생성을 완전히 끌 수 있습니다.

## 8. 한계 및 다음 단계

- 현재 `1885` 리스너는 평문 TCP 위에서 비밀번호 인증을 수행하므로, 같은 LAN 구간에서 패킷 스니핑에 노출될 수 있습니다.
- 신뢰할 수 없는 네트워크나 보안 요구가 높은 현장에서는 사설 CA 인증서를 발급해 TLS 리스너(`8883`)를 추가해야 합니다(아직 구현하지 않음).
- 백엔드도 HTTP로 동작하므로 LAN에 개방하면 토큰과 화면 내용이 암호화되지 않습니다. 가능하면 SSH 포트 포워딩([operations.md](operations.md) 8절)을 사용하세요.
