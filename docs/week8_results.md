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
