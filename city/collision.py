"""Lightweight 2D collision for the player car against static scenery.

Uses axis-aligned rects (buildings) and circles (tree trunks) in a spatial
hash so each frame only tests nearby obstacles — not the whole city.

Building rects carry an optional walkable roof height (relative to the road
surface). Callers that pass ``clear_above`` skip roofs at or below that
altitude so a gliding / jumping ped can land on top instead of being pushed
away as if the prism were infinitely tall.
"""

from __future__ import annotations

import math

# Packed collider tuples:
#   ("r", xmin, xmax, ymin, ymax, top)  — top relative to road surface; inf = solid wall
#   ("c", x, y, radius, 0.0, 0.0)       — trunks; always solid, never walkable
Collider = tuple[str, float, float, float, float, float]

# Roofs at/below feet + this pad are treated as clear (stand / glide over).
_ROOF_CLEAR_PAD = 0.05


class CollisionWorld:
    """Static obstacle set with O(nearby) circle queries."""

    __slots__ = ("cell_size", "_inv_cell", "_cells", "_count")

    def __init__(self, cell_size: float = 8.0) -> None:
        self.cell_size = cell_size
        self._inv_cell = 1.0 / cell_size
        self._cells: dict[tuple[int, int], list[Collider]] = {}
        self._count = 0

    @property
    def count(self) -> int:
        return self._count

    def add_rect(
        self,
        xmin: float,
        xmax: float,
        ymin: float,
        ymax: float,
        *,
        top: float = math.inf,
    ) -> None:
        if xmax <= xmin or ymax <= ymin:
            return
        col: Collider = ("r", xmin, xmax, ymin, ymax, top)
        self._insert(col, xmin, xmax, ymin, ymax)
        self._count += 1

    def add_box(
        self,
        cx: float,
        cy: float,
        sx: float,
        sy: float,
        *,
        top: float = math.inf,
    ) -> None:
        """Axis-aligned box centred at ``(cx, cy)`` with full sizes ``sx``×``sy``."""
        hx, hy = sx * 0.5, sy * 0.5
        self.add_rect(cx - hx, cx + hx, cy - hy, cy + hy, top=top)

    def add_oriented_box(
        self,
        cx: float,
        cy: float,
        sx: float,
        sy: float,
        heading_rad: float,
        *,
        top: float = math.inf,
    ) -> None:
        """World AABB covering a Panda-style yawed box (local X/Y sizes)."""
        hx, hy = sx * 0.5, sy * 0.5
        c = math.cos(heading_rad)
        s = math.sin(heading_rad)
        xs: list[float] = []
        ys: list[float] = []
        for lx, ly in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)):
            xs.append(cx + lx * c - ly * s)
            ys.append(cy + lx * s + ly * c)
        self.add_rect(min(xs), max(xs), min(ys), max(ys), top=top)

    def add_circle(self, x: float, y: float, radius: float) -> None:
        if radius <= 0.0:
            return
        col: Collider = ("c", x, y, radius, 0.0, 0.0)
        self._insert(col, x - radius, x + radius, y - radius, y + radius)
        self._count += 1

    def _insert(
        self,
        col: Collider,
        xmin: float,
        xmax: float,
        ymin: float,
        ymax: float,
    ) -> None:
        inv = self._inv_cell
        ix0 = math.floor(xmin * inv)
        ix1 = math.floor(xmax * inv)
        iy0 = math.floor(ymin * inv)
        iy1 = math.floor(ymax * inv)
        cells = self._cells
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                key = (ix, iy)
                bucket = cells.get(key)
                if bucket is None:
                    cells[key] = [col]
                else:
                    bucket.append(col)

    def _gather_candidates(
        self, x: float, y: float, radius: float
    ) -> list[Collider]:
        """Nearby colliders once per resolve (deduped across overlapping cells)."""
        inv = self._inv_cell
        ix0 = math.floor((x - radius) * inv)
        ix1 = math.floor((x + radius) * inv)
        iy0 = math.floor((y - radius) * inv)
        iy1 = math.floor((y + radius) * inv)
        seen: set[int] = set()
        out: list[Collider] = []
        cells = self._cells
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                bucket = cells.get((ix, iy))
                if not bucket:
                    continue
                for col in bucket:
                    # Identity by object id avoids retesting the same collider
                    # when it spans multiple cells.
                    cid = id(col)
                    if cid in seen:
                        continue
                    seen.add(cid)
                    out.append(col)
        return out

    def roof_at(self, x: float, y: float) -> float:
        """Highest finite roof under ``(x, y)``, relative to the road surface.

        Returns ``0.0`` when standing on open ground (no walkable roof).
        """
        candidates = self._gather_candidates(x, y, 0.01)
        best = 0.0
        for kind, a, b, c, d, top in candidates:
            if kind != "r" or not math.isfinite(top):
                continue
            if a <= x <= b and c <= y <= d and top > best:
                best = top
        return best

    def resolve_circle(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        iterations: int = 3,
        clear_above: float | None = None,
    ) -> tuple[float, float, bool]:
        """Push a circle out of overlapping static colliders. Returns hit flag.

        When ``clear_above`` is set, rects whose roof is at or below that
        altitude (relative to the road surface) are ignored so the ped can
        stand or glide on top of them.
        """
        # Gather once; positions move only slightly across iterations.
        candidates = self._gather_candidates(x, y, radius)
        if not candidates:
            return x, y, False
        hit = False
        clear = None if clear_above is None else clear_above + _ROOF_CLEAR_PAD
        for _ in range(iterations):
            moved = False
            for kind, a, b, c, d, top in candidates:
                if kind == "r":
                    if clear is not None and top <= clear:
                        continue
                    # Closest point on AABB → circle.
                    qx = min(max(x, a), b)
                    qy = min(max(y, c), d)
                    dx = x - qx
                    dy = y - qy
                    dist_sq = dx * dx + dy * dy
                    if dist_sq >= radius * radius:
                        continue
                    hit = True
                    moved = True
                    if dist_sq > 1e-10:
                        dist = math.sqrt(dist_sq)
                        push = (radius - dist) / dist
                        x += dx * push
                        y += dy * push
                    else:
                        # Centre inside the rect: push out along shortest axis.
                        left = x - a
                        right = b - x
                        down = y - c
                        up = d - y
                        m = min(left, right, down, up)
                        if m == left:
                            x = a - radius
                        elif m == right:
                            x = b + radius
                        elif m == down:
                            y = c - radius
                        else:
                            y = d + radius
                else:
                    # Circle vs circle (always solid).
                    ox, oy, orad = a, b, c
                    dx = x - ox
                    dy = y - oy
                    min_dist = radius + orad
                    dist_sq = dx * dx + dy * dy
                    if dist_sq >= min_dist * min_dist:
                        continue
                    hit = True
                    moved = True
                    if dist_sq > 1e-10:
                        dist = math.sqrt(dist_sq)
                        push = (min_dist - dist) / dist
                        x += dx * push
                        y += dy * push
                    else:
                        x += min_dist
            if not moved:
                break
        return x, y, hit
