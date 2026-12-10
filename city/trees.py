"""Procedural trees for street, yard, and campus ambiance."""

from __future__ import annotations

import math
import random

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import bark_material, foliage_material
from city.mesh import box_instance

_FOLIAGE = (
    (0.18, 0.42, 0.16),
    (0.22, 0.48, 0.2),
    (0.14, 0.36, 0.14),
    (0.28, 0.46, 0.18),
    (0.2, 0.4, 0.22),
)

# Spatial batches so frustum culling can drop off-screen tree clusters.
_CHUNK_SIZE = 36.0


def _chunk_node(
    parent: NodePath,
    chunks: dict[tuple[int, int], NodePath],
    x: float,
    y: float,
    *,
    prefix: str,
) -> NodePath:
    key = (math.floor(x / _CHUNK_SIZE), math.floor(y / _CHUNK_SIZE))
    node = chunks.get(key)
    if node is None:
        node = parent.attachNewNode(f"{prefix}-{key[0]}-{key[1]}")
        chunks[key] = node
    return node


def _flatten_chunks(chunks: dict[tuple[int, int], NodePath]) -> None:
    for node in chunks.values():
        node.flattenStrong()


def place_tree(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    rng: random.Random,
    *,
    scale: float = 1.0,
    colliders: CollisionWorld | None = None,
) -> None:
    """Trunk + stacked canopy blobs. Local origin at ground."""
    s = scale * rng.choice((0.85, 0.95, 1.0, 1.1, 1.2))
    trunk_h = 1.7 * s
    trunk_w = 0.22 * s
    trunk = box_instance(parent, trunk_w, trunk_w, trunk_h, bottom=False)
    trunk.setPos(x, y, surface_z + trunk_h * 0.5)
    trunk.setMaterial(bark_material(), 1)
    if colliders is not None:
        # Only the trunk blocks the car; canopy is visual-only.
        colliders.add_circle(x, y, trunk_w * 0.55)

    leaf = foliage_material(rng.choice(_FOLIAGE))
    canopy_z = surface_z + trunk_h + 0.15 * s
    # Two to three overlapping crowns for a fuller silhouette.
    layers = (
        (1.8 * s, 1.8 * s, 1.3 * s, 0.0, 0.0, 0.0),
        (1.35 * s, 1.35 * s, 1.1 * s, 0.25 * s, 0.15 * s, 0.55 * s),
        (1.1 * s, 1.1 * s, 0.9 * s, -0.2 * s, -0.18 * s, 1.0 * s),
    )
    for i, (sx, sy, sz, ox, oy, oz) in enumerate(layers):
        if i == 2 and rng.random() < 0.35:
            continue
        crown = box_instance(parent, sx, sy, sz, bottom=False)
        crown.setPos(x + ox, y + oy, canopy_z + oz)
        crown.setMaterial(leaf, 1)


