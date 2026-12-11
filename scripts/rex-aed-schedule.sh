#!/usr/bin/env bash
# rex-aed-schedule.sh — Install, inspect, diagnose, trigger, or uninstall the
# macOS launchd periodic snapshot job for rex-aed.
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

find_rex() {
  for cand in "$(command -v rex || true)" /opt/homebrew/bin/rex /usr/local/bin/rex "$HOME/.local/bin/rex"; do
    if [[ -n "$cand" && -x "$cand" ]]; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

usage() {
  cat <<EOF
Usage: $(basename "$0") <command> [options]

Commands:
  doctor                        Run health check (rex, launchd timer, plist path, snapshots)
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
    umask 077
    mkdir -p "$HOME/Library/LaunchAgents" "$SNAP_DIR"
    chmod 700 "$(dirname "$SNAP_DIR")" "$SNAP_DIR"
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

  <key>Umask</key>
  <integer>63</integer>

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

  doctor)
    echo "=== rex-aed doctor ==="
    NEEDS_SETUP=0
    NEEDS_REPAIR=0
    GUARD_ACTIVE=0

    # 1. Check rex CLI & running server
    if REX_BIN="$(find_rex)"; then
      if "$REX_BIN" --autostart=false ls --json >/dev/null 2>&1; then
        echo "[ok]   rex server reachable ($REX_BIN)"
      else
        echo "[warn] rex CLI found ($REX_BIN), but Rex server is not currently running"
      fi
    else
      echo "[fail] rex CLI not found in PATH"
      NEEDS_REPAIR=1
    fi

    # 2. Check launchd timer & plist target path
    if [[ ! -f "$PLIST_PATH" ]]; then
      echo "[warn] launchd periodic timer is NOT installed ($PLIST_PATH missing)"
      echo "       -> run: $SCRIPT_DIR/rex-aed-schedule.sh install --interval 300"
      NEEDS_SETUP=1
    else
      PLIST_TARGET="$(plutil -extract ProgramArguments.1 raw "$PLIST_PATH" 2>/dev/null || true)"
      PLIST_INTERVAL="$(plutil -extract StartInterval raw "$PLIST_PATH" 2>/dev/null || echo 300)"
      if [[ -z "$PLIST_TARGET" || ! -f "$PLIST_TARGET" ]]; then
        echo "[fail] launchd plist points to missing script: ${PLIST_TARGET:-<empty>}"
        echo "       -> repair: $SCRIPT_DIR/rex-aed-schedule.sh install --interval ${PLIST_INTERVAL}"
        NEEDS_REPAIR=1
      elif [[ "$PLIST_TARGET" != "$SNAPSHOT_SCRIPT" ]]; then
        echo "[warn] launchd plist points to a different copy: $PLIST_TARGET (current: $SNAPSHOT_SCRIPT)"
        echo "       -> update: $SCRIPT_DIR/rex-aed-schedule.sh install --interval ${PLIST_INTERVAL}"
        NEEDS_REPAIR=1
      elif launchctl print "gui/${UID_NUM}/${LABEL}" >/dev/null 2>&1; then
        LAST_EXIT="$(launchctl print "gui/${UID_NUM}/${LABEL}" 2>/dev/null | awk -F'= ' '/last exit code =/{print $2; exit}')"
        echo "[ok]   launchd timer active (${LABEL}, interval=${PLIST_INTERVAL}s, last_exit=${LAST_EXIT:-n/a})"
      else
        echo "[fail] launchd plist exists but job is NOT loaded in gui/${UID_NUM}"
        echo "       -> repair: $SCRIPT_DIR/rex-aed-schedule.sh install --interval ${PLIST_INTERVAL}"
        NEEDS_REPAIR=1
      fi
    fi

    # 3. Check snapshots & anti-clobber guard status
    LATEST_JSON="$SNAP_DIR/latest.json"
    LATEST_LIVE="$SNAP_DIR/latest-live.json"
    if [[ ! -f "$LATEST_JSON" ]]; then
      echo "[warn] no protected snapshot yet ($LATEST_JSON missing)"
      NEEDS_SETUP=1
    else
      PYTHON_BIN="$(find_python)"
      "$PYTHON_BIN" - "$LATEST_JSON" "$LATEST_LIVE" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

latest = Path(sys.argv[1])
live = Path(sys.argv[2])
try:
    data = json.loads(latest.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"[fail] latest.json unreadable: {exc}")
    sys.exit(0)

s = data.get("summary") or {}
cap = data.get("captured_at") or ""
age_str = ""
try:
    dt = datetime.fromisoformat(cap)
    age_min = int((datetime.now(dt.tzinfo or timezone.utc) - dt).total_seconds() // 60)
    age_str = f", {age_min}m ago"
except Exception:
    pass

print(
    f"[ok]   latest.json: {cap[:19]}{age_str} | "
    f"{s.get('session_count','?')}S/{s.get('window_count','?')}T/{s.get('block_count','?')}P | "
    f"active={s.get('active_program_count','?')}"
)
if live.is_file():
    try:
        ldata = json.loads(live.read_text(encoding="utf-8"))
        ls = ldata.get("summary") or {}
        live_active = ls.get("active_program_count", "?")
        prev_inst = str((data.get("server") or {}).get("instance_id") or "")
        live_inst = str((ldata.get("server") or {}).get("instance_id") or "")
        print(
            f"[warn] anti-clobber protection ACTIVE: latest-live.json ({str(ldata.get('captured_at',''))[:19]}, "
            f"active={live_active}) blocked from overwriting latest.json"
        )
        if prev_inst and live_inst and prev_inst == live_inst and live_active == 0:
            print(
                "       -> zero-active guard on same Rex instance: if you intentionally closed all programs "
                "(e.g. end of day), run `rex-snapshot.py --force` to accept the idle baseline"
            )
        else:
            print(
                "       -> post-restart guard: restore sessions first, or run `rex-snapshot.py --force` "
                "to accept the current live state as the new baseline"
            )
    except Exception:
        print("[warn] anti-clobber protection ACTIVE: latest-live.json present")

import stat
snap_dir = latest.parent
dir_mode = stat.S_IMODE(snap_dir.stat().st_mode)
file_mode = stat.S_IMODE(latest.stat().st_mode)
if (dir_mode & 0o077) or (file_mode & 0o077):
    print(
        f"[warn] overly permissive snapshot permissions (dir={oct(dir_mode)}, latest.json={oct(file_mode)}); "
        f"recommend `chmod 700 {snap_dir.parent} {snap_dir}` and `chmod 600` on snapshot files"
    )
else:
    print(f"[ok]   snapshot permissions restricted (dir={oct(dir_mode)}, latest.json={oct(file_mode)})")
PY
      if [[ -f "$LATEST_LIVE" ]]; then
        GUARD_ACTIVE=1
      fi
    fi

    # 4. Summary status tag for agents & humans
    echo ""
    if [[ "$NEEDS_REPAIR" -eq 1 ]]; then
      echo "Status: NEEDS_REPAIR"
    elif [[ "$NEEDS_SETUP" -eq 1 ]]; then
      echo "Status: NEEDS_SETUP"
    elif [[ "$GUARD_ACTIVE" -eq 1 ]]; then
      echo "Status: PROTECTED (recovery pending or run rex-snapshot.py --force to accept new baseline)"
    else
      echo "Status: OK"
    fi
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
