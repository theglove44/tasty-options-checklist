#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SERVICE_LABEL="local.tasty-options-checklist.dashboard"
PLIST_SOURCE="${PROJECT_DIR}/config/${SERVICE_LABEL}.plist"
PLIST_DEST="${HOME}/Library/LaunchAgents/${SERVICE_LABEL}.plist"
DASHBOARD_HOST="0.0.0.0"
DASHBOARD_PORT="8765"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      DASHBOARD_HOST="${2:?--host requires an address, tailscale, or 0.0.0.0}"
      shift 2
      ;;
    --port)
      DASHBOARD_PORT="${2:?--port requires a port number}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
  echo "Project virtual environment is missing: ${PROJECT_DIR}/.venv/bin/python" >&2
  exit 1
fi
if [[ ! "${DASHBOARD_PORT}" =~ ^[0-9]+$ ]] || (( DASHBOARD_PORT < 1 || DASHBOARD_PORT > 65535 )); then
  echo "Dashboard port must be between 1 and 65535." >&2
  exit 2
fi

mkdir -p "${HOME}/Library/LaunchAgents" "${HOME}/Library/Logs"
TEMP_PLIST="$(mktemp "${TMPDIR:-/tmp}/${SERVICE_LABEL}.XXXXXX.plist")"
trap 'rm -f "${TEMP_PLIST}"' EXIT

sed \
  -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" \
  -e "s|__HOME_DIR__|${HOME}|g" \
  -e "s|__DASHBOARD_HOST__|${DASHBOARD_HOST}|g" \
  -e "s|__DASHBOARD_PORT__|${DASHBOARD_PORT}|g" \
  "${PLIST_SOURCE}" > "${TEMP_PLIST}"
/usr/bin/plutil -lint "${TEMP_PLIST}"

existing_pid="$(/usr/sbin/lsof -nP -tiTCP:"${DASHBOARD_PORT}" -sTCP:LISTEN 2>/dev/null || true)"
if [[ -n "${existing_pid}" ]]; then
  existing_cwd="$(/usr/sbin/lsof -a -p "${existing_pid}" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
  existing_command="$(/bin/ps -p "${existing_pid}" -o command= 2>/dev/null || true)"
  if [[ "${existing_cwd}" == "${PROJECT_DIR}" ]] &&
     [[ "${existing_command}" == *"tasty_checklist.py dashboard"* ||
        "${existing_command}" == *"tasty_checklist.py spx-0dte-dashboard"* ]]; then
    /bin/kill "${existing_pid}"
    for _ in {1..50}; do
      if ! /usr/sbin/lsof -nP -iTCP:"${DASHBOARD_PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
        break
      fi
      /bin/sleep 0.1
    done
  else
    echo "Port ${DASHBOARD_PORT} is already used by another process (PID ${existing_pid}); service not installed." >&2
    exit 1
  fi
fi

/bin/launchctl bootout "gui/$(id -u)/${SERVICE_LABEL}" 2>/dev/null || true
/bin/cp "${TEMP_PLIST}" "${PLIST_DEST}"
/bin/launchctl bootstrap "gui/$(id -u)" "${PLIST_DEST}"

echo "Dashboard service installed."
echo "Local URL: http://127.0.0.1:${DASHBOARD_PORT}/"
echo "LAN/Tailnet URL: http://<this-mac-address>:${DASHBOARD_PORT}/"
echo "Service: ${SERVICE_LABEL}"
