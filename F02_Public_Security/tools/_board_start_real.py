"""在板上后台常驻真实视频演示（18082），启动后脱离 SSH 会话。"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = "/opt/Public_Security"
DATA = "/opt/Public_Security/data-real"
PORT = 18082


def http(path: str) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5) as r:
        return json.loads(r.read().decode())


def main() -> int:
    Path(DATA).mkdir(parents=True, exist_ok=True)
    try:
        body = http("/api/health")
        print("already running:", body.get("ok"))
        return 0
    except Exception:
        pass
    log = open(f"{DATA}/demo.log", "ab")
    proc = subprocess.Popen(
        [sys.executable, "-u", "scripts/run_demo.py",
         "--config", "config/site.real.yaml", "--detector", "onnx",
         "--loop", "--speed", "1", "--port", str(PORT), "--data", DATA],
        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True)
    for _ in range(60):
        time.sleep(1)
        try:
            body = http("/api/health")
            print("started pid", proc.pid, "ok", body.get("ok"))
            print(json.dumps(body.get("data", {}), ensure_ascii=False)[:400])
            return 0
        except Exception:
            continue
    print("start timeout, see", f"{DATA}/demo.log")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
