"""单路多目标跟踪：脚点质心贪心关联。

边界：只做单路短时轨迹；跨镜头关联一期不做。
min_hits 确认帧抑制单帧误检；max_coast 滑行帧容忍短时遮挡。
"""
from __future__ import annotations

from ..domain import Detection, Track


class CentroidTracker:
    def __init__(self, max_dist: float = 0.05, max_coast: int = 6,
                 min_hits: int = 2, trail_len: int = 32):
        self.max_dist = max_dist
        self.max_coast = max_coast
        self.min_hits = min_hits
        self.trail_len = trail_len
        self._tracks: dict[int, Track] = {}
        self._next_id = 1

    def update(self, ts: float, dets: list[Detection],
               include_coasting: bool = False) -> list[Track]:
        # 1) 贪心匹配：距离升序，先到先得
        pairs = []
        for tid, trk in self._tracks.items():
            fx, fy = trk.det.foot
            for di, d in enumerate(dets):
                dx, dy = d.foot
                dist = ((fx - dx) ** 2 + (fy - dy) ** 2) ** 0.5
                if dist <= self.max_dist:
                    pairs.append((dist, tid, di))
        pairs.sort(key=lambda p: p[0])
        matched_t: set[int] = set()
        matched_d: set[int] = set()
        for dist, tid, di in pairs:
            if tid in matched_t or di in matched_d:
                continue
            matched_t.add(tid)
            matched_d.add(di)
            trk = self._tracks[tid]
            trk.det = dets[di]
            trk.cls = dets[di].cls  # 类别跟随最新观测（早期合并亮斑可能误分类）
            trk.last_seen = ts
            trk.hits += 1
            trk.coast = 0
            fx, fy = dets[di].foot
            trk.trail.append((ts, fx, fy))
            if len(trk.trail) > self.trail_len:
                del trk.trail[: len(trk.trail) - self.trail_len]

        # 2) 未匹配检测 → 新轨迹
        for di, d in enumerate(dets):
            if di in matched_d:
                continue
            trk = Track(track_id=self._next_id, cls=d.cls, det=d,
                        first_seen=ts, last_seen=ts)
            fx, fy = d.foot
            trk.trail.append((ts, fx, fy))
            self._tracks[self._next_id] = trk
            self._next_id += 1

        # 3) 未匹配轨迹 → 滑行/消亡
        for tid in list(self._tracks):
            if tid in matched_t:
                continue
            trk = self._tracks[tid]
            trk.coast += 1
            if trk.coast > self.max_coast:
                del self._tracks[tid]

        # 4) 输出已确认且当前在线的轨迹
        return [
            t for t in self._tracks.values()
            if t.hits >= self.min_hits
            and (t.coast == 0 or include_coasting)
        ]
