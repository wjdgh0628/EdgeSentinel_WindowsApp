#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=0
WITH_MOSQUITTO=0
WITH_JOURNALD=0
NO_ENABLE=0

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --with-mosquitto) WITH_MOSQUITTO=1 ;;
        --with-journald) WITH_JOURNALD=1 ;;
        --no-enable) NO_ENABLE=1 ;;
        -h|--help)
            echo "Usage: sudo scripts/install.sh [--dry-run] [--with-mosquitto] [--with-journald] [--no-enable]"
            exit 0
            ;;
        *)
            echo "오류: 알 수 없는 옵션: $arg" >&2
            exit 1
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DESTDIR="${DESTDIR:-}"
EXPECTED_ROOT="/home/orangepi/EdgeSentinel"
EXPECTED_USER="orangepi"
STAMP="$(date +%Y%m%d%H%M%S)"

SYSTEMD_DIR="${DESTDIR}/etc/systemd/system"
ENV_DIR="${DESTDIR}/etc/edgesentinel"
MOSQ_CONF_DIR="${DESTDIR}/etc/mosquitto/conf.d"
MOSQ_BASE_DIR="${DESTDIR}/etc/mosquitto"
JOURNALD_DIR="${DESTDIR}/etc/systemd/journald.conf.d"

# 1. 권한 및 경로 확인
if [[ -z "$DESTDIR" && "$DRY_RUN" -eq 0 && "$(id -u)" -ne 0 ]]; then
    echo "오류: root 권한으로 실행해야 합니다 (sudo scripts/install.sh)." >&2
    exit 1
fi
echo "[1/8] 저장소 경로 확인: $REPO_ROOT (dry-run=$DRY_RUN${DESTDIR:+, destdir=$DESTDIR})"
if [[ "$REPO_ROOT" != "$EXPECTED_ROOT" ]]; then
    echo "경고: 저장소 경로($REPO_ROOT)가 서비스 파일의 WorkingDirectory($EXPECTED_ROOT)와 다릅니다 (자동 치환하지 않음)."
fi
REPO_OWNER="$(stat -c '%U' "$REPO_ROOT" 2>/dev/null || echo unknown)"
if [[ "$REPO_OWNER" != "$EXPECTED_USER" ]]; then
    echo "경고: 저장소 소유자($REPO_OWNER)가 서비스 파일의 User($EXPECTED_USER)와 다릅니다 (자동 치환하지 않음)."
fi

# 2. 설정 파일 검사
echo "[2/8] 설정 검사 실행: python3 scripts/check_config.py"
python3 "$REPO_ROOT/scripts/check_config.py" --config "$REPO_ROOT/config/config.yaml" >/dev/null
echo "[2/8] 설정 검사 통과 (OK)"

install_file_idempotent() {
    local src="$1"
    local dst="$2"
    local label="$3"
    if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then
        echo "  - $label: 변경 없음 ($dst)"
        return 0
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
        if [[ -f "$dst" ]]; then
            echo "  - [dry-run] $label: 백업 후 덮어쓰기 예정 ($dst)"
        else
            echo "  - [dry-run] $label: 새로 복사 예정 ($dst)"
        fi
        return 0
    fi
    mkdir -p "$(dirname "$dst")"
    if [[ -f "$dst" ]]; then
        cp -p "$dst" "${dst}.bak-${STAMP}"
        echo "  - $label: 기존 파일 백업(${dst}.bak-${STAMP}) 후 갱신"
    else
        echo "  - $label: 복사 완료 ($dst)"
    fi
    cp "$src" "$dst"
}

