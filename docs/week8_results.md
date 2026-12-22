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
