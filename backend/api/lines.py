"""/api/lines: route geometry as GeoJSON, built from shapes.txt + routes.txt.

MTA ships ~260 shapes (one per route/direction/path variant), and the N and
S variants of a path are almost the same line. To keep the payload well under
the contract's ~600 KB we (1) skip a shape when nearly all of its points are
already covered by shapes kept for the same route, and (2) simplify each kept
shape with Douglas-Peucker. Everything is pure; the app caches the result.
"""
from __future__ import annotations

import json
from typing import Dict, List, Sequence, Tuple

from backend.delay.models import ScheduleIndex

Point = Tuple[float, float]  # (lat, lon)


def _perp_distance(p: Point, a: Point, b: Point) -> float:
    (py, px), (ay, ax), (by, bx) = p, a, b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    cx, cy = ax + t * dx, ay + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


def douglas_peucker(points: Sequence[Point], tolerance: float) -> List[Point]:
    """Iterative Douglas-Peucker (no recursion limit issues on long shapes)."""
    n = len(points)
    if n <= 2:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        start, end = stack.pop()
        if end - start < 2:
            continue
        max_d, idx = 0.0, -1
        a, b = points[start], points[end]
        for i in range(start + 1, end):
            d = _perp_distance(points[i], a, b)
            if d > max_d:
                max_d, idx = d, i
        if max_d > tolerance and idx > 0:
            keep[idx] = True
            stack.append((start, idx))
            stack.append((idx, end))
    return [p for p, k in zip(points, keep) if k]


def _rounded(points: Sequence[Point], digits: int) -> set:
    return {(round(lat, digits), round(lon, digits)) for lat, lon in points}


def build_lines_geojson(
    index: ScheduleIndex,
    tolerance: float = 0.00005,     # degrees, ~5 m
    coverage_digits: int = 4,       # ~10 m grid for the "already covered" test
    novelty_threshold: float = 0.08,
    coord_digits: int = 5,
) -> dict:
    features = []
    for route_id in sorted(index.route_shapes):
        shape_ids = [s for s in index.route_shapes[route_id] if s in index.shapes]
        # longest first so trunk lines are kept and short variants get deduped
        shape_ids.sort(key=lambda s: -len(index.shapes[s]))
        covered: set = set()
        for sid in shape_ids:
            pts = index.shapes[sid]
            if len(pts) < 2:
                continue
            cells = _rounded(pts, coverage_digits)
            novel = len(cells - covered) / len(cells)
            if covered and novel < novelty_threshold:
                continue
            covered |= cells
            simplified = douglas_peucker(pts, tolerance)
            color = index.routes[route_id].color if route_id in index.routes else "#808183"
            features.append({
                "type": "Feature",
                "properties": {"route_id": route_id, "color": color, "shape_id": sid},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[round(lon, coord_digits), round(lat, coord_digits)] for lat, lon in simplified],
                },
            })
    return {"type": "FeatureCollection", "features": features}


def lines_geojson_bytes(index: ScheduleIndex) -> bytes:
    """Compact JSON; shrinks the tolerance-vs-size tradeoff until < 600 KB."""
    tolerance = 0.00005
    for _ in range(6):
        payload = json.dumps(build_lines_geojson(index, tolerance=tolerance), separators=(",", ":")).encode()
        if len(payload) < 600_000:
            return payload
        tolerance *= 2
    return payload
