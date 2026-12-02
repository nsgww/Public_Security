"""板上 NPU EP 探针：YOLO / RTMPose 在 SpaceMITExecutionProvider 下的耗时。"""
import time

import numpy as np
import spacemit_ort  # noqa: F401  注册 SpaceMITExecutionProvider
import onnxruntime as ort

print("providers", ort.get_available_providers())

CASES = [
    ("/var/lib/models/yolov8n.q.onnx", "yolo"),
    ("/var/lib/models/rtmpose-t/end2end.onnx", "rtmpose"),
]

for path, tag in CASES:
    print("==", tag, path)
    so = ort.SessionOptions()
    so.log_severity_level = 3
    try:
        sess = ort.InferenceSession(
            path, sess_options=so,
            providers=["SpaceMITExecutionProvider", "CPUExecutionProvider"])
        print("ep", sess.get_providers())
    except Exception as exc:  # noqa: BLE001
        print("session failed:", exc)
        continue
    feeds = {}
    for inp in sess.get_inputs():
        shape = [d if isinstance(d, int) and d > 0 else 1 for d in inp.shape]
        feeds[inp.name] = np.zeros(shape, dtype=np.float32)
    for _ in range(3):
        res = sess.run(None, feeds)
    t0 = time.perf_counter()
    n = 20 if tag == "yolo" else 50
    for _ in range(n):
        res = sess.run(None, feeds)
    dt = (time.perf_counter() - t0) / n
    print("avg_ms", round(dt * 1000, 1), "fps", round(1.0 / dt, 2))
    for arr in res:
        print("outshape", arr.shape, arr.dtype)
