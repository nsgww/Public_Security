#!/usr/bin/env bash
# 安装 / 卸载 / 查询 F01–F03 的 systemd 开机自启服务。
#
# 用法（板端，需 root）:
#   sudo bash deploy/install_services.sh              # 安装并立即启动
#   sudo bash deploy/install_services.sh install --no-start
#   sudo bash deploy/install_services.sh status
#   sudo bash deploy/install_services.sh restart
#   sudo bash deploy/install_services.sh uninstall
#
# 可用环境变量覆盖:
#   K3_ROOT=/opt/Public_Security  K3_SERVICES="F01 F02 F03"
set -euo pipefail

ROOT="${K3_ROOT:-/opt/Public_Security}"
UNIT_SRC="$ROOT/deploy/systemd/public-security@.service"
UNIT_DST="/etc/systemd/system/public-security@.service"
WATCHDOG_UNIT_SRC="$ROOT/deploy/systemd/public-security-watchdog@.service"
WATCHDOG_TIMER_SRC="$ROOT/deploy/systemd/public-security-watchdog@.timer"
WATCHDOG_UNIT_DST="/etc/systemd/system/public-security-watchdog@.service"
WATCHDOG_TIMER_DST="/etc/systemd/system/public-security-watchdog@.timer"
PROJECTS="${K3_SERVICES:-F01 F02 F03}"
SERVICE_USER="${K3_SERVICE_USER:-bianbu}"
ENABLE_WATCHDOG="${K3_WATCHDOG:-0}"

ACTION="${1:-install}"
shift || true
START=1
for arg in "$@"; do
  case "$arg" in
    --no-start) START=0 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

need_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "请用 root 运行: sudo bash deploy/install_services.sh $ACTION" >&2
    exit 1
  fi
}

port_of() {
  case "$1" in
    F01) echo 18101 ;;
    F02) echo 18102 ;;
    F03) echo 18103 ;;
    F04) echo 18104 ;;
    *) echo "" ;;
  esac
}

check_layout() {
  [ -f "$UNIT_SRC" ] || { echo "缺少单元模板: $UNIT_SRC" >&2; exit 1; }
  for project in $PROJECTS; do
    local dir="$ROOT/${project}_Public_Security"
    [ -f "$dir/start.sh" ] || { echo "缺少启动脚本: $dir/start.sh" >&2; exit 1; }
    [ -f "$dir/config/site.yaml" ] || {
      echo "缺少配置: $dir/config/site.yaml" >&2; exit 1; }
  done
  if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    echo "服务用户不存在: $SERVICE_USER" >&2
    exit 1
  fi
}

stop_legacy() {
  # 先停掉 start.sh bg 起的旧进程，避免端口占用导致服务反复重启。
  for project in $PROJECTS; do
    local dir="$ROOT/${project}_Public_Security"
    if [ -f "$dir/data/demo.pid" ]; then
      echo "--- 停止旧进程 $project ---"
      su -s /bin/bash "$SERVICE_USER" -c "cd '$dir' && bash start.sh stop" || true
    fi
  done
}

health_wait() {
  local failed=0
  for project in $PROJECTS; do
    local port
    port="$(port_of "$project")"
    if [ -z "$port" ]; then
      continue
    fi
    local ok=0
    for _ in $(seq 1 60); do
      if curl -fsS --max-time 3 \
        "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
        ok=1
        break
      fi
      sleep 1
    done
    if [ "$ok" -eq 1 ]; then
      echo "HEALTH ${project} :${port} OK"
    else
      echo "HEALTH ${project} :${port} FAIL" >&2
      failed=1
    fi
  done
  return "$failed"
}

do_install() {
  need_root
  check_layout
  stop_legacy

  if [ -f "$UNIT_DST" ] && ! cmp -s "$UNIT_SRC" "$UNIT_DST"; then
    local stamp
    stamp="$(date '+%Y%m%d-%H%M%S')"
    cp -p "$UNIT_DST" "${UNIT_DST}.bak.${stamp}"
    echo "已备份旧单元: ${UNIT_DST}.bak.${stamp}"
  fi
  install -m 0644 "$UNIT_SRC" "$UNIT_DST"
  install -m 0644 "$WATCHDOG_UNIT_SRC" "$WATCHDOG_UNIT_DST"
  install -m 0644 "$WATCHDOG_TIMER_SRC" "$WATCHDOG_TIMER_DST"
  systemctl daemon-reload

  for project in $PROJECTS; do
    if [ "$START" -eq 1 ]; then
      systemctl enable --now "public-security@${project}.service"
    else
      systemctl enable "public-security@${project}.service"
    fi
    echo "ENABLED public-security@${project}.service"
  done

  for project in $PROJECTS; do
    if [ "$ENABLE_WATCHDOG" = "1" ]; then
      systemctl enable --now \
        "public-security-watchdog@${project}.timer"
      echo "ENABLED public-security-watchdog@${project}.timer"
    else
      echo "WATCHDOG public-security-watchdog@${project}.timer installed, not enabled"
    fi
  done

  if [ "$START" -eq 1 ]; then
    health_wait
  fi
  echo "完成。查看日志: journalctl -u 'public-security@F01' -f"
}

do_uninstall() {
  need_root
  for project in $PROJECTS; do
    systemctl disable --now \
      "public-security-watchdog@${project}.timer" 2>/dev/null || true
    systemctl disable --now "public-security@${project}.service" 2>/dev/null || true
    echo "DISABLED public-security@${project}.service"
  done
  rm -f "$UNIT_DST" "$WATCHDOG_UNIT_DST" "$WATCHDOG_TIMER_DST"
  systemctl daemon-reload
  echo "已移除 $UNIT_DST"
}

do_status() {
  for project in $PROJECTS; do
    echo "--- public-security@${project} ---"
    systemctl --no-pager --lines=0 status \
      "public-security@${project}.service" 2>&1 | head -12 || true
    local port
    port="$(port_of "$project")"
    if [ -n "$port" ]; then
      printf 'health :%s ' "$port"
      curl -fsS --max-time 3 \
        "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1 \
        && echo OK || echo FAIL
    fi
  done
}

do_restart() {
  need_root
  for project in $PROJECTS; do
    systemctl restart "public-security@${project}.service"
    echo "RESTARTED public-security@${project}.service"
  done
  health_wait
}

case "$ACTION" in
  install) do_install ;;
  uninstall) do_uninstall ;;
  status) do_status ;;
  restart) do_restart ;;
  *) echo "用法: $0 {install|uninstall|status|restart} [--no-start]" >&2; exit 2 ;;
esac
