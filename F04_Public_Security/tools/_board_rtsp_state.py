"""临时启动 RTSP 配置，验证健康接口上报 reconnecting 后退出。"""
import json
import subprocess
import sys
import time
import urllib.request

p = subprocess.Popen(
    [sys.executable, "-u", "scripts/run_demo.py",
     "--config", "config/site.rtsp.yaml", "--detector", "onnx",
     "--port", "18083", "--data", "/tmp/k3rtspcheck"],
    cwd="/opt/Public_Security", stdin=subprocess.DEVNULL,
    stdout=open("/tmp/k3rtspcheck.log", "wb"), stderr=subprocess.STDOUT)
time.sleep(14)
try:
    with urllib.request.urlopen("http://127.0.0.1:18083/api/health",
                                timeout=5) as r:
        body = json.loads(r.read().decode())
    print(json.dumps(body.get("data", {}).get("sources", []),
                     ensure_ascii=False))
finally:
    p.terminate()
    p.wait(timeout=10)
