#!/bin/bash
cd /opt/Public_Security
D=/tmp/k3onnxstart1
mkdir -p "$D"
setsid nohup python3 -u scripts/run_demo.py --detector onnx --frames 6 \
  --port 18997 --data "$D" > /tmp/k3onnxstart.log 2>&1 < /dev/null &
PID=$!
echo "demo pid=$PID"
for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:18997/api/health > /tmp/k3onnx_health.json; then
    break
  fi
  sleep 1
done
sleep 25
echo "---health---"
head -c 500 /tmp/k3onnx_health.json
echo
echo "---events---"
curl -s -H 'X-Token: demo-duty-token' \
  'http://127.0.0.1:18997/api/events?page_size=5' | head -c 300
echo
kill "$PID" 2>/dev/null || true
sleep 1
echo "---log---"
head -8 /tmp/k3onnxstart.log
tail -4 /tmp/k3onnxstart.log
