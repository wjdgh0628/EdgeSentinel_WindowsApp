# EdgeSentinel 3주차 구현 및 실기기 검증 결과

- **측정 일시:** 2026-12-17
- **측정 장비:** Orange Pi 5 Plus (RK3588, Ubuntu 22.04, Python 3.10.12) + DEEPX DX-M1 (`DXRT 3.5.0`, `RT Driver 2.7.0`, `FW 2.7.6`, `dx-engine 3.5.0` 변경 없음)

## 1. 단위 테스트 결과

```bash
python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py -v
```

- **결과:** **23/23 통과 (`0.083s`)**
  - `test_spool_keeps_event_until_db_recovers`, `test_spool_memory_limit_preserves_oldest`
  - `test_health_states_and_instance_id` (`ok`, `stalled`, `degraded`, `unknown`, `instance_id`)
  - `test_retention_updates_db_before_deleting_files` (DB 갱신 실패 시 파일 보존 + 성공 시 DB `NULL` 선갱신 후 삭제)
  - `test_restart_limit` (`RestartLimiter(2, 600)`)
  - 기존 1·2주차 테스트 18건 유지

## 2. systemd 서비스 기동 및 시스템 MQTT 실측

등록 서비스 3종 (`WorkingDirectory=/home/orangepi/EdgeSentinel`, `User=orangepi`):
- `edgesentinel-ai.service`: `active` (enabled)
- `edgesentinel-monitor.service`: `active` (enabled)
- `edgesentinel-recovery.service`: `active` (enabled, Dry-run 검증 후 `--enable-kill` 적용)

실제 수신 확인 (`/dev/shm/edgesentinel/heartbeat.json` 및 `mosquitto_sub -t 'edgesentinel/system/#' -v`):
- `heartbeat.json`: `{"pid": 11434, "instance_id": "510bae842698", "loop": 9832.748591119, "frame": 9832.747808006, "frames": 46}`
- `edgesentinel/system/metrics`: `{"timestamp": "2026-12-17T11:57:22+09:00", "cpu_percent": 15.5, "memory_percent": 15.8, "disk_percent": 30.2, "disk_free_mb": 39942, "temperature_c": 42.538}`
- `edgesentinel/system/health`: `{"timestamp": "2026-12-17T11:57:22+09:00", "ai_engine": "ok", "instance_id": "510bae842698"}`

## 3. 실기기 장애 복구 테스트 결과

| 시험 항목 | 수행 방법 | 실측 결과 |
| --- | --- | --- |
| 프로세스 강제 종료 (`SIGKILL`) | `sudo systemctl kill -s SIGKILL edgesentinel-ai` | **통과** — `PID 11434 (510bae842698)` → systemd 자동 재시작 → `PID 11653 (d7885865cac7)` |
| 루프 정지 (Dry-run) | `--enable-kill` 미적용 상태에서 `SIGSTOP` 전송 | **통과** — `edgesentinel/system/recovery`에 `dry_run_would_kill` 발행 확인, `PID 11653` 미종료 유지 후 `SIGCONT` 복귀 |
| 루프 정지 (`--enable-kill` 활성화) | `--enable-kill` 적용·재시작 후 `SIGSTOP` 전송 | **통과** — `kill_for_restart` 발행 및 `SIGKILL` 전송 → systemd 자동 재시작 → `PID 11789 (7f75450ef4fb)` |
| 재시작 횟수 제한 (`limit_reached`) | 단위 테스트 + 실기기 4회 `SIGSTOP` | **통과** (단위 테스트 + 아래 4절 시험 3번 실기기 검증 완료) |
| USB 카메라 물리 분리 / `sudo reboot` | 실기기 분리·재연결 및 재부팅 | **통과** (아래 4절 시험 4번·7번 실기기 검증 완료) |
| 2시간 연속 실행 | - | **사용자 결정으로 생략** (4절 시험 6번 참고) |

## 4. 수정 사항 실기기 검증 (커밋 `8d1b5cc`, 2026-12-17)

사전 준비: `git log -1` (`8d1b5cc`) 확인 → `deploy/*.service` 반영 및 `daemon-reload` → 서비스 3종(`edgesentinel-ai`, `edgesentinel-monitor`, `edgesentinel-recovery`) 모두 `active` 확인 → `/tmp/mqtt_w3.log` 구독 기록.

