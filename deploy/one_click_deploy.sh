#!/usr/bin/env bash
# K3 板端一键部署：创建共享虚拟环境、校验运行时并安装 systemd 服务。
#
# 用法:
#   sudo bash deploy/one_click_deploy.sh
#   sudo bash deploy/one_click_deploy.sh --recreate
#   sudo bash deploy/one_click_deploy.sh --no-start
set -euo pipefail

ROOT="${K3_ROOT:-/opt/Public_Security}"
SERVICE_USER="${K3_SERVICE_USER:-bianbu}"
PROJECTS="${K3_SERVICES:-F01 F02 F03}"
PYTHON="${K3_SYSTEM_PYTHON:-python3}"
VENV="${K3_VENV:-/opt/envs/Public_Security}"
REQUIREMENTS="$ROOT/deploy/requirements-runtime.txt"
RECREATE=0
START=1

for arg in "$@"; do
  case "$arg" in
    --recreate) RECREATE=1 ;;
    --no-start) START=0 ;;
    -h|--help)
      sed -n '2,8p' "$0"
      exit 0
      ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行: sudo bash deploy/one_click_deploy.sh" >&2
  exit 1
fi

[ -f "$REQUIREMENTS" ] || {
  echo "缺少依赖清单: $REQUIREMENTS" >&2
  exit 1
}
[ -f "$ROOT/deploy/install_services.sh" ] || {
  echo "缺少服务安装脚本: $ROOT/deploy/install_services.sh" >&2
  exit 1
}
id "$SERVICE_USER" >/dev/null 2>&1 || {
  echo "服务用户不存在: $SERVICE_USER" >&2
  exit 1
}
command -v "$PYTHON" >/dev/null 2>&1 || {
  echo "找不到 Python: $PYTHON" >&2
  exit 1
}

ensure_venv_support() {
  if "$PYTHON" -c 'import ensurepip, venv' >/dev/null 2>&1; then
    return
  fi
  command -v apt-get >/dev/null 2>&1 || {
    echo "Python 缺少 ensurepip/venv，且系统没有 apt-get" >&2
    exit 1
  }
  local py_version package
  py_version="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  package="python${py_version}-venv"
  echo "==> 安装虚拟环境组件: $package"
  apt-get update
  if ! apt-get install -y "$package"; then
    echo "未找到 $package，回退安装 python3-venv"
    apt-get install -y python3-venv
  fi
  "$PYTHON" -c 'import ensurepip, venv' >/dev/null 2>&1 || {
    echo "安装后 Python 仍缺少 ensurepip/venv" >&2
    exit 1
  }
}

for command_name in curl ffmpeg ffprobe; do
  command -v "$command_name" >/dev/null 2>&1 || {
    echo "缺少系统命令: $command_name" >&2
    exit 1
  }
done

ensure_venv_support

for project in $PROJECTS; do
  [ -f "$ROOT/${project}_Public_Security/start.sh" ] || {
    echo "缺少项目: ${project}_Public_Security" >&2
    exit 1
  }
  systemctl stop "public-security@${project}.service" 2>/dev/null || true
done

if [ "$RECREATE" -eq 1 ] && [ -e "$VENV" ]; then
  rm -rf "$VENV"
fi

if [ -x "$VENV/bin/python" ] \
    && ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
  echo "==> 清理未完成的虚拟环境: $VENV"
  rm -rf "$VENV"
fi

if [ ! -x "$VENV/bin/python" ]; then
  echo "==> 创建虚拟环境: $VENV"
  install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$(dirname "$VENV")"
  runuser -u "$SERVICE_USER" -- \
    "$PYTHON" -m venv --system-site-packages "$VENV"
fi

if ! grep -Eq '^include-system-site-packages = true$' "$VENV/pyvenv.cfg"; then
  echo "现有虚拟环境未启用 system-site-packages，请加 --recreate 重建" >&2
  exit 1
fi

echo "==> 安装 Python 运行依赖"
PIP_ARGS=(--disable-pip-version-check --no-input)
if [ -d "$ROOT/wheelhouse" ]; then
  PIP_ARGS+=(--no-index "--find-links=$ROOT/wheelhouse")
fi
runuser -u "$SERVICE_USER" -- \
  "$VENV/bin/python" -m pip install "${PIP_ARGS[@]}" -r "$REQUIREMENTS"

echo "==> 校验 Python、ONNX Runtime 与 SpaceMIT EP"
runuser -u "$SERVICE_USER" -- "$VENV/bin/python" - <<'PY'
import importlib
import sys

for name in ("numpy", "yaml", "onnxruntime"):
    importlib.import_module(name)

import onnxruntime as ort
providers = ort.get_available_providers()
try:
    importlib.import_module("spacemit_ort")
    spacemit = "available"
except ImportError:
    spacemit = "not-installed (CPU fallback only)"

print("python:", sys.executable)
print("onnxruntime:", ort.__version__)
print("providers:", ", ".join(providers))
print("spacemit_ort:", spacemit)
PY

echo "==> 安装 systemd 服务"
export K3_ROOT="$ROOT"
export K3_SERVICE_USER="$SERVICE_USER"
export K3_SERVICES="$PROJECTS"
if [ "$START" -eq 1 ]; then
  bash "$ROOT/deploy/install_services.sh" install
else
  bash "$ROOT/deploy/install_services.sh" install --no-start
fi

echo "部署完成。虚拟环境: $VENV"
