"""Townhouse rows on the non-downtown city grid blocks."""

from __future__ import annotations

import random

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import building_material
from city.mesh import box_instance, quantize, quantize_size

# Brick, clapboard, stucco, painted residential tones.
_FACADES = (
    (0.62, 0.38, 0.32),
    (0.55, 0.42, 0.34),
    (0.72, 0.68, 0.58),
    (0.48, 0.52, 0.48),
    (0.58, 0.5, 0.42),
    (0.4, 0.45, 0.5),
    (0.68, 0.55, 0.45),
    (0.5, 0.36, 0.3),
    (0.66, 0.6, 0.52),
)
_ROOF = (0.28, 0.26, 0.25)
_TRIM = (0.88, 0.85, 0.78)
_DOOR_ACCENT = (
    (0.35, 0.18, 0.14),
    (0.15, 0.28, 0.22),
    (0.2, 0.22, 0.35),
)
_STOOP = (0.55, 0.54, 0.5)
_WINDOW = (0.2, 0.3, 0.38)
_BASEMENT = (0.4, 0.38, 0.36)

# Fixed part sizes → heavy box-template reuse after quantization.
_UNIT_WS = (2.3, 2.5, 2.7, 2.9, 3.1)
_STORY_H = 2.2
_BASEMENT_H = 0.45
_DOOR_W = 0.6
_DOOR_H = 1.25
_WIN_W = 0.7
_WIN_W_WIDE = 0.85
_WIN_H = 0.65
_WIN_H_WIDE = 0.7


