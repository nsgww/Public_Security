#!/bin/bash
cd /opt/Public_Security
D=/tmp/k3real2
mkdir -p "$D"
setsid nohup python3 -u scripts/run_demo.py --config config/site.real.yaml \
  --detector onnx --frames 60 --port 18082 --data "$D" \
  > /tmp/k3real1.log 2>&1 < /dev/null &
PID=$!
echo "demo pid=$PID"
for _ in $(seq 1 30); do
  curl -sf http://127.0.0.1:18082/api/health > /dev/null && break
  sleep 1
done
for _ in $(seq 1 150); do
  grep -q '场景帧已跑完' /tmp/k3real1.log && break
  sleep 1
done
echo "---log---"
head -10 /tmp/k3real1.log
echo "---health---"
curl -s http://127.0.0.1:18082/api/health | head -c 600
echo
echo "---events---"
curl -s -H 'X-Token: demo-duty-token' \
  'http://127.0.0.1:18082/api/events?page_size=10' > /tmp/k3real_events.json
python3 - <<'PY'
import json
d = json.load(open("/tmp/k3real_events.json", encoding="utf-8"))["data"]
print("total", d["total"])
for e in d["items"]:
    print(e["scenario"], e["stage"], "count", e["count"], "peak", e["peak"],
          "history", [h["stage"] for h in e.get("detail", {}).get("history", [])])
PY
echo "---clips---"
ls -l "$D"/evidence/*.mp4 2>/dev/null | tail -3
kill "$PID" 2>/dev/null || true
sleep 1
pgrep -f 'site.real.yaml' > /dev/null && echo still-running || echo stopped
