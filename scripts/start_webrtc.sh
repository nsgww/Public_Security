#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PID_FILE="${ROOT}/data/webrtc.pid"
LOG_FILE="${ROOT}/data/webrtc.log"
URL="${K3_RTSP_URL:-rtsp://USER:PASSWORD@CAMERA_IP:554/Streaming/Channels/102}"
PORT="${K3_WEBRTC_PORT:-18190}"
WIDTH="${K3_WEBRTC_WIDTH:-1920}"
HEIGHT="${K3_WEBRTC_HEIGHT:-1080}"
FPS="${K3_WEBRTC_FPS:-25}"
mkdir -p "${ROOT}/data"

case "${1:-bg}" in
  bg)
    if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "WebRTC bridge already running: $(cat "$PID_FILE")"
      exit 0
    fi
    setsid nohup python3 -u "${ROOT}/scripts/webrtc_bridge.py" \
      --url "$URL" --port "$PORT" \
      --width "$WIDTH" --height "$HEIGHT" --fps "$FPS" \
      > "$LOG_FILE" 2>&1 < /dev/null &
    echo $! > "$PID_FILE"
    sleep 3
    echo "WebRTC bridge: http://0.0.0.0:${PORT}/"
    ;;
  stop)
    if [[ -f "$PID_FILE" ]]; then
      kill "$(cat "$PID_FILE")" 2>/dev/null || true
      rm -f "$PID_FILE"
    fi
    echo "WebRTC bridge stopped"
    ;;
  *)
    echo "usage: $0 {bg|stop}" >&2
    exit 2
    ;;
esac
