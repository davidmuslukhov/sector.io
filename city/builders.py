"""Scene builders: lots, roads, signals, houses, lights."""

from __future__ import annotations

import math
from collections.abc import Sequence

from panda3d.core import (
    AmbientLight,
    AntialiasAttrib,
    DirectionalLight,
    Fog,
    Material,
    NodePath,
    loadPrcFileData,
)

from city.materials import (
    BLOCK_SHADES,
    block_material,
    car_material,
    centerline_material,
    curb_material,
    lawn_material,
    mark_material,
    plinth_material,
    road_material,
    roof_material,
    sidewalk_material,
    signal_lens_material,
    signal_material,
    stack_material,
)
from city.mesh import (
    _point_in_gaps,
    arterial_crossing_gaps,
    box_instance,
    car_template,
    chamfer_box_instance,
    contact_shadow_instance,
    factory_template,
    house_template,
    make_annulus_sector,
    make_pyramid,
    make_stripes_batch,
    sky_horizon_fog_color,
    streetlight_template,
    tree_template,
    tri_prism_instance,
    tri_pyramid_instance,
    z_cylinder_instance,
)
from city.plan import CityPlan


# Lighting + fog horizon palettes for ``SceneBuilders._add_lights``.
_LIGHT_PRESETS: dict[str, dict] = {
    "day": {
        "ambient": (0.34, 0.37, 0.42),
        "sun": (1.15, 1.05, 0.9),
        "sun_hpr": (38.0, -48.0, 0.0),
        "fill": (0.18, 0.22, 0.3),
        "fill_hpr": (220.0, -25.0, 0.0),
        "horizon_cool": (0.62, 0.72, 0.86),
        "horizon_warm": (0.92, 0.82, 0.68),
        "glow_strength": 0.18,
    },
    "golden_hour": {
        "ambient": (0.28, 0.26, 0.32),
        "sun": (1.3, 0.86, 0.56),
        "sun_hpr": (38.0, -16.0, 0.0),
        "fill": (0.16, 0.24, 0.44),
        "fill_hpr": (218.0, -28.0, 0.0),
        "horizon_cool": (0.45, 0.40, 0.52),
        "horizon_warm": (1.0, 0.48, 0.22),
        "glow_strength": 0.35,
    },
    "dusk": {
        "ambient": (0.14, 0.16, 0.24),
        "sun": (0.65, 0.42, 0.38),
        "sun_hpr": (38.0, -8.0, 0.0),
        "fill": (0.12, 0.18, 0.36),
        "fill_hpr": (218.0, -35.0, 0.0),
        "horizon_cool": (0.38, 0.28, 0.42),
        "horizon_warm": (1.0, 0.40, 0.18),
        "glow_strength": 0.28,
    },
}


def configure_render_quality(base, *, bloom: bool = False):
    """MSAA + antialias, optionally bloom for emissive lamps / windows.

    Call once before ``ShowBase`` so the PRC multisample flags take effect::

        from city.builders import configure_render_quality
        configure_render_quality(None)  # PRC only — see below

    Or after constructing the app (AA / bloom always apply; MSAA needs the
    PRC lines to have run first)::

        filters = configure_render_quality(base, bloom=True)

    When ``base`` is ``None``, only the framebuffer PRC is applied and the
    function returns ``None``.
    """
    loadPrcFileData("", "framebuffer-multisample 1\nmultisamples 4")
    if base is None:
        return None

    base.render.setAntialias(AntialiasAttrib.MAuto)
    if not bloom:
        return None

    from direct.filter.CommonFilters import CommonFilters

    filters = CommonFilters(base.win, base.cam)
    filters.setBloom(
        blend=(0.2, 0.2, 0.2, 0.0),
        mintrigger=0.78,
        maxtrigger=1.0,
        desat=0.2,
        intensity=0.8,
        size="medium",
    )
    return filters


def _spatial_hash(x: float, y: float, seed: int = 0) -> int:
    """Deterministic 32-bit mix of quantized world coordinates."""
    ix = int(round(x * 10.0))
    iy = int(round(y * 10.0))
    h = seed & 0xFFFFFFFF
    for value in (ix, iy):
        h = (h + value * 374761393) & 0xFFFFFFFF
        h = (h ^ (h >> 13)) & 0xFFFFFFFF
        h = (h * 1274126177) & 0xFFFFFFFF
        h = (h ^ (h >> 16)) & 0xFFFFFFFF
    return int(h)


