"""Pure-Python 2D bounding-box and polygon geometry helpers (stdlib-only)."""

import math
from typing import List, Sequence, Tuple

EPS = 1e-9


def bbox_iou(a: Sequence[float], b: Sequence[float]) -> float:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return (inter / union) if union > 0.0 else 0.0


def bbox_center(box: Sequence[float]) -> Tuple[float, float]:
    return ((box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5)


def bbox_bottom_center(box: Sequence[float]) -> Tuple[float, float]:
    return ((box[0] + box[2]) * 0.5, float(box[3]))


def anchor_point(bbox: Sequence[float]) -> Tuple[float, float]:
    """Return bottom-center anchor point ((x1+x2)/2, y2) for foot-based zone/line checks."""
    return bbox_bottom_center(bbox)


def bbox_diagonal(box: Sequence[float]) -> float:
    return math.hypot(max(0.0, box[2] - box[0]), max(0.0, box[3] - box[1]))


def point_distance(p1: Tuple[float, float], p2: Tuple[float, float]) -> float:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def to_pixels(points: Sequence[Sequence[float]], width: int, height: int) -> List[Tuple[int, int]]:
    w = int(width)
    h = int(height)
    return [(int(round(float(p[0]) * w)), int(round(float(p[1]) * h))) for p in points]


def _point_on_segment(
    pt: Tuple[float, float],
    a: Tuple[float, float],
    b: Tuple[float, float],
    eps: float = EPS,
) -> bool:
    px, py = pt
    ax, ay = a
    bx, by = b
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    seg_len = math.hypot(bx - ax, by - ay)
    if seg_len <= eps:
        return math.hypot(px - ax, py - ay) <= eps
    if abs(cross) > eps * max(1.0, seg_len):
        return False
    return (
        min(ax, bx) - eps <= px <= max(ax, bx) + eps
        and min(ay, by) - eps <= py <= max(ay, by) + eps
    )


def point_in_polygon(pt: Tuple[float, float], poly: Sequence[Sequence[float]]) -> bool:
    """Ray-casting point-in-polygon test. Points on edges/vertices count as inside."""
    n = len(poly)
    if n < 3:
        return False
    px, py = float(pt[0]), float(pt[1])
    inside = False
    for i in range(n):
        ax, ay = float(poly[i][0]), float(poly[i][1])
        bx, by = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        if _point_on_segment((px, py), (ax, ay), (bx, by)):
            return True
        if (ay > py) != (by > py):
            x_inter = ax + (py - ay) * (bx - ax) / (by - ay)
            if px < x_inter:
                inside = not inside
    return inside


def _orient(a: Tuple[float, float], b: Tuple[float, float], c: Tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_intersect(
    a1: Tuple[float, float],
    a2: Tuple[float, float],
    b1: Tuple[float, float],
    b2: Tuple[float, float],
    eps: float = EPS,
) -> bool:
    o1 = _orient(a1, a2, b1)
    o2 = _orient(a1, a2, b2)
    o3 = _orient(b1, b2, a1)
    o4 = _orient(b1, b2, a2)

    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and _point_on_segment(b1, a1, a2, eps):
        return True
    if abs(o2) <= eps and _point_on_segment(b2, a1, a2, eps):
        return True
    if abs(o3) <= eps and _point_on_segment(a1, b1, b2, eps):
        return True
    if abs(o4) <= eps and _point_on_segment(a2, b1, b2, eps):
        return True
    return False


def polygon_self_intersects(poly: Sequence[Sequence[float]]) -> bool:
    """Return True if any two non-adjacent edges of the polygon intersect."""
    n = len(poly)
    if n < 4:
        return False
    pts = [(float(p[0]), float(p[1])) for p in poly]
    for i in range(n):
        a1, a2 = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue  # adjacent wrap-around edges
            b1, b2 = pts[j], pts[(j + 1) % n]
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def side(pt: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Signed cross product indicating which side of directed line a->b the point pt lies on."""
    return (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0])


def segments_intersect(
    p: Tuple[float, float],
    q: Tuple[float, float],
    a: Tuple[float, float],
    b: Tuple[float, float],
    eps: float = EPS,
) -> bool:
    """Return True if segment p-q intersects segment a-b (endpoint contact included; parallel/collinear -> False)."""
    d1 = side(a, p, q)
    d2 = side(b, p, q)
    d3 = side(p, a, b)
    d4 = side(q, a, b)

    # Parallel or collinear lines (zero cross product of direction vectors) -> False
    dir_cross = (q[0] - p[0]) * (b[1] - a[1]) - (q[1] - p[1]) * (b[0] - a[0])
    if abs(dir_cross) <= eps:
        return False

    # Proper crossing
    if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
        (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
    ):
        return True

    # Endpoint contact (non-collinear since dir_cross != 0)
    if abs(d1) <= eps and _point_on_segment(a, p, q, eps):
        return True
    if abs(d2) <= eps and _point_on_segment(b, p, q, eps):
        return True
    if abs(d3) <= eps and _point_on_segment(p, a, b, eps):
        return True
    if abs(d4) <= eps and _point_on_segment(q, a, b, eps):
        return True
    return False
