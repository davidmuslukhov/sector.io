"""Grand university campus wrapped around the southern road loop."""

from __future__ import annotations

import math

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import (
    building_material,
    concrete_material,
    lawn_material,
    terminal_glass_material,
    terminal_material,
)
from city.mesh import box_instance

_HALL = (0.55, 0.42, 0.36)
_HALL_ALT = (0.52, 0.5, 0.48)
_LIBRARY = (0.4, 0.36, 0.32)
_TRIM = (0.88, 0.84, 0.76)
_ROOF = (0.26, 0.24, 0.22)
_PATH = (0.52, 0.5, 0.46)
_GOLD = (0.72, 0.62, 0.38)

# Keep every building mass outside the loop asphalt (+ margin).
_ROAD_CLEAR = 3.0
_PORCH_REACH = 2.2  # inward overhang past the building front face


def university_radius(loop_outer_r: float) -> float:
    """How far from the loop centre the campus footprint reaches."""
    # Deepest hall (~10) + clearance + porch + outer pad.
    return loop_outer_r + _ROAD_CLEAR + _PORCH_REACH + 12.0


def _hall_center_dist(loop_outer_r: float, depth: float) -> float:
    """Radial distance to building centre so the porch clears the roadway."""
    return loop_outer_r + _ROAD_CLEAR + _PORCH_REACH + depth * 0.5


def build_university(
    parent: NodePath,
    cx: float,
    cy: float,
    *,
    loop_inner_r: float,
    loop_outer_r: float,
    surface_z: float,
    arterial_half_w: float = 2.0,
    colliders: CollisionWorld | None = None,
) -> NodePath:
    """Monumental halls outside the loop; formal quad inside — roads stay clear."""
    root = parent.attachNewNode("university")
    brick = building_material(_HALL)
    stone = building_material(_HALL_ALT)
    library_mat = building_material(_LIBRARY)
    trim = building_material(_TRIM)
    roof = building_material(_ROOF)
    glass = terminal_glass_material()
    path_mat = building_material(_PATH)
    concrete = concrete_material()
    gold = building_material(_GOLD)

    _build_quad(
        root,
        cx,
        cy,
        loop_inner_r,
        surface_z,
        path_mat,
        concrete,
        trim,
        gold,
        glass,
        stone,
        roof,
        colliders=colliders,
    )

    # Halls around the loop. Skip due-north (π/2): that is the arterial entry.
    # angle 0 = +X east, π/2 = +Y north, π = west, 3π/2 = south.
    halls = (
        (math.radians(0), brick, 18.0, 9.0, 7.5),  # east — Science
        (math.radians(40), stone, 14.0, 8.0, 6.5),  # NE — Arts (clear of arterial)
        (math.radians(140), stone, 14.0, 8.0, 6.5),  # NW — Admin flank
        (math.radians(180), library_mat, 22.0, 10.0, 9.0),  # west — Library
        (math.radians(220), brick, 15.0, 8.5, 6.8),  # SW — Engineering
        (math.radians(270), stone, 20.0, 9.5, 8.0),  # south — Great Hall
        (math.radians(320), brick, 15.0, 8.5, 6.8),  # SE — Student Union
    )
    for angle, mat, length, depth, height in halls:
        dist = _hall_center_dist(loop_outer_r, depth)
        _academic_hall(
            root,
            cx + math.cos(angle) * dist,
            cy + math.sin(angle) * dist,
            angle,
            length,
            depth,
            height,
            surface_z,
            mat,
            trim,
            roof,
            glass,
            concrete,
            colliders=colliders,
        )

    # Twin gatehouses flanking the arterial north of the loop (outside the road).
    tip_clear = loop_outer_r + _ROAD_CLEAR + 1.5
    gate_y = cy + tip_clear
    gate_span = arterial_half_w + 5.5
    for side in (-1.0, 1.0):
        _gatehouse(
            root,
            cx + side * gate_span,
            gate_y,
            surface_z,
            stone,
            trim,
            roof,
            glass,
            colliders=colliders,
        )

    # Dormitory court further south-east, well clear of the loop.
    dorm_depth = 7.0
    dorm_dist = _hall_center_dist(loop_outer_r, dorm_depth) + 6.0
    dorm_angle = math.radians(300)
    _dorm(
        root,
        cx + math.cos(dorm_angle) * dorm_dist,
        cy + math.sin(dorm_angle) * dorm_dist,
        dorm_angle,
        surface_z,
        brick,
        trim,
        roof,
        glass,
        colliders=colliders,
    )

    root.flattenStrong()
    return root


