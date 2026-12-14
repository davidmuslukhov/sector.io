"""Central downtown highrise cluster on the middle city blocks."""

from __future__ import annotations

import random

from panda3d.core import NodePath

from city.collision import CollisionWorld
from city.materials import building_material
from city.mesh import box_instance, quantize, quantize_size

_DOWNTOWN_BLOCKS = 8
_FLOOR = 3.15
_WIN_H = 1.6
_LEDGE_H = 0.1
_PIER = 0.3

# Facade palette: stone, glass, warm concrete, cool grey.
_FACADES = (
    (0.55, 0.58, 0.62),
    (0.42, 0.52, 0.62),
    (0.62, 0.58, 0.52),
    (0.48, 0.48, 0.5),
    (0.35, 0.42, 0.5),
    (0.7, 0.68, 0.64),
    (0.3, 0.34, 0.38),
)
_PODIUM = (
    (0.58, 0.56, 0.52),
    (0.5, 0.48, 0.45),
    (0.42, 0.42, 0.44),
)
_GLASS = (0.18, 0.28, 0.38)
_GLASS_LIT = (0.35, 0.42, 0.5)
_CROWN = (0.22, 0.23, 0.25)
_METAL = (0.55, 0.56, 0.58)
_LEDGE = (0.4, 0.4, 0.42)