class SceneBuilders:
    """Mesh placement helpers bound to a city NodePath and layout plan."""

    def __init__(self, city: NodePath, plan: CityPlan, render: NodePath) -> None:
        self.city = city
        self.plan = plan
        self.render = render

    def _add_city_block(
        self,
        west_face: float,
        block_size: tuple[float, float, float],
        floors: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...], tuple[int, ...]],
        *,
        y_offset: float = 0.0,
        eastern_road: bool,
        southern_road: bool,
        factory: bool = True,
    ) -> None:
        """One ring of towers with a road along each outer face.

        ``west_face`` is the western face of the western towers. ``y_offset``
        shifts the whole ring north. A road that faces another block is left
        out, along with its corner squares, so the rings share one road.
        All-empty floors still draw a 2x5-sized road loop (29 by 11); with
        ``factory`` True they also get a dark-brown factory from the shared
        flattened template, nine units tall.
        """
        south_floors, west_floors, east_floors, north_floors = floors
        empty = not (south_floors or west_floors or east_floors or north_floors)
        tower_gap = self.plan.tower_gap
        # Empty rings keep the same footprint as a depth-2, five-wide ring.
        tower_count = self.plan.tower_count if empty else len(south_floors)
        road_length = tower_count * block_size[0] + (tower_count - 1) * tower_gap
        # East-west slab. Each tower's front face meets the near edge, and the slab
        # runs from the first tower's left edge to the last tower's right edge.
        road_size = (road_length, self.plan.road_width, 0.1)
        road_y = -(block_size[1] / 2 + 1.0 + road_size[1] / 2)
        road_z = -block_size[2] / 2 + road_size[2] / 2
        tower_y = road_y + road_size[1] / 2 + block_size[1] / 2 + y_offset

        shades = iter(BLOCK_SHADES)
        # Front (-Y) meets the south road. The two end stacks also meet a side road.
        for tower, count in enumerate(south_floors):
            tower_x = west_face + block_size[0] / 2 + tower * (block_size[0] + tower_gap)
            self._add_stack(tower_x, tower_y, count, block_size, block_material(next(shades)))

        # North of the leftmost tower. Positive heading turns the front (+X);
        # -90 degrees sends the front face from -Y to -X, 90 degrees clockwise.
        leftmost_x = west_face + block_size[0] / 2
        for index, count in enumerate(west_floors):
            north_y = tower_y + (index + 1) * (block_size[1] + tower_gap)
            self._add_stack(
                leftmost_x,
                north_y,
                count,
                block_size,
                block_material(next(shades)),
                heading=-90,
            )

        # North of the rightmost tower. +90 degrees sends the front from -Y to +X,
        # 90 degrees counterclockwise.
        rightmost_x = west_face + block_size[0] / 2 + (tower_count - 1) * (block_size[0] + tower_gap)
        for index, count in enumerate(east_floors):
            north_y = tower_y + (index + 1) * (block_size[1] + tower_gap)
            self._add_stack(
                rightmost_x,
                north_y,
                count,
                block_size,
                block_material(next(shades)),
                heading=90,
            )

        # North row. Side columns put the corners; an empty west/east column
        # means this row is the full width, including the NW and NE corners.
        # Depth matches the side columns, or one step north of south when none.
        # A fully empty ring still uses depth 2 so the road loop stays 11 deep.
        spacing_y = block_size[1] + tower_gap
        if west_floors:
            north_step = len(west_floors)
        elif north_floors or empty:
            north_step = 1
        else:
            north_step = 0
        top_y = tower_y + north_step * spacing_y
        stride = block_size[0] + tower_gap
        if west_floors or east_floors:
            north_indices = range(1, len(north_floors) + 1)
            north_items = zip(north_indices, north_floors)
        else:
            north_items = enumerate(north_floors)
        for index, count in north_items:
            self._add_stack(
                leftmost_x + index * stride,
                top_y,
                count,
                block_size,
                block_material(next(shades)),
                heading=180,
            )

        # One road in front of each side. The near edge meets that side's outer face.
        road_width = road_size[1]
        south = tower_y - block_size[1] / 2
        north = top_y + block_size[1] / 2
        west = leftmost_x - block_size[0] / 2
        east = rightmost_x + block_size[0] / 2
        mid_x = (west + east) / 2
        mid_y = (south + north) / 2
        if empty and factory:
            # Same plan as the ring, nine units tall, bottom flush with the towers.
            # Identical lots reuse one flattened template via copyTo.
            factory_height = 9.0
            building = factory_template(
                east - west,
                north - south,
                factory_height,
                -block_size[2] / 2,
            ).copyTo(self.city)
            building.setPos(mid_x, mid_y, 0.0)
        # Thin road-coloured pads in the one-unit gaps between neighbouring towers.
        gap_thickness = road_size[2]
        if south_floors and north_floors and not west_floors and not east_floors:
            depth = north - south
            for index in range(tower_count - 1):
                gap_x = west + block_size[0] + index * stride + tower_gap / 2
                self._add_block(
                    gap_x,
                    mid_y,
                    road_z,
                    (tower_gap, depth, gap_thickness),
                    road_material(),
                )
            for index in range(tower_count):
                tower_x = leftmost_x + index * stride
                self._add_block(
                    tower_x,
                    mid_y,
                    road_z,
                    (block_size[0], tower_gap, gap_thickness),
                    road_material(),
                )
        if southern_road:
            self._add_road(
                mid_x, south - road_width / 2, road_z, east - west, along_x=True,
                sidewalk_inner=1.0,
            )
        self._add_road(
            mid_x, north + road_width / 2, road_z, east - west, along_x=True,
            sidewalk_inner=-1.0,
        )
        self._add_road(
            west - road_width / 2, mid_y, road_z, north - south, along_x=False,
            sidewalk_inner=1.0,
        )
        if eastern_road:
            self._add_road(
                east + road_width / 2, mid_y, road_z, north - south, along_x=False,
                sidewalk_inner=-1.0,
            )
        # The straight sections stop at the building faces. Each corner square
        # joins the two roads that meet there, so a side with no road has no corners.
        x_edges = ((west, -1.0), (east, 1.0)) if eastern_road else ((west, -1.0),)
        y_edges = ((south, -1.0), (north, 1.0)) if southern_road else ((north, 1.0),)
        walk_w = 0.95
        for x_edge, x_sign in x_edges:
            for y_edge, y_sign in y_edges:
                cx = x_edge + x_sign * road_width / 2
                cy = y_edge + y_sign * road_width / 2
                self._add_block(
                    cx,
                    cy,
                    road_z,
                    (road_width, road_width, road_size[2]),
                    road_material(),
                )
                # Corner walk pads sit on the lot-side quadrant of the asphalt.
                road_top = road_z + road_size[2] / 2
                self._add_block(
                    cx - x_sign * (road_width / 2 - walk_w / 2),
                    cy - y_sign * (road_width / 2 - walk_w / 2),
                    road_top + 0.04,
                    (walk_w, walk_w, 0.08),
                    sidewalk_material(),
                )
    def _add_stack(
        self,
        x: float,
        y: float,
        floors: int,
        size: tuple[float, float, float],
        material: Material,
        heading: float = 0.0,
        footprint: str | None = None,
    ) -> None:
        """Tower as a few shaped masses (not a stack of cubes).

        ``footprint`` is ``\"rect\"``, ``\"round\"``, or ``\"tri\"``. When omitted,
        style is hashed from position (chamfer rect / round / deep chamfer).
        """
        # Style / setback hashes must use world coords before the local-frame reset.
        hash_x, hash_y = x, y
        if footprint == "rect":
            style = 0
        elif footprint == "round":
            style = 1
        elif footprint == "tri":
            style = 3
        else:
            # 0=chamfer rect, 1=round, 2=deep chamfer (almost octagon).
            style = _spatial_hash(hash_x, hash_y) % 3
        parent = None
        if heading:
            parent = self.city.attachNewNode("tower")
            parent.setPos(x, y, 0)
            parent.setH(heading)
            x, y = 0.0, 0.0
        root = self.city if parent is None else parent
        sx, sy, sz = size
        total_h = floors * sz
        bottom = -sz / 2

        plinth_h = 0.35
        tri_side = min(sx, sy) * 1.2
        # Round towers sit on a flat square plinth; tri keeps a matching pad.
        if style == 3:
            plinth = tri_prism_instance(root, tri_side + 0.55, plinth_h)
        else:
            plinth = chamfer_box_instance(
                root, sx + 0.5, sy + 0.5, plinth_h, chamfer=0.22,
            )
        plinth.setPos(x, y, bottom + plinth_h / 2)
        plinth.setMaterial(plinth_material(), 1)

        shadow = contact_shadow_instance(root, sx + 1.4, sy + 1.4)
        shadow.setPos(x, y, bottom + 0.015)

        # Two massing steps: podium + shaft (and a slim top for tall towers).
        podium_h = min(total_h * 0.28, sz * 4)
        shaft_h = total_h - podium_h
        top_h = 0.0
        if floors >= 12:
            top_h = min(shaft_h * 0.22, sz * 5)
            shaft_h -= top_h

        # ~40% of mid/tall towers offset the shaft for an asymmetric terrace ledge.
        shaft_x, shaft_y = x, y
        if floors >= 10 and _spatial_hash(hash_x, hash_y, seed=41) % 100 < 40:
            axis_bits = _spatial_hash(hash_x, hash_y, seed=42)
            sign = 1.0 if (axis_bits & 1) == 0 else -1.0
            offset = sign * sx * 0.08
            if (axis_bits >> 1) & 1:
                shaft_x = x + offset
            else:
                shaft_y = y + offset

        # Baked vertical vertex tints: canyon shade at street level, sky bounce up high.
        podium_bot = (0.68, 0.70, 0.76)
        podium_top = (0.92, 0.94, 0.98)
        shaft_bot = (0.86, 0.88, 0.93)
        shaft_top = (1.08, 1.08, 1.10)

        def add_mass(
            wx: float,
            wy: float,
            hz: float,
            z_center: float,
            *,
            chamfer: float,
            cx: float | None = None,
            cy: float | None = None,
            round_r: float | None = None,
            tri_s: float | None = None,
            bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
            top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
            mat: Material | None = None,
        ) -> None:
            if round_r is not None:
                mass = z_cylinder_instance(
                    root, round_r, hz, segments=16,
                    bottom_tint=bottom_tint, top_tint=top_tint,
                )
            elif tri_s is not None:
                mass = tri_prism_instance(
                    root, tri_s, hz,
                    bottom_tint=bottom_tint, top_tint=top_tint,
                )
            else:
                mass = chamfer_box_instance(
                    root, wx, wy, hz, chamfer=chamfer,
                    bottom_tint=bottom_tint, top_tint=top_tint,
                )
            mass.setPos(x if cx is None else cx, y if cy is None else cy, z_center)
            mass.setMaterial(material if mat is None else mat, 1)

        podium_z = bottom + plinth_h + podium_h / 2
        if style == 3:
            add_mass(
                sx, sy, podium_h, podium_z, chamfer=0.2, tri_s=tri_side,
                bottom_tint=podium_bot, top_tint=podium_top,
            )
        else:
            # Round towers keep a flat rectangular podium; shaft above is circular.
            add_mass(
                sx, sy, podium_h, podium_z,
                chamfer=0.35 if style == 2 else 0.22,
                bottom_tint=podium_bot, top_tint=podium_top,
            )

        inset = 0.28 if floors >= 8 else 0.12
        if style == 1:
            shaft_wx = sx - inset
            shaft_wy = sy - inset
            shaft_r = min(sx, sy) * 0.42
            shaft_tri = None
            shaft_chamfer = 0.2
        elif style == 3:
            shaft_wx = sx
            shaft_wy = sy
            shaft_r = None
            shaft_tri = tri_side * (0.88 if floors >= 8 else 0.94)
            shaft_chamfer = 0.2
        else:
            shaft_wx = sx - inset * 2
            shaft_wy = sy - inset * 2
            shaft_r = None
            shaft_tri = None
            shaft_chamfer = 0.4 if style == 2 else 0.25

        shaft_base_z = bottom + plinth_h + podium_h
        mech_h = 0.0
        if floors >= 14 and shaft_h > sz * 1.2:
            # Recessed mechanical / louver band splits the shaft (~72% mark).
            mech_h = sz * 0.55
            available = max(0.4, shaft_h - mech_h)
            lower_h = available * 0.72
            upper_h = available - lower_h
            lower_z = shaft_base_z + lower_h / 2
            add_mass(
                shaft_wx, shaft_wy, lower_h, lower_z,
                chamfer=shaft_chamfer, cx=shaft_x, cy=shaft_y,
                round_r=shaft_r, tri_s=shaft_tri,
                bottom_tint=shaft_bot, top_tint=shaft_top,
            )
            mech_z = shaft_base_z + lower_h + mech_h / 2
            mech_inset = 0.12
            if shaft_r is not None:
                add_mass(
                    shaft_wx, shaft_wy, mech_h, mech_z,
                    chamfer=0.1, cx=shaft_x, cy=shaft_y,
                    round_r=max(0.2, shaft_r - mech_inset),
                    mat=plinth_material(),
                )
            elif shaft_tri is not None:
                add_mass(
                    shaft_wx, shaft_wy, mech_h, mech_z,
                    chamfer=0.1, cx=shaft_x, cy=shaft_y,
                    tri_s=max(0.4, shaft_tri - mech_inset * 2),
                    mat=plinth_material(),
                )
            else:
                add_mass(
                    max(0.4, shaft_wx - mech_inset * 2),
                    max(0.4, shaft_wy - mech_inset * 2),
                    mech_h, mech_z,
                    chamfer=0.12, cx=shaft_x, cy=shaft_y,
                    mat=plinth_material(),
                )
            if upper_h > 0.25:
                upper_z = shaft_base_z + lower_h + mech_h + upper_h / 2
                add_mass(
                    shaft_wx, shaft_wy, upper_h, upper_z,
                    chamfer=shaft_chamfer, cx=shaft_x, cy=shaft_y,
                    round_r=shaft_r, tri_s=shaft_tri,
                    bottom_tint=shaft_bot, top_tint=shaft_top,
                )
            crown_z = shaft_base_z + lower_h + mech_h + max(upper_h, 0.0)
        else:
            shaft_z = shaft_base_z + shaft_h / 2
            add_mass(
                shaft_wx, shaft_wy, shaft_h, shaft_z,
                chamfer=shaft_chamfer, cx=shaft_x, cy=shaft_y,
                round_r=shaft_r, tri_s=shaft_tri,
                bottom_tint=shaft_bot, top_tint=shaft_top,
            )
            crown_z = shaft_base_z + shaft_h

        # Uppermost mass footprint drives parapet / roof clutter sizing.
        roof_sx, roof_sy = shaft_wx * 0.92, shaft_wy * 0.92
        roof_r = shaft_r
        roof_tri = shaft_tri
        if top_h > 0.5:
            top_z = crown_z + top_h / 2
            if style == 1:
                roof_r = min(sx, sy) * 0.28
                roof_sx = roof_sy = roof_r * 2.0
                add_mass(
                    roof_sx, roof_sy, top_h, top_z,
                    chamfer=0.15, cx=shaft_x, cy=shaft_y,
                    round_r=roof_r,
                    bottom_tint=shaft_bot, top_tint=shaft_top,
                )
            elif style == 3:
                roof_tri = tri_side * 0.55
                roof_sx = roof_sy = roof_tri
                add_mass(
                    roof_sx, roof_sy, top_h, top_z,
                    chamfer=0.15, cx=shaft_x, cy=shaft_y,
                    tri_s=roof_tri,
                    bottom_tint=shaft_bot, top_tint=shaft_top,
                )
            else:
                roof_sx, roof_sy = sx * 0.55, sy * 0.55
                add_mass(
                    roof_sx, roof_sy, top_h, top_z,
                    chamfer=0.3 if style == 2 else 0.18,
                    cx=shaft_x, cy=shaft_y,
                    bottom_tint=shaft_bot, top_tint=shaft_top,
                )
            crown_z += top_h

        # Roof: disc / tri pyramid keep silhouettes; rect/chamfer get parapets + clutter.
        if style == 1:
            cap_r = (roof_r if roof_r is not None else min(sx, sy) * 0.42)
            cap = z_cylinder_instance(root, cap_r, 0.22, segments=16)
            cap.setPos(shaft_x, shaft_y, crown_z + 0.11)
            cap.setMaterial(roof_material(), 1)
            if floors >= 10:
                mast = z_cylinder_instance(root, 0.06, 1.4, segments=6)
                mast.setPos(shaft_x, shaft_y, crown_z + 0.9)
                mast.setMaterial(stack_material(), 1)
            if floors >= 14:
                hut = chamfer_box_instance(root, 0.55, 0.45, 0.7, chamfer=0.08)
                hut.setPos(shaft_x - sx * 0.12, shaft_y + sy * 0.1, crown_z + 0.4)
                hut.setMaterial(stack_material(), 1)
        elif style == 3:
            roof = tri_pyramid_instance(
                root,
                roof_tri if roof_tri is not None else tri_side * 0.55,
                1.1 if floors >= 10 else 0.7,
            )
            roof.setPos(shaft_x, shaft_y, crown_z)
            roof.setMaterial(roof_material(), 1)
        elif style in (0, 2):
            # Dark recessed membrane inside a raised perimeter parapet.
            deck_h = 0.1
            deck = chamfer_box_instance(
                root, roof_sx * 0.9, roof_sy * 0.9, deck_h, chamfer=0.08,
            )
            deck.setPos(shaft_x, shaft_y, crown_z + deck_h / 2)
            deck.setMaterial(plinth_material(), 1)

            parapet_h = 0.32
            wall_t = 0.07
            parapet_mat = roof_material()
            parapet_z = crown_z + parapet_h / 2
            for wall_sx, wall_sy, ox, oy in (
                (roof_sx, wall_t, 0.0, (roof_sy - wall_t) * 0.5),
                (roof_sx, wall_t, 0.0, -(roof_sy - wall_t) * 0.5),
                (wall_t, roof_sy, (roof_sx - wall_t) * 0.5, 0.0),
                (wall_t, roof_sy, -(roof_sx - wall_t) * 0.5, 0.0),
            ):
                wall = box_instance(root, wall_sx, wall_sy, parapet_h)
                wall.setPos(shaft_x + ox, shaft_y + oy, parapet_z)
                wall.setMaterial(parapet_mat, 1)

            roof_deck_z = crown_z + deck_h
            hvac_hash = _spatial_hash(hash_x, hash_y, seed=77)
            hvac_count = 2 + (hvac_hash % 2)  # 2 or 3
            unit_mat = stack_material()
            for i in range(hvac_count):
                slot = _spatial_hash(hash_x, hash_y, seed=80 + i)
                # Scatter across the deck quadrants so neighbours differ.
                qx = -0.28 if (slot & 1) == 0 else 0.28
                qy = -0.26 if (slot & 2) == 0 else 0.24
                if hvac_count == 3 and i == 2:
                    qx, qy = 0.0, -0.05 + ((slot >> 2) & 1) * 0.12
                bx = 0.42 + 0.08 * ((slot >> 3) % 3)
                by = 0.32 + 0.06 * ((slot >> 5) % 3)
                bz = 0.38 + 0.1 * ((slot >> 7) % 3)
                hut = chamfer_box_instance(root, bx, by, bz, chamfer=0.06)
                hut.setPos(
                    shaft_x + qx * roof_sx,
                    shaft_y + qy * roof_sy,
                    roof_deck_z + bz / 2,
                )
                hut.setMaterial(unit_mat, 1)

            if floors >= 16 and style == 0:
                pad_r = min(sx, sy)
                self._add_annulus_sector(
                    shaft_x,
                    shaft_y,
                    roof_deck_z + 0.03,
                    pad_r * 0.19,
                    pad_r * 0.24,
                    0.0,
                    2.0 * math.pi,
                    0.04,
                    mark_material(),
                    parent=root,
                    segments=20,
                )
                # Crossed bars form a centre "H".
                bar_mat = mark_material()
                bar_z = roof_deck_z + 0.05
                bar_len = pad_r * 0.22
                bar_w = pad_r * 0.035
                bar_h = 0.03
                for bx, by, sx_b, sy_b in (
                    (0.0, 0.0, bar_w, bar_len),
                    (0.0, 0.0, bar_len * 0.55, bar_w),
                ):
                    bar = box_instance(root, sx_b, sy_b, bar_h)
                    bar.setPos(shaft_x + bx, shaft_y + by, bar_z)
                    bar.setMaterial(bar_mat, 1)
            elif floors >= 10 and style == 0:
                mast = z_cylinder_instance(root, 0.06, 1.6, segments=6)
                mast.setPos(shaft_x, shaft_y, crown_z + 0.95)
                mast.setMaterial(stack_material(), 1)

    def _add_block(
        self,
        x: float,
        y: float,
        z: float,
        size: tuple[float, float, float],
        material: Material,
        top: bool = True,
        bottom: bool = True,
        parent=None,
    ) -> None:
        root = self.city if parent is None else parent
        block = box_instance(root, *size, top=top, bottom=bottom)
        block.setPos(x, y, z)
        block.setMaterial(material, 1)

    def _add_annulus_sector(
        self,
        x: float,
        y: float,
        z: float,
        inner_radius: float,
        outer_radius: float,
        start_angle: float,
        end_angle: float,
        thickness: float,
        material: Material,
        parent=None,
        segments: int = 24,
    ) -> None:
        """Place a flat annular sector centred at ``(x, y, z)``."""
        root = self.city if parent is None else parent
        pad = root.attachNewNode(
            make_annulus_sector(
                inner_radius,
                outer_radius,
                start_angle,
                end_angle,
                thickness,
                segments=segments,
            )
        )
        pad.setPos(x, y, z)
        pad.setMaterial(material, 1)

    def _add_signal_post(
        self,
        x: float,
        y: float,
        road_top: float,
        block_size: tuple[float, float, float],
    ) -> None:
        """Mast post with a wider base flange up to traffic-light height."""
        floor = block_size[2] * 0.45  # ~45% of original fixture size; height fixed
        rod_thin = floor * 0.06
        arm_thick = floor * 0.1
        # Top of post seats into the crossbar so the joint has no visible gap.
        rod_z = road_top + 5.0
        post_top = rod_z + arm_thick / 2
        post_h = post_top - road_top
        trim = signal_material("trim")
        housing = signal_material("housing")
        base_h = floor * 0.2
        base = box_instance(self.city, rod_thin * 3.2, rod_thin * 3.2, base_h)
        base.setPos(x, y, road_top + base_h / 2)
        base.setMaterial(trim, 1)
        post = box_instance(self.city, rod_thin, rod_thin, post_h - base_h)
        post.setPos(x, y, road_top + base_h + (post_h - base_h) / 2)
        post.setMaterial(housing, 1)

    def _add_traffic_light(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        road_top: float,
        block_size: tuple[float, float, float],
        *,
        face_x: float,
        face_y: float,
    ) -> None:
        """Crossbar between curb posts at (x0,y0) and (x1,y1); head hangs from it."""
        floor = block_size[2] * 0.45  # ~45% of original head/arm size; height fixed
        rod_z = road_top + 5.0
        box_w = floor * 0.42
        box_d = floor * 0.22
        box_h = floor * 1.35
        lamp = floor * 0.26
        lamp_depth = floor * 0.05
        gap = floor * 0.08
        rod_thin = floor * 0.06
        # Arm is a bit deeper than the post so the joint reads as attached.
        arm_thick = floor * 0.1
        housing = signal_material("housing")
        trim = signal_material("trim")

        along_x = abs(x1 - x0) >= abs(y1 - y0)
        # Mast along X faces N/S traffic; mast along Y faces E/W.
        axis = "ns" if along_x else "ew"
        # Overlap each post so the bar clearly seats on both poles.
        overlap = rod_thin * 1.5
        rod_len = (abs(x1 - x0) if along_x else abs(y1 - y0)) + 2.0 * overlap
        mid_x = (x0 + x1) / 2
        mid_y = (y0 + y1) / 2
        if along_x:
            rod = box_instance(self.city, rod_len, arm_thick, arm_thick)
        else:
            rod = box_instance(self.city, arm_thick, rod_len, arm_thick)
        rod.setPos(mid_x, mid_y, rod_z)
        rod.setMaterial(housing, 1)

        # Hang over the right-hand lanes (near the far post on a span).
        tip_t = 0.72
        hang_x = x0 + (x1 - x0) * tip_t
        hang_y = y0 + (y1 - y0) * tip_t
        hang = floor * 0.2
        root = self.city.attachNewNode("traffic-light")
        root.setPos(hang_x, hang_y, rod_z - arm_thick / 2 - hang - box_h / 2)
        root.lookAt(face_x, face_y, root.getZ())

        # Short drop pipe from the arm into the head.
        drop = box_instance(root, rod_thin * 0.9, rod_thin * 0.9, hang)
        drop.setPos(0.0, 0.0, box_h / 2 + hang / 2)
        drop.setMaterial(trim, 1)

        # Dark backboard behind the head (reads clearly from a distance).
        board_w = box_w * 1.55
        board_h = box_h * 1.12
        board = box_instance(root, board_w, floor * 0.04, board_h)
        board.setPos(0.0, -box_d / 2 - floor * 0.02, 0.0)
        board.setMaterial(trim, 1)

        head = box_instance(root, box_w, box_d, box_h)
        head.setPos(0.0, 0.0, 0.0)
        head.setMaterial(housing, 1)

        lamp_y = box_d / 2 + lamp_depth / 2
        # Top to bottom: red, amber, green. Axis materials are phase-mutated.
        colours = ("red", "amber", "green")
        span = 3 * lamp + 2 * gap
        visor_depth = floor * 0.14
        visor_h = floor * 0.05
        for index, name in enumerate(colours):
            lamp_z = span / 2 - lamp / 2 - index * (lamp + gap)
            lens = box_instance(root, lamp, lamp_depth, lamp)
            lens.setPos(0.0, lamp_y, lamp_z)
            lens.setMaterial(signal_lens_material(name, axis), 1)
            # Hood over each lens so they read as real signal visors.
            visor = box_instance(root, lamp * 1.15, visor_depth, visor_h)
            visor.setPos(
                0.0,
                box_d / 2 + visor_depth / 2,
                lamp_z + lamp / 2 - visor_h / 2,
            )
            visor.setMaterial(trim, 1)

    def _add_road(
        self,
        x: float,
        y: float,
        z: float,
        length: float,
        along_x: bool,
        parent=None,
        *,
        sidewalk_inner: float | None = None,
    ) -> None:
        """Asphalt slab with center dashes and optional inner curb/sidewalk.

        ``sidewalk_inner`` is the signed offset from the road centre toward the
        lot (+Y for an EW road, +X for an NS road). Omit for highway-only pads.
        """
        width = self.plan.road_width
        thickness = 0.1
        size = (length, width, thickness) if along_x else (width, length, thickness)
        self._add_block(x, y, z, size, road_material(), parent=parent)
        self._add_road_marks(
            x, y, z + thickness / 2, length, along_x, parent=parent
        )
        if sidewalk_inner is None:
            return
        # Towers sit flush with the curb line, so the walk overlays the lot-side
        # strip of asphalt instead of disappearing under the facade.
        walk_w = 0.78
        walk_h = 0.08
        curb_w = 0.16
        curb_h = 0.14
        road_top = z + thickness / 2
        sign = 1.0 if sidewalk_inner >= 0 else -1.0
        edge = width / 2
        if along_x:
            curb_y = y + sign * (edge - curb_w / 2)
            walk_y = y + sign * (edge - curb_w - walk_w / 2)
            self._add_block(
                x, curb_y, road_top + curb_h / 2,
                (length, curb_w, curb_h), curb_material(), parent=parent,
            )
            self._add_block(
                x, walk_y, road_top + walk_h / 2,
                (length, walk_w, walk_h), sidewalk_material(), parent=parent,
            )
        else:
            curb_x = x + sign * (edge - curb_w / 2)
            walk_x = x + sign * (edge - curb_w - walk_w / 2)
            self._add_block(
                curb_x, y, road_top + curb_h / 2,
                (curb_w, length, curb_h), curb_material(), parent=parent,
            )
            self._add_block(
                walk_x, y, road_top + walk_h / 2,
                (walk_w, length, walk_h), sidewalk_material(), parent=parent,
            )

    def _add_road_marks(
        self,
        x: float,
        y: float,
        road_top: float,
        road_length: float,
        along_x: bool = True,
        parent=None,
        *,
        paint: Material | None = None,
    ) -> None:
        """Dashes on the road centerline, one unit apart edge to edge."""
        length = 2.0
        width = 0.5
        gap = 2.0
        thickness = 0.04
        # Sparser dashes — same read from overview, fewer boxes to flatten.
        count = int((road_length + gap) / (length + gap))
        if count <= 0:
            return
        span = count * length + (count - 1) * gap
        z_top = road_top + thickness
        paint = paint if paint is not None else centerline_material()
        root = self.city if parent is None else parent
        quads: list[tuple[float, float, float, float]] = []
        for index in range(count):
            offset = -span / 2 + length / 2 + index * (length + gap)
            if along_x:
                quads.append((x + offset, y, length, width))
            else:
                quads.append((x, y + offset, width, length))
        marks = root.attachNewNode(make_stripes_batch(quads, z_top, "centerline"))
        marks.setMaterial(paint, 1)

    def _add_housing_lot(
        self,
        west_face: float,
        block_size: tuple[float, float, float],
        lot_width: float,
        lot_depth: float,
        *,
        y_offset: float,
        eastern_road: bool,
        southern_road: bool,
        northern_road: bool = True,
        houses_across: int = 6,
        houses_deep: int = 2,
    ) -> None:
        """Road loop sized to the lot, lawn, and a centred grid of brown houses."""
        road_width = self.plan.road_width
        road_thickness = 0.1
        road_z = -block_size[2] / 2 + road_thickness / 2
        # Same south face as an empty city-block ring at this y_offset.
        south = -1.0 + y_offset - block_size[1] / 2
        north = south + lot_depth
        west = west_face
        east = west_face + lot_width
        mid_x = (west + east) / 2
        mid_y = (south + north) / 2
        if southern_road:
            self._add_road(
                mid_x, south - road_width / 2, road_z, east - west, along_x=True,
                sidewalk_inner=1.0,
            )
        if northern_road:
            self._add_road(
                mid_x, north + road_width / 2, road_z, east - west, along_x=True,
                sidewalk_inner=-1.0,
            )
        self._add_road(
            west - road_width / 2, mid_y, road_z, north - south, along_x=False,
            sidewalk_inner=1.0,
        )
        if eastern_road:
            self._add_road(
                east + road_width / 2, mid_y, road_z, north - south, along_x=False,
                sidewalk_inner=-1.0,
            )
        x_edges = ((west, -1.0), (east, 1.0)) if eastern_road else ((west, -1.0),)
        y_edges: list[tuple[float, float]] = []
        if southern_road:
            y_edges.append((south, -1.0))
        if northern_road:
            y_edges.append((north, 1.0))
        walk_w = 0.95
        for x_edge, x_sign in x_edges:
            for y_edge, y_sign in y_edges:
                self._add_block(
                    x_edge + x_sign * road_width / 2,
                    y_edge + y_sign * road_width / 2,
                    road_z,
                    (road_width, road_width, road_thickness),
                    road_material(),
                )
                road_top = road_z + road_thickness / 2
                cx = x_edge + x_sign * road_width / 2
                cy = y_edge + y_sign * road_width / 2
                self._add_block(
                    cx - x_sign * (road_width / 2 - walk_w / 2),
                    cy - y_sign * (road_width / 2 - walk_w / 2),
                    road_top + 0.04,
                    (walk_w, walk_w, 0.08),
                    sidewalk_material(),
                )
        # Yard sits a touch above the asphalt so grass meets the sidewalk lip.
        self._add_block(
            mid_x,
            mid_y,
            road_z + 0.04,
            (lot_width, lot_depth, road_thickness),
            lawn_material(),
        )
        house_pitch = 5.0
        for crow in range(houses_deep):
            for ccol in range(houses_across):
                shade = 0.62 + 0.08 * ((crow * 3 + ccol * 5) % 5)
                hx = mid_x + (ccol - (houses_across - 1) / 2) * house_pitch
                hy = mid_y + (crow - (houses_deep - 1) / 2) * house_pitch
                self._add_house(
                    hx,
                    hy,
                    brick=shade,
                    chimney=(crow + ccol) % 3 != 0,
                )
                # Yard tree beside every other house — softens the grid.
                if (crow + ccol) % 2 == 0:
                    tree = tree_template((crow * 2 + ccol) % 5).copyTo(self.city)
                    tree.setPos(hx + 1.6, hy + 1.1, road_z + 0.05)
                    tree.setH((crow * 37 + ccol * 19) % 360)
                    tree.setScale(0.85 + 0.12 * ((crow + ccol) % 3))

        # ~50% of residential blocks get 1–2 muted cars parked on the inner curb.
        lot_hash = _spatial_hash(mid_x, mid_y, seed=91)
        if lot_hash % 100 < 50:
            muted = (
                (0.55, 0.55, 0.58),
                (0.42, 0.38, 0.35),
                (0.35, 0.42, 0.48),
                (0.5, 0.28, 0.25),
                (0.28, 0.32, 0.28),
                (0.62, 0.58, 0.45),
            )
            n_cars = 1 + (lot_hash % 2)
            # Prefer the south inner curb; fall back to west when no south road.
            park_along_x = southern_road or northern_road
            if park_along_x:
                curb_y = (
                    south + 1.15 if southern_road else north - 1.15
                )
                heading = 90.0
                for i in range(n_cars):
                    colour = muted[(lot_hash >> (i * 3)) % len(muted)]
                    px = mid_x + (i - 0.5 * (n_cars - 1)) * 3.4
                    self._add_parked_car(px, curb_y, road_z, heading, colour)
            else:
                curb_x = west + 1.15
                heading = 0.0
                for i in range(n_cars):
                    colour = muted[(lot_hash >> (i * 3)) % len(muted)]
                    py = mid_y + (i - 0.5 * (n_cars - 1)) * 3.4
                    self._add_parked_car(curb_x, py, road_z, heading, colour)

    def _add_parked_car(
        self,
        x: float,
        y: float,
        road_z: float,
        heading: float,
        colour: tuple[float, float, float],
    ) -> None:
        """Place a static sedan with custom body paint on the curb."""
        car = car_template().copyTo(self.city)
        body = car.find("**/body")
        if not body.isEmpty():
            body.replaceMaterial(
                car_material("body"),
                car_material("body", colour),
            )
        # Tire bottoms sit near local z≈-0.50.
        car.setPos(x, y, road_z + 0.55)
        car.setH(heading)

    def _add_house(
        self,
        x: float,
        y: float,
        *,
        brick: float = 0.7,
        chimney: bool = True,
    ) -> None:
        """Shaped brick house — copy a cached flattened template."""
        h = _spatial_hash(x, y)
        hip = (h % 2) == 0
        garage = ((h >> 3) % 5) == 0
        variant = (1 if hip else 0) | ((1 if chimney else 0) << 1) | ((1 if garage else 0) << 2)
        house = house_template(variant, brick).copyTo(self.city)
        house.setPos(x, y, 0.0)

    def _add_crosswalk(
        self,
        x: float,
        y: float,
        road_top: float,
        *,
        along_x: bool,
        span: float | None = None,
    ) -> None:
        """Zebra stripes across one approach, just outside the intersection."""
        road_w = self.plan.road_width
        if span is None:
            span = road_w * 0.85
        stripe_w = 0.5
        stripe_len = 1.6
        gap = 0.45
        paint = mark_material()
        # Four stripes reads as a crosswalk without packing the flatten budget.
        count = 4
        total = count * stripe_w + (count - 1) * gap
        z_top = road_top + 0.03
        quads: list[tuple[float, float, float, float]] = []
        for index in range(count):
            offset = -total / 2 + stripe_w / 2 + index * (stripe_w + gap)
            if along_x:
                # Stripes run along Y (across an EW road).
                quads.append((x + offset, y, stripe_w, stripe_len))
            else:
                quads.append((x, y + offset, stripe_len, stripe_w))
        marks = self.city.attachNewNode(make_stripes_batch(quads, z_top, "crosswalk"))
        marks.setMaterial(paint, 1)

        # Thick white stop bar on the right-hand approach, behind the zebra.
        bar_along = 0.45
        bar_across = road_w * 0.45
        bar_h = 0.04
        behind = total / 2 + 1.4
        bar_z = road_top + bar_h / 2
        if along_x:
            # EW road: approach from −X; right-hand lane is −Y.
            self._add_block(
                x - behind,
                y - road_w * 0.25,
                bar_z,
                (bar_along, bar_across, bar_h),
                paint,
            )
        else:
            # NS road: approach from −Y; right-hand lane is −X.
            self._add_block(
                x - road_w * 0.25,
                y - behind,
                bar_z,
                (bar_across, bar_along, bar_h),
                paint,
            )

    def _add_streetlights_along_polyline(
        self,
        points: Sequence[tuple[float, float]],
        road_width: float,
        road_top: float,
        spacing: float = 22.0,
        *,
        gaps: Sequence[tuple[float, float, float]] | None = None,
    ) -> None:
        """Place cobra streetlights on alternating curbs along a centreline.

        Skips samples that fall inside ``gaps`` (or, when omitted, every disc
        from ``arterial_crossing_gaps`` on the plan's highway arterials).
        """
        pts = [(float(p[0]), float(p[1])) for p in points]
        if len(pts) < 2 or spacing <= 1e-6:
            return

        gap_discs: list[tuple[float, float, float]]
        if gaps is not None:
            gap_discs = list(gaps)
        else:
            gap_discs = []
            try:
                arterials = list(self.plan.highway_geometry().get("arterials") or ())
                for discs in arterial_crossing_gaps(arterials).values():
                    gap_discs.extend(discs)
            except Exception:
                gap_discs = []

        template = streetlight_template()
        # Sit just outside the asphalt on the sidewalk strip.
        curb_offset = road_width * 0.5 + 0.4
        dist_to_next = spacing * 0.5
        index = 0
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            seg_dx = x1 - x0
            seg_dy = y1 - y0
            seg_len = math.hypot(seg_dx, seg_dy)
            if seg_len < 1e-6:
                continue
            ux, uy = seg_dx / seg_len, seg_dy / seg_len
            nx, ny = -uy, ux
            cursor = 0.0
            while cursor + dist_to_next <= seg_len + 1e-9:
                t = cursor + dist_to_next
                cx = x0 + ux * t
                cy = y0 + uy * t
                if not _point_in_gaps(cx, cy, gap_discs):
                    side = 1.0 if (index % 2 == 0) else -1.0
                    px = cx + nx * side * curb_offset
                    py = cy + ny * side * curb_offset
                    if not _point_in_gaps(px, py, gap_discs):
                        # Local +X mast points toward the roadway centreline.
                        heading = math.degrees(
                            math.atan2(-side * ny, -side * nx)
                        )
                        lamp = template.copyTo(self.city)
                        lamp.setPos(px, py, road_top)
                        lamp.setH(heading)
                index += 1
                cursor += dist_to_next
                dist_to_next = spacing
            dist_to_next = cursor + dist_to_next - seg_len

    def _add_lights(
        self,
        preset: str = "day",
        *,
        sky_np: NodePath | None = None,
        fog_mode: str = "exp",
    ) -> None:
        """Key / fill / ambient plus horizon-matched atmospheric fog.

        ``preset`` is ``\"day\"``, ``\"golden_hour\"``, or ``\"dusk\"``. Fog
        tints to ``sky_horizon_fog_color`` for the preset so distant towers
        melt into the dome. Pass ``sky_np`` (or ensure a ``sky-root`` /
        ``sky`` under ``render``) so the dome itself is excluded via
        ``setFogOff(1)``.
        """
        if preset not in _LIGHT_PRESETS:
            raise ValueError(
                f"unknown light preset {preset!r}; expected one of "
                f"{sorted(_LIGHT_PRESETS)}"
            )
        pal = _LIGHT_PRESETS[preset]

        ambient = AmbientLight("ambient")
        ar, ag, ab = pal["ambient"]
        ambient.setColor((ar, ag, ab, 1))
        ambient_np = self.render.attachNewNode(ambient)
        self.render.setLight(ambient_np)

        # Warm key — no shadow map / shader-auto (those crushed FPS).
        sun = DirectionalLight("sun")
        sr, sg, sb = pal["sun"]
        sun.setColor((sr, sg, sb, 1))
        sun_np = self.render.attachNewNode(sun)
        sun_np.setHpr(*pal["sun_hpr"])
        self.render.setLight(sun_np)

        # Soft bounce from the opposite sky so towers don't go pure black.
        fill = DirectionalLight("fill")
        fr, fg, fb = pal["fill"]
        fill.setColor((fr, fg, fb, 1))
        fill_np = self.render.attachNewNode(fill)
        fill_np.setHpr(*pal["fill_hpr"])
        self.render.setLight(fill_np)
        # Fixed-function lighting: same materials, far cheaper than setShaderAuto.

        fog_rgb = sky_horizon_fog_color(
            pal["horizon_cool"],
            pal["horizon_warm"],
            pal["glow_strength"],
        )
        fog = Fog("city-fog")
        fog.setColor(*fog_rgb)
        if fog_mode == "linear":
            bounds = self.plan.framing_bounds()
            extent = max(
                bounds["right"] - bounds["left"],
                bounds["city_north"] - bounds["city_south"],
                1.0,
            )
            fog.setMode(Fog.MLinear)
            # Soft onset mid-city; opaque past the far framing rim.
            fog.setLinearRange(extent * 0.45, extent * 1.25)
        else:
            fog.setMode(Fog.MExponential)
            fog.setExpDensity(0.00055)
        fog_np = self.render.attachNewNode(fog)
        self.render.setFog(fog)
        self._fog = fog
        self._fog_np = fog_np
        self._light_preset = preset

        if sky_np is None:
            sky_np = self.render.find("**/sky-root")
            if sky_np.isEmpty():
                sky_np = self.render.find("**/sky")
        if sky_np is not None and not sky_np.isEmpty():
            sky_np.setFogOff(1)
