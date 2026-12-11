"""异步人脸/车牌隐私检测；专用模型故障不影响主检测链路。"""
from __future__ import annotations

from dataclasses import dataclass
import os
import queue
import threading
import time
from typing import Any

import numpy as np

from ..config.roles import role_model_file
from .runtime_lock import run_session

FACE_MODEL = "/var/lib/models/face/yolov5n-face_320_cut.q.onnx"
PLATE_MODEL = "/var/lib/models/plate/plate_trunc.q.onnx"
_FACE_ANCHORS = (
    ((4, 5), (8, 10), (13, 16)),
    ((23, 29), (43, 55), (73, 105)),
    ((146, 217), (231, 300), (335, 433)),
)


@dataclass(frozen=True)
class PrivacyDetection:
    """protect_privacy 可直接消费的轻量像素框。"""

    cls: str
    box: tuple[float, float, float, float]
    conf: float


def _resize_bilinear(image: np.ndarray, width: int, height: int) -> np.ndarray:
    src_h, src_w = image.shape[:2]
    ys = (np.arange(height, dtype=np.float32) + 0.5) * (
        src_h / height) - 0.5
    xs = (np.arange(width, dtype=np.float32) + 0.5) * (
        src_w / width) - 0.5
    y0 = np.clip(np.floor(ys), 0, src_h - 1).astype(np.int32)
    x0 = np.clip(np.floor(xs), 0, src_w - 1).astype(np.int32)
    y1 = np.clip(y0 + 1, 0, src_h - 1)
    x1 = np.clip(x0 + 1, 0, src_w - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    top = image[y0][:, x0] * (1.0 - wx) + image[y0][:, x1] * wx
    bottom = image[y1][:, x0] * (1.0 - wx) + image[y1][:, x1] * wx
    return (top * (1.0 - wy) + bottom * wy).astype(np.uint8)


def _letterbox(image: np.ndarray, size: int):
    height, width = image.shape[:2]
    scale = min(size / width, size / height)
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    resized = _resize_bilinear(image, new_w, new_h)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    dx, dy = (size - new_w) // 2, (size - new_h) // 2
    canvas[dy:dy + new_h, dx:dx + new_w] = resized
    blob = np.ascontiguousarray(
        canvas.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
    return blob, scale, dx, dy


def _sigmoid(value: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(value, -30.0, 30.0)))


def _nms(boxes: np.ndarray, scores: np.ndarray,
         iou_threshold: float) -> list[int]:
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        index = int(order[0])
        keep.append(index)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[index, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[index, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[index, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[index, 3], boxes[rest, 3])
        intersection = (
            np.clip(xx2 - xx1, 0, None) *
            np.clip(yy2 - yy1, 0, None)
        )
        area = (
            np.clip(boxes[:, 2] - boxes[:, 0], 0, None) *
            np.clip(boxes[:, 3] - boxes[:, 1], 0, None)
        )
        union = area[index] + area[rest] - intersection
        iou = intersection / np.clip(union, 1e-6, None)
        order = rest[iou <= iou_threshold]
    return keep


def _restore_boxes(boxes: np.ndarray, scale: float, dx: int, dy: int,
                   width: int, height: int) -> np.ndarray:
    restored = boxes.astype(np.float32, copy=True)
    restored[:, (0, 2)] = (restored[:, (0, 2)] - dx) / scale
    restored[:, (1, 3)] = (restored[:, (1, 3)] - dy) / scale
    restored[:, (0, 2)] = np.clip(restored[:, (0, 2)], 0, width)
    restored[:, (1, 3)] = np.clip(restored[:, (1, 3)], 0, height)
    return restored


class SensitiveRegionDetector:
    """单线程、最新帧优先的人脸和车牌检测器。"""

    def __init__(self, face_model: str = "",
                 plate_model: str = "", conf: float = 0.35,
                 iou: float = 0.45, max_age_s: float = 1.0,
                 min_interval_s: float = 1.0):
        self.face_model = (
            face_model or role_model_file("cv-face") or FACE_MODEL)
        self.plate_model = (
            plate_model or role_model_file("cv-plate") or PLATE_MODEL)
        self.conf = float(conf)
        self.iou = float(iou)
        self.max_age_s = max(3.0, float(max_age_s))
        self.min_interval_s = max(0.1, float(min_interval_s))
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._results: dict[
            str, dict[str, tuple[float, list[PrivacyDetection]]]
        ] = {}
        self._last_submit: dict[str, float] = {}
        self._model_paths = {
            "face": self.face_model,
            "plate": self.plate_model,
        }
        self._initialized: set[str] = set()
        self._models: dict[str, dict[str, Any]] = {
            "face": {"loaded": False, "provider": "", "error": ""},
            "plate": {"loaded": False, "provider": "", "error": ""},
        }
        self._thread = threading.Thread(
            target=self._worker, name="privacy-detector", daemon=True)
        self._thread.start()

    def reconfigure(self, face_model: str = "",
                    plate_model: str = "") -> None:
        with self._lock:
            if face_model:
                self.face_model = face_model
                self._model_paths["face"] = face_model
            if plate_model:
                self.plate_model = plate_model
                self._model_paths["plate"] = plate_model
            self._initialized.clear()
            self._results.clear()
            for name in ("face", "plate"):
                self._models[name] = {
                    "loaded": False, "provider": "", "error": ""}

    def submit(self, camera_id: str, image, kinds: set[str]) -> bool:
        """复制并提交当前帧；队列满时丢弃旧帧，调用方永不等待。"""
        requested = frozenset(kinds) & {"face", "plate"}
        if self._stop.is_set() or image is None or not requested:
            return False
        now = time.monotonic()
        with self._lock:
            last = self._last_submit.get(str(camera_id), 0.0)
            if now - last < self.min_interval_s:
                return False
            self._last_submit[str(camera_id)] = now
        frame = np.asarray(image)
        if frame.ndim == 2:
            frame = np.stack((frame, frame, frame), axis=-1)
        if frame.ndim != 3 or frame.shape[0] < 1 or frame.shape[1] < 1:
            return False
        item = (
            str(camera_id), np.array(frame[:, :, :3], copy=True),
            now, requested)
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
                return True
            except queue.Full:
                return False

    def regions(self, camera_id: str) -> list[PrivacyDetection]:
        """返回不超过 max_age_s 的最近结果。"""
        now = time.monotonic()
        with self._lock:
            cached = self._results.get(str(camera_id), {})
            regions = [
                detection
                for submitted_at, detections in cached.values()
                if now - submitted_at <= self.max_age_s
                for detection in detections
            ]
        return sorted(regions, key=lambda item: item.conf, reverse=True)

    def status(self, camera_id: str) -> dict:
        with self._lock:
            models = {
                name: dict(value) for name, value in self._models.items()
            }
            cached = dict(self._results.get(str(camera_id), {}))
        now = time.monotonic()
        ages = {
            name: max(0.0, now - value[0])
            for name, value in cached.items()
        }
        valid = {
            name: value for name, value in cached.items()
            if ages[name] <= self.max_age_s
        }
        errors = [
            f"{name}: {item['error']}" for name, item in models.items()
            if item["error"]
        ]
        return {
            "loaded": {
                name: bool(item["loaded"]) for name, item in models.items()
            },
            "provider": {
                name: item["provider"] for name, item in models.items()
            },
            "age": None if not ages else round(min(ages.values()), 3),
            "age_by_kind": {
                name: round(age, 3) for name, age in ages.items()
            },
            "error": "; ".join(errors),
            "count": sum(len(value[1]) for value in valid.values()),
            "min_interval_s": self.min_interval_s,
        }

    def close(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        self._thread.join()

    def _load_model(self, name: str, path: str):
        if not os.path.isfile(path):
            with self._lock:
                self._models[name]["error"] = f"model_not_found: {path}"
            return None
        try:
            import onnxruntime as ort

            use_ep = os.environ.get(
                "K3_PRIVACY_USE_EP", "0").lower() in (
                    "1", "true", "yes", "on")
            if use_ep:
                import spacemit_ort  # noqa: F401 - 导入即注册 EP
                providers = [
                    "SpaceMITExecutionProvider", "CPUExecutionProvider"]
            else:
                providers = ["CPUExecutionProvider"]
            session = ort.InferenceSession(
                path, providers=providers)
            providers = session.get_providers()
            with self._lock:
                self._models[name].update({
                    "loaded": True,
                    "provider": providers[0] if providers else "",
                    "error": "",
                })
            return session
        except Exception as exc:
            with self._lock:
                self._models[name]["error"] = (
                    f"{type(exc).__name__}: {exc}")
            return None

    def _worker(self) -> None:
        sessions = {"face": None, "plate": None}
        detectors = {
            "face": self._detect_face,
            "plate": self._detect_plate,
        }
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            camera_id, image, submitted_at, kinds = item
            for name in ("face", "plate"):
                if name not in kinds:
                    continue
                if name not in self._initialized:
                    sessions[name] = self._load_model(
                        name, self._model_paths[name])
                    self._initialized.add(name)
                session = sessions[name]
                if session is None:
                    continue
                try:
                    detections = detectors[name](session, image)
                    now = time.monotonic()
                    with self._lock:
                        self._models[name]["error"] = ""
                        camera_results = self._results.setdefault(
                            camera_id, {})
                        camera_results[name] = (submitted_at, detections)
                        other = "plate" if name == "face" else "face"
                        state = camera_results.get(other)
                        if state is not None and now - state[0] > self.max_age_s:
                            camera_results.pop(other, None)
                except Exception as exc:
                    with self._lock:
                        self._models[name]["error"] = (
                            f"inference {type(exc).__name__}: {exc}")

    def _detect_plate(self, session, image) -> list[PrivacyDetection]:
        height, width = image.shape[:2]
        blob, scale, dx, dy = _letterbox(image, 640)
        outputs = run_session(
            session, {session.get_inputs()[0].name: blob})
        outputs = [
            np.nan_to_num(np.asarray(value, dtype=np.float32),
                          nan=0.0, posinf=0.0, neginf=0.0)
            for value in outputs
        ]
        named = {
            output.name: np.asarray(value)
            for output, value in zip(session.get_outputs(), outputs)
        }
        boxes_raw = named.get("boxes")
        scores_raw = named.get("score")
        if boxes_raw is None:
            boxes_raw = next((
                value for value in named.values()
                if value.ndim == 3 and 4 in value.shape), None)
        if scores_raw is None:
            scores_raw = next((
                value for name, value in named.items()
                if value.ndim == 3 and value.shape[1] == 1
                and 8400 in value.shape and "sigmoid" in name.lower()), None)
        if scores_raw is None:
            scores_raw = next((
                value for value in named.values()
                if value.ndim == 3 and value.shape[1] == 1
                and 8400 in value.shape), None)
        if boxes_raw is None or scores_raw is None:
            raise ValueError("plate outputs boxes/score not found")
        boxes_xywh = np.asarray(boxes_raw)[0]
        if boxes_xywh.shape[0] == 4:
            boxes_xywh = boxes_xywh.T
        scores = np.asarray(scores_raw).reshape(-1)
        count = min(len(boxes_xywh), len(scores))
        boxes_xywh, scores = boxes_xywh[:count], scores[:count]
        mask = scores >= self.conf
        if not mask.any():
            return []
        boxes_xywh, scores = boxes_xywh[mask], scores[mask]
        boxes = np.empty_like(boxes_xywh, dtype=np.float32)
        boxes[:, 0] = boxes_xywh[:, 0] - boxes_xywh[:, 2] / 2
        boxes[:, 1] = boxes_xywh[:, 1] - boxes_xywh[:, 3] / 2
        boxes[:, 2] = boxes_xywh[:, 0] + boxes_xywh[:, 2] / 2
        boxes[:, 3] = boxes_xywh[:, 1] + boxes_xywh[:, 3] / 2
        boxes = _restore_boxes(boxes, scale, dx, dy, width, height)
        return self._to_detections("plate", boxes, scores)

    def _detect_face(self, session, image) -> list[PrivacyDetection]:
        height, width = image.shape[:2]
        blob, scale, dx, dy = _letterbox(image, 320)
        outputs = run_session(
            session, {session.get_inputs()[0].name: blob})
        outputs = [
            np.nan_to_num(np.asarray(value, dtype=np.float32),
                          nan=0.0, posinf=0.0, neginf=0.0)
            for value in outputs
        ]
        decoded_boxes = []
        decoded_scores = []
        heads = sorted(
            outputs, key=lambda raw: np.asarray(raw).shape[2], reverse=True)
        for raw, anchors in zip(heads, _FACE_ANCHORS):
            head = np.asarray(raw)
            if head.ndim != 5 or head.shape[-1] < 16:
                raise ValueError(f"unexpected face head: {head.shape}")
            head = head[0]
            grid_h, grid_w = head.shape[1:3]
            stride = 320.0 / grid_w
            values = _sigmoid(head)
            grid_y, grid_x = np.meshgrid(
                np.arange(grid_h, dtype=np.float32),
                np.arange(grid_w, dtype=np.float32), indexing="ij")
            grid = np.stack((grid_x, grid_y), axis=-1)[None]
            anchor = np.asarray(
                anchors, dtype=np.float32)[:, None, None, :]
            xy = (values[..., 0:2] * 2.0 - 0.5 + grid) * stride
            wh = (values[..., 2:4] * 2.0) ** 2 * anchor
            score = values[..., 4] * values[..., 15]
            mask = score >= self.conf
            if not mask.any():
                continue
            xy, wh, score = xy[mask], wh[mask], score[mask]
            decoded_boxes.append(np.column_stack((
                xy[:, 0] - wh[:, 0] / 2,
                xy[:, 1] - wh[:, 1] / 2,
                xy[:, 0] + wh[:, 0] / 2,
                xy[:, 1] + wh[:, 1] / 2,
            )))
            decoded_scores.append(score)
        if not decoded_boxes:
            return []
        boxes = _restore_boxes(
            np.concatenate(decoded_boxes), scale, dx, dy, width, height)
        scores = np.concatenate(decoded_scores)
        return self._to_detections("face", boxes, scores)

    def _to_detections(self, cls: str, boxes: np.ndarray,
                       scores: np.ndarray) -> list[PrivacyDetection]:
        result = []
        for index in _nms(boxes, scores, self.iou):
            box = boxes[index]
            if box[2] - box[0] < 1 or box[3] - box[1] < 1:
                continue
            result.append(PrivacyDetection(
                cls=cls, box=tuple(float(value) for value in box),
                conf=float(scores[index])))
        return result
