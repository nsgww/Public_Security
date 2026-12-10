"""Exercise concurrent preview sessions and verify server-side reclamation."""
from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:18102")
    parser.add_argument("--camera", default="cam-f02")
    parser.add_argument("--token", default="demo-duty-token")
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--hold-s", type=float, default=1.0)
    args = parser.parse_args()

    preview_url = (
        f"{args.base}/api/preview/stream?camera_id={args.camera}"
        f"&overlay=1&token={args.token}")
    health_url = f"{args.base}/api/health?token={args.token}"
    opened = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    connected = 0

    def worker() -> None:
        nonlocal connected
        response = urllib.request.urlopen(preview_url, timeout=8)
        with lock:
            connected += 1
            if connected >= args.clients:
                opened.set()
        release.wait(timeout=10)
        response.close()

    threads = [
        threading.Thread(target=worker, daemon=True)
        for _ in range(max(1, args.clients))
    ]
    for thread in threads:
        thread.start()
    opened.wait(timeout=8)
    time.sleep(max(0.2, args.hold_s))

    def active() -> int:
        with urllib.request.urlopen(health_url, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
        return int(data["data"]["runtime_guard"]["preview_streams"]["active"])

    held = active()
    release.set()
    for thread in threads:
        thread.join(timeout=3)

    deadline = time.monotonic() + 8.0
    reclaimed = None
    while time.monotonic() < deadline:
        current = active()
        if current == 0:
            reclaimed = round(time.monotonic() - deadline + 8.0, 2)
            break
        time.sleep(0.25)
    print(json.dumps({
        "clients": args.clients,
        "connected": connected,
        "active_before_close": held,
        "reclaimed": reclaimed is not None,
        "reclaim_s": reclaimed,
    }, ensure_ascii=False))
    return 0 if reclaimed is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
