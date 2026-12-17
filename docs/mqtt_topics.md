# EdgeSentinel MQTT 토픽 규칙

로컬 Mosquitto 브로커(`127.0.0.1:1883`)를 기본으로 사용하며, 기본 발행 QoS는 `1`입니다.  
*(QoS 1은 중복 전달 가능성이 있으므로 2주차 Event Manager에서 `event_id` 기반 중복 제거를 적용할 예정입니다.)*

| 토픽 | 용도 | 발행 주체 |
| --- | --- | --- |
| `edgesentinel/ai/detection` | 객체 탐지 결과 | `ai_engine` |
| `edgesentinel/ai/event` | AI 이벤트 정보 | `ai_engine` / `event_manager` |
| `edgesentinel/system/metrics` | CPU·메모리·디스크·온도 | `system_monitor` |
| `edgesentinel/system/health` | 서비스 상태 | `system_monitor` |
| `edgesentinel/system/recovery` | 복구 작업 기록 | `recovery_manager` |
| `edgesentinel/gateway/status` | 게이트웨이 상태 | `iot_gateway` |

## 탐지 이벤트 JSON 형식 (`edgesentinel/ai/detection`)

실제 `ai_engine/main.py`의 `build_event_payload()`가 생성하는 필드와 일치합니다.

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

- `event_type`: `person` 탐지 시 `"person_detected"`, 그 외 객체 탐지 시 `"object_detected"`, 미탐지 시 `"no_detection"`
- `inference_ms`: 단일 프레임 추론 소요 시간(ms)
- `bbox`: `[x1, y1, x2, y2]` 정수 픽셀 좌표
