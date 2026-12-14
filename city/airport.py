"""Simple procedural airport at the north tip of the main arterial."""

from __future__ import annotations

import math

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import (
    car_material,
    concrete_material,
    highway_material,
    runway_mark_material,
    terminal_glass_material,
    terminal_material,
)
from city.mesh import box_instance, cylinder_instance

# Layout sized for the city plate; origin of the airport root is the
# northern tip of the vertical arterial (road arrives from -Y).
_APRON_X = 28.0
_APRON_Y = 22.0
_RUNWAY_LENGTH = 78.0
_RUNWAY_WIDTH = 7.0
_DECK = 0.1

# Enterable plane footprint (local X width × local Y length, +Y forward).
_PLANE_WIDTH = 9.0
_PLANE_LENGTH = 9.0
_PLANE_ENTER_REACH = 6.5


def airport_north_extent() -> float:
    """How far north of the arterial tip the airport footprint reaches."""
    # Apron sits just north of the tip; runway sits north of the apron.
    return _APRON_Y + 2.0 + _RUNWAY_WIDTH + 4.0


def airport_footprint(tip_x: float, tip_y: float) -> tuple[float, float, float, float]:
    """Axis-aligned pad around the airport (xmin, xmax, ymin, ymax)."""
    apron_cy = 6.0 + _APRON_Y * 0.5
    runway_cy = apron_cy + _APRON_Y * 0.5 + 2.0 + _RUNWAY_WIDTH * 0.5
    half_x = max(_APRON_X, _RUNWAY_LENGTH) * 0.5 + 8.0
    y0 = tip_y - 2.0
    y1 = tip_y + runway_cy + _RUNWAY_WIDTH * 0.5 + 6.0
    return (tip_x - half_x, tip_x + half_x, y0, y1)


def build_airport(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    *,
    colliders: CollisionWorld | None = None,
) -> tuple[NodePath, NodePath]:
    """Apron, E–W runway, terminal, hangar, and a flyable plane on the runway.

    Returns ``(airport_root, plane)``. The plane is parented under ``parent``
    (not flattened into the airport) so Free Roam can move it independently.
    """
    root = parent.attachNewNode("airport")
    root.setPos(x, y, 0.0)

    z = surface_z - _DECK * 0.5 + 0.004
    mark_z = z + _DECK * 0.5 + 0.008
    asphalt = highway_material()
    concrete = concrete_material()
    marks = runway_mark_material()

    # Entry stub from the arterial tip onto the apron.
    entry = box_instance(root, 4.0, 6.0, _DECK)
    entry.setPos(0.0, 3.0, z)
    entry.setMaterial(asphalt, 1)

    # Apron / tarmac pad.
    apron_cy = 6.0 + _APRON_Y * 0.5
    apron = box_instance(root, _APRON_X, _APRON_Y, _DECK)
    apron.setPos(0.0, apron_cy, z)
    apron.setMaterial(concrete, 1)

    # Runway east–west, just north of the apron.
    runway_cy = apron_cy + _APRON_Y * 0.5 + 2.0 + _RUNWAY_WIDTH * 0.5
    runway = box_instance(root, _RUNWAY_LENGTH, _RUNWAY_WIDTH, _DECK)
    runway.setPos(0.0, runway_cy, z)
    runway.setMaterial(asphalt, 1)

    # Centerline dashes.
    dash_w = 0.45
    dash_l = 2.4
    gap = 2.0
    span = _RUNWAY_LENGTH * 0.42
    x0 = -span
    while x0 < span:
        dash = box_instance(root, dash_l, dash_w, 0.02)
        dash.setPos(x0 + dash_l * 0.5, runway_cy, mark_z)
        dash.setMaterial(marks, 1)
        x0 += dash_l + gap

    # Threshold bars at each end.
    for side in (-1.0, 1.0):
        tx = side * (_RUNWAY_LENGTH * 0.5 - 2.2)
        for i in range(6):
            bar = box_instance(root, 1.2, 0.55, 0.02)
            bar.setPos(tx, runway_cy - 2.2 + i * 0.9, mark_z)
            bar.setMaterial(marks, 1)

    # Taxiway from apron to runway.
    taxi = box_instance(root, 5.0, 4.5, _DECK)
    taxi.setPos(0.0, apron_cy + _APRON_Y * 0.5 + 2.0, z)
    taxi.setMaterial(asphalt, 1)

    ox, oy = x, y
    _build_terminal(root, 12.5, apron_cy - 1.0, surface_z, ox, oy, colliders)
    _build_hangar(root, -11.0, apron_cy + 2.0, surface_z, ox, oy, colliders)
    _build_control_tower(root, 16.5, apron_cy + 6.0, surface_z, ox, oy, colliders)

    # Lined up on the runway, nose east (+X). Built under root then lifted
    # out before flatten so it stays a movable Free Roam vehicle.
    plane = _build_plane(root, -14.0, runway_cy, surface_z)
    plane.setH(-90.0)
    plane.wrtReparentTo(parent)

    root.flattenStrong()
    return root, plane


