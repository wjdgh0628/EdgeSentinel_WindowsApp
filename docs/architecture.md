# EdgeSentinel 구조

장치 안에서 어떤 프로세스가 무엇을 하고, 데이터가 어디를 거치며, 장애가 나면 어떻게 되는지 정리한 문서입니다. 수치와 동작은 코드의 기본 설정(`config/config.yaml`, `deploy/`) 기준입니다.

## 1. 전체 구조

```mermaid
flowchart TB
    CAM["USB 카메라<br/>/dev/video0"]
    LOCAL["장치 안 센서·시뮬레이터"]
    LAN["LAN 센서"]

    subgraph DEV["Orange Pi 5 Plus"]
        subgraph AIP["edgesentinel-ai"]
            AI["ai_engine<br/>카메라·DX-M1 추론"] --> AN["analytics<br/>추적·구역·라인"]
            AN --> EM["event_manager<br/>이벤트·스냅샷·발행"]
        end
        MQ["Mosquitto<br/>1883 로컬 / 1885 LAN"]
        GW["iot_gateway<br/>센서 수집·업링크"]
        DB[("SQLite WAL<br/>data/edgesentinel.db")]
        FS["파일<br/>data/events, data/spool"]
        SHM["/dev/shm/edgesentinel<br/>상태 JSON·미리보기"]
        MON["system_monitor<br/>진단·보존 정리"]
        REC["recovery_manager<br/>멈춤 감지"]
        BE["backend<br/>읽기 전용 API·대시보드"]
    end
    UP["상위 MQTT 브로커"]

    CAM --> AI
    LOCAL -- "1883" --> MQ
    LAN -- "1885 비밀번호·ACL" --> MQ
    EM --> DB
    EM --> FS
    EM -- "ai/detection, ai/event" --> MQ
    AI --> SHM
    MQ -- "sensor/+/data" --> GW
    GW <--> DB
    GW --> SHM
    GW -. "uplink.enabled일 때" .-> UP
    SHM <--> MON
    MON --> DB
    MON -- "system/*, gateway/status" --> MQ
    SHM -- "heartbeat.json" --> REC
    REC -. "SIGKILL" .-> AI
    DB -- "mode=ro" --> BE
    SHM --> BE
    FS --> BE
```

`analytics`와 `event_manager`는 별도 프로세스가 아니라 `ai_engine` 프로세스 안에서 도는 패키지입니다. `ai/detection`은 `ai_engine`이 직접 발행합니다.

| 폴더 | 내용 |
| --- | --- |
| `ai_engine/` | 카메라, NPU 추론, 프레임 파이프라인, 영상 재생 |
| `analytics/` | 추적기, 구역, 라인 (표준 라이브러리만 사용) |
| `event_manager/` | 이벤트 생성, 스냅샷, MQTT 발행, DB 실패 시 임시 보관 |
| `iot_gateway/` | MQTT 클라이언트, 센서 수집, 상위 전달 |
| `system_monitor/`, `recovery_manager/` | 진단·보존 정리, 멈춤 복구 |
| `backend/`, `database/` | 읽기 전용 API와 대시보드, SQLite 스키마와 저장소 |
| `config/`, `deploy/`, `scripts/`, `tests/` | 설정, systemd·Mosquitto 파일, 도구, 테스트 |

## 2. 프로세스

| 서비스 | 역할 | 쓰는 곳 | 죽었을 때 영향 |
| --- | --- | --- | --- |
| `edgesentinel-ai` | 추론, 추적, 이벤트 생성 | DB `events`, `data/events`, `data/spool`, `heartbeat.json`·`analytics.json`·`preview.jpg`, MQTT `ai/*`, `logs/` | 새 카메라 이벤트가 없음. 센서 수집, 대시보드는 계속 동작 |
| `edgesentinel-gateway` | 센서 수집·알림, 상위 전달 | DB 센서 테이블 3개와 `events`, `sensors.json`·`uplink.json`, 상위 MQTT | 센서 저장과 상위 전달이 멈춤. 카메라 이벤트는 계속 저장 |
| `edgesentinel-monitor` | 5초마다 진단, 10분마다 보존 정리 | `health.json`·`gateway_status.json`·`system_status.json`, MQTT `system/*`·`gateway/status`, 오래된 행과 스냅샷 삭제 | 통합 상태가 `unknown`이 되고 보존 정리가 멈춤 |
| `edgesentinel-recovery` | 5초마다 AI 멈춤 확인 | MQTT `system/recovery`, AI 프로세스에 `SIGKILL` | AI가 멈춰도 강제 종료하지 못함. AI가 스스로 죽은 경우는 systemd가 재시작 |
| `edgesentinel-backend` | API와 대시보드 | `preview.viewer`(시청 중 표시, 빈 파일)만. DB는 `mode=ro`로 엶 | 대시보드와 API만 중단 |
| `edgesentinel-backup.timer` | 매일 03:30(최대 5분 지연) DB 백업 | `data/backups/`(최근 7개) | 그날 백업이 없음 |

