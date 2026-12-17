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
| 재시작 횟수 제한 (`limit_reached`) | 단위 테스트(`test_restart_limit`) 검증 | **단위 테스트 통과** *(실기기 4회 연속 정지 시험은 미실행)* |
| USB 카메라 물리 분리 / `sudo reboot` / 2시간 연속 실행 | - | **미실행** (현장 물리 작업 및 장시간 실행 필요) |
