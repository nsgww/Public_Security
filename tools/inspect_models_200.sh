#!/usr/bin/env bash
set -u

echo "== project model dirs =="
printf 'bianbu\n' | sudo -S -p '' find /opt/Public_Security \
  -type f \( -name '*.onnx' -o -name '*.q.onnx' -o -name '*.pt' \) \
  -printf '%M %u:%g %s %p\n' 2>/dev/null | head -200

echo "== runtime model dirs =="
printf 'bianbu\n' | sudo -S -p '' find \
  /var/lib/models /app/lg-store/database/models/runtime /opt/YOLOVision \
  -type f \( -name '*.onnx' -o -name '*.q.onnx' -o -name '*.pt' \) \
  -printf '%M %u:%g %s %p\n' 2>/dev/null | head -300

echo "== configured paths =="
grep -RIn --include='*.yaml' --include='*.json' \
  -E '(/var/lib/models|/opt/Public_Security/.*/models|\.onnx)' \
  /opt/Public_Security/F01_Public_Security/config 2>/dev/null | head -100

echo "== dir permissions =="
printf 'bianbu\n' | sudo -S -p '' ls -ld \
  /opt/Public_Security/models \
  /opt/Public_Security/F01_Public_Security/models \
  /var/lib/models /app/lg-store/database/models/runtime 2>/dev/null || true