def _build_quad(
    parent: NodePath,
    cx: float,
    cy: float,
    loop_inner_r: float,
    surface_z: float,
    path_mat,
    concrete,
    trim,
    gold,
    glass,
    stone,
    roof,
    *,
    colliders: CollisionWorld | None = None,
) -> None:
    # Keep the whole quad (lawn, paths, monument, tower) inside the inner curb.
    max_half = loop_inner_r - _ROAD_CLEAR
    quad = max(6.0, max_half * 1.35)
    if quad * 0.5 > max_half:
        quad = max_half * 2.0

    lawn = box_instance(parent, quad, quad, 0.08, bottom=False)
    lawn.setPos(cx, cy, surface_z + 0.02)
    lawn.setMaterial(lawn_material(), 1)

    # Formal outer walk ring just inside the road.
    walk = max_half * 2.0 - 0.4
    ring_pad = box_instance(parent, walk, walk, 0.05, bottom=False)
    ring_pad.setPos(cx, cy, surface_z + 0.03)
    ring_pad.setMaterial(path_mat, 1)
    # Punch the centre back to lawn by overlaying a slightly raised lawn again.
    inner_lawn = box_instance(parent, quad * 0.92, quad * 0.92, 0.06, bottom=False)
    inner_lawn.setPos(cx, cy, surface_z + 0.045)
    inner_lawn.setMaterial(lawn_material(), 1)

    path_w = 2.0
    ns = box_instance(parent, path_w, quad * 0.95, 0.07, bottom=False)
    ns.setPos(cx, cy, surface_z + 0.06)
    ns.setMaterial(path_mat, 1)
    ew = box_instance(parent, quad * 0.95, path_w, 0.07, bottom=False)
    ew.setPos(cx, cy, surface_z + 0.06)
    ew.setMaterial(path_mat, 1)

    # Grand stepped fountain.
    for i, (size, h) in enumerate(((4.5, 0.35), (3.2, 0.45), (2.0, 0.4))):
        z0 = surface_z + 0.15 + i * 0.4
        tier = box_instance(parent, size, size, h, bottom=False)
        tier.setPos(cx, cy, z0 + h * 0.5)
        tier.setMaterial(concrete if i < 2 else terminal_material(), 1)
    if colliders is not None:
        # Low fountain tiers — walkable top of the upper basin.
        colliders.add_box(cx, cy, 4.5, 4.5, top=1.55)
    spout = box_instance(parent, 0.35, 0.35, 2.4, bottom=False)
    spout.setPos(cx, cy, surface_z + 2.4)
    spout.setMaterial(trim, 1)
    orb = box_instance(parent, 0.7, 0.7, 0.7, bottom=False)
    orb.setPos(cx, cy, surface_z + 3.7)
    orb.setMaterial(gold, 1)

    # Landmark clock tower on the south edge of the quad (still inside curb).
    tower_r = min(3.5, max_half - 2.5)
    _clock_tower(
        parent,
        cx,
        cy - tower_r,
        surface_z,
        stone,
        trim,
        roof,
        glass,
        gold,
        colliders=colliders,
    )


