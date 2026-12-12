#!/usr/bin/env bash
# K3 公安场景边缘部署：一键准备运行环境
#
# 该脚本固化新板部署的全部环境要求（基于 179 正常工作板对齐）：
#   1. DNS 自检（失败时设置临时 DNS）
#   2. ffmpeg 7:8.0.1-3ubuntu2bb1 + mpp 0.1.13 版本配对并锁定
#      （mpp 1.x 的 soname 变为 libspacemit_mpp.so.1，会导致 ffmpeg/MPP 硬解瘫痪）
#   3. python3-spacemit-ort（SpaceMIT EP），并卸载冲突的 Debian python3-onnxruntime
#   4. python3-opencv（cv2 图像编码/处理加速）
#   5. RTSP 转播依赖（gst-rtsp-server / openh264enc，plugins 固定 1.28.2-1ubuntu1bb1）
#   6. 硬件解码设备权限（udev + video 组）
#   7. 共享 venv（--system-site-packages 继承系统 onnxruntime/cv2）
#   8. systemd 服务安装
#
# 用法:
#   sudo bash deploy/one_click_deploy.sh [--recreate] [--no-start] [--with-rtsp-output]
#
# 选项:
#   --recreate          删除并重建共享虚拟环境
#   --no-start          只安装/更新 systemd 服务，不立即启动
#   --with-rtsp-output  安装并启用 RTSP 转播服务（f01-rtsp-output@F01，端口 8554）
#
# 环境变量:
#   K3_ROOT           项目根目录（默认 /opt/Public_Security）
#   K3_VENV           共享虚拟环境目录（默认 /opt/envs/Public_Security）
#   K3_SERVICE_USER   运行用户（默认 bianbu）
#   K3_SERVICES       场景列表（默认 "F01 F02 F03"）

set -euo pipefail

ROOT="${K3_ROOT:-/opt/Public_Security}"
VENV="${K3_VENV:-/opt/envs/Public_Security}"
PYTHON="${K3_PYTHON_BOOTSTRAP:-python3}"
SERVICE_USER="${K3_SERVICE_USER:-bianbu}"
PROJECTS="${K3_SERVICES:-F01 F02 F03}"
RECREATE=0
START=1
WITH_RTSP_OUTPUT=0
APT_UPDATED=0

# SpaceMIT Bianbu resolute 源上的稳定版本配对（179 基准板实测）
FFMPEG_VER="7:8.0.1-3ubuntu2bb1"
MPP_VER="0.1.13"
GST_VER="1.28.2-1ubuntu1bb1"

usage() {
  sed -n '2,32p' "$0"
}

log() {
  printf '\033[1;32m==>\033[0m %s\n' "$*"
}

warn() {
  printf '\033[1;33m警告:\033[0m %s\n' "$*" >&2
}

die() {
  printf '\033[1;31m错误:\033[0m %s\n' "$*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --recreate) RECREATE=1 ;;
    --no-start) START=0 ;;
    --with-rtsp-output) WITH_RTSP_OUTPUT=1 ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: $1" ;;
  esac
  shift
done

[ "$(id -u)" -eq 0 ] || die "请使用 root 运行: sudo bash deploy/one_click_deploy.sh"

# ---------- 网络 / DNS ----------

ensure_dns() {
  if getent hosts archive.spacemit.com >/dev/null 2>&1; then
    return 0
  fi
  warn "DNS 无法解析 archive.spacemit.com，设置临时 DNS（223.5.5.5 / 1.1.1.1，重启失效）"
  if command -v resolvectl >/dev/null 2>&1; then
    while read -r link; do
      resolvectl dns "$link" 223.5.5.5 1.1.1.1 2>/dev/null || true
    done < <(ip -o link show up 2>/dev/null | awk -F': ' '{print $2}' | grep -E '^(eth|en)' || true)
    resolvectl flush-caches 2>/dev/null || true
  fi
  getent hosts archive.spacemit.com >/dev/null 2>&1 \
    || die "DNS 仍不可用，请检查网络后重试"
}

apt_update_once() {
  if [ "$APT_UPDATED" -eq 0 ]; then
    log "apt-get update"
    apt-get update
    APT_UPDATED=1
  fi
}

apt_install_if_available() {
  local pkg="$1"
  if dpkg -s "$pkg" >/dev/null 2>&1; then
    return 0
  fi
  if apt-cache show "$pkg" >/dev/null 2>&1; then
    log "安装 $pkg"
    apt-get install -y "$pkg"
    return 0
  fi
  return 1
}

