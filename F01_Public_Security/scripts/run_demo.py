#!/usr/bin/env python3
"""演示入口：合成场景全速闭环 + 本地 Web API。

用法:
    python3 scripts/run_demo.py                          # 实时倍速 1.0，端口 8080
    python3 scripts/run_demo.py --speed 4 --port 8080
    python3 scripts/run_demo.py --frames 300             # 跑 300 轮后自动退出（冒烟用）
    python3 scripts/run_demo.py --config config/site.detect.yaml \
      --video /usr/share/yolo-demo/2.mp4 --detector onnx --loop --port 18082

启动后:
    curl http://<板IP>:8080/api/health
    curl -H "X-Token: demo-duty-token" http://<板IP>:8080/api/events
"""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.api import ApiServer  # noqa: E402
from k3edge.app import EdgeApp, build_detector  # noqa: E402
from k3edge.config import load_site  # noqa: E402
from k3edge.perception import BlobDetector, OnnxYoloDetector  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "site.demo.yaml"))
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--speed", type=float, default=1.0, help="回放倍速；0=全速")
    ap.add_argument("--frames", type=int, default=None, help="每路源最多跑多少帧")
    ap.add_argument("--loop", action="store_true", help="场景循环播放")
    ap.add_argument("--detector", choices=["auto", "blob", "onnx"], default="auto",
                    help="检测后端：auto=按配置，blob=合成演示，onnx=板端真实模型")
    ap.add_argument("--video", default="",
                    help="覆盖单路摄像机为真实视频文件，用于场景回放")
    ap.add_argument("--video-width", type=int, default=960,
                    help="回放输出宽度；0=使用视频原始宽度")
    ap.add_argument("--video-height", type=int, default=540,
                    help="回放输出高度；0=使用视频原始高度")
    ap.add_argument("--video-fps", type=int, default=4,
                    help="回放解码帧率")
    args = ap.parse_args()

    site = load_site(args.config)
    if args.video:
        if len(site.cameras) != 1:
            ap.error("--video 需要配置中恰好包含一路摄像机")
        if (args.video_width == 0) != (args.video_height == 0):
            ap.error("--video-width/--video-height 必须同时为 0 或同时大于 0")
        cam = site.cameras[0]
        cam.source = "file"
        cam.uri = args.video
        cam.width = max(0, args.video_width)
        cam.height = max(0, args.video_height)
        cam.fps = max(1, args.video_fps)
        print(f"[demo] 场景回放 {args.video} -> "
              f"{cam.width or 'native'}x{cam.height or 'native'} @ {cam.fps}fps")
    if args.detector == "blob":
        detector = BlobDetector()
    elif args.detector == "onnx":
        m = dict(site.models.get("detector", {}) or {})
        detector = OnnxYoloDetector(
            str(m.get("path", "/var/lib/models/yolov8n.q.onnx")),
            input_size=int(m.get("input_size", 640)),
            conf=float(m.get("conf", 0.25)), iou=float(m.get("iou", 0.45)),
            threads=int(m.get("threads", 8)))
    else:
        detector = build_detector(site)
    app = EdgeApp(site, data_dir=args.data, config_path=args.config, loop=args.loop,
                  detector=detector)
    server = ApiServer(app.api_context(args.config), host=args.host, port=args.port)
    server.start()

    print(f"[demo] 点位 {site.site_id} 版本 {site.config_version}")
    print(f"[demo] 检测后端 {type(detector).__name__} / {detector.model_version}")
    print(f"[demo] API 已启动: http://{args.host}:{server.port}")
    print(f"[demo] 健康检查: curl http://127.0.0.1:{server.port}/api/health")
    print(f"[demo] 事件查询: curl -H 'X-Token: demo-duty-token' "
          f"http://127.0.0.1:{server.port}/api/events")

    runner = threading.Thread(target=app.run,
                              kwargs={"max_frames": args.frames, "speed": args.speed},
                              daemon=True)
    runner.start()
    try:
        while runner.is_alive():
            runner.join(timeout=0.5)
        # 帧跑完后 API 保持在线（事件/健康/回读仍可查），Ctrl+C 退出
        print("[demo] 场景帧已跑完，API 保持在线（Ctrl+C 退出）")
        while True:
            threading.Event().wait(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        print("\n[demo] 正在退出...")
        server.stop()
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
