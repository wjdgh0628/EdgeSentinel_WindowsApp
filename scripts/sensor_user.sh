#!/usr/bin/env bash
set -euo pipefail

PASSWD_FILE="${EDGESENTINEL_PASSWD_FILE:-/etc/mosquitto/edgesentinel.passwd}"
SENSOR_ID_REGEX='^[A-Za-z0-9_-]{1,32}$'

usage() {
    cat <<'USAGE'
Usage:
  sudo scripts/sensor_user.sh add <sensor_id>
  sudo scripts/sensor_user.sh del <sensor_id>
  sudo scripts/sensor_user.sh list
  scripts/sensor_user.sh validate <sensor_id>
USAGE
}

validate_sensor_id() {
    local sid="${1:-}"
    if [[ -z "$sid" ]] || [[ ! "$sid" =~ $SENSOR_ID_REGEX ]]; then
        echo "ERROR: Invalid sensor_id '$sid'. Allowed: ^[A-Za-z0-9_-]{1,32}$ (no +, #, /, .)" >&2
        return 1
    fi
    return 0
}

require_root() {
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "ERROR: This command must be run as root (use sudo)." >&2
        exit 1
    fi
}

fix_perms() {
    if [[ -f "$PASSWD_FILE" ]]; then
        chown root:mosquitto "$PASSWD_FILE"
        chmod 640 "$PASSWD_FILE"
    fi
}

reload_mosquitto() {
    if systemctl reload mosquitto 2>/dev/null; then
        echo "mosquitto reloaded."
    else
        echo "WARNING: 'systemctl reload mosquitto' failed. Apply manually with: sudo systemctl restart mosquitto" >&2
    fi
}

cmd="${1:-}"
case "$cmd" in
    validate)
        validate_sensor_id "${2:-}"
        echo "OK: ${2}"
        ;;
    add)
        require_root
        sid="${2:-}"
        validate_sensor_id "$sid"
        mkdir -p "$(dirname "$PASSWD_FILE")"
        if [[ ! -f "$PASSWD_FILE" ]]; then
            touch "$PASSWD_FILE"
            fix_perms
        fi
        mosquitto_passwd "$PASSWD_FILE" "$sid"
        fix_perms
        echo "Added/updated sensor user: $sid"
        reload_mosquitto
        ;;
    del)
        require_root
        sid="${2:-}"
        validate_sensor_id "$sid"
        if [[ ! -f "$PASSWD_FILE" ]]; then
            echo "ERROR: Password file not found: $PASSWD_FILE" >&2
            exit 1
        fi
        mosquitto_passwd -D "$PASSWD_FILE" "$sid"
        fix_perms
        echo "Deleted sensor user: $sid"
        reload_mosquitto
        ;;
    list)
        require_root
        if [[ ! -f "$PASSWD_FILE" ]]; then
            echo "(no password file: $PASSWD_FILE)"
            exit 0
        fi
        cut -d: -f1 "$PASSWD_FILE"
        ;;
    *)
        usage >&2
        exit 1
        ;;
esac