# 优先按精确版本安装；指定版本在源中不存在时退化为不指定版本。
apt_try_install() {
  if apt-get install -y --allow-downgrades "$@"; then
    return 0
  fi
  local plain=()
  local p
  for p in "$@"; do
    plain+=("${p%%=*}")
  done
  warn "指定版本不可用，按仓库默认版本安装: ${plain[*]}"
  apt-get install -y --allow-downgrades "${plain[@]}"
}

# ---------- ffmpeg / mpp 版本配对 ----------

ensure_mpp_ffmpeg_pairing() {
  log "配置 ffmpeg 与 mpp 版本配对（ffmpeg $FFMPEG_VER + mpp $MPP_VER）"
  # 清除缓存中可能存在的 mpp 1.x deb，避免安装失败后 dpkg 触发器再次配置它
  rm -f /var/cache/apt/archives/mpp_1.*.deb 2>/dev/null || true
  apt-mark unhold mpp 2>/dev/null || true
  apt_try_install "mpp=$MPP_VER" mpp2 "ffmpeg=$FFMPEG_VER"
  local mpp_ver
  mpp_ver="$(dpkg-query -W -f='${Version}' mpp 2>/dev/null || echo '')"
  case "$mpp_ver" in
    1.*|2.*)
      die "mpp 版本为 $mpp_ver，与 ffmpeg 硬解库不兼容（需要 $MPP_VER）。请检查软件源后重试"
      ;;
  esac
  apt-mark hold mpp >/dev/null 2>&1 || true
  ffmpeg -version >/dev/null 2>&1 \
    || die "ffmpeg 无法运行（共享库不匹配），请检查 mpp/ffmpeg 版本"
  log "ffmpeg: $(ffmpeg -version 2>/dev/null | head -1)"
}

# ---------- ONNX Runtime（SpaceMIT EP） ----------

ensure_onnxruntime_stack() {
  # Debian 版 python3-onnxruntime 会遮蔽 python3-spacemit-ort，
  # 且与 libspacemit-ort 同时加载导致 schema 双注册，必须移除。
  if dpkg-query -W -f='${Status}' python3-onnxruntime 2>/dev/null \
      | grep -q 'install ok installed'; then
    warn "卸载 Debian python3-onnxruntime（与 SpaceMIT EP 冲突）"
    apt-get remove -y python3-onnxruntime
  fi
  apt_install_if_available python3-spacemit-ort \
    || warn "python3-spacemit-ort 不可用，NPU 加速将不可用"
  apt_install_if_available python3-opencv \
    || warn "python3-opencv 不可用，预览 JPEG 编码将使用较慢的纯 Python 路径"
}

# ---------- GStreamer / RTSP 转播依赖 ----------

install_gstreamer_deps() {
  log "安装 GStreamer 与 RTSP 转播依赖"
  apt_try_install \
    gstreamer1.0-tools \
    gir1.2-gst-rtsp-server-1.0 \
    libgstrtspserver-1.0-0 \
    gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good \
    "gstreamer1.0-plugins-bad=$GST_VER" \
    "libgstreamer-plugins-bad1.0-0=$GST_VER" \
    "gstreamer1.0-plugins-extra=$GST_VER" \
    "libgstreamer-plugins-extra1.0-0=$GST_VER" \
    gstreamer1.0-libav \
    libopenh264-8 \
    python3-gi
}

# ---------- venv ----------

has_module() {
  runuser -u "$SERVICE_USER" -- \
    "$VENV/bin/python" -c "import $1" >/dev/null 2>&1
}

ensure_venv_support() {
  if "$PYTHON" -m venv --help >/dev/null 2>&1; then
    return 0
  fi
  apt_update_once
  local pyver
  pyver="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  apt_install_if_available "python${pyver}-venv" \
    || apt_install_if_available python3-venv \
    || die "python3 -m venv 不可用，请安装 python${pyver}-venv"
}

# ---------- 主流程 ----------

ensure_dns
apt_update_once

# 修复可能存在的半配置包状态
dpkg --configure -a >/dev/null 2>&1 || true

ensure_mpp_ffmpeg_pairing

for command_name in curl ffprobe; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    apt_install_if_available "$command_name" \
      || die "缺少系统命令: $command_name"
  fi
done

ensure_onnxruntime_stack
install_gstreamer_deps
ensure_venv_support

for project in $PROJECTS; do
  [ -f "$ROOT/${project}_Public_Security/start.sh" ] \
    || die "缺少项目: ${project}_Public_Security"
  mkdir -p "$ROOT/${project}_Public_Security/data/outbox/pending" \
    "$ROOT/${project}_Public_Security/data/outbox/sent" \
    "$ROOT/${project}_Public_Security/data/evidence" \
    "$ROOT/${project}_Public_Security/data/uploads/videos"
  chown -R "$SERVICE_USER:$SERVICE_USER" "$ROOT/${project}_Public_Security/data"