def plane_near(plane: NodePath, x: float, y: float, *, reach: float = _PLANE_ENTER_REACH) -> bool:
    """True when ``(x, y)`` is close enough to board the plane."""
    return math.hypot(plane.getX() - x, plane.getY() - y) <= reach


def resolve_against_plane(
    x: float,
    y: float,
    radius: float,
    plane: NodePath | None,
    *,
    ignore: bool = False,
) -> tuple[float, float, bool]:
    """Push a circle out of the plane's AABB when it is parked / taxiing."""
    if plane is None or ignore or plane.isEmpty():
        return x, y, False
    # Approximate with a circle around the plane origin.
    pr = 0.5 * max(_PLANE_WIDTH, _PLANE_LENGTH) * 0.55
    dx = x - plane.getX()
    dy = y - plane.getY()
    dist = math.hypot(dx, dy)
    min_dist = radius + pr
    if dist >= min_dist or dist <= 1e-8:
        return x, y, False
    scale = min_dist / dist
    return plane.getX() + dx * scale, plane.getY() + dy * scale, True


def _build_terminal(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    world_x: float,
    world_y: float,
    colliders: CollisionWorld | None,
) -> None:
    body = box_instance(parent, 14.0, 5.5, 3.2)
    body.setPos(x, y, surface_z + 1.6)
    body.setMaterial(terminal_material(), 1)
    if colliders is not None:
        colliders.add_box(world_x + x, world_y + y, 14.0, 5.5, top=3.52)

    glass = box_instance(parent, 12.5, 0.25, 2.0)
    glass.setPos(x, y - 2.85, surface_z + 1.5)
    glass.setMaterial(terminal_glass_material(), 1)

    roof = box_instance(parent, 14.6, 6.0, 0.35)
    roof.setPos(x, y, surface_z + 3.35)
    roof.setMaterial(concrete_material(), 1)


def _build_hangar(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    world_x: float,
    world_y: float,
    colliders: CollisionWorld | None,
) -> None:
    hall = box_instance(parent, 10.0, 8.0, 3.6)
    hall.setPos(x, y, surface_z + 1.8)
    hall.setMaterial(concrete_material(), 1)
    if colliders is not None:
        colliders.add_box(world_x + x, world_y + y, 10.0, 8.0, top=3.6)

    door = box_instance(parent, 7.5, 0.2, 2.8)
    door.setPos(x, y + 4.05, surface_z + 1.4)
    door.setMaterial(highway_material(), 1)


def _build_control_tower(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    world_x: float,
    world_y: float,
    colliders: CollisionWorld | None,
) -> None:
    shaft = box_instance(parent, 2.2, 2.2, 6.0)
    shaft.setPos(x, y, surface_z + 3.0)
    shaft.setMaterial(concrete_material(), 1)
    if colliders is not None:
        colliders.add_box(world_x + x, world_y + y, 3.4, 3.4, top=7.62)

    cab = box_instance(parent, 3.4, 3.4, 1.4)
    cab.setPos(x, y, surface_z + 6.7)
    cab.setMaterial(terminal_glass_material(), 1)

    lid = box_instance(parent, 3.6, 3.6, 0.25)
    lid.setPos(x, y, surface_z + 7.5)
    lid.setMaterial(terminal_material(), 1)


def _build_plane(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
) -> NodePath:
    """Airliner silhouette; local +Y is forward (nose), wheels on Z=0."""
    plane = parent.attachNewNode("plane")
    plane.setPos(x, y, surface_z)
    paint = car_material((0.85, 0.88, 0.92))
    accent = car_material((0.15, 0.35, 0.65))

    # Mesh is authored along +X; rotate the visual so +Y is forward like cars.
    visual = plane.attachNewNode("plane-visual")
    visual.setH(90.0)

    fuselage = cylinder_instance(visual, 0.55, 7.5, segments=10)
    fuselage.setPos(0.0, 0.0, 0.7)
    fuselage.setMaterial(paint, 1)

    nose = box_instance(visual, 1.2, 0.7, 0.7)
    nose.setPos(4.2, 0.0, 0.7)
    nose.setMaterial(paint, 1)

    wing = box_instance(visual, 1.6, 9.0, 0.18)
    wing.setPos(0.3, 0.0, 0.65)
    wing.setMaterial(paint, 1)

    tail = box_instance(visual, 1.4, 0.18, 1.6)
    tail.setPos(-3.2, 0.0, 1.5)
    tail.setMaterial(accent, 1)

    stab = box_instance(visual, 0.7, 2.8, 0.14)
    stab.setPos(-3.3, 0.0, 0.9)
    stab.setMaterial(paint, 1)

    for side in (-1.0, 1.0):
        engine = cylinder_instance(visual, 0.28, 1.4, segments=8)
        engine.setPos(0.5, side * 2.4, 0.35)
        engine.setMaterial(accent, 1)

    return plane