# 3. systemd 서비스·타이머 복사
echo "[3/8] systemd 유닛 설치 ($SYSTEMD_DIR)"
for unit in "$REPO_ROOT"/deploy/*.service "$REPO_ROOT"/deploy/*.timer; do
    [[ -f "$unit" ]] || continue
    base="$(basename "$unit")"
    install_file_idempotent "$unit" "$SYSTEMD_DIR/$base" "$base"
done

# 4. /etc/edgesentinel 및 env 템플릿 생성 (기존 파일 절대 보존)
echo "[4/8] 환경변수 디렉터리 및 템플릿 확인 ($ENV_DIR)"
if [[ "$DRY_RUN" -eq 0 ]]; then
    mkdir -p "$ENV_DIR"
    chmod 700 "$ENV_DIR"
else
    echo "  - [dry-run] $ENV_DIR (권한 700) 확인"
fi

ensure_env_template() {
    local name="$1"
    local content="$2"
    local dst="$ENV_DIR/$name"
    if [[ -f "$dst" ]]; then
        echo "  - $name: 이미 존재함, 내용 보존 ($dst)"
        return 0
    fi
    if [[ "$DRY_RUN" -eq 1 ]]; then
        echo "  - [dry-run] $name: 템플릿 생성 예정 (권한 600, $dst)"
        return 0
    fi
    printf '%s\n' "$content" > "$dst"
    chmod 600 "$dst"
    echo "  - $name: 템플릿 생성 완료 (권한 600, $dst)"
}

ensure_env_template "uplink.env" "# EdgeSentinel uplink MQTT password (uncomment when uplink.enabled=true)
# EDGESENTINEL_UPLINK_PASSWORD=change-me"
ensure_env_template "backend.env" "# EdgeSentinel backend Bearer token (required >=16 chars when backend.host is non-local)
# EDGESENTINEL_BACKEND_TOKEN=change-me-at-least-16-chars"

# 5. 선택: mosquitto 설정
if [[ "$WITH_MOSQUITTO" -eq 1 ]]; then
    echo "[5/8] Mosquitto 설정 설치"
    install_file_idempotent "$REPO_ROOT/deploy/mosquitto/edgesentinel.conf" "$MOSQ_CONF_DIR/edgesentinel.conf" "mosquitto/edgesentinel.conf"
    install_file_idempotent "$REPO_ROOT/deploy/mosquitto/edgesentinel.acl" "$MOSQ_BASE_DIR/edgesentinel.acl" "mosquitto/edgesentinel.acl"
    echo "  - 안내: 적용하려면 수동으로 'sudo systemctl restart mosquitto' 실행 필요"
else
    echo "[5/8] Mosquitto 설정 건너뜀 (--with-mosquitto 미지정)"
fi

# 6. 선택: journald 설정
if [[ "$WITH_JOURNALD" -eq 1 ]]; then
    echo "[6/8] journald 용량 설정 설치"
    install_file_idempotent "$REPO_ROOT/deploy/journald/edgesentinel.conf" "$JOURNALD_DIR/edgesentinel.conf" "journald/edgesentinel.conf"
    echo "  - 안내: 적용하려면 수동으로 'sudo systemctl restart systemd-journald' 실행 필요"
else
    echo "[6/8] journald 설정 건너뜀 (--with-journald 미지정)"
fi

# 7. 데이터·로그·백업 디렉터리 생성
echo "[7/8] 런타임 디렉터리 확인 (data, logs, data/backups)"
for rel in data logs data/backups; do
    d="$REPO_ROOT/$rel"
    if [[ -d "$d" ]]; then
        echo "  - $rel: 이미 존재함"
    elif [[ "$DRY_RUN" -eq 1 ]]; then
        echo "  - [dry-run] $rel: 생성 예정 ($d)"
    else
        mkdir -p "$d"
        if [[ -z "$DESTDIR" && "$(id -u)" -eq 0 ]] && id "$EXPECTED_USER" >/dev/null 2>&1; then
            chown "$EXPECTED_USER:$EXPECTED_USER" "$d"
        fi
        echo "  - $rel: 생성 완료 ($d)"
    fi
done

# 8. systemd daemon-reload 및 enable (start는 하지 않음)
UNITS=(
    edgesentinel-ai.service
    edgesentinel-monitor.service
    edgesentinel-recovery.service
    edgesentinel-gateway.service
    edgesentinel-backend.service
    edgesentinel-backup.timer
)
if [[ "$DRY_RUN" -eq 1 || -n "$DESTDIR" ]]; then
    echo "[8/8] [dry-run/destdir] systemctl daemon-reload 및 enable 생략 (${UNITS[*]})"
else
    echo "[8/8] systemctl daemon-reload 실행"
    systemctl daemon-reload
    if [[ "$NO_ENABLE" -eq 0 ]]; then
        systemctl enable "${UNITS[@]}"
        echo "[8/8] 서비스 5종 + 백업 타이머 enable 완료 (start는 자동 실행하지 않음)"
    else
        echo "[8/8] --no-enable 지정으로 enable 생략"
    fi
fi

echo "설치 완료. 서비스 시작 명령:"
echo "  sudo systemctl start edgesentinel-gateway edgesentinel-backend edgesentinel-monitor edgesentinel-ai edgesentinel-recovery edgesentinel-backup.timer"
