#!/bin/bash
curl -s -X PUT \
  "http://127.0.0.1:18102/api/sources?camera_id=cam-f02&scenario=F02" \
  -H "X-Token: demo-config-token" \
  -H "Content-Type: application/json" \
  --data-binary '{"source":"file","uri":"/opt/Public_Security/F02_Public_Security/data/uploads/videos/9dece55dcf3b72a7.mp4","width":704,"height":576,"fps":10}' \
  | python3 -c "import sys,json; print('put_ok:', json.load(sys.stdin).get('ok'))"
sleep 10
curl -s "http://127.0.0.1:18102/api/health" | python3 -c "
import sys, json
s = json.load(sys.stdin)['data']['sources'][0]
keys = ['state', 'source', 'preview_fps', 'preview_frames_out',
        'inference_ms', 'inference_error', 'detections_last']
print({k: s.get(k) for k in keys})
print('ffmpeg_log:', (s.get('ffmpeg_log') or [])[-3:])
"
