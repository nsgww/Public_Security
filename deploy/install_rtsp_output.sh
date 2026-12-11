#!/usr/bin/env bash
set -euo pipefail

ROOT="${K3_ROOT:-/opt/Public_Security}"
UNIT_SRC="$ROOT/deploy/systemd/f01-rtsp-output@.service"
UNIT_DST="/etc/systemd/system/f01-rtsp-output@.service"
PROJECT="${F01_RTSP_PROJECT:-F01}"
ACTION="${1:-install}"

need_root() {
  [ "$(id -u)" -eq 0 ] || {
    echo "Please run as root: sudo bash deploy/install_rtsp_output.sh $ACTION" >&2
    exit 1
  }
}

case "$ACTION" in
  install)
    need_root
    [ -f "$UNIT_SRC" ] || { echo "missing: $UNIT_SRC" >&2; exit 1; }
    install -m 0644 "$UNIT_SRC" "$UNIT_DST"
    systemctl daemon-reload
    for other in F01 F02 F03; do
      if [ "$other" != "$PROJECT" ]; then
        systemctl disable --now "f01-rtsp-output@${other}.service" 2>/dev/null || true
      fi
    done
    systemctl enable --now "f01-rtsp-output@${PROJECT}.service"
    systemctl --no-pager --lines=0 status "f01-rtsp-output@${PROJECT}.service" || true
    ;;
  start)
    need_root
    systemctl start "f01-rtsp-output@${PROJECT}.service"
    ;;
  stop)
    need_root
    systemctl stop "f01-rtsp-output@${PROJECT}.service"
    ;;
  restart)
    need_root
    systemctl restart "f01-rtsp-output@${PROJECT}.service"
    ;;
  status)
    systemctl --no-pager --lines=20 status "f01-rtsp-output@${PROJECT}.service" || true
    ss -lntp 2>/dev/null | grep ':8554' || true
    ;;
  uninstall)
    need_root
    for other in F01 F02 F03; do
      systemctl disable --now "f01-rtsp-output@${other}.service" 2>/dev/null || true
    done
    rm -f "$UNIT_DST"
    systemctl daemon-reload
    ;;
  *)
    echo "usage: $0 {install|start|stop|restart|status|uninstall}" >&2
    exit 2
    ;;
esac
