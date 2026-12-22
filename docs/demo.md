# EdgeSentinel 데모

## 1부. PC에서 보기

NPU와 카메라가 없는 PC에서 대시보드가 움직이는 모습을 봅니다. DX-M1 NPU로 미리 기록해 둔 탐지 결과를 원본 영상과 함께 실시간 속도로 재생하고, 추적·구역·라인·이벤트 저장·백엔드는 장치와 같은 코드를 그대로 사용합니다.

### 준비

- Python 3.10 (Orange Pi, CI와 같은 버전). `requirements-dev.txt`에 고정한 numpy 2.2.6은 Python 3.10~3.13용 설치 파일만 제공하므로 3.14 이상에서는 설치되지 않습니다. Windows에서는 데모만 지원하고, 전체 테스트는 Linux에서 실행합니다.
- 처음 한 번은 패키지와 영상(약 8MB)을 내려받을 인터넷 연결이 필요합니다. 그 뒤에는 오프라인에서 동작합니다.

Linux / macOS:

```bash
python3.10 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

Windows (PowerShell):

```powershell
py -3.10 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

### 실행

```bash
python scripts/demo.py --download     # 처음 한 번: 영상을 내려받고 데모 시작
python scripts/demo.py                # 이후
```

브라우저에서 <http://127.0.0.1:8010/>을 엽니다. 재생은 약 80초이고, 끝나면 터미널에 요약이 나옵니다. 대시보드는 `Ctrl+C`를 누를 때까지 열려 있습니다.

| 옵션 | 뜻 |
| --- | --- |
| `--port 8011` | 8010 포트가 이미 쓰일 때 다른 포트 사용 |
| `--exit-when-done` | 재생이 끝나면 요약을 출력하고 바로 종료 |
| `--video`, `--dets`, `--config` | 다른 영상, 탐지 기록, 구역·라인 설정 사용 |

`--download`를 붙이지 않으면 네트워크에 접속하지 않습니다. 내려받은 영상은 SHA-256을 확인한 뒤에만 `data/clips/vtest.avi`로 저장합니다.

### 화면에서 볼 것

1. **구역·라인 미리보기**: 2초마다 갱신됩니다. 노란 사각형이 `plaza` 구역, 파란 선이 `walkway` 라인이고, 추적 중인 사람마다 번호가 붙습니다.
2. **실시간 분석**: 구역 안 인원과 라인을 들어가고 나간 수가 바뀝니다.
3. **이벤트 목록**: 사람 감지, 구역 진입·체류·이탈, 라인 통과가 새로 쌓입니다.
4. **이벤트 상세**: 사람 감지 행을 누르면 그 순간의 스냅샷이 열립니다. 라인 통과 이벤트는 설정상 스냅샷을 저장하지 않습니다.

재생이 끝났을 때의 수치는 항상 같습니다: `walkway in 4 / out 9`, `person_detected 73`, `plaza enter 44 / dwell 6`.

### 보여 주는 것과 보여 주지 않는 것

| 보여 주는 것 | 보여 주지 않는 것 |
| --- | --- |
| 추적, 구역·라인 분석, 이벤트와 스냅샷 저장, 읽기 전용 API와 대시보드 | 실시간 NPU 추론(추론 시간은 `0 ms`로 표시), 카메라 입력 |
| 실제 DX-M1 탐지 결과에 대한 분석 결과 | 장애 감지와 자동 복구, 센서, MQTT, 상위 서버 전달 |

- NPU·카메라·서비스 등 상태 카드는 `unknown`, "모니터가 상태 파일을 갱신하지 않음" 주의가 정상입니다. 상태를 쓰는 서비스가 데모에는 없기 때문입니다.
- 재생이 끝나고 30초가 지나면 실시간 분석이 오래된 상태로 표시됩니다.
- `person_detected 73`은 눈으로 센 사람 수(35~45명)보다 많습니다. 멀리 있는 작은 사람을 모델이 자주 놓쳐 같은 사람에게 번호가 다시 붙기 때문입니다. 자세한 내용은 [week7_results.md](week7_results.md)를 참고하세요.

DB와 스냅샷은 임시 폴더에만 저장하고 정상 종료할 때 삭제합니다. 운영 DB, `/dev/shm/edgesentinel`, MQTT, NPU를 사용하지 않으므로 Orange Pi에서 서비스를 켜 둔 채 실행해도 됩니다.

### 영상 출처