def _academic_hall(
    parent: NodePath,
    x: float,
    y: float,
    angle: float,
    length: float,
    depth: float,
    height: float,
    surface_z: float,
    facade,
    trim,
    roof,
    glass,
    concrete,
    *,
    colliders: CollisionWorld | None = None,
) -> None:
    hall = parent.attachNewNode("hall")
    hall.setPos(x, y, 0.0)
    # Local +Y faces the loop centre.
    heading = angle + math.pi * 0.5
    hall.setH(math.degrees(heading))
    # Cap sits just above the body; dome extras are ornaments, not the deck.
    roof_top = 0.55 + height + 0.7
    if colliders is not None:
        # Podium footprint (slightly larger than the hall body).
        colliders.add_oriented_box(
            x, y, length + 1.6, depth + 1.2, heading, top=roof_top
        )

    # Raised terrace / podium clear of the road by placement math.
    podium = box_instance(hall, length + 1.6, depth + 1.2, 0.55, bottom=False)
    podium.setPos(0.0, 0.0, surface_z + 0.28)
    podium.setMaterial(concrete, 1)

    body = box_instance(hall, length, depth, height, bottom=False)
    body.setPos(0.0, 0.0, surface_z + 0.55 + height * 0.5)
    body.setMaterial(facade, 1)

    # Wing setbacks for a more monumental silhouette.
    wing_h = height * 0.72
    for sign in (-1.0, 1.0):
        wing = box_instance(hall, length * 0.22, depth * 0.85, wing_h, bottom=False)
        wing.setPos(sign * length * 0.42, -0.2, surface_z + 0.55 + wing_h * 0.5)
        wing.setMaterial(facade, 1)

    # Grand colonnade facing the loop (inward +Y), kept within _PORCH_REACH.
    col_h = height * 0.62
    entablature = box_instance(hall, length * 0.7, 1.6, 0.45, bottom=False)
    entablature.setPos(0.0, depth * 0.5 + 0.7, surface_z + 0.55 + col_h + 0.1)
    entablature.setMaterial(trim, 1)
    for i in range(5):
        t = -0.35 + i * 0.175
        col = box_instance(hall, 0.45, 0.45, col_h, bottom=False)
        col.setPos(length * t, depth * 0.5 + 1.05, surface_z + 0.55 + col_h * 0.5)
        col.setMaterial(trim, 1)

    # Pediment.
    ped = box_instance(hall, length * 0.55, 1.3, 1.4, bottom=False)
    ped.setPos(0.0, depth * 0.5 + 0.55, surface_z + 0.55 + col_h + 1.0)
    ped.setMaterial(trim, 1)

    # Window ribbons.
    for z_off in (1.6, 3.4, 5.2, 7.0):
        if z_off + 0.9 > height:
            break
        win = box_instance(hall, length * 0.78, 0.12, 1.0, bottom=False, top=False)
        win.setPos(0.0, depth * 0.5 + 0.05, surface_z + 0.55 + z_off)
        win.setMaterial(glass, 1)
        back = box_instance(hall, length * 0.7, 0.12, 1.0, bottom=False, top=False)
        back.setPos(0.0, -depth * 0.5 - 0.05, surface_z + 0.55 + z_off)
        back.setMaterial(glass, 1)

    # Cornice + roof crown.
    cornice = box_instance(hall, length + 0.7, depth + 0.7, 0.4, bottom=False)
    cornice.setPos(0.0, 0.0, surface_z + 0.55 + height + 0.05)
    cornice.setMaterial(trim, 1)
    cap = box_instance(hall, length * 0.92, depth * 0.92, 0.5, bottom=False)
    cap.setPos(0.0, 0.0, surface_z + 0.55 + height + 0.45)
    cap.setMaterial(roof, 1)

    # Central dome drum on the largest halls.
    if length >= 18.0:
        drum = box_instance(hall, 4.5, 4.5, 2.2, bottom=False)
        drum.setPos(0.0, 0.0, surface_z + 0.55 + height + 1.6)
        drum.setMaterial(trim, 1)
        dome = box_instance(hall, 3.6, 3.6, 2.0, bottom=False)
        dome.setPos(0.0, 0.0, surface_z + 0.55 + height + 3.4)
        dome.setMaterial(roof, 1)
        finial = box_instance(hall, 0.35, 0.35, 1.6, bottom=False)
        finial.setPos(0.0, 0.0, surface_z + 0.55 + height + 4.8)
        finial.setMaterial(trim, 1)


