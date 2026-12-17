# EdgeSentinel Model Card (Week 3)

## 1. 채택 모델 (100장 캘리브레이션 INT8 양자화)

| 항목 | 값 |
| --- | --- |
| 모델명 | Ultralytics YOLO26n (INT8 DEEPX `.dxnn`, 3주차 100장 보정 재양자화) |
| 배포 경로 (Orange Pi) | `/home/orangepi/models/yolo26n_w3_deepx_model` |
| 이전 모델 보관 경로 | `/home/orangepi/models/yolo26n_w2_deepx_model` (32장), `/home/orangepi/models/yolo26n_week1_backup_deepx_model` |
| 입력 크기 / 클래스 | `1 × 3 × 640 × 640`, COCO 80개 클래스 (이벤트 대상: `person`, `bicycle`, `car`) |
| 파일 크기 (`yolo26n.dxnn`) | `3.4 MB` |
| 변환 호스트 | `soldeskNPUServer` (Ubuntu 22.04 `x86_64`, glibc 2.35, RAM 31GiB, Python 3.10.12) |
| 변환 도구 버전 (`export-requirements.txt` 확인) | `ultralytics 8.4.115`, `dx-com 2.5.0`, `onnx 1.22.0`, `onnxslim 0.1.99`, `torch 2.13.0` |
| 실행 런타임 (Orange Pi) | `DXRT 3.5.0`, `RT Driver 2.7.0`, `FW 2.7.6`, `dx-engine 3.5.0`, `ultralytics 8.4.215` |
| 캘리브레이션 데이터 | **총 100장** (Orange Pi 현장 시간대별 스냅샷 50장 + COCO8 8장 + COCO128 중 `person`/`bicycle`/`car` 우선 42장, `calib100.yaml`) |

*(투명성 메모: 캘리브레이션 100장 중 42장은 평가에 사용한 `coco128`과 일부 겹치며, 나머지 50장은 실제 Orange Pi 현장 카메라에서 4시간 이상에 걸쳐 수집된 독립 스냅샷입니다.)*

### 변환 명령어

```bash
yolo export model=yolo26n.pt format=deepx imgsz=640 data=calib100.yaml
```

### SHA-256 체크섬

```text
# 3주차 채택 모델 (100장 보정, yolo26n_w3_deepx_model)
9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef  yolo26n.pt
8271d923fdd7c7fa9c14f8ff220600ba636b97ec8235f4f5370b0a8f044dfa4c  yolo26n_w3_deepx_model/yolo26n.dxnn
147fee6797e34f43e277e360bf82a54b8d83630ce0e05fb2e08f4006c708c566  yolo26n_w3_deepx_model/config.json
41bc3cdabb32f2de5fa7020e4d4bdfc293122eabb8f54a88e04f1f746aab6bc8  yolo26n_w3_deepx_model/metadata.yaml

# 2주차 비교 모델 (32장 보정, yolo26n_w2_deepx_model)
c5eeaee4ac873c3b193d514b689c397ac8490a2463001a2d6770d0dac3452781  yolo26n_w2_deepx_model/yolo26n.dxnn

# 1주차 비교 기준 모델 (yolo26n_deepx_model / backup)
f8cbd440f089863f6b9a0f97a5c8fcb49e508b5020f48095282cc69bd4798dca  yolo26n_deepx_model/yolo26n.dxnn
```

---

## 2. 정확도 및 속도 비교 (`coco128.yaml`, 동일 세션 DX-M1 측정)

*(참고: `coco128`은 소규모 회귀 확인용 데이터셋입니다. `bicycle` 3장/6인스턴스, `car` 12장/46인스턴스, `person` 61장/254인스턴스.)*

| 모델 | `all` mAP50 | `all` mAP50-95 | `person` mAP50-95 (R) | `bicycle` mAP50-95 | `car` mAP50-95 | `yolo val` 추론(ms) |
| --- | --- | --- | --- | --- | --- | --- |
| PyTorch FP32 (x86-64 CPU) | `0.642` | `0.476` | `0.549` (`0.697`) | `0.314` | `0.139` | 비교 제외 (`96.5 ms`) |
| 2주차 INT8 (32장, `yolo26n_w2`) | `0.609` | `0.454` | `0.531` (`0.673`) | `0.332` | `0.117` | `59.3 ms` |
| **3주차 INT8 (100장, `yolo26n_w3`)** | **`0.620`** | `0.454` | `0.527` (**`0.687`**) | `0.326` | `0.107` | **`56.6 ms`** |

### 채택 판단
- `all` mAP50-95는 동일(`0.454`), `all` mAP50은 `0.609 → 0.620`, `person` 재현율은 `0.673 → 0.687`로 비슷하거나 소폭 개선되었고 `person` AP 차이(`-0.004`)는 표본 크기를 고려하면 비슷한 수준(채택 기준 `-0.02` 이내).
- `yolo val` 추론 시간은 **`56.6 ms`**로 목표 기준(약 60ms)을 충족하여 `yolo26n_w3_deepx_model`을 채택함.