[OpenCV](https://github.com/opencv/opencv) 저장소의 샘플 영상 [`samples/data/vtest.avi`](https://github.com/opencv/opencv/blob/4.x/samples/data/vtest.avi)입니다. 이 저장소에는 포함하지 않고 필요할 때 내려받습니다.

## 2부. 실기기 시연

Orange Pi에서 장애를 일부러 만들고 스스로 복구되는 과정을 보여 줍니다. 모두 SSH로 할 수 있고 카메라 앞에 설 필요가 없습니다. `orangepi` 사용자로 저장소 폴더에서 실행하며, 1~3번 장면은 `sudo`가 필요 없습니다.

```bash
python3 scripts/demo_device.py kill   --yes   # 1. 강제 종료
python3 scripts/demo_device.py stall  --yes   # 2. 멈춤
python3 scripts/demo_device.py sensor         # 3. 센서 알림
```

| 장면 | 하는 일 | 화면에서 볼 것 | 측정한 시간 (2026-12-22, 각 1회) |
| --- | --- | --- | --- |
| `kill` | AI 프로세스에 `SIGKILL` | AI 엔진 카드의 인스턴스가 바뀌고 다시 `ok` | 새 프로세스 7.8초, 프레임 증가 9.4초 |
| `stall` | AI 프로세스에 `SIGSTOP` | 약 30초 뒤 Recovery Manager가 강제 종료하고 새 인스턴스로 바뀜 | 강제 종료 31.8초, 새 프로세스 39.6초, 프레임 증가 41.0초 |
| `sensor` | 24°C 2건 → 43°C 4건 → 24°C 2건 전송 | 이벤트 목록에 센서 알림과 알림 해제가 1건씩 | 알림 3.3초, 해제 6.5초 |

- 서비스 5종이 `active`이고 AI 엔진이 `ok`일 때만 시작합니다. 아니면 아무것도 하지 않고 종료 코드 2로 끝납니다. `stall`은 Recovery Manager가 `--enable-kill`로 실행 중인지도 확인합니다.
- `kill`과 `stall`은 `--yes`가 없으면 할 일만 출력합니다. 실행하는 동안 감시가 잠깐 끊깁니다.
- `stall`이 시간 초과나 `Ctrl+C`로 끝나면, 멈춰 둔 프로세스가 아직 살아 있을 때 `SIGCONT`로 되돌립니다.
- 마지막 줄은 JSON 요약이고, `--json PATH`로 저장할 수 있습니다.
- `sensor`는 실행할 때마다 `demo-날짜-시각` 센서를 새로 만듭니다. 측정값은 보존 기간(30일) 동안 남습니다.

> **재시작 제한:** Recovery Manager는 10분에 3회, systemd는 10분에 5회까지만 AI를 다시 살립니다. `kill`과 `stall`을 짧은 간격으로 되풀이하지 마세요. 제한을 넘으면 AI가 멈춘 채로 남습니다.

멈춤 복구 메시지를 함께 보려면 다른 터미널에서 실행합니다.

```bash
mosquitto_sub -t edgesentinel/system/recovery -v
```

### 4. 상위 서버 단절·복구 (수동)

설정을 바꾸고 `sudo`가 필요해서 스크립트에 넣지 않았습니다. 밀린 이벤트를 초당 최대 10건씩 먼저 보내므로, `show_status.py`의 `backlog`가 3,000건을 넘으면(5분 초과) 하지 않습니다. 2026-12-22에는 3,310건이라 하지 않았습니다. 측정 결과는 [week5_results.md](week5_results.md)의 Day 5 표 3번에 있습니다(중지 중 `overall: ok` 유지, 복구 후 9초에 전달, 중복 0건).

1. 설정을 백업하고 시험용 브로커를 띄웁니다.
   ```bash
   cp config/config.yaml /tmp/config.yaml.bak
   mosquitto -p 1884
   ```
2. `config/config.yaml`의 `uplink`를 `enabled: true`, `host: "127.0.0.1"`, `port: 1884`로 바꾸고 `sudo systemctl restart edgesentinel-gateway`를 실행합니다.
3. `backlog`가 0이 되면 1884 브로커를 끄고 `python3 scripts/demo_device.py sensor`를 실행합니다. `backlog`가 늘고 `overall=ok`가 유지되는지 봅니다.
4. 1884 브로커를 다시 띄워 밀린 이벤트가 도착하고 `event_id`가 중복되지 않는지 봅니다.
5. **원복합니다.**
   ```bash
   cp /tmp/config.yaml.bak config/config.yaml
   sudo systemctl restart edgesentinel-gateway
   ```

### 끝나고 확인할 것

- [ ] `python3 scripts/show_status.py`에서 `overall=ok`, 서비스 5종 `active`, `spool=0`
- [ ] `git diff config/config.yaml`이 비어 있음
- [ ] 4번을 했다면 1884 브로커 종료
