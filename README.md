# EdgeSentinel for Windows

웹캠 영상에서 사람을 감지하고 센서 값을 모아, 결과를 브라우저 대시보드로 보여 주는 Windows PC용 EdgeSentinel입니다. NPU나 별도 장비 없이 일반 PC의 CPU로 동작합니다.

Orange Pi와 DEEPX NPU에서 동작하는 원래 버전은 [sideproject_EdgeSentinel](https://github.com/wjdgh0628/sideproject_EdgeSentinel)에 있습니다. 이 저장소는 그 코드에 Windows 지원을 더한 것입니다.

> **English summary.** EdgeSentinel for Windows runs YOLO26n on a webcam using only the CPU, tracks people through a zone and across a line, collects MQTT sensor readings with threshold alerts, restarts the AI automatically when it fails, stores events in local SQLite, and shows a live dashboard in the browser. `build_app.bat` packages it as a desktop app that needs no Python; `start_windows.bat` runs it from source. The original version for the Orange Pi 5 Plus and DEEPX DX-M1 NPU lives in a separate repository.

## 앱으로 실행

`EdgeSentinel` 폴더의 `EdgeSentinel.exe`를 더블클릭하면 앱 창에 대시보드가 뜹니다. Python과 인터넷 연결이 필요 없습니다. 처음 화면이 나오기까지 20~30초쯤 걸리고, 창을 닫으면 웹캠도 꺼집니다.

- 폴더째로 옮기세요. `EdgeSentinel.exe`만 따로 옮기면 실행되지 않습니다.
- 다른 PC에서는 "Windows의 PC 보호" 경고가 나올 수 있습니다. 서명하지 않은 프로그램이기 때문입니다.
- 앱 창은 Microsoft Edge WebView2로 그립니다. Windows 11에는 들어 있습니다.
- 사진, 기록, 설정은 `%LOCALAPPDATA%\EdgeSentinel`에 저장합니다. 앱의 **파일** 메뉴에서 바로 열 수 있습니다.

### 앱 만들기

Python 3.12 이상이 있는 Windows PC에서 `build_app.bat`을 실행합니다. `dist\EdgeSentinel`에 앱 폴더(약 640MB)가, `dist\EdgeSentinel-Windows.zip`에 옮기기 좋은 압축 파일(약 250MB)이 생깁니다.

## 소스로 실행

1. [Python](https://www.python.org/downloads/) 3.12 이상을 설치합니다. 시험한 버전은 3.15입니다.
2. 이 저장소를 내려받습니다.
   ```powershell
   git clone https://github.com/wjdgh0628/EdgeSentinel_WindowsApp.git
   ```
3. 폴더 안의 `start_windows.bat`을 더블클릭합니다.

처음에는 필요한 패키지와 AI 모델(약 6MB)을 내려받으므로 인터넷 연결이 필요하고 몇 분 걸릴 수 있습니다. 그 뒤에는 인터넷 없이 동작합니다. 준비가 끝나면 브라우저에 <http://127.0.0.1:8000/>이 열립니다. 끝낼 때는 검은 창에서 `Ctrl+C`를 누르거나 창을 닫습니다.

| 옵션 | 뜻 |
| --- | --- |
| `--port 8011` | 8000 포트가 이미 쓰일 때 다른 포트 사용 |
| `--no-browser` | 브라우저를 자동으로 열지 않음 |
| `--config 파일` | 다른 설정 파일 사용 |
| `--duration 60` | 60초 뒤 자동 종료 |

예: `.\start_windows.bat --port 8011`

## 되는 것과 안 되는 것

| 되는 것 | 이 버전에 없는 것 |
| --- | --- |
| 웹캠 실시간 화면, 사람·자전거·자동차 감지와 추적 | 상위 서버 전달 |
| 구역 진입·체류, 선 통과 집계 | Windows 시작 때 자동 실행 |
| 이벤트와 사진 저장, 대시보드 | GPU·NPU 가속, 설치 프로그램 |
| 센서 값 수집과 임계값 알림, AI 자동 복구 | 앱 자체가 꺼졌을 때 다시 켜기 |
| PC 온도와 CPU, GPU, NPU, RAM, SSD 사용량 | CPU 코어별 온도, 팬 속도 |

## PC 상태 보기

대시보드의 **내 PC** 칸이 2초마다 바뀝니다. 관리자 권한이나 다른 프로그램은 필요 없습니다.

- 사용량은 이 PC 전체의 값입니다. EdgeSentinel의 AI는 CPU로 동작하므로, GPU와 NPU 값은 다른 프로그램과 Windows가 쓰는 양입니다.
- 온도는 Windows가 알려 주는 시스템 온도 센서(ACPI) 값입니다. CPU 코어 온도와 다를 수 있고, 온도를 제공하지 않는 PC에서는 `-`로 나옵니다.
- SSD의 큰 숫자는 저장 공간 사용률이고, **활동**은 읽고 쓰느라 바쁜 시간의 비율입니다.

## 센서 연결

센서는 MQTT로 값을 보냅니다. 앱이 직접 받으므로 Mosquitto 같은 브로커는 필요 없습니다.

- **센서 없이 확인하기**: 앱의 **센서** 메뉴에서 시험 버튼을 누르면 가짜 온도가 들어와 대시보드에 알림이 떴다가 해제됩니다.
- **ESP32 같은 다른 기기**: 같은 창에서 센서 이름을 등록하면 주소, 포트(1885), 사용자 이름, 비밀번호, 보낼 내용이 나옵니다. 비밀번호는 그때 한 번만 보입니다. 첫 등록 때 Windows 방화벽이 물으면 개인 네트워크에서만 허용하세요. 등록한 센서가 없으면 이 포트는 열리지 않습니다.
- **이 PC의 프로그램**: `127.0.0.1:1883`으로 비밀번호 없이 보냅니다. 토픽은 `edgesentinel/sensor/센서이름/data`입니다.

온도 40°C 같은 알림 기준은 설정 파일의 `sensors.rules`에서 바꿉니다. LAN 구간은 암호화하지 않으므로 믿을 수 있는 네트워크에서만 쓰세요. 센서 등록 창은 앱에만 있습니다.

## 자동 복구

AI가 꺼지면 5초 뒤에, 30초 넘게 멈추거나 추론에 계속 실패하면 곧바로 다시 시작합니다. 10분에 3번까지만 시도하고, 그 뒤에는 기다렸다가 다시 시도합니다. 횟수와 이유는 대시보드의 AI 상태와 `logs\service.log`에 남습니다. 끄려면 `recovery.enabled`를 `false`로 바꾸세요.

## 웹캠 영상은 어디에 저장되나

- 영상은 PC 밖으로 보내지 않습니다. 대시보드도 이 PC에서만 열립니다.
- 아래 위치는 소스로 실행할 때 기준입니다. 앱은 같은 폴더들을 `%LOCALAPPDATA%\EdgeSentinel` 안에 만듭니다.
- 이벤트가 생긴 순간의 사진을 `data\events`에, 기록을 `data\edgesentinel.db`에 저장합니다. 사진은 7일, 이벤트와 센서 기록은 30일 뒤 지웁니다. 프로그램이 실행 중일 때만 정리합니다. 센서 비밀번호는 원문 대신 해시만 `data\sensor_users.json`에 저장합니다.
- `data`와 `logs` 폴더는 Git에 올라가지 않습니다. 모두 지우려면 프로그램을 끄고 두 폴더를 삭제하세요. AI 모델은 다음 실행 때 다시 내려받습니다.

## 설정

[config/windows.yaml](config/windows.yaml)을 고치고 다시 실행합니다. 앱에서는 **파일 > 설정 파일 열기**로 엽니다.

| 하고 싶은 것 | 바꿀 값 |
| --- | --- |
| 다른 웹캠 사용 | `camera.device_index`를 1, 2로 |
| 웹캠이 열리지 않음 | `camera.api`를 `"msmf"`로. Windows 설정의 카메라 권한과 다른 앱의 카메라 사용도 확인 |
| 화면 좌우가 뒤집힘(글자가 거꾸로 보임) | `camera.flip_horizontal`을 `true`와 `false` 중 반대 값으로 |
| 구역과 선 위치 | `analytics.zones`, `analytics.lines` ([설명](docs/analytics.md)) |
| 더 확실한 것만 감지 | `events.class_thresholds`를 높게 |

문제가 생기면 `logs\edgesentinel.log`, `logs\ai_stderr.log`, `logs\service.log`를 확인하세요.

## 측정 결과

2026-12-22, Intel Core Ultra 5 228V 노트북과 내장 웹캠(1280×720)으로 1~2분씩 실행해 쟀습니다. 장시간 실행은 시험하지 않았습니다.

| 항목 | 값 |
| --- | --- |
| AI 분석 속도 | 초당 약 17~24장 |
| 대시보드 화면 | 초당 15장(설정값) |
| 실행 프로그램을 강제로 끈 뒤 웹캠이 꺼지기까지 | 약 1~2초 |

한 사람의 일부가 가려지거나 화면 가장자리에 걸리면 여러 명으로 셀 수 있습니다. 정확한 인원 집계에는 맞지 않습니다.

## 개발

```powershell
.venv\Scripts\python -m unittest tests/test_pc_version.py tests/test_pc_sensors.py tests/test_pc_recovery.py tests/test_pc_hardware.py
```

`docs` 폴더와 나머지 테스트는 Orange Pi 버전에서 그대로 가져왔습니다. 전체 테스트는 Linux에서 실행합니다. 일부가 POSIX 신호와 bash를 사용해 Windows에서는 실패합니다.

## 라이선스

이 저장소의 코드는 [GNU AGPL-3.0](LICENSE)을 따릅니다. AI에 쓰는 `ultralytics`와 YOLO26n 모델도 AGPL-3.0입니다. 모델 파일은 저장소에 넣지 않고 처음 실행할 때 Ultralytics 공식 배포처에서 내려받습니다.
