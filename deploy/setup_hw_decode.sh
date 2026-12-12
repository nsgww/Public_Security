#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-bianbu}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash deploy/setup_hw_decode.sh" >&2
  exit 1
fi

usermod -aG video "$USER_NAME"
install -m 0644 "$ROOT/deploy/udev/99-spacemit-video-codec.rules" \
  /etc/udev/rules.d/99-spacemit-video-codec.rules
if [ -f "$ROOT/deploy/systemd/public-security@.service" ]; then
  install -m 0644 "$ROOT/deploy/systemd/public-security@.service" \
    /etc/systemd/system/public-security@.service
fi

udevadm control --reload-rules || true
chmod 0660 /dev/udma /dev/v2d_dev /dev/dma_heap/system \
  /dev/dma_heap/default_cma_region 2>/dev/null || true
chgrp video /dev/udma /dev/v2d_dev /dev/dma_heap/system \
  /dev/dma_heap/default_cma_region 2>/dev/null || true
systemctl daemon-reload

echo "Hardware decode permissions configured for user: $USER_NAME"
