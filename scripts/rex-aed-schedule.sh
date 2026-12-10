#!/usr/bin/env bash
# rex-aed-schedule.sh — Install, inspect, trigger, or uninstall the macOS launchd
# periodic snapshot job for Rex-AED.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SNAPSHOT_SCRIPT="$SCRIPT_DIR/rex-snapshot.py"
LABEL="com.local.rex-snapshot"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
SNAP_DIR="$HOME/.local/state/rex/snapshots"
LOG_PATH="$SNAP_DIR/launchd.log"
UID_NUM="$(id -u)"

find_python() {
  for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)" /usr/bin/python3; do
    if [[ -n "$cand" && -x "$cand" ]]; then
      echo "$cand"
      return 0
    fi
  done
  echo "python3 not found" >&2
  return 1
}

usage() {
  cat <<EOF
Usage: $(basename "$0") <command> [options]

Commands:
  install [--interval SECONDS]  Install/update launchd job (default: 300s)
  status                        Show launchd job status & recent logs
  run [snapshot args...]        Run rex-snapshot.py immediately (e.g. --force)
  uninstall                     Unload and remove the launchd job
EOF
}

cmd="${1:-}"
shift || true

case "$cmd" in
  install)
    INTERVAL=300
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --interval)
          INTERVAL="${2:?missing seconds}"
          shift 2
          ;;
        *)
          echo "Unknown option: $1" >&2
          usage
          exit 1
          ;;
      esac
    done

    PYTHON_BIN="$(find_python)"
    mkdir -p "$HOME/Library/LaunchAgents" "$SNAP_DIR"
    chmod +x "$SNAPSHOT_SCRIPT" "$SCRIPT_DIR/rex-restore.py"

    cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>

  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${SNAPSHOT_SCRIPT}</string>
  </array>

  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>${HOME}</string>
  </dict>

  <key>StartInterval</key>
  <integer>${INTERVAL}</integer>

  <key>RunAtLoad</key>
  <true/>

  <key>StandardOutPath</key>
  <string>${LOG_PATH}</string>

  <key>StandardErrorPath</key>
  <string>${LOG_PATH}</string>
</dict>
</plist>
PLIST

    plutil -lint "$PLIST_PATH"
    launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
    launchctl bootstrap "gui/${UID_NUM}" "$PLIST_PATH"
    echo "[rex-aed] Installed ${LABEL} (interval=${INTERVAL}s) -> ${PLIST_PATH}"
    ;;

  status)
    echo "=== launchd: ${LABEL} ==="
    launchctl print "gui/${UID_NUM}/${LABEL}" 2>&1 | grep -E "state =|last exit code =|runs =|interval =|path =" || true
    echo ""
    echo "=== recent log (${LOG_PATH}) ==="
    if [[ -f "$LOG_PATH" ]]; then
      tail -n 10 "$LOG_PATH"
    else
      echo "(no log yet)"
    fi
    ;;

  run)
    PYTHON_BIN="$(find_python)"
    exec "$PYTHON_BIN" "$SNAPSHOT_SCRIPT" "$@"
    ;;

  uninstall)
    launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
    rm -f "$PLIST_PATH"
    echo "[rex-aed] Uninstalled ${LABEL}"
    ;;

  *)
    usage
    exit 1
    ;;
esac