done

if [ "$RECREATE" -eq 1 ] && [ -e "$VENV" ]; then
  rm -rf "$VENV"
fi

if [ -x "$VENV/bin/python" ] \
    && ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
  log "清理未完成的虚拟环境: $VENV"
  rm -rf "$VENV"
fi

if [ ! -x "$VENV/bin/python" ]; then
  log "创建虚拟环境: $VENV"
  install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$(dirname "$VENV")"
  runuser -u "$SERVICE_USER" -- \
    "$PYTHON" -m venv --system-site-packages "$VENV"
fi

if ! grep -Eq '^include-system-site-packages = true$' "$VENV/pyvenv.cfg"; then
  die "现有虚拟环境未启用 system-site-packages，请加 --recreate 重建"
fi

PIP_ARGS=(--disable-pip-version-check --no-input)
if [ -d "$ROOT/wheelhouse" ]; then
  PIP_ARGS+=(--no-index "--find-links=$ROOT/wheelhouse")
fi

# numpy/PyYAML 优先使用系统包（venv 继承），缺失时才用 pip 纯 Python 兜底。
if ! has_module numpy; then
  apt_install_if_available python3-numpy || true
fi
if ! has_module yaml; then
  apt_install_if_available python3-yaml || true
fi

if ! has_module numpy; then
  log "通过 pip 安装 numpy"
  runuser -u "$SERVICE_USER" -- \
    "$VENV/bin/python" -m pip install "${PIP_ARGS[@]}" numpy
fi
if ! has_module yaml; then
  log "通过 pip 安装 PyYAML"
  runuser -u "$SERVICE_USER" -- \
    "$VENV/bin/python" -m pip install "${PIP_ARGS[@]}" PyYAML
fi

# onnxruntime 不提供 riscv64 官方 wheel，必须来自系统包 python3-spacemit-ort。
if ! has_module onnxruntime; then
  die "onnxruntime 不可用：请确认 python3-spacemit-ort 已安装且 venv 启用了 system-site-packages"
fi

log "硬件解码设备权限"
bash "$ROOT/deploy/setup_hw_decode.sh"

log "校验 Python、ONNX Runtime、OpenCV 与 SpaceMIT EP"
runuser -u "$SERVICE_USER" -- "$VENV/bin/python" - <<'PY'
import importlib
import sys

import onnxruntime as ort

for name in ("numpy", "yaml"):
    importlib.import_module(name)

providers = ort.get_available_providers()
print("python:", sys.executable)
print("numpy:", __import__("numpy").__version__)
print("onnxruntime:", ort.__version__)
print("providers:", ", ".join(providers))
if "spacemit" not in ort.__version__:
    print("警告: onnxruntime 不是 SpaceMIT 构建，NPU 加速不可用，仅 CPU 推理")
try:
    import spacemit_ort  # noqa: F401
    print("spacemit_ort: available")
except ImportError:
    print("spacemit_ort: not-installed")
try:
    import cv2
    print("cv2:", cv2.__version__)
except ImportError:
    print("警告: cv2 不可用，预览编码将退化为纯 Python")
PY

log "校验 ffmpeg 与 GStreamer 插件"
ffmpeg -version | head -1
RTSP_OK=1
for elem in openh264enc rtph264pay souphttpsrc jpegdec; do
  if gst-inspect-1.0 "$elem" >/dev/null 2>&1; then
    echo "  $elem: ok"
  else
    echo "  $elem: MISSING"
    RTSP_OK=0
  fi
done
if [ "$RTSP_OK" -eq 0 ]; then
  warn "GStreamer 插件不完整，RTSP 转播不可用（不影响 WebUI 预览）"
fi

chmod +x "$ROOT"/F0*_Public_Security/start.sh "$ROOT/deploy/"*.sh

log "安装 systemd 服务"
export K3_ROOT="$ROOT"
export K3_SERVICE_USER="$SERVICE_USER"
export K3_SERVICES="$PROJECTS"
if [ "$START" -eq 1 ]; then
  bash "$ROOT/deploy/install_services.sh" install
else
  bash "$ROOT/deploy/install_services.sh" install --no-start
fi

if [ "$WITH_RTSP_OUTPUT" -eq 1 ]; then
  if [ "$RTSP_OK" -eq 1 ]; then
    log "安装并启用 RTSP 转播服务（8554 端口）"
    bash "$ROOT/deploy/install_rtsp_output.sh" install
  else
    warn "跳过 RTSP 转播服务安装：GStreamer 插件不完整"
  fi
fi

log "部署完成。虚拟环境: $VENV"
if [ "$START" -eq 0 ]; then
  log "稍后可用: sudo bash deploy/install_services.sh restart"
fi
