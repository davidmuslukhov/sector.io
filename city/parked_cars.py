"""Static roadside parked cars scattered across the city grid."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from panda3d.core import NodePath

from city.car import CAR_MESH_SCALE, make_npc_car
from city.collision import CollisionWorld

_COLOURS: tuple[tuple[float, float, float], ...] = (
    (0.75, 0.2, 0.18),
    (0.18, 0.32, 0.62),
    (0.92, 0.92, 0.9),
    (0.12, 0.12, 0.14),
    (0.2, 0.55, 0.35),
    (0.55, 0.3, 0.55),
    (0.85, 0.55, 0.15),
    (0.35, 0.55, 0.7),
    (0.6, 0.15, 0.2),
    (0.45, 0.45, 0.42),
)

# NPC sedan footprint (local X width × local Y length), after CAR_MESH_SCALE.
_CAR_WIDTH = 0.56 * CAR_MESH_SCALE
_CAR_LENGTH = 1.2 * CAR_MESH_SCALE
# Curb layout stays in world units — scaling these with the mesh ate the
# mid-block parkable length (~block size minus clearances) and spawned none.
_CORNER_CLEAR = 2.8
_MIN_SPACING = 9.0
_ENTER_REACH = 2.8 * CAR_MESH_SCALE


@dataclass
class ParkedCar:
    """Enterable curb car kept as its own node (not flattened into the root)."""

    node: NodePath
    x: float
    y: float
    heading: float
    width: float = _CAR_WIDTH
    length: float = _CAR_LENGTH

    def sync_from_node(self) -> None:
        self.x = self.node.getX()
        self.y = self.node.getY()
        self.heading = self.node.getH()


def build_parked_cars(
    parent: NodePath,
    *,
    road_centers: list[float],
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    downtown_blocks: int,
    surface_z: float,
    colliders: CollisionWorld | None = None,
    count_range: tuple[int, int] = (10, 16),
) -> tuple[NodePath, list[ParkedCar]]:
    """Place parked cars on mid-block curb lanes; return root + enterable list.

    Cars are not added to ``colliders`` so Free Roam can drive one without being
    trapped by its own static box — use :func:`resolve_against_parked` instead.
    """
    del colliders  # kept in signature for call-site compatibility
    root = parent.attachNewNode("parked-cars")
    rng = random.Random(20260318)
    spots = _candidate_spots(
        road_centers,
        road_width,
        arterial_width,
        arterial_index,
        downtown_blocks,
        rng,
    )
    rng.shuffle(spots)
    lo, hi = count_range
    target = rng.randint(lo, hi)

    placed: list[tuple[float, float]] = []
    cars: list[ParkedCar] = []
    for x, y, heading in spots:
        if len(placed) >= target:
            break
        if any((x - px) ** 2 + (y - py) ** 2 < _MIN_SPACING**2 for px, py in placed):
            continue
        car = make_npc_car(root, colour=rng.choice(_COLOURS))
        # Flatten local mesh only, then place — flattenStrong after setPos
        # would bake the curb transform and reset getPos() to the origin.
        car.flattenStrong()
        car.setPos(x, y, surface_z)
        car.setH(heading)
        cars.append(ParkedCar(node=car, x=x, y=y, heading=heading))
        placed.append((x, y))

    return root, cars


def nearest_parked_car(
    cars: list[ParkedCar],
    x: float,
    y: float,
    *,
    reach: float = _ENTER_REACH,
) -> ParkedCar | None:
    best: ParkedCar | None = None
    best_d = reach
    for car in cars:
        d = math.hypot(car.x - x, car.y - y)
        if d <= best_d:
            best_d = d
            best = car
    return best


def resolve_against_parked(
    x: float,
    y: float,
    radius: float,
    cars: list[ParkedCar],
    *,
    ignore: ParkedCar | None = None,
) -> tuple[float, float, bool]:
    """Push a circle out of parked-car AABBs (oriented-box bounds)."""
    hit = False
    for car in cars:
        if car is ignore:
            continue
        heading = math.radians(car.heading)
        cx, cy = car.x, car.y
        hx, hy = car.width * 0.5, car.length * 0.5
        c = math.cos(heading)
        s = math.sin(heading)
        xs: list[float] = []
        ys: list[float] = []
        for lx, ly in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)):
            xs.append(cx + lx * c - ly * s)
            ys.append(cy + lx * s + ly * c)
        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)
        qx = min(max(x, xmin), xmax)
        qy = min(max(y, ymin), ymax)
        dx = x - qx
        dy = y - qy
        dist_sq = dx * dx + dy * dy
        if dist_sq >= radius * radius:
            continue
        hit = True
        if dist_sq > 1e-10:
            dist = math.sqrt(dist_sq)
            push = (radius - dist) / dist
            x += dx * push
            y += dy * push
        else:
            left = x - xmin
            right = xmax - x
            down = y - ymin
            up = ymax - y
            m = min(left, right, down, up)
            if m == left:
                x = xmin - radius
            elif m == right:
                x = xmax + radius
            elif m == down:
                y = ymin - radius
            else:
                y = ymax + radius
    return x, y, hit


def _candidate_spots(
    road_centers: list[float],
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    downtown_blocks: int,
    rng: random.Random,
) -> list[tuple[float, float, float]]:
    """Mid-block curb positions on local streets outside the downtown core."""
    n_cells = len(road_centers) - 1
    dt_start = (n_cells - downtown_blocks) // 2
    dt_end = dt_start + downtown_blocks
    half_local = road_width * 0.5
    # Sit on asphalt near the curb, clear of the drive lane.
    park_local = half_local - 0.28
    park_arterial = arterial_width * 0.5 - 0.35

    def half_w(i: int) -> float:
        return arterial_width * 0.5 if i == arterial_index else half_local

    def park_off(i: int) -> float:
        return park_arterial if i == arterial_index else park_local

    spots: list[tuple[float, float, float]] = []

    # N–S roads: park on east or west curb, facing along the street.
    for ix, x_c in enumerate(road_centers):
        for by in range(n_cells):
            if dt_start <= ix < dt_end and dt_start <= by < dt_end:
                continue
            y0 = road_centers[by] + half_w(by) + _CORNER_CLEAR
            y1 = road_centers[by + 1] - half_w(by + 1) - _CORNER_CLEAR
            if y1 - y0 < 3.0:
                continue
            side = rng.choice((-1.0, 1.0))
            x = x_c + side * park_off(ix)
            y = rng.uniform(y0, y1)
            heading = 0.0 if rng.random() < 0.5 else 180.0
            spots.append((x, y, heading))

    # E–W roads: park on north or south curb.
    for iy, y_c in enumerate(road_centers):
        for bx in range(n_cells):
            if dt_start <= bx < dt_end and dt_start <= iy < dt_end:
                continue
            x0 = road_centers[bx] + half_w(bx) + _CORNER_CLEAR
            x1 = road_centers[bx + 1] - half_w(bx + 1) - _CORNER_CLEAR
            if x1 - x0 < 3.0:
                continue
            side = rng.choice((-1.0, 1.0))
            y = y_c + side * park_off(iy)
            x = rng.uniform(x0, x1)
            heading = 90.0 if rng.random() < 0.5 else -90.0
            spots.append((x, y, heading))

    return spots
