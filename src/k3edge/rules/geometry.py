"""几何条件：点/多边形/方向线。坐标全部归一化 [0,1]。

边界：纯函数，无状态；供各场景规则复用。
"""
from __future__ import annotations


def point_in_polygon(pt: tuple[float, float], poly: list[list[float]]) -> bool:
    """射线法。pt=(x,y)，poly 为 [[x,y],...]。"""
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            x_int = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_int:
                inside = not inside
        j = i
    return inside


def box_polygon_overlap_ratio(box: tuple[float, float, float, float],
                              poly: list[list[float]],
                              samples: int = 5) -> float:
    """Estimate the fraction of an xywh box that lies inside a polygon."""
    x, y, width, height = (float(value) for value in box)
    if width <= 0 or height <= 0 or len(poly) < 3:
        return 0.0
    grid = max(1, int(samples))
    inside = 0
    for row in range(grid):
        sample_y = y + (row + 0.5) * height / grid
        for col in range(grid):
            sample_x = x + (col + 0.5) * width / grid
            if point_in_polygon((sample_x, sample_y), poly):
                inside += 1
    return inside / float(grid * grid)


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def segments_intersect(p1: tuple[float, float], p2: tuple[float, float],
                       q1: tuple[float, float], q2: tuple[float, float]) -> bool:
    """线段 p1p2 与 q1q2 是否相交（含共线端点）。"""
    d1 = _cross(q1, q2, p1)
    d2 = _cross(q1, q2, p2)
    d3 = _cross(p1, p2, q1)
    d4 = _cross(p1, p2, q2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True

    def on_seg(a, b, p):
        return (min(a[0], b[0]) - 1e-12 <= p[0] <= max(a[0], b[0]) + 1e-12
                and min(a[1], b[1]) - 1e-12 <= p[1] <= max(a[1], b[1]) + 1e-12)

    if abs(d1) < 1e-12 and on_seg(q1, q2, p1):
        return True
    if abs(d2) < 1e-12 and on_seg(q1, q2, p2):
        return True
    if abs(d3) < 1e-12 and on_seg(p1, p2, q1):
        return True
    if abs(d4) < 1e-12 and on_seg(p1, p2, q2):
        return True
    return False


def trail_crossed_line(trail: list[tuple[float, float, float]],
                       p1: list[float], q1: list[float]) -> bool:
    """轨迹（元素为 (ts,x,y)）是否穿越方向线 p1q1。"""
    a = (p1[0], p1[1])
    b = (q1[0], q1[1])
    for i in range(1, len(trail)):
        _, x0, y0 = trail[i - 1]
        _, x1, y1 = trail[i]
        if segments_intersect((x0, y0), (x1, y1), a, b):
            return True
    return False
