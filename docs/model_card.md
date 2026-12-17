# EdgeSentinel Model Card (Week 2)

## 1. 채택 모델 (신규 INT8 양자화)

| 항목 | 값 |
| --- | --- |
| 모델명 | Ultralytics YOLO26n (INT8 DEEPX `.dxnn`, 2주차 신규 양자화) |
| 배포 경로 (Orange Pi) | `/home/orangepi/models/yolo26n_w2_deepx_model` |
| 기존 모델 백업 경로 | `/home/orangepi/models/yolo26n_week1_backup_deepx_model` |
| 입력 크기 / 클래스 | `1 × 3 × 640 × 640`, COCO 80개 클래스 |
| 파일 크기 (`yolo26n.dxnn`) | `3.4 MB` |
| 변환 호스트 | `soldeskNPUServer` (Ubuntu 22.04 `x86_64`, glibc 2.35, RAM 31GiB, Python 3.10.12) |
| 변환 도구 버전 (`export-requirements.txt` 확인) | `ultralytics 8.4.115`, `dx-com 2.5.0`, `onnx 1.22.0`, `onnxslim 0.1.99`, `torch 2.13.0` |
| 실행 런타임 (Orange Pi) | `DXRT 3.5.0`, `RT Driver 2.7.0`, `FW 2.7.6`, `dx-engine 3.5.0`, `ultralytics 8.4.215` |
| 캘리브레이션 데이터 | 총 32장 (Orange Pi USB 카메라 현장 촬영 24장 + COCO8 8장, `calib.yaml`) — 계획한 약 100장보다 적음 |

### 변환 명령어

```bash
yolo export model=yolo26n.pt format=deepx imgsz=640 data=calib.yaml
```

### SHA-256 체크섬

```text
# 신규 채택 모델 (yolo26n_w2_deepx_model)
9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef  yolo26n.pt
c5eeaee4ac873c3b193d514b689c397ac8490a2463001a2d6770d0dac3452781  yolo26n_w2_deepx_model/yolo26n.dxnn
f8f26ad45724498028930756adf10b85fbe6d8e4ed890eb3d46f622831dea167  yolo26n_w2_deepx_model/config.json
2c490612b1f88e1d2761cf8bebec179575d06980f72daffa48cb347c9739b597  yolo26n_w2_deepx_model/metadata.yaml

# 기존 비교 기준 모델 (yolo26n_deepx_model / backup)
f8cbd440f089863f6b9a0f97a5c8fcb49e508b5020f48095282cc69bd4798dca  yolo26n_deepx_model/yolo26n.dxnn
```

---

## 2. 정확도 및 속도 비교 (`coco128.yaml`, 128 images / 929 instances, `person` 61 images / 254 instances)

*(참고: `coco128`은 소규모 회귀 확인용 데이터셋입니다.)*

| 모델 | `all` mAP50 | `all` mAP50-95 | `person` P | `person` R | `person` mAP50 | `person` mAP50-95 (AP) | `yolo val` 추론(ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| PyTorch FP32 (x86-64 CPU) | `0.642` | `0.476` | `0.829` | `0.697` | `0.791` | `0.549` | 비교 제외 (`96.5 ms`) |
| 기존 INT8 (`yolo26n_deepx_model`, DX-M1) | `0.618` | `0.458` | `0.773` | `0.672` | `0.759` | `0.518` | `60.3 ms` |
| **신규 INT8 (`yolo26n_w2_deepx_model`, DX-M1)** | `0.609` | `0.454` | `0.798` | `0.673` | `0.774` | `0.531` | `56.2 ms` |

### 채택 판단
- **채택 기준:** 신규 INT8의 `person` AP가 기존 INT8 대비 `0.02` 이상 하락하지 않고, 현장 탐지 누락이 증가하지 않을 것
- **결과: 채택 완료**
  - `person` AP 차이는 `+0.013` (`0.518 → 0.531`)이나 `person` 표본이 61장으로 작아 **비슷한 수준**으로 판단하며, 채택 기준(`-0.02` 이내)을 충족함.
  - `yolo val` 기준 추론 속도는 `60.3 ms → 56.2 ms`로 빨라졌으나, 라이브 카메라 벤치마크(1주차 기존 모델 20회 평균 `71.88 ms`, 신규 모델 50회 평균 `75.02 ms`)는 실행 횟수·장면·온도 등 조건이 같지 않을 수 있음.
  - 캘리브레이션은 32장(현장 24장 + COCO8 8장)으로 계획한 약 100장보다 적으므로, 향후 현장 데이터를 보강해 재평가할 수 있음.