def build_ambiance_trees(
    parent: NodePath,
    *,
    road_centers: list[float],
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    downtown_blocks: int,
    city_outer: float,
    highway_half: float,
    highway_width: float,
    highway_corner_r: float,
    arterial_y: float,
    arterial_x: float,
    south_loop_x: float,
    south_loop_y: float,
    loop_inner_r: float,
    loop_outer_r: float,
    campus_radius: float,
    spur_start_east: float,
    spur_tip_east: float,
    spur_start_west: float,
    spur_tip_west: float,
    collector_offset: float,
    outer_lot_depth: float,
    airport_pad: tuple[float, float, float, float],
    bounds: tuple[float, float, float, float],
    ns_road_y0: float,
    ns_road_y1: float,
    ew_road_x0: float,
    ew_road_x1: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> NodePath:
    """Scatter street trees plus dense forest on undeveloped plate land."""
    root = parent.attachNewNode("trees")
    rng = random.Random(20260312)
    half_road = road_width * 0.5
    half_art = arterial_width * 0.5

    batch = root.attachNewNode("street-trees")
    _street_trees_residential(
        batch,
        rng,
        road_centers,
        road_width,
        arterial_width,
        arterial_index,
        downtown_blocks,
        surface_z,
        colliders,
    )

    batch = root.attachNewNode("belt-trees")
    _highway_belt_trees(
        batch,
        rng,
        city_outer,
        highway_half,
        highway_width,
        arterial_x,
        arterial_y,
        half_art,
        surface_z,
        colliders,
    )

    batch = root.attachNewNode("campus-trees")
    _campus_trees(
        batch,
        rng,
        south_loop_x,
        south_loop_y,
        loop_inner_r,
        loop_outer_r,
        surface_z,
        colliders,
    )
    batch.flattenStrong()

    batch = root.attachNewNode("spur-trees")
    _spur_street_trees(
        batch,
        rng,
        arterial_y,
        half_art,
        half_road,
        collector_offset,
        spur_start_east,
        spur_tip_east,
        spur_start_west,
        spur_tip_west,
        surface_z,
        colliders,
    )

    batch = root.attachNewNode("forest")
    _plant_forests(
        batch,
        rng,
        highway_half=highway_half,
        highway_width=highway_width,
        highway_corner_r=highway_corner_r,
        arterial_x=arterial_x,
        arterial_y=arterial_y,
        half_art=half_art,
        south_loop_x=south_loop_x,
        south_loop_y=south_loop_y,
        campus_radius=campus_radius,
        spur_start_east=spur_start_east,
        spur_tip_east=spur_tip_east,
        spur_start_west=spur_start_west,
        spur_tip_west=spur_tip_west,
        collector_offset=collector_offset,
        outer_lot_depth=outer_lot_depth,
        airport_pad=airport_pad,
        bounds=bounds,
        ns_road_y0=ns_road_y0,
        ns_road_y1=ns_road_y1,
        ew_road_x0=ew_road_x0,
        ew_road_x1=ew_road_x1,
        surface_z=surface_z,
        colliders=colliders,
    )

    return root

def _in_rounded_rect(x: float, y: float, half: float, corner_r: float) -> bool:
    """True if ``(x, y)`` is inside a centred axis-aligned rounded rectangle."""
    ax, ay = abs(x), abs(y)
    straight = max(0.0, half - corner_r)
    if ax <= straight and ay <= half:
        return True
    if ay <= straight and ax <= half:
        return True
    if ax > half or ay > half:
        return False
    return (ax - straight) ** 2 + (ay - straight) ** 2 <= corner_r * corner_r


def _plant_forests(
    parent: NodePath,
    rng: random.Random,
    *,
    highway_half: float,
    highway_width: float,
    highway_corner_r: float,
    arterial_x: float,
    arterial_y: float,
    half_art: float,
    south_loop_x: float,
    south_loop_y: float,
    campus_radius: float,
    spur_start_east: float,
    spur_tip_east: float,
    spur_start_west: float,
    spur_tip_west: float,
    collector_offset: float,
    outer_lot_depth: float,
    airport_pad: tuple[float, float, float, float],
    bounds: tuple[float, float, float, float],
    ns_road_y0: float,
    ns_road_y1: float,
    ew_road_x0: float,
    ew_road_x1: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> None:
    """Dense woodland on empty plate land outside roads and developed pads."""
    west, east, south, north = bounds
    hwy_outer = highway_half + highway_width * 0.5
    corner_outer = highway_corner_r + highway_width * 0.5
    road_clear = half_art + 3.0
    spur_y0 = arterial_y - (collector_offset + outer_lot_depth + 2.5)
    spur_y1 = arterial_y + (collector_offset + outer_lot_depth + 2.5)
    ax0, ax1, ay0, ay1 = airport_pad
    spacing = 3.6

    def blocked(x: float, y: float) -> bool:
        # Developed city + highway footprint.
        if _in_rounded_rect(x, y, hwy_outer + 1.0, corner_outer + 1.0):
            return True
        # Arterial corridors (including extensions).
        if abs(x - arterial_x) < road_clear and ns_road_y0 <= y <= ns_road_y1:
            return True
        if abs(y - arterial_y) < road_clear and ew_road_x0 <= x <= ew_road_x1:
            return True
        # East / west spur neighbourhoods.
        if spur_y0 <= y <= spur_y1:
            if spur_start_east - 1.5 <= x <= spur_tip_east + 2.0:
                return True
            if -(spur_tip_west + 2.0) <= x <= -(spur_start_west - 1.5):
                return True
        # Airport and university campus.
        if ax0 <= x <= ax1 and ay0 <= y <= ay1:
            return True
        if (x - south_loop_x) ** 2 + (y - south_loop_y) ** 2 <= (campus_radius + 2.0) ** 2:
            return True
        return False

    # Jittered grid over the whole plate; skip occupied cells.
    # Chunk + flatten so distant woodland can be frustum-culled.
    chunks: dict[tuple[int, int], NodePath] = {}
    y = south + 2.0
    row = 0
    while y < north - 2.0:
        x = west + 2.0 + (0.5 * spacing if row % 2 else 0.0)
        while x < east - 2.0:
            px = x + rng.uniform(-0.9, 0.9)
            py = y + rng.uniform(-0.9, 0.9)
            if west + 1.5 <= px <= east - 1.5 and south + 1.5 <= py <= north - 1.5:
                if not blocked(px, py) and rng.random() > 0.08:
                    place_tree(
                        _chunk_node(parent, chunks, px, py, prefix="forest"),
                        px,
                        py,
                        surface_z,
                        rng,
                        scale=rng.choice((1.05, 1.2, 1.35, 1.5)),
                        colliders=colliders,
                    )
            x += spacing
        y += spacing * 0.86
        row += 1
    _flatten_chunks(chunks)


def _street_trees_residential(
    parent: NodePath,
    rng: random.Random,
    road_centers: list[float],
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    downtown_blocks: int,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> None:
    """Trees along local streets outside downtown — one side of each block face."""
    n_cells = len(road_centers) - 1
    dt_start = (n_cells - downtown_blocks) // 2
    dt_end = dt_start + downtown_blocks
    half_r = road_width * 0.5
    curb = half_r + 0.85

    def half_w(i: int) -> float:
        return arterial_width * 0.5 if i == arterial_index else half_r

    chunks: dict[tuple[int, int], NodePath] = {}
    for bx in range(n_cells):
        for by in range(n_cells):
            if dt_start <= bx < dt_end and dt_start <= by < dt_end:
                continue
            # Skip most blocks so it stays airy; keep a steady street rhythm.
            if (bx * 3 + by * 5) % 4 == 0:
                continue
            x0 = road_centers[bx] + half_w(bx) + 0.7
            x1 = road_centers[bx + 1] - half_w(bx + 1) - 0.7
            y0 = road_centers[by] + half_w(by) + 0.7
            y1 = road_centers[by + 1] - half_w(by + 1) - 0.7
            if x1 - x0 < 3.0 or y1 - y0 < 3.0:
                continue
            # South curb line of the north road, a few trees along the block.
            y = road_centers[by + 1] - curb
            span = x1 - x0
            count = 2 if span < 9 else 3
            for i in range(count):
                t = (i + 0.5) / count
                x = x0 + span * t + rng.uniform(-0.25, 0.25)
                place_tree(
                    _chunk_node(parent, chunks, x, y, prefix="street"),
                    x,
                    y,
                    surface_z,
                    rng,
                    scale=rng.choice((0.9, 1.0, 1.1)),
                    colliders=colliders,
                )
    _flatten_chunks(chunks)


def _highway_belt_trees(
    parent: NodePath,
    rng: random.Random,
    city_outer: float,
    highway_half: float,
    highway_width: float,
    arterial_x: float,
    arterial_y: float,
    half_art: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> None:
    """Loose tree belt in the lawn between the city grid and highway ring."""
    hwy_inner = highway_half - highway_width * 0.5
    mid = (city_outer + hwy_inner) * 0.5
    if hwy_inner - city_outer < 1.6:
        return
    spacing = 7.5
    chunks: dict[tuple[int, int], NodePath] = {}
    # Four sides; leave gaps at arterial crossings.
    for axis in ("n", "s", "e", "w"):
        pos = mid if axis in ("n", "e") else -mid
        t = -city_outer + 2.0
        while t < city_outer - 2.0:
            if axis in ("n", "s"):
                x, y = t, pos
                if abs(x - arterial_x) < half_art + 3.5:
                    t += spacing
                    continue
            else:
                x, y = pos, t
                if abs(y - arterial_y) < half_art + 3.5:
                    t += spacing
                    continue
            if rng.random() < 0.18:
                t += spacing
                continue
            px = x + rng.uniform(-0.6, 0.6)
            py = y + rng.uniform(-0.6, 0.6)
            place_tree(
                _chunk_node(parent, chunks, px, py, prefix="belt"),
                px,
                py,
                surface_z,
                rng,
                scale=rng.choice((1.0, 1.15, 1.3)),
                colliders=colliders,
            )
            t += spacing
    _flatten_chunks(chunks)


def _campus_trees(
    parent: NodePath,
    rng: random.Random,
    cx: float,
    cy: float,
    loop_inner_r: float,
    loop_outer_r: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> None:
    """Ring of trees inside the campus loop and a few outside between halls."""
    # Inside curb — formal ring around the quad.
    r = max(3.0, loop_inner_r - 2.2)
    count = 14
    for i in range(count):
        a = (2.0 * math.pi * i) / count + 0.1
        # Leave a wider gap toward the north arterial entry.
        if abs((a - math.pi * 0.5 + math.pi) % (2 * math.pi) - math.pi) < 0.35:
            continue
        place_tree(
            parent,
            cx + math.cos(a) * r,
            cy + math.sin(a) * r,
            surface_z,
            rng,
            scale=rng.choice((1.05, 1.15, 1.25)),
            colliders=colliders,
        )

    # Outside the loop road, between building pads.
    outer = loop_outer_r + 3.2
    for i in range(10):
        a = (2.0 * math.pi * (i + 0.5)) / 10.0
        if abs((a - math.pi * 0.5 + math.pi) % (2 * math.pi) - math.pi) < 0.4:
            continue
        place_tree(
            parent,
            cx + math.cos(a) * outer,
            cy + math.sin(a) * outer,
            surface_z,
            rng,
            scale=rng.choice((1.1, 1.25, 1.4)),
            colliders=colliders,
        )


def _spur_street_trees(
    parent: NodePath,
    rng: random.Random,
    arterial_y: float,
    half_art: float,
    half_road: float,
    collector_offset: float,
    spur_start_east: float,
    spur_tip_east: float,
    spur_start_west: float,
    spur_tip_west: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
) -> None:
    """Street trees along spur collectors and a few in front yards."""
    spacing = 6.5
    chunks: dict[tuple[int, int], NodePath] = {}
    for sign, start, tip in (
        (1.0, spur_start_east, spur_tip_east),
        (-1.0, spur_start_west, spur_tip_west),
    ):
        if tip - start < spacing:
            continue
        for y_off in (collector_offset, -collector_offset):
            # Plant just outside the collector (neighborhood side).
            y = arterial_y + y_off + (half_road + 0.9) * (1.0 if y_off > 0 else -1.0)
            t = start + 2.0
            while t < tip - 2.0:
                if rng.random() < 0.2:
                    t += spacing
                    continue
                px = sign * t + rng.uniform(-0.3, 0.3)
                place_tree(
                    _chunk_node(parent, chunks, px, y, prefix="spur"),
                    px,
                    y,
                    surface_z,
                    rng,
                    scale=rng.choice((0.9, 1.0, 1.1)),
                    colliders=colliders,
                )
                t += spacing

        # A light row along the arterial curb on the spur.
        for y_sign in (1.0, -1.0):
            y = arterial_y + y_sign * (half_art + 0.9)
            t = start + 3.0
            while t < tip - 3.0:
                if rng.random() < 0.35:
                    t += spacing
                    continue
                px = sign * t
                place_tree(
                    _chunk_node(parent, chunks, px, y, prefix="spur"),
                    px,
                    y,
                    surface_z,
                    rng,
                    scale=0.95,
                    colliders=colliders,
                )
                t += spacing * 1.3
    _flatten_chunks(chunks)