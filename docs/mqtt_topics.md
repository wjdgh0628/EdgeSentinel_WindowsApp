# EdgeSentinel MQTT 토픽 규칙

로컬 Mosquitto 브로커(`127.0.0.1:1883`)를 기본으로 사용하며, 기본 발행 QoS는 `1`입니다.  
*(QoS 1은 브로커 전달 확인(PUBACK)을 지원하지만 중복 수신 가능성이 있으므로, 구독자는 `event_id`로 중복을 제거해야 합니다.)*

| 토픽 | 용도 | 발행 주체 |
| --- | --- | --- |
| `edgesentinel/ai/detection` | 실시간 객체 탐지 결과 (0.5초 간격) | `ai_engine` |
| `edgesentinel/ai/event` | 중복 억제된 단일 객체 이벤트 (PUBACK 확인 및 미발행분 재전송) | `event_manager` |
| `edgesentinel/system/metrics` | CPU·메모리·디스크·온도 | `system_monitor` (3주차 예정) |
| `edgesentinel/system/health` | 서비스 상태 | `system_monitor` (3주차 예정) |
| `edgesentinel/system/recovery` | 복구 작업 기록 | `recovery_manager` (3주차 예정) |
| `edgesentinel/gateway/status` | 게이트웨이 상태 | `iot_gateway` |

## 1. 실시간 탐지 JSON (`edgesentinel/ai/detection`)

```json
{
  "device_id": "orangepi-01",
  "event_type": "person_detected",
  "timestamp": "2026-12-17T09:32:53+09:00",
  "inference_ms": 60.3,
  "detections": [
    {
      "class_name": "person",
      "confidence": 0.8534,
      "bbox": [735, 52, 981, 372]
    }
  ]
}
```

## 2. 이벤트 JSON (`edgesentinel/ai/event`)

`database/models.py`의 `Event.to_payload(device_id)`가 생성하는 형식입니다. 이벤트 1건은 객체 1개를 의미합니다.

```json
{
  "schema_version": 1,
  "device_id": "orangepi-01",
  "event_id": "628af9d6-ec98-436c-b706-e372ed10d1bc",
  "event_type": "person_detected",
  "class_name": "person",
  "confidence": 0.8189,
  "bbox": [735, 52, 981, 372],
  "camera_id": "cam-01",
  "captured_at": "2026-12-17T10:05:07.878+09:00",
  "inference_ms": 59.8,
  "snapshot_path": "data/events/2026/12/17/628af9d6-ec98-436c-b706-e372ed10d1bc.jpg",
  "status": "new"
}
```

- `captured_at`: KST(`+09:00`) ISO-8601 밀리초 타임스탬프
- `inference_ms`: `self._model(...)` 호출 전체 소요 시간(전처리 + DX-M1 NPU + 후처리 포함)
- `snapshot_path`: 프로젝트 루트 기준 상대 경로 (저장 실패 시 `null`)