def build_townhouses(
    parent: NodePath,
    road_centers: list[float],
    *,
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    surface_z: float,
    downtown_blocks: int = 8,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> NodePath:
    """Fill every lawn cell outside the centred downtown square with townhouses."""
    n_cells = len(road_centers) - 1
    dt_start = (n_cells - downtown_blocks) // 2
    dt_end = dt_start + downtown_blocks

    root = parent.attachNewNode("townhouses")
    rng = random.Random(20260310)

    def half_w(road_i: int) -> float:
        return arterial_width * 0.5 if road_i == arterial_index else road_width * 0.5

    for bx in range(n_cells):
        x0 = road_centers[bx] + half_w(bx)
        x1 = road_centers[bx + 1] - half_w(bx + 1)
        for by in range(n_cells):
            if dt_start <= bx < dt_end and dt_start <= by < dt_end:
                continue
            y0 = road_centers[by] + half_w(by)
            y1 = road_centers[by + 1] - half_w(by + 1)
            block = root.attachNewNode(f"th-{bx}-{by}")
            _fill_block(
                block,
                rng,
                x0,
                x1,
                y0,
                y1,
                surface_z,
                colliders=colliders,
                loot_sites=loot_sites,
            )
            block.flattenStrong()
    return root


def _fill_block(
    parent: NodePath,
    rng: random.Random,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    *,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    inset = 0.7
    x0 += inset
    x1 -= inset
    y0 += inset
    y1 -= inset
    width = x1 - x0
    depth = y1 - y0
    if width < 3.0 or depth < 3.0:
        return

    if width >= depth:
        _row_along_x(
            parent,
            rng,
            x0,
            x1,
            y0,
            y1,
            surface_z,
            colliders=colliders,
            loot_sites=loot_sites,
        )
    else:
        _row_along_y(
            parent,
            rng,
            x0,
            x1,
            y0,
            y1,
            surface_z,
            colliders=colliders,
            loot_sites=loot_sites,
        )


def _row_along_x(
    parent: NodePath,
    rng: random.Random,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    *,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    depth = y1 - y0
    house_d = quantize_size(min(depth * rng.choice((0.55, 0.62, 0.7)), 5.8))
    if rng.random() < 0.5:
        hy0 = y0 + depth * 0.08
        hy1 = hy0 + house_d
        front_sign = -1.0
    else:
        hy1 = y1 - depth * 0.08
        hy0 = hy1 - house_d
        front_sign = 1.0

    unit_w = rng.choice(_UNIT_WS)
    gap = 0.1
    x = x0
    while x + unit_w <= x1 + 0.05:
        w = min(unit_w, quantize_size(x1 - x))
        if w < 1.8:
            break
        _townhouse(
            parent,
            x,
            x + w,
            hy0,
            hy1,
            surface_z,
            rng,
            face_y=True,
            front_sign=front_sign,
            colliders=colliders,
            loot_sites=loot_sites,
        )
        x += w + gap
        if rng.random() < 0.1:
            x += rng.choice((0.4, 0.6, 0.8))


def _row_along_y(
    parent: NodePath,
    rng: random.Random,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    *,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    width = x1 - x0
    house_d = quantize_size(min(width * rng.choice((0.55, 0.62, 0.7)), 5.8))
    if rng.random() < 0.5:
        hx0 = x0 + width * 0.08
        hx1 = hx0 + house_d
        front_sign = -1.0
    else:
        hx1 = x1 - width * 0.08
        hx0 = hx1 - house_d
        front_sign = 1.0

    unit_w = rng.choice(_UNIT_WS)
    gap = 0.1
    y = y0
    while y + unit_w <= y1 + 0.05:
        w = min(unit_w, quantize_size(y1 - y))
        if w < 1.8:
            break
        _townhouse(
            parent,
            hx0,
            hx1,
            y,
            y + w,
            surface_z,
            rng,
            face_y=False,
            front_sign=front_sign,
            colliders=colliders,
            loot_sites=loot_sites,
        )
        y += w + gap
        if rng.random() < 0.1:
            y += rng.choice((0.4, 0.6, 0.8))


def _townhouse(
    parent: NodePath,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    surface_z: float,
    rng: random.Random,
    *,
    face_y: bool,
    front_sign: float,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    sx = quantize_size(x1 - x0)
    sy = quantize_size(y1 - y0)
    cx = quantize((x0 + x1) * 0.5)
    cy = quantize((y0 + y1) * 0.5)
    stories = 2 if rng.random() < 0.62 else 3
    body_h = quantize_size(_BASEMENT_H + _STORY_H * stories)

    facade = building_material(rng.choice(_FACADES))
    roof_mat = building_material(_ROOF)
    trim = building_material(_TRIM)
    door_mat = building_material(rng.choice(_DOOR_ACCENT))
    stoop_mat = building_material(_STOOP)
    glass = building_material(_WINDOW)
    basement_mat = building_material(_BASEMENT)

    base = box_instance(parent, sx + 0.1, sy + 0.1, _BASEMENT_H, bottom=False)
    base.setPos(cx, cy, surface_z + _BASEMENT_H * 0.5)
    base.setMaterial(basement_mat, 1)
    # Roof slab top is the walkable surface for parachute landings.
    roof_top = body_h + 0.6
    if colliders is not None:
        colliders.add_box(cx, cy, sx + 0.1, sy + 0.1, top=roof_top)
    if loot_sites is not None:
        loot_sites.append((cx, cy, sx + 0.1, sy + 0.1))

    main_h = quantize_size(body_h - _BASEMENT_H)
    body = box_instance(parent, sx, sy, main_h, bottom=False)
    body.setPos(cx, cy, surface_z + _BASEMENT_H + main_h * 0.5)
    body.setMaterial(facade, 1)

    if face_y:
        for sign in (-1.0, 1.0):
            strip = box_instance(parent, 0.1, sy, main_h, bottom=False, top=False)
            strip.setPos(cx + sign * (sx * 0.5), cy, surface_z + _BASEMENT_H + main_h * 0.5)
            strip.setMaterial(trim, 1)
    else:
        for sign in (-1.0, 1.0):
            strip = box_instance(parent, sx, 0.1, main_h, bottom=False, top=False)
            strip.setPos(cx, cy + sign * (sy * 0.5), surface_z + _BASEMENT_H + main_h * 0.5)
            strip.setMaterial(trim, 1)

    cornice = box_instance(parent, sx + 0.3, sy + 0.3, 0.2, bottom=False)
    cornice.setPos(cx, cy, surface_z + body_h + 0.05)
    cornice.setMaterial(trim, 1)

    roof = box_instance(parent, sx + 0.45, sy + 0.45, 0.4, bottom=False)
    roof.setPos(cx, cy, surface_z + body_h + 0.4)
    roof.setMaterial(roof_mat, 1)
    if face_y:
        ridge = box_instance(parent, quantize_size(sx * 0.35), sy + 0.2, 0.3, bottom=False)
    else:
        ridge = box_instance(parent, sx + 0.2, quantize_size(sy * 0.35), 0.3, bottom=False)
    ridge.setPos(cx, cy, surface_z + body_h + 0.55)
    ridge.setMaterial(roof_mat, 1)

    chim_h = rng.choice((1.2, 1.5, 1.8))
    if face_y:
        chim_x = cx + sx * 0.28
        chim_y = cy - front_sign * sy * 0.22
        chim = box_instance(parent, 0.4, 0.55, chim_h, bottom=False)
    else:
        chim_x = cx - front_sign * sx * 0.22
        chim_y = cy + sy * 0.28
        chim = box_instance(parent, 0.55, 0.4, chim_h, bottom=False)
    chim.setPos(chim_x, chim_y, surface_z + body_h + chim_h * 0.5)
    chim.setMaterial(facade, 1)
    cap = box_instance(parent, 0.5, 0.5, 0.1, bottom=False)
    cap.setPos(chim_x, chim_y, surface_z + body_h + chim_h + 0.05)
    cap.setMaterial(trim, 1)

    _front_details(
        parent,
        cx,
        cy,
        sx,
        sy,
        surface_z,
        stories,
        face_y,
        front_sign,
        stoop_mat,
        door_mat,
        trim,
        glass,
    )
    _side_windows(parent, cx, cy, sx, sy, surface_z, stories, face_y, glass, rng)


def _front_details(
    parent: NodePath,
    cx: float,
    cy: float,
    sx: float,
    sy: float,
    surface_z: float,
    stories: int,
    face_y: bool,
    front_sign: float,
    stoop_mat,
    door_mat,
    trim,
    glass,
) -> None:
    stoop_d = 0.85
    stoop_h = _BASEMENT_H

    if face_y:
        front_y = cy + front_sign * (sy * 0.5)
        stoop = box_instance(parent, quantize_size(sx * 0.7), stoop_d, stoop_h, bottom=False)
        stoop.setPos(cx, front_y + front_sign * stoop_d * 0.45, surface_z + stoop_h * 0.5)
        stoop.setMaterial(stoop_mat, 1)
        step = box_instance(parent, quantize_size(sx * 0.55), 0.35, 0.25, bottom=False)
        step.setPos(cx, front_y + front_sign * (stoop_d + 0.1), surface_z + 0.12)
        step.setMaterial(stoop_mat, 1)

        door_x = cx - sx * 0.22
        frame = box_instance(parent, _DOOR_W + 0.2, 0.1, _DOOR_H + 0.35, bottom=False)
        frame.setPos(door_x, front_y + front_sign * 0.05, surface_z + _BASEMENT_H + (_DOOR_H + 0.2) * 0.5)
        frame.setMaterial(trim, 1)
        door = box_instance(parent, _DOOR_W, 0.1, _DOOR_H, bottom=False)
        door.setPos(door_x, front_y + front_sign * 0.1, surface_z + _BASEMENT_H + _DOOR_H * 0.5)
        door.setMaterial(door_mat, 1)
        transom = box_instance(parent, _DOOR_W, 0.1, 0.3, bottom=False)
        transom.setPos(door_x, front_y + front_sign * 0.1, surface_z + _BASEMENT_H + _DOOR_H + 0.2)
        transom.setMaterial(glass, 1)

        for story in range(stories):
            z = surface_z + _BASEMENT_H + story * _STORY_H + 1.05
            cols = (0.2,) if story == 0 else (-0.22, 0.22)
            for t in cols:
                _window_y(parent, cx + sx * t, front_y, front_sign, z, glass, trim, wide=story > 0)
    else:
        front_x = cx + front_sign * (sx * 0.5)
        stoop = box_instance(parent, stoop_d, quantize_size(sy * 0.7), stoop_h, bottom=False)
        stoop.setPos(front_x + front_sign * stoop_d * 0.45, cy, surface_z + stoop_h * 0.5)
        stoop.setMaterial(stoop_mat, 1)
        step = box_instance(parent, 0.35, quantize_size(sy * 0.55), 0.25, bottom=False)
        step.setPos(front_x + front_sign * (stoop_d + 0.1), cy, surface_z + 0.12)
        step.setMaterial(stoop_mat, 1)

        door_y = cy - sy * 0.22
        frame = box_instance(parent, 0.1, _DOOR_W + 0.2, _DOOR_H + 0.35, bottom=False)
        frame.setPos(front_x + front_sign * 0.05, door_y, surface_z + _BASEMENT_H + (_DOOR_H + 0.2) * 0.5)
        frame.setMaterial(trim, 1)
        door = box_instance(parent, 0.1, _DOOR_W, _DOOR_H, bottom=False)
        door.setPos(front_x + front_sign * 0.1, door_y, surface_z + _BASEMENT_H + _DOOR_H * 0.5)
        door.setMaterial(door_mat, 1)
        transom = box_instance(parent, 0.1, _DOOR_W, 0.3, bottom=False)
        transom.setPos(front_x + front_sign * 0.1, door_y, surface_z + _BASEMENT_H + _DOOR_H + 0.2)
        transom.setMaterial(glass, 1)

        for story in range(stories):
            z = surface_z + _BASEMENT_H + story * _STORY_H + 1.05
            cols = (0.2,) if story == 0 else (-0.22, 0.22)
            for t in cols:
                _window_x(parent, front_x, cy + sy * t, front_sign, z, glass, trim, wide=story > 0)


def _window_y(
    parent: NodePath,
    x: float,
    front_y: float,
    front_sign: float,
    z: float,
    glass,
    trim,
    *,
    wide: bool,
) -> None:
    ww = _WIN_W_WIDE if wide else _WIN_W
    wh = _WIN_H_WIDE if wide else _WIN_H
    sill = box_instance(parent, ww + 0.15, 0.15, 0.1, bottom=False)
    sill.setPos(x, front_y + front_sign * 0.05, z - wh * 0.5 - 0.05)
    sill.setMaterial(trim, 1)
    lintel = box_instance(parent, ww + 0.2, 0.1, 0.1, bottom=False)
    lintel.setPos(x, front_y + front_sign * 0.05, z + wh * 0.5 + 0.1)
    lintel.setMaterial(trim, 1)
    pane = box_instance(parent, ww, 0.1, wh, bottom=False)
    pane.setPos(x, front_y + front_sign * 0.1, z)
    pane.setMaterial(glass, 1)
    mull = box_instance(parent, 0.05, 0.1, quantize_size(wh * 0.9), bottom=False, top=False)
    mull.setPos(x, front_y + front_sign * 0.1, z)
    mull.setMaterial(trim, 1)


def _window_x(
    parent: NodePath,
    front_x: float,
    y: float,
    front_sign: float,
    z: float,
    glass,
    trim,
    *,
    wide: bool,
) -> None:
    ww = _WIN_W_WIDE if wide else _WIN_W
    wh = _WIN_H_WIDE if wide else _WIN_H
    sill = box_instance(parent, 0.15, ww + 0.15, 0.1, bottom=False)
    sill.setPos(front_x + front_sign * 0.05, y, z - wh * 0.5 - 0.05)
    sill.setMaterial(trim, 1)
    lintel = box_instance(parent, 0.1, ww + 0.2, 0.1, bottom=False)
    lintel.setPos(front_x + front_sign * 0.05, y, z + wh * 0.5 + 0.1)
    lintel.setMaterial(trim, 1)
    pane = box_instance(parent, 0.1, ww, wh, bottom=False)
    pane.setPos(front_x + front_sign * 0.1, y, z)
    pane.setMaterial(glass, 1)
    mull = box_instance(parent, 0.1, 0.05, quantize_size(wh * 0.9), bottom=False, top=False)
    mull.setPos(front_x + front_sign * 0.1, y, z)
    mull.setMaterial(trim, 1)


def _side_windows(
    parent: NodePath,
    cx: float,
    cy: float,
    sx: float,
    sy: float,
    surface_z: float,
    stories: int,
    face_y: bool,
    glass,
    rng: random.Random,
) -> None:
    for story in range(1, stories):
        z = surface_z + _BASEMENT_H + story * _STORY_H + 1.0
        if face_y:
            for sign in (-1.0, 1.0):
                if rng.random() < 0.35:
                    continue
                pane = box_instance(parent, 0.1, 0.55, 0.55, bottom=False)
                pane.setPos(
                    cx + sign * (sx * 0.5 + 0.05),
                    cy + sy * rng.choice((-0.15, 0.0, 0.15)),
                    z,
                )
                pane.setMaterial(glass, 1)
        else:
            for sign in (-1.0, 1.0):
                if rng.random() < 0.35:
                    continue
                pane = box_instance(parent, 0.55, 0.1, 0.55, bottom=False)
                pane.setPos(
                    cx + sx * rng.choice((-0.15, 0.0, 0.15)),
                    cy + sign * (sy * 0.5 + 0.05),
                    z,
                )
                pane.setMaterial(glass, 1)
