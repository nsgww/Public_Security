"""冒烟 02：几何原语。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.rules.geometry import (  # noqa: E402
    box_polygon_overlap_ratio, point_in_polygon,
    segments_intersect, trail_crossed_line)

SQUARE = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]


def main() -> None:
    assert point_in_polygon((0.5, 0.5), SQUARE) is True
    assert point_in_polygon((0.1, 0.5), SQUARE) is False
    assert point_in_polygon((0.5, 0.9), SQUARE) is False
    assert point_in_polygon((0.21, 0.21), SQUARE) is True
    assert box_polygon_overlap_ratio((0.3, 0.3, 0.2, 0.2), SQUARE) == 1.0
    partial = box_polygon_overlap_ratio((0.7, 0.3, 0.4, 0.4), SQUARE)
    assert 0.19 < partial < 0.41, partial
    assert box_polygon_overlap_ratio((0.0, 0.0, 0.1, 0.1), SQUARE) == 0.0

    # 线段相交
    assert segments_intersect((0.0, 0.0), (1.0, 1.0), (0.0, 1.0), (1.0, 0.0)) is True
    assert segments_intersect((0.0, 0.0), (0.4, 0.0), (0.6, -1.0), (0.6, 1.0)) is False
    # 端点共线接触
    assert segments_intersect((0.0, 0.0), (0.5, 0.5), (0.5, 0.5), (1.0, 0.0)) is True

    # 轨迹穿越竖直方向线 x=0.5
    line_p, line_q = [0.5, 0.0], [0.5, 1.0]
    trail_hit = [(0.0, 0.3, 0.5), (1.0, 0.45, 0.5), (2.0, 0.6, 0.5)]
    assert trail_crossed_line(trail_hit, line_p, line_q) is True
    trail_miss = [(0.0, 0.3, 0.5), (1.0, 0.4, 0.5), (2.0, 0.42, 0.6)]
    assert trail_crossed_line(trail_miss, line_p, line_q) is False
    assert trail_crossed_line([(0.0, 0.3, 0.5)], line_p, line_q) is False  # 单点不算穿越


if __name__ == "__main__":
    main()