def build_downtown(
    parent: NodePath,
    road_centers: list[float],
    *,
    road_width: float,
    arterial_width: float,
    arterial_index: int,
    surface_z: float,
    blocks: int = _DOWNTOWN_BLOCKS,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> NodePath:
    """Fill the centred ``blocks``×``blocks`` lawn cells with highrises."""
    n_cells = len(road_centers) - 1
    if blocks > n_cells:
        raise ValueError("downtown larger than the street grid")
    start = (n_cells - blocks) // 2
    end = start + blocks
    core = (start + end - 1) * 0.5

    root = parent.attachNewNode("downtown")
    rng = random.Random(20260309)

    def half_w(road_i: int) -> float:
        return arterial_width * 0.5 if road_i == arterial_index else road_width * 0.5

    for bx in range(start, end):
        x0 = road_centers[bx] + half_w(bx)
        x1 = road_centers[bx + 1] - half_w(bx + 1)
        for by in range(start, end):
            y0 = road_centers[by] + half_w(by)
            y1 = road_centers[by + 1] - half_w(by + 1)
            dist = max(abs(bx - core), abs(by - core))
            block = root.attachNewNode(f"dt-{bx}-{by}")
            _fill_block(
                block,
                rng,
                x0,
                x1,
                y0,
                y1,
                surface_z,
                dist_from_core=dist,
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
    dist_from_core: float,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    inset = 0.55
    x0 += inset
    x1 -= inset
    y0 += inset
    y1 -= inset
    if x1 - x0 < 2.5 or y1 - y0 < 2.5:
        return

    core_boost = max(0.0, 3.5 - dist_from_core)
    tower_count = 2 if (x1 - x0) > 7.5 and (y1 - y0) > 7.5 and rng.random() < 0.7 else 1

    if tower_count == 1:
        footprints = [_pad_rect(x0, x1, y0, y1, rng, fill=0.72)]
    else:
        footprints = _split_block(x0, x1, y0, y1, rng)

    for fx0, fx1, fy0, fy1 in footprints:
        sx = quantize_size(fx1 - fx0)
        sy = quantize_size(fy1 - fy0)
        if sx < 2.0 or sy < 2.0:
            continue
        height = 10.0 + core_boost * 4.5 + rng.choice((0.0, 4.0, 8.0, 12.0, 14.0))
        if dist_from_core < 1.2 and rng.random() < 0.45:
            height += rng.choice((6.0, 10.0, 14.0))
        height = quantize_size(min(height, 42.0))
        _highrise(
            parent,
            quantize((fx0 + fx1) * 0.5),
            quantize((fy0 + fy1) * 0.5),
            sx,
            sy,
            height,
            surface_z,
            rng,
            colliders=colliders,
            loot_sites=loot_sites,
        )


def _pad_rect(
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    rng: random.Random,
    *,
    fill: float,
) -> tuple[float, float, float, float]:
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    sx = (x1 - x0) * fill * rng.choice((0.85, 0.9, 0.95, 1.0))
    sy = (y1 - y0) * fill * rng.choice((0.85, 0.9, 0.95, 1.0))
    jx = rng.choice((-0.3, -0.15, 0.0, 0.15, 0.3)) * max(0.0, x1 - x0 - sx)
    jy = rng.choice((-0.3, -0.15, 0.0, 0.15, 0.3)) * max(0.0, y1 - y0 - sy)
    return (
        cx - sx * 0.5 + jx,
        cx + sx * 0.5 + jx,
        cy - sy * 0.5 + jy,
        cy + sy * 0.5 + jy,
    )


def _split_block(
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    rng: random.Random,
) -> list[tuple[float, float, float, float]]:
    gap = 0.7
    if (x1 - x0) >= (y1 - y0):
        cut = x0 + (x1 - x0) * rng.choice((0.4, 0.5, 0.6))
        return [
            _pad_rect(x0, cut - gap * 0.5, y0, y1, rng, fill=0.9),
            _pad_rect(cut + gap * 0.5, x1, y0, y1, rng, fill=0.9),
        ]
    cut = y0 + (y1 - y0) * rng.choice((0.4, 0.5, 0.6))
    return [
        _pad_rect(x0, x1, y0, cut - gap * 0.5, rng, fill=0.9),
        _pad_rect(x0, x1, cut + gap * 0.5, y1, rng, fill=0.9),
    ]


def _highrise(
    parent: NodePath,
    x: float,
    y: float,
    sx: float,
    sy: float,
    height: float,
    surface_z: float,
    rng: random.Random,
    *,
    colliders: CollisionWorld | None = None,
    loot_sites: list[tuple[float, float, float, float]] | None = None,
) -> None:
    facade = building_material(rng.choice(_FACADES))
    podium_mat = building_material(rng.choice(_PODIUM))
    glass = building_material(_GLASS)
    glass_lit = building_material(_GLASS_LIT)
    crown_mat = building_material(_CROWN)
    metal = building_material(_METAL)
    ledge_mat = building_material(_LEDGE)

    podium_h = quantize_size(min(6.4, height * 0.22))
    shaft_top = quantize_size(height * rng.choice((0.84, 0.87, 0.9)))
    shaft_h = max(4.0, shaft_top - podium_h)
    crown_h = max(1.2, height - shaft_top)

    podium = box_instance(parent, sx + 0.35, sy + 0.35, podium_h, bottom=False)
    podium.setPos(x, y, surface_z + podium_h * 0.5)
    podium.setMaterial(podium_mat, 1)
    if colliders is not None:
        # Crown cap sits at ``height``; treat that as the walkable roof.
        colliders.add_box(x, y, sx + 0.35, sy + 0.35, top=height)
    if loot_sites is not None:
        loot_sites.append((x, y, sx + 0.35, sy + 0.35))

    lobby_h = min(2.6, podium_h - 0.6)
    if lobby_h > 1.2:
        for px, py, wx, wy in (
            (x, y - sy * 0.5 - 0.2, quantize_size(sx * 0.82), 0.1),
            (x, y + sy * 0.5 + 0.2, quantize_size(sx * 0.82), 0.1),
            (x - sx * 0.5 - 0.2, y, 0.1, quantize_size(sy * 0.82)),
            (x + sx * 0.5 + 0.2, y, 0.1, quantize_size(sy * 0.82)),
        ):
            lobby = box_instance(parent, wx, wy, lobby_h, bottom=False, top=False)
            lobby.setPos(px, py, surface_z + 0.35 + lobby_h * 0.5)
            lobby.setMaterial(glass_lit, 1)

    cornice = box_instance(parent, sx + 0.55, sy + 0.55, 0.3, bottom=False)
    cornice.setPos(x, y, surface_z + podium_h + 0.05)
    cornice.setMaterial(ledge_mat, 1)

    shaft = box_instance(parent, sx, sy, shaft_h, bottom=False)
    shaft.setPos(x, y, surface_z + podium_h + shaft_h * 0.5)
    shaft.setMaterial(facade, 1)

    for dx in (-1.0, 1.0):
        for dy in (-1.0, 1.0):
            col = box_instance(parent, _PIER, _PIER, shaft_h, bottom=False, top=False)
            col.setPos(
                x + dx * (sx * 0.5 - _PIER * 0.35),
                y + dy * (sy * 0.5 - _PIER * 0.35),
                surface_z + podium_h + shaft_h * 0.5,
            )
            col.setMaterial(metal, 1)

    floors = max(2, int(shaft_h / _FLOOR))
    ribbon_x = quantize_size(max(0.8, sx - 0.7))
    ribbon_y = quantize_size(max(0.8, sy - 0.7))
    for i in range(floors):
        z_floor = surface_z + podium_h + (i + 0.08) * (shaft_h / floors)
        ledge = box_instance(parent, sx + 0.2, sy + 0.2, _LEDGE_H, bottom=False, top=False)
        ledge.setPos(x, y, z_floor)
        ledge.setMaterial(ledge_mat, 1)

        win_mat = glass_lit if (i + int(x) + int(y)) % 5 == 0 else glass
        win_z = z_floor + 0.7
        for sign in (-1.0, 1.0):
            ribbon = box_instance(parent, ribbon_x, 0.1, _WIN_H, bottom=False, top=False)
            ribbon.setPos(x, y + sign * (sy * 0.5 + 0.05), win_z)
            ribbon.setMaterial(win_mat, 1)
            ribbon = box_instance(parent, 0.1, ribbon_y, _WIN_H, bottom=False, top=False)
            ribbon.setPos(x + sign * (sx * 0.5 + 0.05), y, win_z)
            ribbon.setMaterial(win_mat, 1)

    if height > 22.0:
        mid_z = surface_z + podium_h + shaft_h * 0.55
        band = box_instance(parent, sx + 0.4, sy + 0.4, 0.45, bottom=False)
        band.setPos(x, y, mid_z)
        band.setMaterial(metal, 1)

    cx = quantize_size(max(1.2, sx * rng.choice((0.62, 0.7, 0.78))))
    cy = quantize_size(max(1.2, sy * rng.choice((0.62, 0.7, 0.78))))
    crown = box_instance(parent, cx, cy, crown_h, bottom=False)
    crown.setPos(x, y, surface_z + shaft_top + crown_h * 0.5)
    crown.setMaterial(crown_mat, 1)

    cap = box_instance(parent, cx + 0.35, cy + 0.35, 0.2, bottom=False)
    cap.setPos(x, y, surface_z + shaft_top + crown_h + 0.05)
    cap.setMaterial(metal, 1)

    for ox, oy in rng.sample(
        ((-0.2, -0.15), (0.15, -0.2), (-0.15, 0.2), (0.2, 0.15), (0.0, 0.0)),
        k=rng.randint(1, 3),
    ):
        mh = rng.choice((0.6, 1.0, 1.4))
        mech = box_instance(parent, rng.choice((0.6, 1.0, 1.2)), rng.choice((0.6, 1.0, 1.2)), mh, bottom=False)
        mech.setPos(x + ox * cx, y + oy * cy, surface_z + shaft_top + crown_h + mh * 0.5)
        mech.setMaterial(metal, 1)

    if height > 26.0 and rng.random() < 0.65:
        spire_h = rng.choice((3.0, 4.5, 5.5))
        spire = box_instance(parent, 0.35, 0.35, spire_h, bottom=False)
        spire.setPos(x, y, surface_z + height + spire_h * 0.5)
        spire.setMaterial(metal, 1)
        tip = box_instance(parent, 0.15, 0.15, 1.2, bottom=False)
        tip.setPos(x, y, surface_z + height + spire_h + 0.5)
        tip.setMaterial(metal, 1)