| 번호 | 시험 항목 | 실행 명령 | 시작 ~ 종료 (KST) | PID / `instance_id` 변화 | 관찰된 MQTT 메시지 (요약) | 판정 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **시작 중 정지** | `sudo systemctl restart edgesentinel-ai` → 2초 뒤 `SIGSTOP` *(2초 시점은 `import ultralytics` 중이라 이전 PID `15961` 잔존)* → `phase="starting"` 기록 직후(~2.3초) `SIGSTOP` 재시도 | `12:46:12 ~ 12:48:35` | `PID 16065 (6a9fe8a5a275)` → ~124초 뒤 재시작 → `PID 16300 (ebe6f5cc7793)` | `health`: `{"monitor": "online", "ai_engine": "starting", "instance_id": "6a9fe8a5a275"}` → `recovery`: `{"action": "kill_for_restart", "pid": 16065, "instance_id": "6a9fe8a5a275"}` → `health`: `{"ai_engine": "ok", "instance_id": "ebe6f5cc7793"}` | **통과** *(참고: `sleep 2`는 `import ultralytics` 완료 전)* |
| 2 | **monitor 종료 (LWT)** | `sudo systemctl kill -s SIGKILL edgesentinel-monitor` → `mosquitto_sub -t edgesentinel/system/health -C 1 -v` | `12:48:35 ~ 12:48:48` | `ai_engine` 변동 없음 (`PID 16300`, `ebe6f5cc7793`), `monitor` 자동 재시작 | 직후 retain: `{"monitor": "offline", "ai_engine": "unknown"}` → 복구 후: `{"monitor": "online", "ai_engine": "ok", "instance_id": "ebe6f5cc7793"}` | **통과** |
| 3 | **재시작 한도 (4회)** | `reset-failed` 후 10분 내 running 상태에서 `SIGSTOP` 4회 반복 → 4회차 15초 중복 체크 → `SIGCONT` 해제 → `edgesentinel-recovery` 재시작 | `12:54:58 ~ 12:58:13` | `17269 (1487f780b3e2)` → `17555 (0d8b1fac681d)` → `17668 (8717db52efec)` → `17772 (46ce90320a21)` (4회차 유지) | 1~3회차 `kill_for_restart`, 4회차 `limit_reached` **1회만 발행**(15초간 `NO_DUPLICATE`), `SIGCONT` 후 `health: ok` *(참고: 직전 연속 실행에서는 시험 1 재시작과 합산되어 systemd `StartLimitBurst=5`가 먼저 작동함)* | **통과** |
| 4 | **카메라 분리·재연결** | 사용자 USB 카메라 분리 → 30초 이상 관찰 → USB 카메라 재연결 | `12:58:51 ~ 12:59:54` | 재시작 없음 (`PID 17772`, `46ce90320a21` 유지, `frames: 531 → 707`) | 분리 후 `/dev/video0` 제거, `12:59:17` `health: degraded` → 재연결 후 `/dev/video0` 번호 동일 복구, `12:59:52` `health: ok` | **통과** |
| 5 | **2주차 재시험 (30분)** | 서비스 3종 중지 → `python3 ai_engine/main.py --duration 1800 --no-show` → 서비스 3종 재시작 | `13:00:15 ~ 13:30:29` | 단독 실행(`exit 0`) 후 서비스 3종 모두 `active` 복구 | `frames=24145 (13.4 fps)`, `avg_infer=60.51ms`, `created=29`, `suppressed=11811`, `snapshot/db/mqtt=29/0`, `--unpublished=0` (이전 146건 대비 감소, 장면 조건 상이) | **통과** |
| 6 | **장시간 (2시간)** | - | - | - | - | **사용자 결정으로 생략** (30분 테스트까지만 진행) |
| 7 | **재부팅 후 자동 시작** | `sudo reboot` (`14:10:25 KST`) → 재접속 후 `uptime -s`, `systemctl show`, `mosquitto_sub`, `/dev/video0`, DB/spool, `journalctl -b -u edgesentinel-recovery` 확인 | `14:10:25 ~ 14:12:41` (부팅 `14:12:08`) | 서비스 3종 모두 부팅 후 `+8초`(`14:12:16`) `active` (`ai PID 1555`, `instance_id=79cd57fbae72`), `/dev/video0` 인식 및 `frames: 71 → 122` (+3초), recovery 불필요 `kill_for_restart` 0건 | 첫 `health: ok` `14:12:34` (부팅 후 `+26초`, `monitor: online`, `ai_engine: ok`, `79cd57fbae72`); DB `658 → 659건`(재부팅 전 마지막 이벤트 `bc0a0cd6-c8cc-424f-a853-dcd590a4f7ea` 유지 + 부팅 후 1건 추가), 스냅샷 `658 → 659개`, 미발행 `0건`, spool `0개` | **통과** |

## 5. 3주차 코드 미비점 4가지 보완 검증 (2026-12-17)

1. **이벤트 대상 클래스 확대 (`26eca9c`):**
   - `config/config.yaml`: `events.classes: ["person", "bicycle", "car"]`, `class_thresholds` (`person: 0.5`, `bicycle: 0.45`, `car: 0.45`) 적용
   - 단위 테스트 2건 추가(`test_different_classes_same_bbox_are_suppressed_independently`, `test_per_class_confidence_thresholds`) 통과
2. **100장 캘리브레이션 재양자화 (`9de484f`):**
   - 50장 현장 시간대별 스냅샷 + COCO8 8장 + COCO128 42장 = 총 100장으로 `yolo26n_w3_deepx_model` 생성·배포 (SHA256 `8271d923...`)
   - DX-M1 `coco128.yaml` 비교: `all mAP50` `0.609 → 0.620`, `all mAP50-95` `0.454` 유지, `person` 재현율 `0.673 → 0.687`, `yolo val` 추론 `59.3 ms → 56.6 ms` (`docs/model_card.md` 반영)
