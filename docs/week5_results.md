# EdgeSentinel 5주차 개발 및 검증 결과

## Day 1: 통합 상태 JSON 및 `edgesentinel/system/status` (2026-12-21)

- **변경 요약:**
  - `system_monitor/system_status.py`: 표준 라이브러리만 사용하는 `read_shm_sources()`, `build_system_status()`, `ServiceChecker`(30초 캐시) 구현. 흩어진 `/dev/shm/edgesentinel/{health,gateway_status,uplink,sensors}.json`과 systemd 서비스 상태를 하나의 JSON으로 통합 (`VALID_STATUSES` 고정, `overall`은 `health.status` 유지, 업링크/센서/서비스 이상은 `warnings`로 분리)
  - `iot_gateway/mqtt_client.py`: `TOPICS["system_status"] = "edgesentinel/system/status"` 추가
  - `system_monitor/main.py`: 5초마다 `/dev/shm/edgesentinel/system_status.json` 원자적 기록 및 `edgesentinel/system/status`(QoS 1, retain) 발행 (기존 `health`, `gateway/status` 토픽 유지)
  - `scripts/show_status.py`: 모니터 종료 상태에서도 `/dev/shm` 원본 파일을 직접 합산해 표 또는 `--json`으로 출력하는 CLI 추가
  - 문서 갱신: `docs/mqtt_topics.md`, `README.md`
- **단위 테스트:**
  - 명령: `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py tests/test_week4.py tests/test_week5.py -v`
  - 결과: **80/80 통과 (`0.278s`)** *(신규 `tests/test_week5.py` 9건 포함)*
- **Orange Pi 실기기 짧은 검증 (`2026-12-21 11:21:05 ~ 11:22:22 KST`):**
  1. **모니터 재시작 후 상태 생성 (`11:21:05 ~ 11:21:15 KST`):** `systemctl restart edgesentinel-monitor` 10초 후 `show_status.py` 및 `/dev/shm/edgesentinel/system_status.json` 정상 출력 (`overall=ok`, 4개 source 모두 `stale=False`) (**통과**)
  2. **MQTT retain 수신 (`11:21:15 KST`):** `mosquitto_sub -t edgesentinel/system/status -C 1 -v`로 retain 통합 JSON 1건 수신 확인 (**통과**)
  3. **gateway 중지 후 40초 (`11:21:15 ~ 11:21:57 KST`):** `edgesentinel-gateway` 중지 40초 후 `show_status.py`에서 `uplink: unknown (source_stale)`, `warnings: [source_stale:uplink, sensors_stale, service_inactive:edgesentinel-gateway]`, `overall: ok` 유지 확인 *(참고: `sensors`는 `sensors_stale_sec=90초` 기준이므로 40초 시점에는 아직 `source_stale` 미도달)* → 재시작 복구 (**통과**)
  4. **로컬 mosquitto 중지 (`11:22:02 ~ 11:22:22 KST`):** `systemctl stop mosquitto` 10초 후 `/dev/shm/edgesentinel/system_status.json`에서 `overall: degraded`, `mqtt: {status: disconnected, broker_connected: false}` 확인 → `mosquitto` 재시작 후 `overall: ok`, `mqtt: {status: ok, broker_connected: true}` 복귀 확인 (**통과**)
  5. **서비스 4종 확인 (`11:22:22 KST`):** `edgesentinel-ai`, `edgesentinel-monitor`, `edgesentinel-recovery`, `edgesentinel-gateway` 모두 `active` (**통과**)

### Day 1 보완 (2026-12-21)

- `system_monitor/system_status.py`: `VALID_STATUSES`에 `error`(NPU 점검 실패), `missing`(카메라 장치 없음)을 추가하고, 미등록 상태는 `status: "unknown"`으로 정규화하되 원래 값을 `raw_status` 필드에 보존하도록 수정. `ServiceChecker`의 `systemctl` 타임아웃/오류 실패 결과(`None`)도 `interval_sec`(30초) 동안 캐시해 모니터 루프 블로킹을 방지.
- 단위 테스트: **82/82 통과** (`tests/test_week5.py`에 `error`/`missing`/`raw_status` 보존 및 `ServiceChecker` 실패 캐시 테스트 2건 추가).
- 실기기 확인: `edgesentinel-monitor` 재시작 후 `python3 scripts/show_status.py` 정상 출력 확인.