def _gatehouse(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    facade,
    trim,
    roof,
    glass,
    *,
    colliders: CollisionWorld | None = None,
) -> None:
    h = 5.5
    body = box_instance(parent, 4.5, 4.5, h, bottom=False)
    body.setPos(x, y, surface_z + h * 0.5)
    body.setMaterial(facade, 1)
    if colliders is not None:
        colliders.add_box(x, y, 4.5, 4.5, top=h + 0.37)
    arch = box_instance(parent, 2.2, 0.3, 2.8, bottom=False)
    arch.setPos(x, y + 2.3, surface_z + 1.5)
    arch.setMaterial(glass, 1)
    cap = box_instance(parent, 5.2, 5.2, 0.45, bottom=False)
    cap.setPos(x, y, surface_z + h + 0.15)
    cap.setMaterial(roof, 1)
    pier = box_instance(parent, 1.0, 1.0, 2.0, bottom=False)
    pier.setPos(x, y, surface_z + h + 1.2)
    pier.setMaterial(trim, 1)


def _dorm(
    parent: NodePath,
    x: float,
    y: float,
    angle: float,
    surface_z: float,
    facade,
    trim,
    roof,
    glass,
    *,
    colliders: CollisionWorld | None = None,
) -> None:
    dorm = parent.attachNewNode("dorm")
    dorm.setPos(x, y, 0.0)
    heading = angle + math.pi * 0.5
    dorm.setH(math.degrees(heading))
    h = 8.5
    if colliders is not None:
        # Main mass + end pavilions as one covering AABB.
        colliders.add_oriented_box(x, y, 25.0, 8.0, heading, top=h + 0.35)
    body = box_instance(dorm, 20.0, 7.0, h, bottom=False)
    body.setPos(0.0, 0.0, surface_z + h * 0.5)
    body.setMaterial(facade, 1)
    for z_off in (1.5, 3.4, 5.3, 7.2):
        for dx in (-7.5, -4.5, -1.5, 1.5, 4.5, 7.5):
            win = box_instance(dorm, 1.2, 0.1, 1.0, bottom=False)
            win.setPos(dx, 3.55, surface_z + z_off)
            win.setMaterial(glass, 1)
    roof_slab = box_instance(dorm, 20.8, 7.6, 0.4, bottom=False)
    roof_slab.setPos(0.0, 0.0, surface_z + h + 0.15)
    roof_slab.setMaterial(roof, 1)
    # End pavilions.
    for sign in (-1.0, 1.0):
        pav = box_instance(dorm, 4.0, 8.0, h + 1.2, bottom=False)
        pav.setPos(sign * 10.5, 0.0, surface_z + (h + 1.2) * 0.5)
        pav.setMaterial(facade, 1)


def _clock_tower(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    facade,
    trim,
    roof,
    glass,
    gold,
    *,
    colliders: CollisionWorld | None = None,
) -> None:
    # Tiered campanile — footprint kept small so it stays inside the quad curb.
    base = box_instance(parent, 4.0, 4.0, 3.5, bottom=False)
    base.setPos(x, y, surface_z + 1.75)
    base.setMaterial(facade, 1)
    if colliders is not None:
        colliders.add_box(x, y, 4.0, 4.0, top=11.72)
    mid = box_instance(parent, 3.0, 3.0, 5.5, bottom=False)
    mid.setPos(x, y, surface_z + 3.5 + 2.75)
    mid.setMaterial(facade, 1)
    for face in ((0.0, -1.55), (0.0, 1.55), (-1.55, 0.0), (1.55, 0.0)):
        dial = box_instance(
            parent,
            1.4 if face[0] == 0 else 0.12,
            0.12 if face[0] == 0 else 1.4,
            1.4,
            bottom=False,
        )
        dial.setPos(x + face[0], y + face[1], surface_z + 7.8)
        dial.setMaterial(glass, 1)
    belfry = box_instance(parent, 2.4, 2.4, 2.4, bottom=False)
    belfry.setPos(x, y, surface_z + 10.2)
    belfry.setMaterial(trim, 1)
    cap = box_instance(parent, 3.2, 3.2, 0.45, bottom=False)
    cap.setPos(x, y, surface_z + 11.5)
    cap.setMaterial(roof, 1)
    spire = box_instance(parent, 0.5, 0.5, 3.5, bottom=False)
    spire.setPos(x, y, surface_z + 13.4)
    spire.setMaterial(gold, 1)