3. **`system_monitor` 진단 범위 확장 (`5226509`):**
   - `ai_engine`, `npu` (`/dev/dxrt0` + `dxcli -s`), `camera` (`/dev/video0` + sysfs + heartbeat 신선도), `disk`, `mqtt` 항목별 진단 발행 (`components`)
   - `recovery_manager`는 `ai_engine` 루프 정지(`stalled`)일 때만 재시작 유지 (카메라/NPU/디스크/MQTT 장애는 `degraded`, 재시작 없음)
   - 실기기 검증:
     - 브로커 중지(`14:30:25`): `Health=degraded (ai=ok npu=ok camera=ok disk=30.4% mqtt=disconnected)`, `ai_engine` 재시작 없음(`PID 5594` 유지) → 브로커 재시작 후 `14:30:35` `ok` 복귀
     - USB 카메라 분리(`14:31:31`): `status=degraded`, `components.camera={"status": "missing", "present": false}`, `PID 5594` 유지 → 재연결(`14:32:21`) `status=ok`, `NRestarts=0`
4. **`edgesentinel/gateway/status` 토픽 구현 (`49f19b8`):**
   - 전용 `MqttClient`로 `retain=True` + LWT(`{"status": "offline", "broker_connected": false}`) 발행 (`status`, `broker_connected`, `unpublished_count`, `spool_count`, `last_published_at`)
   - 실기기 검증: `edgesentinel-monitor` `SIGKILL` 시 `health`와 `gateway/status` 모두 LWT `offline` 발행 후 자동 재시작으로 `online` 복귀 (`14:30:20`)
5. **전체 단위 테스트 및 연속 동작 확인:**
   - 단위 테스트 (`test_resilience`, `test_event_*`, `test_week3`): **36/36 통과 (`0.115s`)**
   - 보완 직후 추가 30분 연속 실행: 직전 `13:00 ~ 13:30 KST` 30분 실행을 이미 완료해 **사용자 결정으로 생략** (보완 후 서비스 3종 기동 및 샘플 #0 `14:32:46 KST` `PID 5594`, `NRestarts=0`, `RSS 694.0 MB`, `frames=1418`, `unpublished=0`, `spool=0` 확인)

## 6. 2차 보완 (커밋 `ebf02a9` 이후, 2026-12-17)

- **적용 사항:**
  1. `NpuChecker`로 `/dev/dxrt0`는 매 루프 확인하되 `dxcli -s` 결과는 60초 캐시(실패 시 즉시 캐시 폐기, CLI 미설치 시 `unknown`으로 두고 `degraded` 미승격)
  2. 매 루프 `/dev/shm/edgesentinel/health.json`, `/dev/shm/edgesentinel/gateway_status.json` 원자적 기록, `components.mqtt` 상태 변경 시에만 로그 기록
  3. `health`의 `ai_engine`을 `evaluate()` 원본 값으로 복원(`status`만 전체 상태, 중복 `components.ai_engine` 제거)
  4. `coco128_holdout.yaml`(보정 42장 제외 86장)로 W2 vs W3 각 3회 재비교 — 정확도(`all` `0.498` vs `0.498`, `person` `0.567` vs `0.566`) 및 추론 시간(`58.23 ms` [`55.5~61.3`] vs `58.20 ms` [`56.9~60.4`]) 모두 **동등** (`docs/model_card.md` 반영)
  5. `last_published_at` KST ISO 8601(`+09:00`) 변환, `event_type_for()`/`event_type_for_classes()`(`person > vehicle > object`), `check_camera`의 `device_index`를 `config.yaml`에서 로드
- **단위 테스트:** `python3 -m unittest tests/test_resilience.py tests/test_event_*.py tests/test_week3.py -v` — **39/39 통과 (`0.110s`)**
- **짧은 실기기 검증 결과:**
  1. 브로커 중지(`14:46:20 KST`): `/dev/shm/edgesentinel/health.json`에 `"status": "degraded"`, `"ai_engine": "ok"`, `"components.mqtt": {"status": "disconnected", "connected": false}` 및 `gateway_status.json`에 `"broker_connected": false` 기록 확인; `journalctl`에 상태 변화 1회만 WARNING 기록 → 브로커 재시작 후 첫 `health` 메시지(`14:46:27 KST`)에서 `"status": "ok"`, `"ai_engine": "ok"` 복귀 확인
  2. 정상 `health` 메시지(`14:46:15 KST`): `"ai_engine": "ok"`, `"status": "ok"`, `gateway/status` `"last_published_at": "2026-12-17T14:46:12+09:00"` 확인
  3. `dxcli` 호출 주기(`journalctl -u edgesentinel-monitor`): `14:45:19 KST` → `14:46:20 KST` (`+60.2s`) → `14:47:24 KST` (`+64.4s`) — 약 60초 간격 확인