**재시작 정책**
- 서비스 5종 모두 `Restart=on-failure`, `RestartSec=5`입니다. 정상 종료(`SIGTERM`으로 스스로 끝난 경우 포함)는 다시 시작하지 않습니다.
- `ai`는 10분에 5회까지만 재시작합니다. 나머지는 systemd 기본 제한(10초에 5회)을 따릅니다.
- `recovery`를 뺀 4종은 설정 오류(종료 코드 2)면 재시작하지 않고 `failed`로 남습니다.
- 백업은 한 번 실행하고 끝나는 작업이라 실패해도 재시도하지 않습니다. 03:30에 꺼져 있었다면 켜진 뒤 실행합니다(`Persistent=true`).

## 3. 데이터 흐름

### 3.1 카메라 이벤트: 프레임에서 대시보드까지

1. `ai_engine/camera.py`가 1280×720 프레임을 읽고 `npu_adapter.py`가 DX-M1으로 추론합니다.
2. `analytics/tracker.py`가 탐지를 트랙으로 잇습니다. 3번 이상 매칭된 트랙만 확정합니다.
3. 확정 트랙마다 감지 이벤트를 1건 만들고, 신뢰도 기준을 넘은 트랙으로 구역과 라인을 판정합니다.
4. 이벤트마다 스냅샷을 `data/events/`에 저장한 뒤 `events` 행을 추가합니다. DB 저장이 실패하면 `data/spool/`에 JSON으로 남깁니다.
5. 로컬 MQTT `edgesentinel/ai/event`로 QoS 1 발행하고, PUBACK을 받으면 `mqtt_published_at`을 기록합니다.
6. 1초마다 `analytics.json`, 2초마다 `preview.jpg`를 `/dev/shm/edgesentinel/`에 씁니다. 대시보드를 보는 동안에는 `preview.jpg`를 초당 10장까지 씁니다. 그리기와 JPEG 압축은 별도 스레드가 맡아 추론을 기다리게 하지 않습니다.
7. `backend`가 DB와 상태 파일을 읽고, 대시보드가 5초마다 API를 조회합니다. 미리보기만 새 이미지가 생기는 대로 받습니다.

### 3.2 센서 측정값: 수신에서 업링크까지

1. 센서가 `edgesentinel/sensor/{sensor_id}/data`로 발행합니다. LAN 센서는 1885 포트에서 인증합니다.
2. 게이트웨이의 수신 콜백이 원본과 수신 시각을 `sensor_inbox`에 바로 저장합니다.
3. 메인 루프가 최대 200건씩 꺼내 형식, 범위, 단위, 토픽과 `sensor_id`의 일치를 검사합니다.
4. 통과한 값을 `sensor_readings`에 저장합니다. 센서·종류·측정 시각이 같으면 중복으로 보고 버립니다.
5. 임계값을 넘거나 정상으로 돌아오면 이벤트와 알림 상태를 한 트랜잭션으로 저장합니다.
6. 업링크가 켜져 있으면 `events`에서 전달하지 않은 72시간 이내 이벤트를 오래된 순서로 초당 최대 10건 보내고, PUBACK 뒤 `uplink_forwarded_at`을 기록합니다.

상위로 가는 것은 이벤트(카메라 이벤트, 센서 알림·해제)뿐입니다. 센서 측정값 자체와 스냅샷 이미지는 보내지 않습니다.

### 3.3 멈춤 복구: 하트비트에서 재시작까지

1. AI 메인 루프가 1초마다 `heartbeat.json`에 PID, `instance_id`, 루프 시각을 씁니다.
2. `recovery_manager`가 5초마다 읽고, 하트비트의 PID가 systemd의 `MainPID`와 같은지 확인합니다.
3. 루프 시각이 30초 넘게 그대로면 `stalled`입니다. 시작 중(`phase: starting`)에는 120초를 기다립니다. 루프는 돌지만 추론이 30초 넘게 한 번도 성공하지 못하고 계속 실패할 때도 같은 절차로 재시작합니다(`reason: inference_failing`).
4. 10분에 3회 이내면 `edgesentinel/system/recovery`에 알리고 `SIGKILL`을 보냅니다. 넘으면 `limit_reached`만 알립니다.
5. systemd가 5초 뒤 새 프로세스를 띄우고 새 `instance_id`가 기록됩니다.

