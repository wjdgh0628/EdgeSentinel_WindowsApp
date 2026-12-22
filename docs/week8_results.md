# EdgeSentinel 8주차 검증 결과

## Day 1: 누구나 재현되는 환경 + CI

### 1) 해결한 문제
- 깨끗한 Python 3.10 가상환경에서 `pip install -r requirements.txt` 실행 시 `PyYAML==5.4.1` 소스 빌드 오류(`build_ext ... cython_sources`)로 실패하던 문제.
- `ultralytics`가 `torch`까지 함께 설치해 테스트 전용 환경이 약 5.8GB로 비대해지던 문제.
- `tests/test_week7_integration.py`의 `test_07_vtest_dump_regression`이 `.gitignore` 대상인 `data/clips/` 파일에 의존해 Pi 밖에서 항상 skip되던 문제.

### 2) 변경 사항
- `ai_engine/npu_adapter.py`: `from ultralytics import YOLO`를 선택 import(`ImportError` 시 `YOLO = None`)로 변경. `NpuDetector.__init__`에서 기존 `ValueError`/`FileNotFoundError` 검사 이후 `YOLO is None`이면 `RuntimeError`(`requirements.txt` 설치 안내) 발생. 추론·후처리 코드 무변경.
- `requirements.txt`: 모든 패키지 버전 고정 유지, 맨 위에 Orange Pi 운영용 안내 주석 추가.
- `requirements-dev.txt`: NPU 없는 PC·CI용 의존성 추가 (`ultralytics` 제외, `opencv-python-headless==5.0.0.93`, `PyYAML==6.0.2`).
- `tests/fixtures/vtest_dets_yolo26n_w3.jsonl`: DX-M1 NPU `vtest.avi` 탐지 덤프(795줄, 646,801B, 키 `i/t/w/h/dets`)를 저장소 fixture로 커밋하고 `test_07_vtest_dump_regression`의 skip 조건 제거.
- `.github/workflows/tests.yml`: `push(main)` / `pull_request`에서 Python 3.10 + `requirements-dev.txt` + `scripts/check_config.py` + 통일 테스트 명령(`python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week*.py`) 실행.
- `README.md`: 전체 테스트 명령을 통일 명령(`tests/test_week*.py`, 230건)으로 갱신.

