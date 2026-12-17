# EdgeSentinel MQTT 토픽 규칙

로컬 Mosquitto 브로커(`localhost:1883`)를 기본으로 사용합니다.

| 토픽 | 용도 | 발행 주체 |
| --- | --- | --- |
| `edgesentinel/ai/detection` | 객체 탐지 결과 | `ai_engine` |
| `edgesentinel/ai/event` | AI 이벤트 정보 | `ai_engine` / `event_manager` |
| `edgesentinel/system/metrics` | CPU·메모리·디스크·온도 | `system_monitor` |
| `edgesentinel/system/health` | 서비스 상태 | `system_monitor` |
| `edgesentinel/system/recovery` | 복구 작업 기록 | `recovery_manager` |
| `edgesentinel/gateway/status` | 게이트웨이 상태 | `iot_gateway` |

## 탐지 이벤트 JSON 형식 (`edgesentinel/ai/detection`)

```json
{
  "device_id": "orangepi-01",
  "event_type": "person_detected",
  "timestamp": "2026-12-16T10:00:00+09:00",
  "detections": [
    {
      "class_name": "person",
      "confidence": 0.92,
      "bbox": [120, 80, 320, 420]
    }
  ]
}
```