2026-12-22 시연에서는 멈춘 뒤 강제 종료까지 31.8초, 새 프로세스까지 39.6초, 프레임 처리 재개까지 41.0초였습니다([8주차 Day 3](week8_results.md), 1회).

## 4. 장애별 동작

| 장애 | 동작과 데이터가 남는 곳 | 복구 | 확인 |
| --- | --- | --- | --- |
| 로컬 브로커 중지 | 카메라 이벤트는 DB에 `mqtt_published_at` 없이 남음. 실시간 탐지(`ai/detection`)는 보관하지 않음. 센서 메시지는 장치에 도착하지 못하므로 센서가 재전송해야 함. `overall: degraded` | 자동 재접속 후 5초마다 최대 20건씩 재발행 | 실기기([2주차](week2_results.md) 1절, [5주차](week5_results.md) Day 5) |
| 상위 서버 단절 | 이벤트가 DB에 `uplink_forwarded_at` 없이 남음. `overall`은 그대로이고 경고만 표시 | 재연결 후 오래된 순서로 전송. 72시간이 지난 이벤트는 보내지 않음. QoS 1이라 드물게 중복될 수 있어 상위에서 `event_id`로 걸러야 함 | 실기기([4주차](week4_results.md) Day 2~3, [5주차](week5_results.md) Day 5). 8주차에는 다시 시연하지 않음 |
| DB 잠김 | 쓰기마다 최대 5초 대기. AI는 한 번 잠김을 만나거나 DB 호출이 1초 이상 걸리면 5초 동안 DB를 건너뛰므로 대기가 쌓여 멈춤으로 판정되지 않음. 카메라 이벤트는 `data/spool/*.json`에, 그 파일도 못 쓰면 메모리(500건)에 보관. 센서 메시지는 메모리 큐(1,000건)에 보관하고 넘치면 버린 수를 `queue_dropped`에 기록 | 5초마다 보관 파일을 최대 20건씩 DB로 옮김. 센서 큐는 다음 루프에서 재시도. 메모리에만 있던 것은 프로세스가 강제 종료되면 사라짐 | 센서는 실기기([4주차](week4_results.md) Day 4 보완: 25초 잠금, 5건 모두 저장), 카메라 쪽은 단위 테스트 |
| 카메라 분리 | 프레임을 못 읽는 동안 새 이벤트 없음. AI 루프와 하트비트는 계속 돌아 재시작하지 않음. `camera: missing`, `overall: degraded` | 연속 10회 실패하면 닫고 3초 간격으로 다시 엶 | 실기기([3주차](week3_results.md) 4·5절) |
| NPU 오류 | 실행 중 추론 예외면 그 프레임을 건너뛰고 계속 진행. 프레임이 30초 넘게 없으면 `degraded`. 장치 파일이 없거나 `dxcli -s`가 실패해도 `degraded` | 추론이 다시 되면 이어짐. 예외만 30초 넘게 반복되면 AI 멈춤과 같은 절차로 재시작. 10분에 3회를 넘으면 더 재시작하지 않고 추론만 계속 시도. 추론 호출이 멈춰 루프가 서면 AI 멈춤으로 처리. 시작 후 첫 추론에서 NPU 사용이 확인되지 않으면 종료 코드 2로 멈춤 | 재시작 판정은 모의 추론 오류로 테스트([8주차](week8_results.md) Day 4 보완). 실기기에서 NPU 오류를 만든 기록은 없음 |
| AI 멈춤 | 이미 저장한 이벤트는 DB에 있음. 멈춘 동안의 영상은 분석하지 않음 | 3.3절. 재시작하면 추적 번호, 구역 상태, 누적 라인 수는 처음부터 다시 시작 | 실기기([8주차](week8_results.md) Day 3) |
| 게이트웨이 재시작 | 센서가 QoS 1로 보내면 브로커가 메시지를 보관(대기열 1,000건). 처리 전 메시지는 `sensor_inbox`, 알림 상태는 `sensor_alert_state`, 보낼 이벤트는 `events`에 남음 | 다시 뜨면 보관된 메시지를 받고 센서 목록과 알림 상태를 DB에서 복원 | 실기기([4주차](week4_results.md) Day 4 보완: 중지 중 보낸 10건 모두 저장, [6주차](week6_results.md) Day 5) |