### 3) 확인 결과 (2026-12-22 KST)
| 환경 | 의존성 | 테스트 결과 | 비고 |
| --- | --- | --- | --- |
| 깨끗한 Python 3.10 venv (`ultralytics`/`torch` 미설치) | `requirements-dev.txt` | **230건 실행, 229 통과, 1 skip (`8.445s`)** | `check_config.py` OK, `test_07` 실제 실행, `NpuDetector` 예외 순서 확인, skip은 Playwright 1건만 |
| Orange Pi 5 Plus (시스템 Python 3.10.12) | `requirements.txt` (기존 유지) | **230건 실행, 229 통과, 1 skip (`8.334s`)** | `edgesentinel-ai` 재시작 후 `show_status.py` `ai_engine: ok`, `npu: ok`, `using_dx_m1_npu=True` 확인 |
| GitHub Actions (`ubuntu-latest`, Python 3.10) | `requirements-dev.txt` | **성공** (테스트 단계 약 7초, 작업 전체 31초) | [커밋 `42ad6cc` 실행 결과](https://github.com/wjdgh0628/sideproject_EdgeSentinel/actions/runs/50967907955), 워크플로: `.github/workflows/tests.yml` |

## Day 2: PC에서 한 줄로 보는 대시보드 데모

### 1) 변경 사항
- `scripts/demo.py`: 기록된 DX-M1 탐지와 `vtest.avi`를 실시간 속도로 재생하면서 같은 프로세스에서 읽기 전용 백엔드를 띄움. 추적·구역·라인·백엔드 로직은 기존 코드를 그대로 호출하고 새 패키지는 없음.
  - 백엔드의 기준 폴더(`root`)를 임시 폴더로 바꿔 이벤트 상세 창에 스냅샷이 나오게 함.
  - Orange Pi에서 실행해도 상태 카드가 운영 서비스 상태를 섞어 보여 주지 않도록 서비스 조회를 끔.
  - `--download` 없이는 네트워크에 접속하지 않고, 내려받은 영상은 SHA-256이 맞을 때만 저장.
- `backend/static/index.html`: 기존 이벤트 유형 5개(사람·차량·물체 감지, 센서 알림·해제)를 한글로 표시. API 값은 그대로.
- `tests/test_week8.py`: 6건 추가(전체 236건).
- `docs/demo.md`: 1부 "PC에서 보기".

### 2) 확인 결과 (2026-12-22 KST)
| 환경 | 결과 |
| --- | --- |
| Orange Pi, 시스템 Python 3.10.12 | 236건 실행, 235 통과, 1 skip(Playwright) |
| Orange Pi, 새 venv + `requirements-dev.txt` | 236건 실행, 235 통과, 1 skip(Playwright) |
| Windows 11 PC, `demo.py --download` | 795프레임, 79.5초 영상을 79.4초에 재생. 미리보기 갱신, 새 이벤트, 상세 창 스냅샷(768×576) 확인, 브라우저 콘솔 오류 0 |
| Orange Pi, 서비스 가동 중 `demo.py --exit-when-done` | 795프레임, 79.4초에 재생. 운영 DB의 `camera_id='replay'` 0건, 서비스 5종 `active`, AI·백엔드 재시작 0회 |
| 종료 처리 (PC, Orange Pi) | `Ctrl+C`에 종료 코드 0, 임시 폴더 삭제. 포트 사용 중이면 종료 코드 2 |

두 장치의 재생 수치는 같고 회귀 테스트 값과도 일치함: `walkway in 4 / out 9`, `person_detected 73`, `plaza enter 44 / dwell 6`.

PC 확인의 한계: 이 PC에는 Python 3.15와 3.9만 있어 고정 버전을 그대로 설치할 수 없었음. PC에서는 Python 3.15에 `numpy 2.5.5`, `PyYAML 6.0.5`만 바꿔 설치해 확인했고, `requirements-dev.txt` 그대로의 설치는 Orange Pi의 새 가상환경(Python 3.10)에서 확인함.

## Day 3: 실기기 시연과 캡처

### 1) 변경 사항
- `scripts/demo_device.py`: `kill`·`stall`·`sensor` 장면을 실행하고 단계별 시간을 재서 표와 한 줄 JSON으로 출력. 복구 로직은 바꾸지 않음.
  - systemd의 `MainPID`와 `heartbeat.json`의 `pid`가 같을 때만 신호를 보냄. PID가 재사용된 경우를 구분하려고 프로세스 시작 시각도 비교함.
  - `stall`이 시간 초과·예외·`Ctrl+C`·SSH 끊김으로 끝나면 원래 프로세스에 `SIGCONT`를 보냄.
- `tests/test_week8.py`: 8건 추가(전체 244건). 실제 신호와 systemd를 쓰지 않음.
- `docs/demo.md`: 2부 "실기기 시연".
- `docs/images/`: `dashboard_live.png`, `dashboard_demo.png`, `dashboard_event.png`, `demo_tracking.gif`.

### 2) 실기기 장면 (Orange Pi, 2026-12-22 KST, 각 1회)
시작 전: 커밋 `c67a53c`, `overall=ok`, 서비스 5종 `active`, `spool=0`, 이벤트 6,186건.

| 장면 | 시작 | 명령 | 단계별 시간 | 판정 |
| --- | --- | --- | --- | --- |
| 강제 종료 | 14:38:38 | `demo_device.py kill --yes` | 새 프로세스 7.8초 → 프레임 증가 9.4초 | **합격** (`pid` 6591→30420, `instance_id` `5c40b572ef9a`→`f86cf8354f69`) |
| 멈춤 | 14:38:48 | `demo_device.py stall --yes` | Recovery Manager 강제 종료 31.8초 → 새 프로세스 39.6초 → 프레임 증가 41.0초 | **합격** (`pid` 30420→30488, `instance_id` → `b287c48a66b9`, MQTT `kill_for_restart` 1건, `reason: loop_stalled`) |
| 센서 알림 | 14:39:33 | `demo_device.py sensor` | 알림 3.3초 → 해제 6.5초 → 전송 완료 8.6초 | **합격** (`sensor_alert` 1건, `sensor_alert_cleared` 1건, 측정값 8건) |
| 상위 서버 단절·복구 | - | - | - | **하지 않음** |

상위 서버 장면을 하지 않은 이유: 밀린 이벤트가 3,310건이라 초당 10건으로 약 5분 31초가 걸려 장면당 5분 제한을 넘음. 이 기능의 측정 결과는 `week5_results.md` Day 5 표 3번(복구 9초, 중복 0건)을 따름. 설정 파일은 바꾸지 않음.

끝난 뒤(14:39:41): `overall=ok`, 서비스 5종 `active`, `spool=0`, `git diff config/config.yaml` 비어 있음.

### 3) 캡처
| 파일 | 내용 |
| --- | --- |
| `dashboard_live.png` | 운영 대시보드의 상태 카드 영역만. 카메라 영상이 보이지 않도록 아래쪽은 자름 |
| `dashboard_demo.png`, `dashboard_event.png` | Orange Pi에서 `scripts/demo.py`를 실행해 PC 브라우저로 본 화면. 브라우저 콘솔 오류는 `favicon.ico` 404뿐 |
| `demo_tracking.gif` | vtest 주석 영상 7초, 640×480, 8fps, 3.07MB |

- GIF는 계획과 달리 NPU로 다시 추론하지 않고, 저장된 DX-M1 탐지 기록(`tests/fixtures/vtest_dets_yolo26n_w3.jsonl`)으로 만듦. AI 서비스를 멈추지 않아도 되기 때문. 재생 수치는 회귀 테스트 값과 같음(`walkway in 4 / out 9`, `person_detected 73`).
- `dashboard_live.png`는 시험용 센서를 정리한 뒤(14:51) 다시 캡처함. 처음 캡처에는 응답 없는 센서 28개가 표시됐음.
- 영상 출처: OpenCV 샘플 `vtest.avi`.

### 4) 시험용 센서 정리 (14:50)
- 운영 DB에 남아 있던 시험용 센서 29개(`env-*` 28개, 오늘 시연한 `demo-*` 1개)를 승인받아 삭제함. 삭제 전에 Orange Pi에서 실제 센서 장치, 외부 MQTT 접속, 전송 프로그램이 없는 것을 확인함(GPIO 직결 센서와 꺼져 있는 센서는 확인할 수 없음).
- 순서: 게이트웨이 중지 → DB 백업(`data/backups/edgesentinel-20261222-145056.db`) → `sensor_readings` 2,270건과 `sensor_alert_state` 9건을 한 트랜잭션으로 삭제 → 게이트웨이 시작. `events`의 센서 이벤트 34건은 유지.
- 확인: DB와 백업 모두 `integrity_check` `ok`, `overall=ok`, 경고 없음, 서비스 5종 `active`.

### 5) 테스트
Orange Pi(Python 3.10.12): 244건 실행, 243 통과, 1 skip(Playwright).

## Day 4. README, 구조 문서, 최종 보고서

### 1) 변경 사항
- `README.md`: 처음 보는 사람 기준으로 다시 씀(130줄). README에서 뺀 센서 시뮬레이터·세션 유지 설명은 `operations.md`, 백엔드 토큰 설정은 `security.md`로 옮김.
- `docs/architecture.md`, `docs/final_report.md` 추가. 수치는 새로 재지 않고 주차별 기록에서 옮김.
- `operations`, `analytics`, `api`, `mqtt_topics`, `model_card`, `security` 문서에서 현재 코드와 다른 설명을 고침. 토픽 이름, JSON, 설정값, 코드 동작은 바꾸지 않음.
- `tests/test_week8.py`: 문서 점검 3건 추가(상대 링크, API 경로 누락, 추적 설정 예시와 `config.yaml` 일치).

### 2) 확인 (Orange Pi, Python 3.10.12, 2026-12-22)
- 전체 테스트: 247건 실행, 246 통과, 1 skip(Playwright).
- 새로 복제한 폴더와 새 가상환경에서 README의 PC 데모 명령을 실행: 795프레임 재생, `walkway in 4 / out 9`, `person_detected 73`.
- `scripts/install.sh --dry-run`, `check_config.py`, `tune_tracker.py`, `sim_sensor.py`(별도 포트 브로커) 실행 확인.

### 3) 작성 중 찾은 코드 문제 (Day 4에는 고치지 않음, 앞의 두 건은 아래 보완에서 수정)
- DB가 오래 잠겨 있으면 `EventPublisher.retry_unmarked()`가 이벤트마다 최대 5초씩 기다림. 임시 DB를 잠그고 7건으로 재현하니 35.1초 동안 멈춤. AI 루프의 멈춤 기준 30초를 넘으므로 정상 프로세스가 강제 종료될 수 있음(실제 서비스에서 일어난 기록은 없음).
- NPU 추론이 매 프레임 실패해도 루프는 계속 돌아 상태가 `degraded`에 머물고 자동 재시작되지 않음(코드로만 확인).
- `sensor_alert_state`의 오래된 행은 자동으로 지워지지 않고, `system_monitor`는 설정 파일의 YAML 문법 오류를 따로 처리하지 않음(코드로만 확인).

## Day 4 보완. 자동 복구 문제 두 건 수정

### 1) DB 잠김으로 정상 AI가 강제 종료될 수 있던 문제
- 원인: 이벤트 저장과 발행 표시가 건마다 최대 5초씩 기다려, 한 루프 안에서 대기가 쌓임.
- 수정: AI가 쓰는 `EventRepository`에 `lock_backoff_sec`(5초) 추가. 잠김을 만나거나 DB 호출이 1초 이상 걸리면 5초 동안 DB 호출을 바로 실패시킴. 그동안의 이벤트는 기존처럼 `data/spool/`에 두었다가 옮김. 게이트웨이와 모니터는 기존 동작 그대로임.

### 2) 추론이 계속 실패해도 재시작되지 않던 문제
- 수정: 하트비트에 `infer_error_since`, `infer_error_last`를 추가하고, 연속 실패가 30초를 넘으면 Recovery Manager가 재시작함(`reason: inference_failing`). 재시작 횟수 제한(10분에 3회)은 멈춤 복구와 함께 셈.
- 카메라가 빠져 추론을 시도하지 않은 시간은 실패로 세지 않음.

### 3) 확인 (Orange Pi, 2026-12-22)
가짜 카메라와 탐지기, 임시 DB로 실제 `ai_engine/main.py` 루프를 실행함. 운영 서비스와 DB는 쓰지 않음.

| 장면 | 수정 전 | 수정 후 |
| --- | --- | --- |
| DB를 잠근 채 새 사람 8명 동시 등장(대기 5초) | 하트비트 최대 간격 45.3초 | 6.0초 |
| 추론이 35초 동안 매번 실패 | `degraded`, 재시작 대상 아님 | `degraded`, 재시작 대상으로 판정 |

- `tests/test_week8_recovery.py`: 10건 추가. 전체 257건 중 256 통과, 1 skip(Playwright).
- 7주차 테스트만 따로 돌리면 추적기 속도 시험(`test_11`, 기준 5ms)이 운영 AI가 도는 Pi에서 가끔 5.2~5.5ms로 넘음. 수정 전 코드도 같아서 이번 수정과는 무관함.
- 실제 NPU 오류를 일으키거나 운영 중인 AI를 재시작하는 시험은 하지 않음.

## Day 5. 최종 점검과 v1.0.0

### 1) 새 사본 점검 (2026-12-22, 커밋 `2d195b7`)
| 환경 | 결과 |
| --- | --- |
| Orange Pi, 새 clone + 새 venv(Python 3.10, `requirements-dev.txt` 그대로) | 257건 실행, 256 통과, 1 skip(Playwright). `demo.py --download` 795프레임, `walkway in 4 / out 9`, `person_detected 73` |
| Orange Pi, `DESTDIR=/tmp/es_dest scripts/install.sh --with-mosquitto --with-journald` | 유닛 7개, env 템플릿 2개(권한 600), mosquitto 2개, journald 1개 생성. 두 번째 실행은 모두 변경 없음(env는 내용 보존) |
| Windows 11 PC, 새 clone + 새 venv(Python 3.15) | `requirements-dev.txt`는 numpy 2.2.6에서 설치 실패. `numpy 2.5.5`, `PyYAML 6.0.5`로 바꿔 설치하면 데모 대시보드가 정상이고 `Ctrl+C` 종료 코드 0. 테스트는 일부 실패 |
| Orange Pi, 운영 폴더 | 257건 실행, 256 통과, 1 skip(Playwright). `check_config.py` OK |

- PC에 Python 3.10이 없어 README의 고정 버전 설치는 Orange Pi에서만 확인함.
- Windows의 테스트 실패 원인은 `SIGKILL`과 bash가 없는 것, 열린 임시 DB 삭제 거부, 심볼릭 링크 권한임. 코드는 바꾸지 않고 README와 `demo.md`에 테스트는 Linux에서 실행한다고 적음.

### 2) 공개 저장소 점검
- 추적 파일과 전체 커밋 이력에서 실제 비밀번호·토큰·개인 키, `.env`, `*.passwd`, DB, 영상은 나오지 않음(패턴 검색, 테스트용 가짜 값과 문서 예시만 있음).
- 1MB가 넘는 파일은 `demo_tracking.gif`(3.07MB)뿐임.
- `docs/images/` 10개를 열어 확인함. 카메라 화면은 모두 공개 샘플 `vtest.avi`이고 운영 카메라 영상은 없음.

### 3) 라이선스
- `LICENSE`에 gnu.org의 AGPL-3.0 원문을 그대로 추가함(GitHub 템플릿과 문구 일치 확인). README에 라이선스 절, `CHANGELOG.md` 추가.

### 4) 운영 장치 최종 확인 (KST, 커밋 `4562667`)
| 항목 | 결과 |
| --- | --- |
| `sudo scripts/install.sh` | 유닛 7개 모두 변경 없음, env 2개 보존 |
| 수동 백업(15:27:35) | `edgesentinel-20261222-152735.db`, 4,239,360B, 이벤트 6,523건, `integrity_check` `ok` |
| 재부팅 1회(15:27:48 부팅) | 서비스 5종과 백업 타이머가 자동 시작해 `active`, 서비스 재시작 0회 |
| 재부팅 약 3분 뒤 상태 | `overall=ok`, 14.5fps, `spool=0`, 경고 없음 |
| 데이터 | 이벤트 6,496건(재부팅 전) → 6,575건(재부팅 후), 센서 측정값 0건 그대로, DB `integrity_check` `ok` |
| 업링크 | `uplink.enabled: false`, 1884 시험 브로커 없음 |

- 백업 로그는 확인하지 못함. 이 장치에는 재부팅 전 systemd 로그가 남지 않아 백업 파일을 직접 열어 확인함.
- `deploy/journald/` 설정은 운영 장치에 설치돼 있지 않음(선택 항목).

### 5) 최종 테스트 수
| 환경 | 결과 |
| --- | --- |
| Orange Pi (운영 폴더, 새 clone + 새 venv) | 257건 실행, 256 통과, 1 skip(Playwright) |
| GitHub Actions | [커밋 `4562667` 성공](https://github.com/wjdgh0628/sideproject_EdgeSentinel/actions/runs/50989858765) |
| Windows 11 PC | 데모만 지원. 테스트는 일부 실패(1절) |
