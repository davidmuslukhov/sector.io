"""Detached houses in the east/west arterial spur neighborhoods."""

from __future__ import annotations

import random

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import building_material, lawn_material
from city.mesh import box_instance, quantize, quantize_size
from city.trees import place_tree

_FACADES = (
    (0.72, 0.7, 0.64),
    (0.62, 0.55, 0.48),
    (0.58, 0.62, 0.58),
    (0.7, 0.58, 0.5),
    (0.5, 0.55, 0.6),
    (0.66, 0.48, 0.42),
    (0.78, 0.74, 0.68),
)
_ROOF = (0.3, 0.28, 0.26)
_TRIM = (0.9, 0.88, 0.82)
_DOOR = (0.28, 0.22, 0.18)
_GARAGE = (0.45, 0.45, 0.46)
_WINDOW = (0.22, 0.32, 0.4)
_DRIVE = (0.35, 0.35, 0.36)
_OUTER_LOT_DEPTH = 11.0  # housing beyond the collector roads


def build_spur_housing(
    parent: NodePath,
    *,
    arterial_y: float,
    arterial_half_w: float,
    road_width: float,
    highway_half: float,
    highway_width: float,
    highway_gap: float,
    collector_offset: float,
    cross_spacing: float,
    east_extend: float,
    west_extend: float,
    surface_z: float,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> NodePath:
    """Fill parcels along the spur grid: inside and outside the collectors."""
    root = parent.attachNewNode("spur-housing")
    rng = random.Random(20260311)
    hwy_outer = highway_half + highway_width * 0.5
    half_road = road_width * 0.5

    for sign, extend in ((1.0, east_extend), (-1.0, west_extend)):
        tip = highway_half + extend
        start = hwy_outer + highway_gap
        if tip - start < cross_spacing:
            continue

        # Cross-street centerlines along the spur (same layout as the roads),
        # including the single tip vertical.
        crosses: list[float] = []
        offset = start + cross_spacing * 0.5
        while offset < tip - cross_spacing:
            crosses.append(offset)
            offset += cross_spacing
        crosses.append(tip)

        # Parcel x-edges: highway gap end, each cross, tip cap.
        x_edges = [start] + crosses
        for i in range(len(x_edges) - 1):
            inner = x_edges[i]
            outer = x_edges[i + 1]
            # Inset from cross-street asphalt.
            if i == 0:
                x0 = inner + 0.4
            else:
                x0 = inner + half_road + 0.55
            x1 = outer - half_road - 0.55
            if x1 - x0 < 4.5:
                continue

            wx0 = sign * x0 if sign > 0 else sign * x1
            wx1 = sign * x1 if sign > 0 else sign * x0

            for y_sign in (1.0, -1.0):
                # Inner band: between arterial curb and collector curb.
                y_art = arterial_y + y_sign * arterial_half_w
                y_col_in = arterial_y + y_sign * (collector_offset - half_road)
                if y_sign > 0:
                    inner_y0, inner_y1 = y_art + 0.5, y_col_in - 0.5
                else:
                    inner_y0, inner_y1 = y_col_in + 0.5, y_art - 0.5
                if inner_y1 - inner_y0 >= 5.0:
                    block = root.attachNewNode(f"sub-in-{int(sign)}-{i}-{int(y_sign)}")
                    _fill_parcel(
                        block,
                        rng,
                        wx0,
                        wx1,
                        inner_y0,
                        inner_y1,
                        surface_z,
                        face_north=(y_sign < 0),  # face the arterial
                        colliders=colliders,
                        loot_sites=loot_sites,
                    )
                    block.flattenStrong()

                # Outer band: beyond the collector, facing back toward it.
                y_col_out = arterial_y + y_sign * (collector_offset + half_road)
                if y_sign > 0:
                    outer_y0 = y_col_out + 0.5
                    outer_y1 = outer_y0 + _OUTER_LOT_DEPTH
                    face_north = False
                else:
                    outer_y1 = y_col_out - 0.5
                    outer_y0 = outer_y1 - _OUTER_LOT_DEPTH
                    face_north = True
                block = root.attachNewNode(f"sub-out-{int(sign)}-{i}-{int(y_sign)}")
                _fill_parcel(
                    block,
                    rng,
                    wx0,
                    wx1,
                    outer_y0,
                    outer_y1,
                    surface_z,
                    face_north=face_north,
                    colliders=colliders,
                    loot_sites=loot_sites,
                )
                block.flattenStrong()

    return root


def _fill_parcel(
    parent: NodePath,
    rng: random.Random,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    *,
    face_north: bool,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    # Normalize so x0 < x1, y0 < y1.
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0

    width = x1 - x0
    depth = y1 - y0
    # One house for typical lots; two if the parcel is wide.
    lots = 2 if width >= 11.0 else 1
    lot_w = width / lots
    for i in range(lots):
        lx0 = x0 + i * lot_w + 0.45
        lx1 = x0 + (i + 1) * lot_w - 0.45
        if lx1 - lx0 < 3.8:
            continue
        _detached_house(
            parent,
            rng,
            lx0,
            lx1,
            y0 + 0.35,
            y1 - 0.35,
            surface_z,
            face_north=face_north,
            colliders=colliders,
            loot_sites=loot_sites,
        )


def _detached_house(
    parent: NodePath,
    rng: random.Random,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    *,
    face_north: bool,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    lot_w = x1 - x0
    lot_d = y1 - y0
    cx = quantize((x0 + x1) * 0.5)
    cy = quantize((y0 + y1) * 0.5)

    # House footprint: leave side yards and a front setback toward the arterial.
    house_w = quantize_size(min(lot_w * rng.choice((0.55, 0.6, 0.65)), 5.8))
    house_d = quantize_size(min(lot_d * rng.choice((0.42, 0.48, 0.52)), 5.2))
    # Shift house toward the back (collector) so front yard faces arterial.
    if face_north:
        # Arterial is north of this south-side parcel → face +Y.
        hy1 = y1 - lot_d * 0.12
        hy0 = hy1 - house_d
        front_y = hy1
        front_sign = 1.0
    else:
        hy0 = y0 + lot_d * 0.12
        hy1 = hy0 + house_d
        front_y = hy0
        front_sign = -1.0

    # Nudge house off-centre for a driveway / garage on one side.
    garage_left = rng.random() < 0.5
    side_gap = max(0.0, lot_w - house_w - 2.6)
    if garage_left:
        hx0 = x0 + 0.35 + side_gap * rng.choice((0.0, 0.15))
        hx1 = hx0 + house_w
    else:
        hx1 = x1 - 0.35 - side_gap * rng.choice((0.0, 0.15))
        hx0 = hx1 - house_w
    hcx = quantize((hx0 + hx1) * 0.5)
    hcy = quantize((hy0 + hy1) * 0.5)

    facade = building_material(rng.choice(_FACADES))
    roof = building_material(_ROOF)
    trim = building_material(_TRIM)
    door = building_material(_DOOR)
    glass = building_material(_WINDOW)
    garage_mat = building_material(_GARAGE)
    drive_mat = building_material(_DRIVE)

    stories = 1 if rng.random() < 0.35 else 2
    body_h = quantize_size(2.4 * stories + 0.3)

    # Soft lawn patch under the lot (reads as a yard).
    yard = box_instance(
        parent,
        quantize_size(lot_w * 0.95),
        quantize_size(lot_d * 0.95),
        0.04,
        bottom=False,
    )
    yard.setPos(cx, cy, surface_z + 0.015)
    yard.setMaterial(lawn_material(), 1)

    body = box_instance(parent, house_w, house_d, body_h, bottom=False)
    body.setPos(hcx, hcy, surface_z + body_h * 0.5)
    body.setMaterial(facade, 1)
    # Simple gable roof slab + ridge.
    roof_h = 0.45
    if colliders is not None:
        colliders.add_box(hcx, hcy, house_w, house_d, top=body_h + roof_h)
    if loot_sites is not None:
        loot_sites.append((hcx, hcy, house_w, house_d))

    roof_slab = box_instance(
        parent, house_w + 0.35, house_d + 0.35, roof_h, bottom=False
    )
    roof_slab.setPos(hcx, hcy, surface_z + body_h + roof_h * 0.5)
    roof_slab.setMaterial(roof, 1)
    ridge = box_instance(parent, house_w * 0.4, house_d + 0.2, 0.35, bottom=False)
    ridge.setPos(hcx, hcy, surface_z + body_h + 0.55)
    ridge.setMaterial(roof, 1)

    # Front door + windows facing the arterial.
    door_w, door_h = 0.55, 1.15
    door_x = hcx + house_w * rng.choice((-0.18, 0.18))
    frame = box_instance(parent, door_w + 0.15, 0.1, door_h + 0.25, bottom=False)
    frame.setPos(door_x, front_y + front_sign * 0.04, surface_z + (door_h + 0.15) * 0.5)
    frame.setMaterial(trim, 1)
    door_np = box_instance(parent, door_w, 0.08, door_h, bottom=False)
    door_np.setPos(door_x, front_y + front_sign * 0.08, surface_z + door_h * 0.5)
    door_np.setMaterial(door, 1)

    for story in range(stories):
        z = surface_z + 1.15 + story * 2.35
        for t in (-0.28, 0.28):
            if abs(hcx + house_w * t - door_x) < 0.9 and story == 0:
                continue
            _window(parent, hcx + house_w * t, front_y, front_sign, z, glass, trim)

    # Side windows.
    for story in range(stories):
        z = surface_z + 1.15 + story * 2.35
        for side in (-1.0, 1.0):
            if rng.random() < 0.25:
                continue
            pane = box_instance(parent, 0.1, 0.55, 0.55, bottom=False)
            pane.setPos(hcx + side * (house_w * 0.5 + 0.04), hcy, z)
            pane.setMaterial(glass, 1)

    # Detached garage toward the side yard, with a short driveway to the arterial.
    garage_w, garage_d, garage_h = 2.6, 3.0, 2.2
    if garage_left:
        gx = hx0 - 0.35 - garage_w * 0.5
        if gx - garage_w * 0.5 < x0 + 0.2:
            gx = x0 + 0.2 + garage_w * 0.5
    else:
        gx = hx1 + 0.35 + garage_w * 0.5
        if gx + garage_w * 0.5 > x1 - 0.2:
            gx = x1 - 0.2 - garage_w * 0.5
    if face_north:
        gy = hy0 + garage_d * 0.45
    else:
        gy = hy1 - garage_d * 0.45

    garage = box_instance(parent, garage_w, garage_d, garage_h, bottom=False)
    garage.setPos(gx, gy, surface_z + garage_h * 0.5)
    garage.setMaterial(garage_mat, 1)
    if colliders is not None:
        colliders.add_box(gx, gy, garage_w, garage_d, top=garage_h + 0.25)
    g_roof = box_instance(parent, garage_w + 0.2, garage_d + 0.2, 0.3, bottom=False)
    g_roof.setPos(gx, gy, surface_z + garage_h + 0.1)
    g_roof.setMaterial(roof, 1)
    # Garage door facing the arterial.
    gdoor = box_instance(parent, garage_w * 0.75, 0.1, 1.6, bottom=False)
    gdoor.setPos(gx, gy + front_sign * (garage_d * 0.5 + 0.04), surface_z + 0.9)
    gdoor.setMaterial(trim, 1)

    # Driveway from arterial curb into the garage apron.
    if face_north:
        drive_y0 = gy + garage_d * 0.35
        drive_y1 = y1
    else:
        drive_y0 = y0
        drive_y1 = gy - garage_d * 0.35
    drive_d = abs(drive_y1 - drive_y0)
    if drive_d > 1.0:
        drive = box_instance(parent, 2.0, quantize_size(drive_d), 0.05, bottom=False)
        drive.setPos(gx, (drive_y0 + drive_y1) * 0.5, surface_z + 0.02)
        drive.setMaterial(drive_mat, 1)

    # Chimney.
    if rng.random() < 0.7:
        chim_h = rng.choice((1.2, 1.5))
        chim = box_instance(parent, 0.4, 0.5, chim_h, bottom=False)
        chim.setPos(
            hcx + house_w * 0.3,
            hcy - front_sign * house_d * 0.2,
            surface_z + body_h + chim_h * 0.5,
        )
        chim.setMaterial(facade, 1)

    # Front-yard tree for ambiance (keep clear of driveway side).
    if rng.random() < 0.7:
        tree_x = hcx - house_w * (0.35 if garage_left else -0.35)
        if face_north:
            tree_y = (front_y + y1) * 0.5
        else:
            tree_y = (y0 + front_y) * 0.5
        place_tree(
            parent, tree_x, tree_y, surface_z, rng, scale=0.85, colliders=colliders
        )


def _window(
    parent: NodePath,
    x: float,
    front_y: float,
    front_sign: float,
    z: float,
    glass,
    trim,
) -> None:
    ww, wh = 0.75, 0.7
    sill = box_instance(parent, ww + 0.15, 0.12, 0.08, bottom=False)
    sill.setPos(x, front_y + front_sign * 0.04, z - wh * 0.5 - 0.05)
    sill.setMaterial(trim, 1)
    pane = box_instance(parent, ww, 0.08, wh, bottom=False)
    pane.setPos(x, front_y + front_sign * 0.06, z)
    pane.setMaterial(glass, 1)