## 5. 설계 결정과 이유

**기능별로 서비스를 나눔.** AI, 게이트웨이, 모니터, 복구, 백엔드를 한 프로그램으로 합치지 않았습니다. 한쪽이 죽어도 나머지가 계속 돌고, 멈춘 AI를 바깥에서 종료할 수 있습니다. 모니터를 강제 종료했을 때 AI의 PID가 바뀌지 않은 것을 확인했습니다([3주차](week3_results.md) 4절).

**상태는 `/dev/shm` 파일로 공유.** 상태 확인을 MQTT에만 맡기지 않았습니다. 브로커가 죽어도 `show_status.py`와 백엔드가 상태를 읽을 수 있고([5주차](week5_results.md) Day 1), 미리보기 이미지는 디스크에 남지 않습니다([보안 문서](security.md)). 재부팅하면 사라지므로 보존할 데이터는 두지 않습니다.

**SQLite WAL과 5초 대기.** 여러 프로세스가 DB 파일 하나를 같이 쓰므로 WAL 모드와 `busy_timeout_sec: 5.0`을 씁니다. 백엔드가 조회하는 동안 AI 쪽 `database is locked` 오류는 0건이었습니다([5주차](week5_results.md) Day 2). 그래도 저장에 실패할 때를 위해 임시 보관 파일을 뒀습니다.

**업링크는 DB를 거침.** AI가 상위 서버로 직접 보내지 않고, 게이트웨이가 DB에서 미전달 이벤트를 읽어 보냅니다. 단절과 재시작을 거쳐도 보낼 목록이 남습니다. 상위 중지 중 게이트웨이를 재시작했을 때 남은 1건만 전달된 것을 확인했습니다([4주차](week4_results.md) Day 2~3).

**센서 메시지는 먼저 Inbox에 저장.** `paho-mqtt` 1.5.1은 수신 콜백을 부르기 전에 PUBACK을 보내고 수동 확인을 지원하지 않습니다. 메모리에만 두면 브로커는 전달이 끝났다고 보는데 데이터는 사라질 수 있어, 콜백에서 바로 `sensor_inbox`에 저장합니다([4주차](week4_results.md) Day 4 보완).

**백엔드는 읽기 전용.** DB를 `mode=ro`로 열고, 스키마를 만들거나 바꾸는 `EventRepository`를 쓰지 않습니다. 조회 화면이 운영 데이터를 바꿀 수 없는 대신 대시보드에서 설정 변경이나 원격 제어는 할 수 없습니다([5주차](week5_results.md) Day 2).

**추적기는 직접 구현.** 새 pip 패키지를 추가하지 않는 조건에서 표준 라이브러리만으로 IoU와 중심 거리 기반 추적기를 만들었습니다([7주차](week7_results.md) Day 1). 프레임당 부하는 작지만 외형 정보를 쓰지 않아 오래 가려지거나 탐지가 끊기면 같은 사람에게 새 번호가 붙습니다.

## 6. SQLite 테이블

`database/db.py`가 만들고, 시작할 때 부족한 열과 인덱스를 추가합니다.

| 테이블 | 내용 | 주요 열 | 삭제 |
| --- | --- | --- | --- |
| `events` | 카메라 이벤트, 센서 알림·해제 | `event_id`(PK), `event_type`, `source`, `captured_at`, `snapshot_path`, `details_json`, `mqtt_published_at`, `uplink_forwarded_at` | 30일. 열려 있는 알림의 원본은 유지 |
| `sensor_readings` | 검증을 통과한 측정값 | `sensor_id`, `type`, `value`, `unit`, `measured_at`, `received_at`. (`sensor_id`, `type`, `measured_at`) 유일 | 30일 |
| `sensor_inbox` | 처리 전 센서 메시지 원본 | `topic`, `payload`, `received_at` | 처리하면 삭제 |
| `sensor_alert_state` | 센서·규칙별 알림 상태 | (`sensor_id`, `rule_key`)(PK), `state`, `since`, `alert_event_id`, `suppressed` | 자동 삭제 없음 |

스냅샷 파일은 7일 또는 총 2,000MB를 넘으면 오래된 것부터 지우고, 해당 이벤트의 `snapshot_path`를 비웁니다.
