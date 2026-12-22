# EdgeSentinel Model Card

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

## 2. Holdout 분리 평가 비교 (`coco128_holdout.yaml`, 보정용 42장 제외 86장 / 525 인스턴스, 동일 세션 DX-M1 3회 측정)

*(변환 호스트에 COCO `val2017`이 없어 `coco128`에서 보정에 사용한 42장을 제외한 86장 분리 평가셋을 사용했습니다. `person` 25장/93인스턴스, `bicycle` 2장/5인스턴스, `car` 2장/14인스턴스.)*

| 모델 | `all` mAP50-95 | `person` mAP50-95 | `bicycle` mAP50-95 | `car` mAP50-95 | `yolo val` 추론 시간 (3회 평균 / 범위) |
| --- | --- | --- | --- | --- | --- |
| 2주차 INT8 (32장, `yolo26n_w2`) | `0.498` | `0.567` | `0.197` | `0.0643` | `58.23 ms` (`55.5 ~ 61.3 ms`: 61.3 / 55.5 / 57.9) |
| **3주차 INT8 (100장, `yolo26n_w3`)** | **`0.498`** | **`0.566`** | `0.188` | `0.0774` | **`58.20 ms`** (`56.9 ~ 60.4 ms`: 56.9 / 60.4 / 57.3) |

`bicycle`/`car`는 각 2장이라 클래스별 수치는 참고용이며, 채택 판단은 `all`과 `person` 기준.

### 채택 판단
- **정확도 및 추론 시간: 동등** — 분리 평가셋(86장) 기준 `all` mAP50-95는 동일(`0.498`), `person` mAP50-95 차이는 `-0.001` (`0.567` vs `0.566`)로 채택 기준(`person` AP 하락 `0.02` 이내)을 충족합니다.
- 3회 측정 추론 시간 역시 W2 `58.23 ms` (`55.5~61.3 ms`) vs W3 `58.20 ms` (`56.9~60.4 ms`)로 측정 범위 내에서 **동등**합니다.
- 기존 채택 기준을 충족하므로 `yolo26n_w3_deepx_model`과 `config/config.yaml` 설정을 그대로 유지합니다.

## 3. 용도

- **맞는 용도:** 고정된 카메라에서 사람을 감지해 이벤트를 만들고, 전신이 보이는 거리에서 구역 진입과 라인 통과를 확인하는 일.
- **맞지 않는 용도:** 정확한 인원 집계, 신원 확인, 사람의 안전을 이 모델의 판단에만 맡기는 일.
- 모델은 탐지만 합니다. 추적, 구역, 라인 집계는 추론 이후 CPU에서 `analytics/`가 처리합니다.

## 4. 한계

- **원거리 소형 객체:** 화면에서 높이 약 80px 이하인 사람은 프레임마다 탐지가 끊깁니다. 이 때문에 `vtest.avi`에서 사람 감지가 73건으로, 눈으로 센 35~45명보다 많았습니다([week7_results.md](week7_results.md)).
- **평가 데이터가 작고 학습 데이터와 겹칩니다.** 86장은 보정(calibration)에 쓴 이미지만 뺀 것입니다. COCO128은 COCO train2017의 앞 128장이고([Ultralytics 문서](https://docs.ultralytics.com/datasets/detect/coco128)), 원본 `yolo26n.pt`는 COCO로 사전 학습된 모델이므로 학습 때 본 이미지일 수 있습니다. 2절의 mAP는 두 양자화 모델을 비교하는 값으로만 쓰고, 처음 보는 영상에서의 성능으로 해석하지 마세요.
- **자전거·자동차:** 평가 이미지가 각 2장뿐이고 실제 차량 영상으로 확인하지 않았습니다.
- **현장 정확도 미측정:** 운영 카메라 화면에 정답을 표시해 정확도를 잰 기록은 없습니다.
