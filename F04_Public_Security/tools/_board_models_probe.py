"""板上模型探针：查看 ONNX 输入输出与推理耗时（不改动业务代码）。"""
import json
import time

import numpy as np
import onnxruntime as ort

PATHS = [
    "/var/lib/models/yolov8n.q.onnx",
    "/var/lib/models/rtmpose-t/end2end.onnx",
]

for path in PATHS:
    print("==", path)
    so = ort.SessionOptions()
    so.log_severity_level = 3
    sess = ort.InferenceSession(path, sess_options=so,
                                providers=["CPUExecutionProvider"])
    feeds = {}
    for inp in sess.get_inputs():
        shape = [d if isinstance(d, int) and d > 0 else 1 for d in inp.shape]
        if "uint8" in inp.type:
            dtype = np.uint8
        elif "int8" in inp.type:
            dtype = np.int8
        elif "int64" in inp.type:
            dtype = np.int64
        else:
            dtype = np.float32
        print("in ", inp.name, inp.shape, inp.type)
        feeds[inp.name] = np.zeros(shape, dtype=dtype)
    for out in sess.get_outputs():
        print("out", out.name, out.shape, out.type)
    for _ in range(2):
        res = sess.run(None, feeds)
    t0 = time.perf_counter()
    n = 5
    for _ in range(n):
        res = sess.run(None, feeds)
    dt = (time.perf_counter() - t0) / n
    print("avg_ms", round(dt * 1000, 1))
    for arr in res:
        print("outshape", arr.shape, arr.dtype)

for meta in ("deploy.json", "detail.json"):
    p = f"/var/lib/models/rtmpose-t/{meta}"
    print("==", p)
    try:
        with open(p, encoding="utf-8") as f:
            print(json.dumps(json.load(f), ensure_ascii=False)[:1200])
    except Exception as exc:  # noqa: BLE001
        print("read error:", exc)
