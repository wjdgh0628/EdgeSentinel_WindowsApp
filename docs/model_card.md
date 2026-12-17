# EdgeSentinel Model Card (Week 2)

## 1. 현재 적용 모델 (기준 모델)

| 항목 | 값 |
| --- | --- |
| 모델명 | Ultralytics YOLO26n (INT8 DEEPX `.dxnn`) |
| 경로 (Orange Pi) | `/home/orangepi/models/yolo26n_deepx_model` |
| 백업 경로 | `/home/orangepi/models/yolo26n_week1_backup_deepx_model` |
| 입력 크기 / 클래스 | `1 × 3 × 640 × 640`, COCO 80개 클래스 |
| 파일 크기 (`yolo26n.dxnn`) | `3,503,752 bytes` (~3.5 MB) |
| 런타임 환경 | `DXRT v3.5.0`, `RT Driver v2.7.0`, `FW v2.7.6`, `dx-engine 3.5.0`, `ultralytics 8.4.215` |

### SHA-256 체크섬

```text
f8cbd440f089863f6b9a0f97a5c8fcb49e508b5020f48095282cc69bd4798dca  yolo26n.dxnn
248e05203151040825e8fa808ebf9e2884ce4ad45f8e0c490f19a09cfb0f2494  config.json
f50d949170a7ab1539b07a96952fadbac0073ec600e340a3c49b5137007011d3  metadata.yaml
```

## 2. x86-64 Linux 신규 INT8 재양자화 상태

- **현재 상태:** 2주차 개발 시점에 x86-64 Linux 변환 호스트가 없어, 2주차 계획서 8장 Day 1 대응 방침에 따라 기존 검증된 `yolo26n_deepx_model`을 유지한 채 2주차 전체 파이프라인을 구현·검증했습니다.
- **준비 완료 항목:**
  - 기존 모델 백업: `~/models/yolo26n_week1_backup_deepx_model`
  - 현장 캘리브레이션 이미지 수집 스크립트: `scripts/collect_calib.py` (`data/calib/images/`, Git 제외)
- **x86-64 Linux 호스트 확보 시 전환 절차:**
  1. Orange Pi에서 `python3 scripts/collect_calib.py` 실행 (100장 수집)
  2. x86-64 Linux에서 `yolo export model=yolo26n.pt format=deepx imgsz=640 data=calib.yaml` 실행
  3. 산출물 폴더를 Orange Pi `~/models/yolo26n_w2_deepx_model`로 복사 후 `config/config.yaml`의 `detector.model_path` 변경
  4. `yolo val`로 `coco128.yaml` 정확도 비교 및 `python3 scripts/verify_npu_detector.py --camera --runs 100` 재검증
