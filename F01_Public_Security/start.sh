#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$ROOT/data/demo.pid"
LOG_FILE="$ROOT/data/demo.log"
DEFAULT_PYTHON="/opt/envs/Public_Security/bin/python"
if [ ! -x "$DEFAULT_PYTHON" ]; then
  DEFAULT_PYTHON="python3"
fi
PYTHON_BIN="${K3_PYTHON:-$DEFAULT_PYTHON}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  PYTHON_BIN="python3"
fi
mkdir -p "$ROOT/data/outbox/pending" "$ROOT/data/outbox/sent" \
  "$ROOT/data/evidence" "$ROOT/data/uploads/videos"
cd "$ROOT"

if [ "$(id -u)" -eq 0 ]; then
  echo "F01 must run as bianbu, not root" >&2
  exit 1
fi

case "${1:-run}" in
  run)
    exec env K3_PREVIEW_FPS="${K3_PREVIEW_FPS:-12}" \
      K3_PREVIEW_MAX_HEIGHT="${K3_PREVIEW_MAX_HEIGHT:-480}" \
      K3_PREVIEW_JPEG_QUALITY="${K3_PREVIEW_JPEG_QUALITY:-72}" \
      "$PYTHON_BIN" -u scripts/run_demo.py --config config/site.yaml \
      --detector onnx --loop --port 18101 --data "$ROOT/data"
    ;;
  bg)
    if systemctl is-active --quiet public-security@F01.service 2>/dev/null; then
      echo "F01 由 systemd 托管，请用: sudo systemctl restart public-security@F01" >&2
      exit 1
    fi
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "F01 already running: $(cat "$PID_FILE")"
      exit 1
    fi
    env K3_PREVIEW_FPS="${K3_PREVIEW_FPS:-12}" \
      K3_PREVIEW_MAX_HEIGHT="${K3_PREVIEW_MAX_HEIGHT:-480}" \
      K3_PREVIEW_JPEG_QUALITY="${K3_PREVIEW_JPEG_QUALITY:-72}" \
      nohup "$PYTHON_BIN" -u scripts/run_demo.py --config config/site.yaml \
      --detector onnx --loop --port 18101 --data "$ROOT/data" \
      > "$LOG_FILE" 2>&1 < /dev/null &
    echo $! > "$PID_FILE"
    sleep 2
    if kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "F01 started: http://0.0.0.0:18101/"
    else
      echo "F01 failed; see $LOG_FILE"
      tail -20 "$LOG_FILE"
      exit 1
    fi
    ;;
  stop)
    if systemctl is-active --quiet public-security@F01.service 2>/dev/null; then
      echo "F01 由 systemd 托管，请用: sudo systemctl stop public-security@F01" >&2
      exit 1
    fi
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      kill "$(cat "$PID_FILE")"
      rm -f "$PID_FILE"
      echo "F01 stopped"
    else
      echo "F01 not running"
    fi
    ;;
  *)
    echo "usage: $0 {run|bg|stop}"
    exit 2
    ;;
esac
