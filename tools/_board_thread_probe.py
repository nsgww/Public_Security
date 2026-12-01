"""线程数对 YOLO/RTMPose CPU 推理耗时的影响。"""
import time

import numpy as np
import onnxruntime as ort


def bench(path: str, threads: int, n: int) -> float:
    so = ort.SessionOptions()
    so.log_severity_level = 3
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    sess = ort.InferenceSession(path, sess_options=so,
                                providers=["CPUExecutionProvider"])
    feeds = {}
    for inp in sess.get_inputs():
        shape = [d if isinstance(d, int) and d > 0 else 1 for d in inp.shape]
        feeds[inp.name] = np.zeros(shape, dtype=np.float32)
    for _ in range(3):
        sess.run(None, feeds)
    t0 = time.perf_counter()
    for _ in range(n):
        sess.run(None, feeds)
    return (time.perf_counter() - t0) / n * 1000


for threads in (1, 2, 4, 8):
    ms = bench("/var/lib/models/yolov8n.q.onnx", threads, 10)
    print(f"yolo threads={threads}: {ms:.1f} ms  fps={1000/ms:.2f}")

for threads in (1, 4, 8):
    ms = bench("/var/lib/models/rtmpose-t/end2end.onnx", threads, 30)
    print(f"rtmpose threads={threads}: {ms:.1f} ms  fps={1000/ms:.2f}")
