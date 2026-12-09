"""Procedural mesh primitives and cached templates."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence

from panda3d.core import (
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    Material,
    NodePath,
    TransparencyAttrib,
)

from city.materials import (
    bark_material,
    brown_material,
    car_material,
    factory_material,
    foliage_material,
    roof_material,
    sidewalk_material,
    signal_material,
    square_lightness,
    square_material,
    stack_material,
)

def make_annulus_sector(
    inner_radius: float,
    outer_radius: float,
    start_angle: float,
    end_angle: float,
    thickness: float,
    segments: int = 24,
) -> GeomNode:
    """Flat annular sector in XY, centred on the origin, extruded along Z.

    Angles are radians from +X toward +Y (standard CCW). ``segments`` is the
    number of wedges across the arc. Suitable for highway corner pads.
    """
    if outer_radius <= inner_radius:
        raise ValueError("outer_radius must exceed inner_radius")
    if segments < 1:
        raise ValueError("segments must be at least 1")
    hz = thickness / 2.0
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("annulus_sector", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_cap(z: float, nz: float, reverse: bool) -> None:
        base = vertex.getWriteRow()
        for i in range(segments + 1):
            t = i / segments
            angle = start_angle + (end_angle - start_angle) * t
            c = math.cos(angle)
            s = math.sin(angle)
            vertex.addData3(inner_radius * c, inner_radius * s, z)
            normal.addData3(0.0, 0.0, nz)
            vertex.addData3(outer_radius * c, outer_radius * s, z)
            normal.addData3(0.0, 0.0, nz)
        for i in range(segments):
            i0 = base + 2 * i
            i1 = i0 + 1
            i2 = i0 + 2
            i3 = i0 + 3
            # reverse=False is CCW from +Z (top); reverse=True flips for the underside.
            if reverse:
                tris.addVertices(i0, i3, i1)
                tris.addVertices(i0, i2, i3)
            else:
                tris.addVertices(i0, i1, i3)
                tris.addVertices(i0, i3, i2)

    # Top (+Z) and bottom (-Z) decks.
    add_cap(hz, 1.0, reverse=False)
    add_cap(-hz, -1.0, reverse=True)

    def add_arc_wall(radius: float, outward: bool) -> None:
        base = vertex.getWriteRow()
        for i in range(segments + 1):
            t = i / segments
            angle = start_angle + (end_angle - start_angle) * t
            c = math.cos(angle)
            s = math.sin(angle)
            nx = c if outward else -c
            ny = s if outward else -s
            vertex.addData3(radius * c, radius * s, -hz)
            normal.addData3(nx, ny, 0.0)
            vertex.addData3(radius * c, radius * s, hz)
            normal.addData3(nx, ny, 0.0)
        for i in range(segments):
            i0 = base + 2 * i
            i1 = i0 + 1
            i2 = i0 + 2
            i3 = i0 + 3
            if outward:
                tris.addVertices(i0, i2, i1)
                tris.addVertices(i1, i2, i3)
            else:
                tris.addVertices(i0, i1, i2)
                tris.addVertices(i1, i3, i2)

    add_arc_wall(outer_radius, outward=True)
    add_arc_wall(inner_radius, outward=False)

    def add_radial_wall(angle: float, at_end: bool) -> None:
        c = math.cos(angle)
        s = math.sin(angle)
        # Outward normals point into the missing sector: opposite the CCW sweep
        # at the start cut, along the CCW sweep at the end cut.
        if at_end:
            nx, ny = -s, c
        else:
            nx, ny = s, -c
        corners = (
            (inner_radius * c, inner_radius * s, -hz),
            (outer_radius * c, outer_radius * s, -hz),
            (outer_radius * c, outer_radius * s, hz),
            (inner_radius * c, inner_radius * s, hz),
        )
        base = vertex.getWriteRow()
        for corner in corners:
            vertex.addData3(*corner)
            normal.addData3(nx, ny, 0.0)
        if at_end:
            tris.addVertices(base, base + 1, base + 2)
            tris.addVertices(base, base + 2, base + 3)
        else:
            tris.addVertices(base, base + 2, base + 1)
            tris.addVertices(base, base + 3, base + 2)

    add_radial_wall(start_angle, at_end=False)
    add_radial_wall(end_angle, at_end=True)

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("annulus_sector")
    node.addGeom(geom)
    return node


def make_ramp_slab(
    length: float,
    width: float,
    thickness: float,
    dz: float,
) -> GeomNode:
    """Road slab along +Y with vertical ends and a constant vertical thickness.

    Centres on the origin. At ``y = -length/2`` the slab is centred at
    ``z = -dz/2``; at ``y = +length/2`` it is centred at ``z = +dz/2``. Vertical
    end caps let the high end butt cleanly against a flat bridge deck.
    """
    if length <= 0.0 or width <= 0.0 or thickness <= 0.0:
        raise ValueError("ramp slab dimensions must be positive")
    hw = width / 2.0
    hl = length / 2.0
    ht = thickness / 2.0
    z0 = -dz / 2.0
    z1 = dz / 2.0
    # Corner order: start-left, start-right, end-right, end-left.
    top = (
        (-hw, -hl, z0 + ht),
        (hw, -hl, z0 + ht),
        (hw, hl, z1 + ht),
        (-hw, hl, z1 + ht),
    )
    bot = (
        (-hw, -hl, z0 - ht),
        (hw, -hl, z0 - ht),
        (hw, hl, z1 - ht),
        (-hw, hl, z1 - ht),
    )
    hyp = math.hypot(length, dz) or 1.0
    top_n = (0.0, -dz / hyp, length / hyp)
    bot_n = (0.0, dz / hyp, -length / hyp)

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("ramp_slab", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_face(
        corners: tuple[tuple[float, float, float], ...],
        nrm: tuple[float, float, float],
    ) -> None:
        base = vertex.getWriteRow()
        for corner in corners:
            vertex.addData3(*corner)
            normal.addData3(*nrm)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    # Top (CCW from above) and bottom (outward = downward).
    add_face(top, top_n)
    add_face((bot[0], bot[3], bot[2], bot[1]), bot_n)
    # Start / end caps (vertical).
    add_face((bot[0], bot[1], top[1], top[0]), (0.0, -1.0, 0.0))
    add_face((bot[2], bot[3], top[3], top[2]), (0.0, 1.0, 0.0))
    # Left / right walls.
    add_face((bot[0], top[0], top[3], bot[3]), (-1.0, 0.0, 0.0))
    add_face((bot[1], bot[2], top[2], top[1]), (1.0, 0.0, 0.0))

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("ramp_slab")
    node.addGeom(geom)
    return node


def make_pitched_slab(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    width: float,
    thickness: float,
    *,
    end0_along: tuple[float, float] | None = None,
    end1_along: tuple[float, float] | None = None,
) -> GeomNode:
    """World-space road slab along a centreline with vertical thickness.

    ``z0`` / ``z1`` are slab-centre heights. Optional ``end*_along`` sets that
    end's edge direction in XY (miter); default is square to the centreline.
    Place the node at the origin — corners are already in world coordinates.
    """
    if width <= 0.0 or thickness <= 0.0:
        raise ValueError("pitched slab dimensions must be positive")
    dx = x1 - x0
    dy = y1 - y0
    length = math.hypot(dx, dy)
    if length < 1e-6:
        raise ValueError("pitched slab centreline must have length")
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    hw = width / 2.0
    ht = thickness / 2.0

    def unit(vec: tuple[float, float]) -> tuple[float, float]:
        vx, vy = vec
        mag = math.hypot(vx, vy) or 1.0
        return (vx / mag, vy / mag)

    def rail_hit(
        side: float,
        end_x: float,
        end_y: float,
        along: tuple[float, float] | None,
    ) -> tuple[float, float]:
        ox = x0 + side * hw * nx
        oy = y0 + side * hw * ny
        if along is None:
            return (end_x + side * hw * nx, end_y + side * hw * ny)
        ex, ey = unit(along)
        cross = ux * ey - uy * ex
        if abs(cross) < 1e-8:
            return (end_x + side * hw * nx, end_y + side * hw * ny)
        t = ((end_x - ox) * ey - (end_y - oy) * ex) / cross
        return (ox + t * ux, oy + t * uy)

    def corner_z(cx: float, cy: float) -> float:
        along = (cx - x0) * ux + (cy - y0) * uy
        t = max(0.0, min(1.0, along / length))
        return (z0 + (z1 - z0) * t) + ht

    # CCW from above: start-left, start-right, end-right, end-left.
    sl = rail_hit(1.0, x0, y0, end0_along)
    sr = rail_hit(-1.0, x0, y0, end0_along)
    er = rail_hit(-1.0, x1, y1, end1_along)
    el = rail_hit(1.0, x1, y1, end1_along)
    top = (
        (sl[0], sl[1], corner_z(*sl)),
        (sr[0], sr[1], corner_z(*sr)),
        (er[0], er[1], corner_z(*er)),
        (el[0], el[1], corner_z(*el)),
    )
    bot = tuple((x, y, z - thickness) for x, y, z in top)
    top_n = face_normal(top[0], top[1], top[2])
    bot_n = (-top_n[0], -top_n[1], -top_n[2])

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("pitched_slab", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_face(
        corners: tuple[tuple[float, float, float], ...],
        nrm: tuple[float, float, float],
    ) -> None:
        base = vertex.getWriteRow()
        for corner in corners:
            vertex.addData3(*corner)
            normal.addData3(*nrm)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    add_face(top, top_n)
    add_face((bot[0], bot[3], bot[2], bot[1]), bot_n)

    def add_wall(
        a: tuple[float, float, float],
        b: tuple[float, float, float],
        c: tuple[float, float, float],
        d: tuple[float, float, float],
    ) -> None:
        add_face((a, b, c, d), face_normal(a, b, c))

    add_wall(bot[0], bot[1], top[1], top[0])
    add_wall(bot[1], bot[2], top[2], top[1])
    add_wall(bot[2], bot[3], top[3], top[2])
    add_wall(bot[3], bot[0], top[0], top[3])

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("pitched_slab")
    node.addGeom(geom)
    return node


def make_rhombus_slab(
    vertices: tuple[tuple[float, float], ...],
    thickness: float,
) -> GeomNode:
    """Flat slab whose top outline is the XY polygon ``vertices`` (CCW)."""
    if len(vertices) < 3:
        raise ValueError("rhombus slab needs at least 3 vertices")
    hz = thickness / 2.0
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("rhombus_slab", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    # Ensure CCW in XY so the top deck faces +Z under right-hand winding.
    area = 0.0
    count = len(vertices)
    for index in range(count):
        x0, y0 = vertices[index]
        x1, y1 = vertices[(index + 1) % count]
        area += x0 * y1 - x1 * y0
    ordered = vertices if area > 0 else tuple(reversed(vertices))

    # Top face (normal +Z), fan from vertex 0.
    top_base = vertex.getWriteRow()
    for x, y in ordered:
        vertex.addData3(x, y, hz)
        normal.addData3(0.0, 0.0, 1.0)
    for index in range(1, len(ordered) - 1):
        tris.addVertices(top_base, top_base + index, top_base + index + 1)

    # Bottom face (normal -Z), opposite winding.
    bot_base = vertex.getWriteRow()
    for x, y in ordered:
        vertex.addData3(x, y, -hz)
        normal.addData3(0.0, 0.0, -1.0)
    for index in range(1, len(ordered) - 1):
        tris.addVertices(bot_base, bot_base + index + 1, bot_base + index)

    # Side walls (outward for a CCW polygon).
    for index in range(count):
        x0, y0 = ordered[index]
        x1, y1 = ordered[(index + 1) % count]
        edge_x, edge_y = x1 - x0, y1 - y0
        length = math.hypot(edge_x, edge_y) or 1.0
        nx, ny = edge_y / length, -edge_x / length
        base = vertex.getWriteRow()
        for corner in (
            (x0, y0, -hz),
            (x1, y1, -hz),
            (x1, y1, hz),
            (x0, y0, hz),
        ):
            vertex.addData3(*corner)
            normal.addData3(nx, ny, 0.0)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("rhombus_slab")
    node.addGeom(geom)
    return node


def make_box(
    sx: float,
    sy: float,
    sz: float,
    top: bool = True,
    bottom: bool = True,
) -> GeomNode:
    """Closed box centred on the origin, with a flat outward normal on each face."""
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    # Four corners per face, wound counter-clockwise when seen from outside.
    faces = [
        ((hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz), (hx, -hy, hz), (1.0, 0.0, 0.0)),
        ((-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz), (-hx, hy, -hz), (-1.0, 0.0, 0.0)),
        ((hx, hy, -hz), (-hx, hy, -hz), (-hx, hy, hz), (hx, hy, hz), (0.0, 1.0, 0.0)),
        ((-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz), (0.0, -1.0, 0.0)),
    ]
    if top:
        faces.append(
            ((-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz), (0.0, 0.0, 1.0))
        )
    if bottom:
        faces.append(
            ((-hx, hy, -hz), (hx, hy, -hz), (hx, -hy, -hz), (-hx, -hy, -hz), (0.0, 0.0, -1.0))
        )

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("box", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    for corners in faces:
        nx, ny, nz = corners[4]
        base = vertex.getWriteRow()
        for corner in corners[:4]:
            vertex.addData3(*corner)
            normal.addData3(nx, ny, nz)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("box")
    node.addGeom(geom)
    return node


# Shared box Geoms. Keyed by size and which caps are present.
BOX_TEMPLATES: dict[tuple[float, float, float, bool, bool], NodePath] = {}
# Chamfered floor slabs (cut corners). Keyed by size + chamfer + vertical tints.
CHAMFER_BOX_TEMPLATES: dict[
    tuple[float, float, float, float, tuple[float, float, float], tuple[float, float, float]],
    NodePath,
] = {}
# Wheel cylinders (axis +Y). Keyed by radius, length, segments.
CYLINDER_TEMPLATES: dict[tuple[float, float, int], NodePath] = {}
# Vertical cylinders (axis +Z). Keyed by radius, height, segments + tints.
Z_CYLINDER_TEMPLATES: dict[
    tuple[float, float, int, tuple[float, float, float], tuple[float, float, float]],
    NodePath,
] = {}
# Cones / spires. Keyed by radius, height, segments.
CONE_TEMPLATES: dict[tuple[float, float, int], NodePath] = {}
# Equilateral triangular prisms. Keyed by side, height + tints.
TRI_PRISM_TEMPLATES: dict[
    tuple[float, float, tuple[float, float, float], tuple[float, float, float]],
    NodePath,
] = {}
# Equilateral triangular pyramids. Keyed by side, height.
TRI_PYRAMID_TEMPLATES: dict[tuple[float, float], NodePath] = {}
# Flattened factory buildings. Keyed by plan, height, and bottom z.
FACTORY_TEMPLATES: dict[tuple[float, float, float, float], NodePath] = {}
# Soft contact-shadow quads. Keyed by size, alpha, feather.
SHADOW_QUAD_TEMPLATES: dict[tuple[float, float, float, float], NodePath] = {}
# Soft contact-shadow discs. Keyed by radius, alpha, segments.
SHADOW_DISC_TEMPLATES: dict[tuple[float, float, int], NodePath] = {}
# Flattened car mesh. Copied once per scene.
CAR_TEMPLATE: NodePath | None = None
CPD_CRUISER_TEMPLATE: NodePath | None = None
TREE_TEMPLATE: NodePath | None = None
STREETLIGHT_TEMPLATE: NodePath | None = None


def sky_horizon_fog_color(
    horizon_cool: tuple[float, float, float],
    horizon_warm: tuple[float, float, float],
    glow_strength: float,
) -> tuple[float, float, float]:
    """Average horizon RGB so scene fog blends into the sky dome wash.

    Mirrors ``make_sky_dome`` horizon shading averaged over azimuth: the
    sun-side weight ``(0.5 + 0.5 cos φ)²`` has mean ``0.375``.
    """
    sun_avg = 0.375
    hz = (
        horizon_cool[0] + (horizon_warm[0] - horizon_cool[0]) * sun_avg,
        horizon_cool[1] + (horizon_warm[1] - horizon_cool[1]) * sun_avg,
        horizon_cool[2] + (horizon_warm[2] - horizon_cool[2]) * sun_avg,
    )
    glow = sun_avg * glow_strength
    return (
        min(1.0, hz[0] + glow),
        min(1.0, hz[1] + glow * 0.85),
        min(1.0, hz[2] + glow * 0.45),
    )


def make_sky_dome(
    radius: float = 4000.0,
    *,
    rings: int = 6,
    sectors: int = 16,
    zenith: tuple[float, float, float] = (0.22, 0.42, 0.78),
    horizon_cool: tuple[float, float, float] = (0.62, 0.72, 0.86),
    horizon_warm: tuple[float, float, float] = (0.92, 0.82, 0.68),
    sun_phi_deg: float = 38.0,
    glow_strength: float = 0.18,
) -> GeomNode:
    """Upper hemisphere with a zenith→horizon colour wash (no textures).

    Horizon warms toward the sun azimuth so the dome reads as daylight, not a
    flat fill. Cheap: vertex colours only, no textures or shaders. An extra
    ring near ``θ ≈ 0.485π`` densifies the horizon blend for fog matching.
    """
    sun_phi = math.radians(sun_phi_deg)
    fmt = GeomVertexFormat.getV3c4()
    vdata = GeomVertexData("sky", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    color = GeomVertexWriter(vdata, "color")
    tris = GeomTriangles(Geom.UHStatic)

    def vert(theta: float, phi: float) -> int:
        # theta: 0 at +Z zenith … π/2 at horizon. phi around Y-up cylinder.
        st = math.sin(theta)
        x = radius * st * math.cos(phi)
        y = radius * st * math.sin(phi)
        z = radius * math.cos(theta)
        # Ease toward the horizon so mid-sky stays richer blue.
        t = theta / (0.5 * math.pi)
        t = t * t * (3.0 - 2.0 * t)
        # 0..1 how aligned this azimuth is with the sun (cos falloff).
        sun = 0.5 + 0.5 * math.cos(phi - sun_phi)
        sun = sun * sun
        hz = (
            horizon_cool[0] + (horizon_warm[0] - horizon_cool[0]) * sun,
            horizon_cool[1] + (horizon_warm[1] - horizon_cool[1]) * sun,
            horizon_cool[2] + (horizon_warm[2] - horizon_cool[2]) * sun,
        )
        # Soft sun glow near the horizon on the warm side.
        glow = sun * t * t * glow_strength
        row = vertex.getWriteRow()
        vertex.addData3(x, y, z)
        color.addData4(
            min(1.0, zenith[0] + (hz[0] - zenith[0]) * t + glow),
            min(1.0, zenith[1] + (hz[1] - zenith[1]) * t + glow * 0.85),
            min(1.0, zenith[2] + (hz[2] - zenith[2]) * t + glow * 0.45),
            1.0,
        )
        return row

    # Uniform rings plus a denser horizon blend ring just above the rim.
    thetas = [(0.5 * math.pi) * (ring / rings) for ring in range(rings + 1)]
    horizon_blend = 0.485 * math.pi
    if all(abs(theta - horizon_blend) > 1e-4 for theta in thetas):
        thetas.append(horizon_blend)
        thetas.sort()

    rows: list[list[int]] = []
    for theta in thetas:
        row_idx = [
            vert(theta, (2.0 * math.pi) * (s / sectors))
            for s in range(sectors)
        ]
        rows.append(row_idx)

    for ring in range(len(rows) - 1):
        for s in range(sectors):
            s1 = (s + 1) % sectors
            a = rows[ring][s]
            b = rows[ring][s1]
            c = rows[ring + 1][s1]
            d = rows[ring + 1][s]
            # Inward-facing so the camera inside sees the wash.
            tris.addVertices(a, d, c)
            tris.addVertices(a, c, b)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("sky")
    node.addGeom(geom)
    return node


# Flattened street-tree variants (foliage colour / crown shape).
TREE_TEMPLATES: dict[int, NodePath] = {}
# Flattened house variants. Keyed by (variant, brick lightness).
HOUSE_TEMPLATES: dict[tuple[int, float], NodePath] = {}


def tree_template(variant: int = 0) -> NodePath:
    """Simple street tree: trunk + stacked canopy. Flattened for copyTo.

    Five variants: three greens, a wide oak multi-lobe crown, and autumn gold.
    """
    key = variant % 5
    cached = TREE_TEMPLATES.get(key)
    if cached is not None:
        return cached
    root = NodePath(f"tree-{key}")
    trunk = z_cylinder_instance(root, 0.12, 1.5, segments=6)
    trunk.setPos(0.0, 0.0, 0.75)
    trunk.setMaterial(bark_material(), 1)
    leaf = foliage_material(key)
    # Cone + disc canopy — reads as a tree, not stacked crates.
    if key == 0:
        disc = z_cylinder_instance(root, 0.85, 0.55, segments=10)
        disc.setPos(0.0, 0.0, 1.85)
        disc.setMaterial(leaf, 1)
        cone = cone_instance(root, 0.95, 1.4, segments=10)
        cone.setPos(0.0, 0.0, 2.05)
        cone.setMaterial(leaf, 1)
    elif key == 1:
        disc = z_cylinder_instance(root, 0.7, 0.7, segments=10)
        disc.setPos(0.0, 0.0, 2.0)
        disc.setMaterial(leaf, 1)
        disc2 = z_cylinder_instance(root, 0.5, 0.55, segments=8)
        disc2.setPos(0.0, 0.0, 2.55)
        disc2.setMaterial(leaf, 1)
    elif key == 2:
        cone = cone_instance(root, 1.05, 1.8, segments=10)
        cone.setPos(0.0, 0.0, 1.7)
        cone.setMaterial(leaf, 1)
    elif key == 3:
        # Wider oak-style multi-sphere crown.
        for rx, ry, rz, rad, hz in (
            (0.0, 0.0, 2.05, 1.05, 0.85),
            (0.55, 0.2, 2.15, 0.7, 0.65),
            (-0.5, -0.15, 2.0, 0.65, 0.6),
            (0.15, -0.55, 2.25, 0.55, 0.55),
            (-0.1, 0.5, 2.35, 0.5, 0.5),
        ):
            lobe = z_cylinder_instance(root, rad, hz, segments=8)
            lobe.setPos(rx, ry, rz)
            lobe.setMaterial(leaf, 1)
    else:
        # Autumn-gold foliage on a full rounded crown.
        disc = z_cylinder_instance(root, 0.95, 0.7, segments=10)
        disc.setPos(0.0, 0.0, 1.95)
        disc.setMaterial(leaf, 1)
        disc2 = z_cylinder_instance(root, 0.7, 0.55, segments=8)
        disc2.setPos(0.25, -0.15, 2.45)
        disc2.setMaterial(leaf, 1)
        cone = cone_instance(root, 0.85, 1.1, segments=10)
        cone.setPos(0.0, 0.0, 2.15)
        cone.setMaterial(leaf, 1)
    shadow_r = 1.55 if key == 3 else 1.25
    shadow = round_shadow_instance(root, radius=shadow_r, alpha=0.35)
    shadow.setPos(0.0, 0.0, 0.02)
    root.flattenStrong()
    TREE_TEMPLATES[key] = root
    global TREE_TEMPLATE
    if key == 0:
        TREE_TEMPLATE = root
    return root


def streetlight_template() -> NodePath:
    """Cobra streetlight: pole + angled mast + warm emissive lens. Flattened."""
    global STREETLIGHT_TEMPLATE
    if STREETLIGHT_TEMPLATE is not None:
        return STREETLIGHT_TEMPLATE

    root = NodePath("streetlight")
    static = root.attachNewNode("static")
    pole_mat = signal_material("pole")

    # Slender vertical pole; origin at the base.
    pole = z_cylinder_instance(static, 0.05, 4.6, segments=6)
    pole.setPos(0.0, 0.0, 2.3)
    pole.setMaterial(pole_mat, 1)

    # Angled mast arm reaches 1.3 units over the roadway (+X local).
    arm = box_instance(static, 1.3, 0.07, 0.07)
    arm.setPos(0.62, 0.0, 4.5)
    arm.setP(-12.0)
    arm.setMaterial(pole_mat, 1)

    # Luminaire head at the tip.
    head = box_instance(static, 0.32, 0.2, 0.12)
    head.setPos(1.22, 0.0, 4.32)
    head.setMaterial(pole_mat, 1)
    static.flattenStrong()

    # Downward-facing warm lens stays unflattened so setLightOff sticks.
    lens = box_instance(root, 0.24, 0.14, 0.04)
    lens.setName("lens")
    lens.setPos(1.22, 0.0, 4.24)
    lens.setMaterial(_emissive_rgba((1.0, 0.88, 0.65), strength=1.2), 1)
    lens.setLightOff(1)

    STREETLIGHT_TEMPLATE = root
    return root


def _polyline_miters(
    points: Sequence[tuple[float, float]],
    max_miter_ratio: float = 2.85,
) -> list[tuple[float, float, float]]:
    """Per-vertex left-hand unit normal ``(nx, ny)`` and miter ``scale``.

    Endpoints use the adjacent segment normal with ``scale = 1``. Interior
    joints use the unit bisector of the incoming/outgoing left normals, scaled
    so offset width stays true without unbounded spikes at acute bends.
    """
    n = len(points)
    if n == 0:
        return []
    if n == 1:
        return [(0.0, 1.0, 1.0)]

    def seg_left_normal(
        a: tuple[float, float], b: tuple[float, float]
    ) -> tuple[float, float]:
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        length = math.hypot(dx, dy) or 1.0
        tx, ty = dx / length, dy / length
        return (-ty, tx)

    out: list[tuple[float, float, float]] = []
    for i in range(n):
        if i == 0:
            nx, ny = seg_left_normal(points[0], points[1])
            out.append((nx, ny, 1.0))
            continue
        if i == n - 1:
            nx, ny = seg_left_normal(points[n - 2], points[n - 1])
            out.append((nx, ny, 1.0))
            continue
        n0 = seg_left_normal(points[i - 1], points[i])
        n1 = seg_left_normal(points[i], points[i + 1])
        bx, by = n0[0] + n1[0], n0[1] + n1[1]
        blen = math.hypot(bx, by)
        if blen < 1e-8:
            # Near-180° reversal — bisector vanishes; keep outgoing normal.
            out.append((n1[0], n1[1], 1.0))
            continue
        mx, my = bx / blen, by / blen
        dot = mx * n1[0] + my * n1[1]
        scale = 1.0 / max(dot, 1.0 / max_miter_ratio)
        out.append((mx, my, scale))
    return out


def offset_polyline(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    offset: float,
) -> list[tuple[float, float]]:
    """Shift a centreline left (positive) / right (negative) of travel."""
    if len(points) < 2:
        return list(points)
    out: list[tuple[float, float]] = []
    for (x, y), (nx, ny, scale) in zip(points, _polyline_miters(points)):
        out.append((x + nx * offset * scale, y + ny * offset * scale))
    return out


def _seg_intersection(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[float, float] | None:
    """Proper intersection of segments AB and CD, or None."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    abx, aby = bx - ax, by - ay
    cdx, cdy = dx - cx, dy - cy
    den = abx * cdy - aby * cdx
    if abs(den) < 1e-9:
        return None
    t = ((cx - ax) * cdy - (cy - ay) * cdx) / den
    u = ((cx - ax) * aby - (cy - ay) * abx) / den
    if t < 0.0 or t > 1.0 or u < 0.0 or u > 1.0:
        return None
    return (ax + t * abx, ay + t * aby)


def arterial_crossings(
    arterials: list[dict],
) -> dict[str, list[tuple[float, float]]]:
    """Map each arterial name to world-space crossings with other arterials."""
    gaps = arterial_crossing_gaps(arterials)
    return {name: [(x, y) for x, y, _radius in discs] for name, discs in gaps.items()}


def _polyline_length(pts: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(pts) - 1):
        total += math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
    return total


def _dist2_point_segment(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> tuple[float, float, float]:
    """Return ``(dist2, qx, qy)`` for the closest point on segment AB to P."""
    abx = bx - ax
    aby = by - ay
    denom = abx * abx + aby * aby
    if denom < 1e-12:
        return (px - ax) * (px - ax) + (py - ay) * (py - ay), ax, ay
    t = ((px - ax) * abx + (py - ay) * aby) / denom
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    qx = ax + abx * t
    qy = ay + aby * t
    dx = px - qx
    dy = py - qy
    return dx * dx + dy * dy, qx, qy


def _seg_unit(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length = math.hypot(dx, dy) or 1.0
    return dx / length, dy / length


def _crossing_clear_radius(
    own_w: float,
    other_w: float,
    sin_angle: float,
) -> float:
    """Median/mark opening radius that clears the other ribbon at this angle.

    Shallow crossings (Fraser Hwy × 88 Ave) need a much larger disc than a
    right-angle junction so barriers don't clip through the skewed pad.
    """
    sin_a = max(0.22, min(1.0, abs(sin_angle)))
    # Pad scales with ribbon width so thin 2× roads don't open huge voids.
    pad = max(0.12, max(own_w, other_w) * 0.55)
    return (other_w * 0.5) / sin_a + own_w * 0.35 + pad


def _arms_for_arterial_at(
    pts: list[tuple[float, float]],
    width: float,
    jx: float,
    jy: float,
) -> list[tuple[float, float]]:
    """Outward unit arms along ``pts`` at junction (jx, jy)."""
    if len(pts) < 2:
        return []
    tip = max(0.45, width * 0.9)
    tip2 = (tip * 2.5) ** 2
    best = None
    for i in range(len(pts) - 1):
        d2, qx, qy = _dist2_point_segment(
            jx, jy, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]
        )
        if best is None or d2 < best[0]:
            best = (d2, i, qx, qy)
    if best is None or best[0] > tip2:
        return []
    _d2, i, qx, qy = best
    ux, uy = _seg_unit(pts[i], pts[i + 1])
    along = 0.0
    for k in range(i):
        along += math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
    along += math.hypot(qx - pts[i][0], qy - pts[i][1])
    total = _polyline_length(pts)
    if along < tip:
        return [(ux, uy)]
    if total - along < tip:
        return [(-ux, -uy)]
    return [(ux, uy), (-ux, -uy)]


def _dedup_arm_dirs(
    arms: list[tuple[float, float]], *, tol_deg: float = 38.0
) -> list[tuple[float, float]]:
    """Collapse near-duplicate outward directions."""
    if not arms:
        return []
    cos_tol = math.cos(math.radians(tol_deg))
    out: list[tuple[float, float]] = []
    for ox, oy in arms:
        length = math.hypot(ox, oy) or 1.0
        ox, oy = ox / length, oy / length
        if any(ax * ox + ay * oy >= cos_tol for ax, ay in out):
            continue
        out.append((ox, oy))
    return out


# Segment record: arterial index, segment index, endpoints, unit tangent.
_Seg = tuple[int, int, float, float, float, float, float, float]


def _arterial_segment_index(
    arterials: list[dict],
    *,
    cell: float = 40.0,
) -> tuple[
    list[tuple[str, float, list[tuple[float, float]]]],
    list[_Seg],
    dict[tuple[int, int], list[int]],
    float,
]:
    """Build named arterials, flat segment list, and a spatial hash of segments."""
    routes: list[tuple[str, float, list[tuple[float, float]]]] = []
    segs: list[_Seg] = []
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for ai, arterial in enumerate(arterials):
        name = str(arterial.get("name", ""))
        pts = list(arterial.get("points") or ())
        width = float(arterial.get("width") or 0.0)
        routes.append((name, width, pts))
        if len(pts) < 2 or not name:
            continue
        for si in range(len(pts) - 1):
            ax, ay = pts[si]
            bx, by = pts[si + 1]
            ux, uy = _seg_unit(pts[si], pts[si + 1])
            idx = len(segs)
            segs.append((ai, si, ax, ay, bx, by, ux, uy))
            i0 = int(math.floor(min(ax, bx) / cell))
            i1 = int(math.floor(max(ax, bx) / cell))
            j0 = int(math.floor(min(ay, by) / cell))
            j1 = int(math.floor(max(ay, by) / cell))
            for ci in range(i0, i1 + 1):
                for cj in range(j0, j1 + 1):
                    grid[(ci, cj)].append(idx)
    return routes, segs, grid, cell


def _nearby_segment_ids(
    grid: dict[tuple[int, int], list[int]],
    cell: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    pad: float = 0.0,
) -> list[int]:
    """Unique segment indices whose cells overlap the padded AABB."""
    i0 = int(math.floor((min(x0, x1) - pad) / cell))
    i1 = int(math.floor((max(x0, x1) + pad) / cell))
    j0 = int(math.floor((min(y0, y1) - pad) / cell))
    j1 = int(math.floor((max(y0, y1) + pad) / cell))
    seen: set[int] = set()
    out: list[int] = []
    for ci in range(i0, i1 + 1):
        for cj in range(j0, j1 + 1):
            for idx in grid.get((ci, cj), ()):
                if idx not in seen:
                    seen.add(idx)
                    out.append(idx)
    return out


def _iter_arterial_pair_hits(
    arterials: list[dict],
) -> list[tuple[str, str, float, float, float, float, float]]:
    """Crossings and T-tips as ``(a, b, x, y, a_w, b_w, sin_angle)``.

    Dense Chaikin polylines make naive segment×segment scans take minutes; a
    spatial hash keeps this near-linear in total segment count.
    """
    routes, segs, grid, cell = _arterial_segment_index(arterials)
    hits: list[tuple[str, str, float, float, float, float, float]] = []
    # Pairs that already have a proper segment intersection (skip tip snap).
    crossed: set[tuple[int, int]] = set()

    for idx, (ai, _si, ax, ay, bx, by, aux, auy) in enumerate(segs):
        a_name, a_w, _a_pts = routes[ai]
        for other in _nearby_segment_ids(grid, cell, ax, ay, bx, by):
            if other <= idx:
                continue
            bi, _sj, cx, cy, dx, dy, bux, buy = segs[other]
            if bi == ai:
                continue
            hit = _seg_intersection((ax, ay), (bx, by), (cx, cy), (dx, dy))
            if hit is None:
                continue
            b_name, b_w, _b_pts = routes[bi]
            pair = (ai, bi) if ai < bi else (bi, ai)
            crossed.add(pair)
            sin_a = abs(aux * buy - auy * bux)
            hits.append((a_name, b_name, hit[0], hit[1], a_w, b_w, sin_a))

    # T-tips / near-miss ends: snap each endpoint onto nearby foreign segments.
    for ai, (a_name, a_w, a_pts) in enumerate(routes):
        if len(a_pts) < 2 or not a_name:
            continue
        query_pad = max(2.5, 0.35 * a_w) + 8.0
        for tip_i, tip in ((0, a_pts[0]), (-1, a_pts[-1])):
            best_by_road: dict[int, tuple[float, float, float, int]] = {}
            for other in _nearby_segment_ids(
                grid, cell, tip[0], tip[1], tip[0], tip[1], pad=query_pad
            ):
                bi, sj, cx, cy, dx, dy, _bux, _buy = segs[other]
                if bi == ai:
                    continue
                pair = (ai, bi) if ai < bi else (bi, ai)
                if pair in crossed:
                    continue
                _b_name, b_w, _b_pts = routes[bi]
                tip_tol = max(2.5, 0.35 * max(a_w, b_w))
                d2, qx, qy = _dist2_point_segment(tip[0], tip[1], cx, cy, dx, dy)
                if d2 > tip_tol * tip_tol:
                    continue
                prev = best_by_road.get(bi)
                if prev is None or d2 < prev[0]:
                    best_by_road[bi] = (d2, qx, qy, sj)
            if tip_i == 0:
                aux, auy = _seg_unit(a_pts[0], a_pts[1])
            else:
                aux, auy = _seg_unit(a_pts[-2], a_pts[-1])
            for bi, (_d2, qx, qy, sj) in best_by_road.items():
                b_name, b_w, b_pts = routes[bi]
                bux, buy = _seg_unit(b_pts[sj], b_pts[sj + 1])
                hits.append(
                    (a_name, b_name, qx, qy, a_w, b_w, abs(aux * buy - auy * bux))
                )
    return hits


def _gaps_from_pair_hits(
    arterials: list[dict],
    pair_hits: list[tuple[str, str, float, float, float, float, float]],
) -> dict[str, list[tuple[float, float, float]]]:
    hits: dict[str, list[tuple[float, float, float]]] = {
        str(a.get("name", "")): [] for a in arterials
    }

    def add_hit(
        name: str, x: float, y: float, radius: float, *, merge: float = 4.0
    ) -> None:
        bucket = hits[name]
        for i, (hx, hy, hr) in enumerate(bucket):
            if (hx - x) * (hx - x) + (hy - y) * (hy - y) <= merge * merge:
                bucket[i] = (0.5 * (hx + x), 0.5 * (hy + y), max(hr, radius))
                return
        bucket.append((x, y, radius))

    for a_name, b_name, x, y, a_w, b_w, sin_a in pair_hits:
        add_hit(a_name, x, y, _crossing_clear_radius(a_w, b_w, sin_a))
        add_hit(b_name, x, y, _crossing_clear_radius(b_w, a_w, sin_a))
    return hits


def _junctions_from_pair_hits(
    arterials: list[dict],
    pair_hits: list[tuple[str, str, float, float, float, float, float]],
    *,
    merge: float = 8.0,
) -> list[dict]:
    raw = [
        (x, y, a_name, b_name)
        for a_name, b_name, x, y, _a_w, _b_w, _sin in pair_hits
    ]
    merge2 = merge * merge
    clusters: list[dict] = []
    for x, y, a_name, b_name in raw:
        matched = None
        for cluster in clusters:
            dx = cluster["x"] - x
            dy = cluster["y"] - y
            if dx * dx + dy * dy <= merge2:
                matched = cluster
                break
        if matched is None:
            clusters.append(
                {"x": x, "y": y, "n": 1.0, "roads": {a_name, b_name}}
            )
            continue
        n = matched["n"] + 1.0
        matched["x"] = (matched["x"] * matched["n"] + x) / n
        matched["y"] = (matched["y"] * matched["n"] + y) / n
        matched["n"] = n
        matched["roads"].add(a_name)
        matched["roads"].add(b_name)

    by_name = {
        str(a.get("name", "")): a
        for a in arterials
        if str(a.get("name", ""))
    }
    junctions: list[dict] = []
    for cluster in clusters:
        jx = float(cluster["x"])
        jy = float(cluster["y"])
        roads = frozenset(cluster["roads"])
        arms: list[tuple[float, float]] = []
        max_w = 0.0
        for name in roads:
            arterial = by_name.get(name)
            if arterial is None:
                continue
            pts = list(arterial.get("points") or ())
            width = float(arterial.get("width") or 0.0)
            max_w = max(max_w, width)
            arms.extend(_arms_for_arterial_at(pts, width, jx, jy))
        arms = _dedup_arm_dirs(arms)
        if len(arms) not in (3, 4):
            continue
        junctions.append(
            {
                "x": jx,
                "y": jy,
                "roads": roads,
                "arms": arms,
                "half": max(4.0, max_w * 0.55),
            }
        )
    return junctions


def arterial_topology(
    arterials: list[dict],
    *,
    merge: float = 8.0,
) -> tuple[dict[str, list[tuple[float, float, float]]], list[dict]]:
    """Crossing gap discs and 3-/4-way junctions from one spatial pass."""
    pair_hits = _iter_arterial_pair_hits(arterials)
    return (
        _gaps_from_pair_hits(arterials, pair_hits),
        _junctions_from_pair_hits(arterials, pair_hits, merge=merge),
    )


def arterial_junctions(
    arterials: list[dict],
    *,
    merge: float = 8.0,
) -> list[dict]:
    """3-/4-way arterial junctions with outward arm directions.

    Each entry: ``x``, ``y``, ``roads`` (frozenset), ``arms`` (outward unit
    vectors), ``half`` (intersection half-size for mast placement).
    """
    return arterial_topology(arterials, merge=merge)[1]


def arterial_crossing_gaps(
    arterials: list[dict],
) -> dict[str, list[tuple[float, float, float]]]:
    """Map each arterial to ``(x, y, clear_radius)`` discs at crossings / T-tips.

    ``clear_radius`` already accounts for both paved widths and the crossing
    angle — use it directly for median / mark gaps (add edge offset for fences).
    """
    return arterial_topology(arterials)[0]


def _point_in_gaps(
    x: float,
    y: float,
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
) -> bool:
    # Strict interior so circle-boundary cut points stay outside the gap.
    for gx, gy, radius in gaps:
        if radius <= 0.0:
            continue
        dx = x - gx
        dy = y - gy
        if dx * dx + dy * dy < radius * radius:
            return True
    return False


def _segment_gap_exit_points(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
) -> list[tuple[float, float, float]]:
    """``(t, x, y)`` where AB crosses a gap circle, sorted along the segment."""
    hits: list[tuple[float, float, float]] = []
    dx = bx - ax
    dy = by - ay
    aa = dx * dx + dy * dy
    if aa < 1e-12:
        return hits
    for gx, gy, radius in gaps:
        if radius <= 0.0:
            continue
        fx = ax - gx
        fy = ay - gy
        bb = 2.0 * (fx * dx + fy * dy)
        cc = fx * fx + fy * fy - radius * radius
        disc = bb * bb - 4.0 * aa * cc
        if disc < 0.0:
            continue
        root = math.sqrt(disc)
        for sign in (-1.0, 1.0):
            t = (-bb + sign * root) / (2.0 * aa)
            if 0.0 < t < 1.0:
                x = ax + dx * t
                y = ay + dy * t
                # Nudge onto the outside of the disc so float error doesn't
                # classify the cut vertex as interior (which drops a piece).
                fx, fy = x - gx, y - gy
                fl = math.hypot(fx, fy) or 1.0
                pad = max(1e-4, radius * 1e-4)
                x = gx + fx / fl * (radius + pad)
                y = gy + fy / fl * (radius + pad)
                hits.append((t, x, y))
    hits.sort(key=lambda item: item[0])
    # Dedup near-identical crossings from overlapping discs.
    out: list[tuple[float, float, float]] = []
    for t, x, y in hits:
        if out and abs(t - out[-1][0]) < 1e-5:
            continue
        out.append((t, x, y))
    return out


def split_polyline_around_gaps(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
) -> list[list[tuple[float, float]]]:
    """Split a polyline into runs that stay outside circular gaps.

    Cuts segments at the exact gap radii so openings stay square to the
    intersection pad instead of depending on sample spacing.
    """
    pts = list(points)
    if len(pts) < 2:
        return []
    active = [(gx, gy, r) for gx, gy, r in gaps if r > 0.0]
    if not active:
        return [pts]

    # Original vertices + circle crossings. Boundary hits are kept as piece ends.
    dense: list[tuple[float, float]] = [pts[0]]
    for i in range(len(pts) - 1):
        a = pts[i]
        b = pts[i + 1]
        for _t, x, y in _segment_gap_exit_points(a[0], a[1], b[0], b[1], active):
            dense.append((x, y))
        dense.append(b)

    pieces: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []

    def flush() -> None:
        nonlocal current
        if len(current) >= 2:
            pieces.append(current)
        current = []

    def emit(p: tuple[float, float]) -> None:
        if current and abs(current[-1][0] - p[0]) < 1e-9 and abs(current[-1][1] - p[1]) < 1e-9:
            return
        current.append(p)

    for i, p in enumerate(dense):
        if _point_in_gaps(p[0], p[1], active):
            flush()
            continue
        if current:
            prev = current[-1]
            mx = 0.5 * (prev[0] + p[0])
            my = 0.5 * (prev[1] + p[1])
            # Two boundary hits of the same disc are both "outside" — break
            # the span when the midpoint still sits inside the gap.
            if _point_in_gaps(mx, my, active):
                flush()
        emit(p)
    flush()
    return pieces


def split_polyline_around_points(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    gaps: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    radius: float,
) -> list[list[tuple[float, float]]]:
    """Split a polyline into runs that stay outside circular gaps."""
    discs = [(gx, gy, radius) for gx, gy in gaps]
    return split_polyline_around_gaps(points, discs)


def make_highway_ribbon(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    width: float,
    thickness: float,
) -> GeomNode:
    """Continuous road ribbon following a centreline polyline in XY.

    Builds a capped prism whose left/right edges track the path, so bends read
    as smooth curves instead of abutting rectangular slabs.
    """
    if len(points) < 2:
        raise ValueError("ribbon needs at least two centreline points")
    if width <= 0.0 or thickness <= 0.0:
        raise ValueError("ribbon width/thickness must be positive")

    miters = _polyline_miters(points)
    half = width / 2.0
    hz = thickness / 2.0
    left: list[tuple[float, float]] = []
    right: list[tuple[float, float]] = []
    for (x, y), (nx, ny, scale) in zip(points, miters):
        ox, oy = nx * half * scale, ny * half * scale
        left.append((x + ox, y + oy))
        right.append((x - ox, y - oy))

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("highway_ribbon", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    n = len(points)

    def add_pair(side: list[tuple[float, float]], z: float, nz: float) -> int:
        base = vertex.getWriteRow()
        for x, y in side:
            vertex.addData3(x, y, z)
            normal.addData3(0.0, 0.0, nz)
        return base

    # Top deck (left→right strips).
    top_l = add_pair(left, hz, 1.0)
    top_r = add_pair(right, hz, 1.0)
    for i in range(n - 1):
        tris.addVertices(top_l + i, top_r + i, top_r + i + 1)
        tris.addVertices(top_l + i, top_r + i + 1, top_l + i + 1)

    # Bottom deck.
    bot_l = add_pair(left, -hz, -1.0)
    bot_r = add_pair(right, -hz, -1.0)
    for i in range(n - 1):
        tris.addVertices(bot_l + i, bot_r + i + 1, bot_r + i)
        tris.addVertices(bot_l + i, bot_l + i + 1, bot_r + i + 1)

    def add_side_wall(
        edge: list[tuple[float, float]], outward: bool
    ) -> None:
        # One wall quad per centreline segment with that segment's outward
        # normal — shared vertex normals at miters would flip under BFC.
        for i in range(n - 1):
            x0, y0 = edge[i]
            x1, y1 = edge[i + 1]
            dx, dy = x1 - x0, y1 - y0
            length = math.hypot(dx, dy) or 1.0
            tx, ty = dx / length, dy / length
            nx, ny = (-ty, tx) if outward else (ty, -tx)
            base = vertex.getWriteRow()
            for x, y, z in (
                (x0, y0, -hz),
                (x0, y0, hz),
                (x1, y1, -hz),
                (x1, y1, hz),
            ):
                vertex.addData3(x, y, z)
                normal.addData3(nx, ny, 0.0)
            if outward:
                tris.addVertices(base, base + 2, base + 1)
                tris.addVertices(base + 1, base + 2, base + 3)
            else:
                tris.addVertices(base, base + 1, base + 2)
                tris.addVertices(base + 1, base + 3, base + 2)

    # Left edge normals point left of travel; right edge must point the other way
    # or the road-facing wall of a thin barrier is back-face culled (see-through).
    add_side_wall(left, outward=True)
    add_side_wall(right, outward=False)

    # End caps — use adjacent centreline segment direction (not miter bisector).
    for end_i, invert in ((0, False), (n - 1, True)):
        if end_i == 0:
            dx = points[1][0] - points[0][0]
            dy = points[1][1] - points[0][1]
        else:
            dx = points[n - 1][0] - points[n - 2][0]
            dy = points[n - 1][1] - points[n - 2][1]
        length = math.hypot(dx, dy) or 1.0
        tx, ty = dx / length, dy / length
        nx, ny = (tx, ty) if invert else (-tx, -ty)
        lx, ly = left[end_i]
        rx, ry = right[end_i]
        base = vertex.getWriteRow()
        for x, y, z in (
            (lx, ly, -hz),
            (rx, ry, -hz),
            (rx, ry, hz),
            (lx, ly, hz),
        ):
            vertex.addData3(x, y, z)
            normal.addData3(nx, ny, 0.0)
        if invert:
            tris.addVertices(base, base + 1, base + 2)
            tris.addVertices(base, base + 2, base + 3)
        else:
            tris.addVertices(base, base + 2, base + 1)
            tris.addVertices(base, base + 3, base + 2)

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("highway_ribbon")
    node.addGeom(geom)
    return node


def flat_deck_surface_z(
    z_center: float,
    thickness: float,
    *,
    top_only: bool = True,
) -> float:
    """World Z of the drivable asphalt for ``make_flat_deck_batch``.

    Axis-aligned Chicago ribbons use ``top_only=True``: the card sits on the
    slab underside (``z_center - thickness/2``) with a 0.002 lift so it clears
    the baseplate. Full slabs put the top at ``z_center + thickness/2``.
    Vehicles must use this helper — ``road_z + thickness/2`` floats them.
    """
    hz = thickness * 0.5
    if top_only:
        return float(z_center) - hz + 0.002
    return float(z_center) + hz


# Concrete walk strip just outside the asphalt edge (shared with pedestrians).
SIDEWALK_WALK_WIDTH = 0.16
SIDEWALK_Z_LIFT = 0.012
# Layers that get curb sidewalks (not expressways / freeways).
_SIDEWALK_LAYERS = frozenset({"arterial", "collector", "minor"})


def _sidewalk_clear_radius(a_w: float, b_w: float, sin_angle: float) -> float:
    """Centreline gap so sidewalks stop at the cross-street curb, not mid-pad."""
    sin_a = max(0.25, min(1.0, abs(sin_angle)))
    # Shared disc sized for the wider asphalt half (+ tiny margin so strips
    # don't kiss inside the intersection).
    return max(a_w, b_w) * 0.5 / sin_a + 0.05


def sidewalk_gap_discs(
    arterials: list[dict],
    *,
    layers: frozenset[str] = _SIDEWALK_LAYERS,
) -> list[tuple[float, float, float]]:
    """Intersection discs where sidewalk ribbons must open (edges only).

    Uses proper segment crossings plus tight T-tip snaps (not the wide
    median tip tolerance — that invented false opens at distant tips).
    Expressways are excluded — they never get sidewalks.
    """
    routes = [
        a
        for a in arterials
        if str(a.get("layer", "arterial")) in layers
    ]
    if not routes:
        return []

    named, segs, grid, cell = _arterial_segment_index(routes)
    discs: list[tuple[float, float, float]] = []
    merge = 0.75
    merge2 = merge * merge
    # Spatial hash for near-duplicate merge — linear scan over 10k+ discs
    # was O(n²) and dominated highway startup (~25s+).
    merge_cell = max(merge, 0.25)
    merge_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    crossed: set[tuple[int, int]] = set()

    def add_disc(x: float, y: float, radius: float) -> None:
        ci = int(math.floor(x / merge_cell))
        cj = int(math.floor(y / merge_cell))
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for idx in merge_grid.get((ci + di, cj + dj), ()):
                    dx, dy, dr = discs[idx]
                    if (dx - x) * (dx - x) + (dy - y) * (dy - y) <= merge2:
                        discs[idx] = (
                            0.5 * (dx + x),
                            0.5 * (dy + y),
                            max(dr, radius),
                        )
                        return
        idx = len(discs)
        discs.append((float(x), float(y), float(radius)))
        merge_grid[(ci, cj)].append(idx)

    # Proper crossings only.
    for idx, (ai, _si, ax, ay, bx, by, aux, auy) in enumerate(segs):
        _a_name, a_w, _a_pts = named[ai]
        for other in _nearby_segment_ids(grid, cell, ax, ay, bx, by):
            if other <= idx:
                continue
            bi, _sj, cx, cy, dx, dy, bux, buy = segs[other]
            if bi == ai:
                continue
            hit = _seg_intersection((ax, ay), (bx, by), (cx, cy), (dx, dy))
            if hit is None:
                continue
            pair = (ai, bi) if ai < bi else (bi, ai)
            crossed.add(pair)
            _b_name, b_w, _b_pts = named[bi]
            sin_a = abs(aux * buy - auy * bux)
            add_disc(hit[0], hit[1], _sidewalk_clear_radius(a_w, b_w, sin_a))

    # Real T-tips: endpoint sits on (or almost on) a foreign segment.
    for ai, (_a_name, a_w, a_pts) in enumerate(named):
        if len(a_pts) < 2:
            continue
        for tip_i, tip in ((0, a_pts[0]), (-1, a_pts[-1])):
            tip_tol = max(0.28, 0.55 * a_w)
            tip_tol2 = tip_tol * tip_tol
            best: tuple[float, float, float, float, float, float] | None = None
            for other in _nearby_segment_ids(
                grid, cell, tip[0], tip[1], tip[0], tip[1], pad=tip_tol
            ):
                bi, sj, cx, cy, dx, dy, bux, buy = segs[other]
                if bi == ai:
                    continue
                pair = (ai, bi) if ai < bi else (bi, ai)
                if pair in crossed:
                    continue
                d2, qx, qy = _dist2_point_segment(tip[0], tip[1], cx, cy, dx, dy)
                if d2 > tip_tol2:
                    continue
                _b_name, b_w, _b_pts = named[bi]
                if best is None or d2 < best[0]:
                    best = (d2, qx, qy, b_w, bux, buy)
            if best is None:
                continue
            _d2, qx, qy, b_w, bux, buy = best
            if tip_i == 0:
                aux, auy = _seg_unit(a_pts[0], a_pts[1])
            else:
                aux, auy = _seg_unit(a_pts[-2], a_pts[-1])
            sin_a = abs(aux * buy - auy * bux)
            add_disc(qx, qy, _sidewalk_clear_radius(a_w, b_w, sin_a))

    return discs


def _index_gap_discs(
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    *,
    cell: float = 8.0,
) -> tuple[dict[tuple[int, int], list[int]], float]:
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (gx, gy, r) in enumerate(gaps):
        if r <= 0.0:
            continue
        i0 = int(math.floor((gx - r) / cell))
        i1 = int(math.floor((gx + r) / cell))
        j0 = int(math.floor((gy - r) / cell))
        j1 = int(math.floor((gy + r) / cell))
        for ci in range(i0, i1 + 1):
            for cj in range(j0, j1 + 1):
                grid[(ci, cj)].append(i)
    return grid, cell


def _gaps_near_aabb(
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    grid: dict[tuple[int, int], list[int]],
    cell: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    pad: float = 0.0,
) -> list[tuple[float, float, float]]:
    i0 = int(math.floor((min(x0, x1) - pad) / cell))
    i1 = int(math.floor((max(x0, x1) + pad) / cell))
    j0 = int(math.floor((min(y0, y1) - pad) / cell))
    j1 = int(math.floor((max(y0, y1) + pad) / cell))
    seen: set[int] = set()
    out: list[tuple[float, float, float]] = []
    for ci in range(i0, i1 + 1):
        for cj in range(j0, j1 + 1):
            for idx in grid.get((ci, cj), ()):
                if idx in seen:
                    continue
                seen.add(idx)
                out.append(gaps[idx])
    return out


def split_deck_segments_around_gaps(
    segments: list[tuple[float, float, float, float, float, float]],
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    *,
    min_len: float = 0.08,
    gap_index: tuple[dict[tuple[int, int], list[int]], float] | None = None,
) -> list[tuple[float, float, float, float, float, float]]:
    """Cut road-deck segments so sidewalks stop at intersection curb edges."""
    if not segments:
        return []
    if not gaps:
        return list(segments)
    if gap_index is None:
        grid, cell = _index_gap_discs(gaps)
    else:
        grid, cell = gap_index
    out: list[tuple[float, float, float, float, float, float]] = []
    for x0, y0, x1, y1, width, zc in segments:
        local = _gaps_near_aabb(
            gaps, grid, cell, x0, y0, x1, y1, pad=max(width, 1.0)
        )
        if not local:
            out.append((x0, y0, x1, y1, width, zc))
            continue
        for piece in split_polyline_around_gaps([(x0, y0), (x1, y1)], local):
            for i in range(len(piece) - 1):
                ax, ay = piece[i]
                bx, by = piece[i + 1]
                if math.hypot(bx - ax, by - ay) >= min_len:
                    out.append((ax, ay, bx, by, width, zc))
    return out


def split_polyline_for_sidewalks(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    gaps: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    *,
    gap_index: tuple[dict[tuple[int, int], list[int]], float] | None = None,
) -> list[list[tuple[float, float]]]:
    """Split a centreline into sidewalk runs that stay outside intersection discs."""
    pts = list(points)
    if len(pts) < 2:
        return []
    if not gaps:
        return [pts]
    # Bound the query so city-scale gap lists stay cheap per ribbon.
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if gap_index is None:
        grid, cell = _index_gap_discs(gaps)
    else:
        grid, cell = gap_index
    local = _gaps_near_aabb(
        gaps,
        grid,
        cell,
        min(xs),
        min(ys),
        max(xs),
        max(ys),
        pad=2.0,
    )
    return split_polyline_around_gaps(pts, local)


def make_flat_deck_batch(
    segments: list[tuple[float, float, float, float, float, float]],
    thickness: float,
    *,
    name: str = "flat_deck_batch",
    top_only: bool = False,
) -> GeomNode:
    """Single GeomNode of road decks for many axis-aligned segments.

    Each segment is ``(x0, y0, x1, y1, width, z_center)``. Built for dense
    minor / collector grids — one draw call, no per-street NodePath overhead.
    ``top_only`` halves triangle count (enough for flat Z=0 ribbons).
    """
    if thickness <= 0.0:
        raise ValueError("deck thickness must be positive")
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    hz = thickness * 0.5
    row = 0
    for x0, y0, x1, y1, width, zc in segments:
        if width <= 0.0:
            continue
        dx = x1 - x0
        dy = y1 - y0
        length = math.hypot(dx, dy)
        if length < 0.05:
            continue
        # Perpendicular in XY.
        nx, ny = -dy / length, dx / length
        half = width * 0.5
        lx0, ly0 = x0 + nx * half, y0 + ny * half
        rx0, ry0 = x0 - nx * half, y0 - ny * half
        lx1, ly1 = x1 + nx * half, y1 + ny * half
        rx1, ry1 = x1 - nx * half, y1 - ny * half
        # Full slabs center on zc; top-only cards sit on the slab underside
        # (flush with the baseplate) and keep hierarchy via zc / z_offset.
        if top_only:
            z_top = flat_deck_surface_z(zc, thickness, top_only=True)
            z_bot = None
        else:
            z_top = flat_deck_surface_z(zc, thickness, top_only=False)
            z_bot = zc - hz
        for x, y in ((lx0, ly0), (rx0, ry0), (rx1, ry1), (lx1, ly1)):
            vertex.addData3(x, y, z_top)
            normal.addData3(0.0, 0.0, 1.0)
        tris.addVertices(row, row + 1, row + 2)
        tris.addVertices(row, row + 2, row + 3)
        row += 4
        if z_bot is not None:
            for x, y in ((lx0, ly0), (lx1, ly1), (rx1, ry1), (rx0, ry0)):
                vertex.addData3(x, y, z_bot)
                normal.addData3(0.0, 0.0, -1.0)
            tris.addVertices(row, row + 1, row + 2)
            tris.addVertices(row, row + 2, row + 3)
            row += 4
    if row == 0:
        # Empty placeholder so callers can still attach a node.
        vertex.addData3(0.0, 0.0, 0.0)
        normal.addData3(0.0, 0.0, 1.0)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def make_sidewalk_deck_batch(
    segments: list[tuple[float, float, float, float, float, float]],
    thickness: float,
    *,
    walk_width: float = SIDEWALK_WALK_WIDTH,
    z_lift: float = SIDEWALK_Z_LIFT,
    name: str = "sidewalk_deck",
    top_only: bool = True,
) -> GeomNode:
    """Batched curb sidewalk strips for many road segments (both sides).

    Each segment is ``(x0, y0, x1, y1, road_width, z_center)`` — same schema as
    ``make_flat_deck_batch``. Skips expressway callers; walks sit just outside
    the asphalt edge and slightly above the road surface.
    """
    if thickness <= 0.0:
        raise ValueError("deck thickness must be positive")
    if walk_width <= 0.0:
        raise ValueError("walk_width must be positive")
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    row = 0
    for x0, y0, x1, y1, width, zc in segments:
        if width <= 0.0:
            continue
        dx = x1 - x0
        dy = y1 - y0
        length = math.hypot(dx, dy)
        if length < 0.05:
            continue
        nx, ny = -dy / length, dx / length
        half = width * 0.5
        z_top = flat_deck_surface_z(zc, thickness, top_only=top_only) + z_lift
        for sign in (1.0, -1.0):
            inner = half
            outer = half + walk_width
            # Quad: inner-start, outer-start, outer-end, inner-end.
            i0x = x0 + nx * sign * inner
            i0y = y0 + ny * sign * inner
            o0x = x0 + nx * sign * outer
            o0y = y0 + ny * sign * outer
            i1x = x1 + nx * sign * inner
            i1y = y1 + ny * sign * inner
            o1x = x1 + nx * sign * outer
            o1y = y1 + ny * sign * outer
            for x, y in ((i0x, i0y), (o0x, o0y), (o1x, o1y), (i1x, i1y)):
                vertex.addData3(x, y, z_top)
                normal.addData3(0.0, 0.0, 1.0)
            # CCW from +Z so the top face is not back-face culled.
            # Left of travel (+sign): i0→i1→o1→o0; right (−sign): i0→o0→o1→i1.
            if sign >= 0.0:
                tris.addVertices(row, row + 3, row + 2)
                tris.addVertices(row, row + 2, row + 1)
            else:
                tris.addVertices(row, row + 1, row + 2)
                tris.addVertices(row, row + 2, row + 3)
            row += 4
    if row == 0:
        vertex.addData3(0.0, 0.0, 0.0)
        normal.addData3(0.0, 0.0, 1.0)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def make_sidewalk_ribbon(
    points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    road_width: float,
    thickness: float,
    *,
    walk_width: float = SIDEWALK_WALK_WIDTH,
    z_lift: float = SIDEWALK_Z_LIFT,
) -> GeomNode:
    """Sidewalk strips along both edges of a curved centreline ribbon."""
    if len(points) < 2:
        raise ValueError("sidewalk ribbon needs at least two centreline points")
    if road_width <= 0.0 or thickness <= 0.0 or walk_width <= 0.0:
        raise ValueError("sidewalk ribbon dimensions must be positive")

    miters = _polyline_miters(points)
    half = road_width * 0.5
    # Match make_highway_ribbon placement: geom centred on Z=0, caller shifts.
    # Here we emit absolute top-only style relative to thickness so callers can
    # parent beside the road ribbon with the same surface shift.
    z_top = thickness * 0.5 + z_lift
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("sidewalk_ribbon", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    n = len(points)
    row = 0

    for sign in (1.0, -1.0):
        inner: list[tuple[float, float]] = []
        outer: list[tuple[float, float]] = []
        for (x, y), (nx, ny, scale) in zip(points, miters):
            inner.append(
                (x + nx * sign * half * scale, y + ny * sign * half * scale)
            )
            outer.append(
                (
                    x + nx * sign * (half + walk_width) * scale,
                    y + ny * sign * (half + walk_width) * scale,
                )
            )
        base = row
        # Per sample: inner then outer (2 verts).
        for i in range(n):
            ix, iy = inner[i]
            ox, oy = outer[i]
            vertex.addData3(ix, iy, z_top)
            normal.addData3(0.0, 0.0, 1.0)
            vertex.addData3(ox, oy, z_top)
            normal.addData3(0.0, 0.0, 1.0)
        for i in range(n - 1):
            # i0=inner_i, i1=outer_i, i2=inner_i+1, i3=outer_i+1
            i0 = base + 2 * i
            i1 = i0 + 1
            i2 = i0 + 2
            i3 = i0 + 3
            # CCW from +Z on both sides of the road.
            if sign >= 0.0:
                tris.addVertices(i0, i2, i3)
                tris.addVertices(i0, i3, i1)
            else:
                tris.addVertices(i0, i1, i3)
                tris.addVertices(i0, i3, i2)
        row = vertex.getWriteRow()

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("sidewalk_ribbon")
    node.addGeom(geom)
    return node


def make_stripes_batch(
    quads: list[tuple[float, float, float, float]],
    z_top: float,
    name: str = "stripes_batch",
) -> GeomNode:
    """Single-sided +Z quads ``(cx, cy, sx, sy)`` in one ``GeomNode``."""
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    for cx, cy, sx, sy in quads:
        hx, hy = sx * 0.5, sy * 0.5
        base = vertex.getWriteRow()
        for x, y in (
            (cx - hx, cy - hy),
            (cx + hx, cy - hy),
            (cx + hx, cy + hy),
            (cx - hx, cy + hy),
        ):
            vertex.addData3(x, y, z_top)
            normal.addData3(0.0, 0.0, 1.0)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def box_instance(
    parent: NodePath,
    sx: float,
    sy: float,
    sz: float,
    top: bool = True,
    bottom: bool = True,
) -> NodePath:
    """Copy a cached box Geom into ``parent`` instead of rebuilding vertices."""
    key = (sx, sy, sz, top, bottom)
    template = BOX_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_box(sx, sy, sz, top=top, bottom=bottom))
        BOX_TEMPLATES[key] = template
    return template.copyTo(parent)


def chamfer_box_instance(
    parent: NodePath,
    sx: float,
    sy: float,
    sz: float,
    chamfer: float = 0.35,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> NodePath:
    """Floor slab with cut corners — breaks the pure extruded-box silhouette."""
    key = (sx, sy, sz, chamfer, bottom_tint, top_tint)
    template = CHAMFER_BOX_TEMPLATES.get(key)
    if template is None:
        template = NodePath(
            make_chamfer_box(
                sx, sy, sz, chamfer=chamfer,
                bottom_tint=bottom_tint, top_tint=top_tint,
            )
        )
        CHAMFER_BOX_TEMPLATES[key] = template
    return template.copyTo(parent)


def cylinder_instance(
    parent: NodePath,
    radius: float,
    length: float,
    segments: int = 10,
) -> NodePath:
    """Cylinder along local +Y (axle). Used for car wheels."""
    key = (radius, length, segments)
    template = CYLINDER_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_cylinder(radius, length, segments=segments))
        CYLINDER_TEMPLATES[key] = template
    return template.copyTo(parent)


def make_chamfer_box(
    sx: float,
    sy: float,
    sz: float,
    chamfer: float = 0.35,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> GeomNode:
    """Axis-aligned box with 45° corner cuts in plan (octagonal footprint).

    Optional ``bottom_tint`` / ``top_tint`` bake a vertical vertex-color
    gradient (V3n3c4) that multiplies the assigned Material under fixed-function
    lighting — street-canyon shade at the base, sky bounce at the crown.
    """
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    c = min(chamfer, hx * 0.45, hy * 0.45)
    # CCW plan ring: start mid-front, walk around with cut corners.
    ring = (
        (-hx + c, -hy),
        (hx - c, -hy),
        (hx, -hy + c),
        (hx, hy - c),
        (hx - c, hy),
        (-hx + c, hy),
        (-hx, hy - c),
        (-hx, -hy + c),
    )
    use_color = bottom_tint != top_tint
    fmt = (
        GeomVertexFormat.getV3n3c4() if use_color else GeomVertexFormat.getV3n3()
    )
    vdata = GeomVertexData("chamfer_box", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    color = GeomVertexWriter(vdata, "color") if use_color else None
    tris = GeomTriangles(Geom.UHStatic)
    n = len(ring)

    def emit(x: float, y: float, z: float, nx: float, ny: float, nz: float) -> int:
        row = vertex.getWriteRow()
        vertex.addData3(x, y, z)
        normal.addData3(nx, ny, nz)
        if color is not None:
            tint = bottom_tint if z < 0.0 else top_tint
            color.addData4(tint[0], tint[1], tint[2], 1.0)
        return row

    # Top fan.
    top_i = [0] * n
    for i, (x, y) in enumerate(ring):
        top_i[i] = emit(x, y, hz, 0.0, 0.0, 1.0)
    center_top = emit(0.0, 0.0, hz, 0.0, 0.0, 1.0)
    for i in range(n):
        tris.addVertices(center_top, top_i[i], top_i[(i + 1) % n])

    # Bottom fan (CW when viewed from above so normal faces −Z).
    bot_i = [0] * n
    for i, (x, y) in enumerate(ring):
        bot_i[i] = emit(x, y, -hz, 0.0, 0.0, -1.0)
    center_bot = emit(0.0, 0.0, -hz, 0.0, 0.0, -1.0)
    for i in range(n):
        tris.addVertices(center_bot, bot_i[(i + 1) % n], bot_i[i])

    # Side quads.
    for i in range(n):
        j = (i + 1) % n
        ax, ay = ring[i]
        bx, by = ring[j]
        nx, ny = face_normal((ax, ay, -hz), (bx, by, -hz), (bx, by, hz))[:2]
        # Renormalize XY normal (sides are vertical).
        length = math.hypot(nx, ny) or 1.0
        nx, ny = nx / length, ny / length
        base = emit(ax, ay, -hz, nx, ny, 0.0)
        emit(bx, by, -hz, nx, ny, 0.0)
        emit(bx, by, hz, nx, ny, 0.0)
        emit(ax, ay, hz, nx, ny, 0.0)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("chamfer_box")
    node.addGeom(geom)
    return node


def make_cylinder(
    radius: float,
    length: float,
    segments: int = 10,
) -> GeomNode:
    """Solid cylinder centred on the origin, axis along +Y."""
    if segments < 5:
        raise ValueError("segments must be at least 5")
    hy = length / 2.0
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("cylinder", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    # Side strip.
    for i in range(segments):
        a0 = (2.0 * math.pi) * (i / segments)
        a1 = (2.0 * math.pi) * ((i + 1) / segments)
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        # Circle in XZ; +Y is the axle.
        p00 = (radius * c0, -hy, radius * s0)
        p10 = (radius * c1, -hy, radius * s1)
        p11 = (radius * c1, hy, radius * s1)
        p01 = (radius * c0, hy, radius * s0)
        n0 = (c0, 0.0, s0)
        n1 = (c1, 0.0, s1)
        base = vertex.getWriteRow()
        for p, n in ((p00, n0), (p10, n1), (p11, n1), (p01, n0)):
            vertex.addData3(*p)
            normal.addData3(*n)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    # Caps.
    for y, nz in ((-hy, -1.0), (hy, 1.0)):
        center = vertex.getWriteRow()
        vertex.addData3(0.0, y, 0.0)
        normal.addData3(0.0, nz, 0.0)
        rim = []
        for i in range(segments):
            a = (2.0 * math.pi) * (i / segments)
            rim.append(vertex.getWriteRow())
            vertex.addData3(radius * math.cos(a), y, radius * math.sin(a))
            normal.addData3(0.0, nz, 0.0)
        for i in range(segments):
            j = (i + 1) % segments
            if nz > 0:
                tris.addVertices(center, rim[i], rim[j])
            else:
                tris.addVertices(center, rim[j], rim[i])

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("cylinder")
    node.addGeom(geom)
    return node


def z_cylinder_instance(
    parent: NodePath,
    radius: float,
    height: float,
    segments: int = 12,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> NodePath:
    """Vertical cylinder (axis +Z), centred on the origin."""
    key = (radius, height, segments, bottom_tint, top_tint)
    template = Z_CYLINDER_TEMPLATES.get(key)
    if template is None:
        template = NodePath(
            make_z_cylinder(
                radius, height, segments=segments,
                bottom_tint=bottom_tint, top_tint=top_tint,
            )
        )
        Z_CYLINDER_TEMPLATES[key] = template
    return template.copyTo(parent)


def cone_instance(
    parent: NodePath,
    radius: float,
    height: float,
    segments: int = 12,
) -> NodePath:
    """Cone with base on z=0 and apex at z=height (centred in XY)."""
    key = (radius, height, segments)
    template = CONE_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_cone(radius, height, segments=segments))
        CONE_TEMPLATES[key] = template
    return template.copyTo(parent)


def make_z_cylinder(
    radius: float,
    height: float,
    segments: int = 12,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> GeomNode:
    """Solid cylinder centred on the origin, axis along +Z.

    Optional ``bottom_tint`` / ``top_tint`` bake a vertical V3n3c4 gradient.
    """
    if segments < 5:
        raise ValueError("segments must be at least 5")
    hz = height / 2.0
    use_color = bottom_tint != top_tint
    fmt = (
        GeomVertexFormat.getV3n3c4() if use_color else GeomVertexFormat.getV3n3()
    )
    vdata = GeomVertexData("z_cylinder", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    color = GeomVertexWriter(vdata, "color") if use_color else None
    tris = GeomTriangles(Geom.UHStatic)

    def emit(x: float, y: float, z: float, nx: float, ny: float, nz: float) -> int:
        row = vertex.getWriteRow()
        vertex.addData3(x, y, z)
        normal.addData3(nx, ny, nz)
        if color is not None:
            tint = bottom_tint if z < 0.0 else top_tint
            color.addData4(tint[0], tint[1], tint[2], 1.0)
        return row

    for i in range(segments):
        a0 = (2.0 * math.pi) * (i / segments)
        a1 = (2.0 * math.pi) * ((i + 1) / segments)
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        n0 = (c0, s0, 0.0)
        n1 = (c1, s1, 0.0)
        base = emit(radius * c0, radius * s0, -hz, *n0)
        emit(radius * c1, radius * s1, -hz, *n1)
        emit(radius * c1, radius * s1, hz, *n1)
        emit(radius * c0, radius * s0, hz, *n0)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    for z, nz in ((-hz, -1.0), (hz, 1.0)):
        center = emit(0.0, 0.0, z, 0.0, 0.0, nz)
        rim = []
        for i in range(segments):
            a = (2.0 * math.pi) * (i / segments)
            rim.append(
                emit(radius * math.cos(a), radius * math.sin(a), z, 0.0, 0.0, nz)
            )
        for i in range(segments):
            j = (i + 1) % segments
            if nz > 0:
                tris.addVertices(center, rim[i], rim[j])
            else:
                tris.addVertices(center, rim[j], rim[i])

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("z_cylinder")
    node.addGeom(geom)
    return node


def make_cone(
    radius: float,
    height: float,
    segments: int = 12,
) -> GeomNode:
    """Cone: base disc in z=0, apex at (0,0,height)."""
    if segments < 5:
        raise ValueError("segments must be at least 5")
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("cone", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)
    apex = (0.0, 0.0, height)
    # Side slope length for outward normals.
    slope = math.hypot(radius, height) or 1.0
    for i in range(segments):
        a0 = (2.0 * math.pi) * (i / segments)
        a1 = (2.0 * math.pi) * ((i + 1) / segments)
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        p0 = (radius * c0, radius * s0, 0.0)
        p1 = (radius * c1, radius * s1, 0.0)
        # Normal blends radial with up along the slant.
        n0 = (c0 * height / slope, s0 * height / slope, radius / slope)
        n1 = (c1 * height / slope, s1 * height / slope, radius / slope)
        na = (
            (n0[0] + n1[0]) * 0.5,
            (n0[1] + n1[1]) * 0.5,
            (n0[2] + n1[2]) * 0.5,
        )
        base = vertex.getWriteRow()
        for p, n in ((p0, n0), (p1, n1), (apex, na)):
            vertex.addData3(*p)
            normal.addData3(*n)
        tris.addVertices(base, base + 1, base + 2)

    # Base cap (down).
    center = vertex.getWriteRow()
    vertex.addData3(0.0, 0.0, 0.0)
    normal.addData3(0.0, 0.0, -1.0)
    rim = []
    for i in range(segments):
        a = (2.0 * math.pi) * (i / segments)
        rim.append(vertex.getWriteRow())
        vertex.addData3(radius * math.cos(a), radius * math.sin(a), 0.0)
        normal.addData3(0.0, 0.0, -1.0)
    for i in range(segments):
        j = (i + 1) % segments
        tris.addVertices(center, rim[j], rim[i])

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("cone")
    node.addGeom(geom)
    return node


def house_template(variant: int, brick_lightness: float) -> NodePath:
    """Flattened brick house. Origin at plan centre; place with ``setPos(x, y, 0)``.

    ``variant`` bits: bit0 hip roof, bit1 chimney, bit2 side garage wing.
    """
    brick_key = round(float(brick_lightness), 3)
    key = (int(variant), brick_key)
    cached = HOUSE_TEMPLATES.get(key)
    if cached is not None:
        return cached

    hip = bool(variant & 1)
    chimney = bool(variant & 2)
    garage = bool(variant & 4)
    body = (2.4, 1.85, 1.85)
    sx, sy, sz = body
    brick_mat = brown_material(brick_lightness)

    root = NodePath("house")
    pad = box_instance(root, sx + 0.25, sy + 0.25, 0.18)
    pad.setPos(0.0, 0.0, -sz / 2 + 0.08)
    pad.setMaterial(sidewalk_material(), 1)
    mass = chamfer_box_instance(root, sx, sy, sz, chamfer=0.22)
    mass.setPos(0.0, 0.0, 0.0)
    mass.setMaterial(brick_mat, 1)

    # Door on −Y plus unframed panes on the other faces.
    depth = 0.05
    door_h = 1.15
    door = box_instance(root, 0.55, depth, door_h)
    door.setPos(0.0, -sy / 2 - depth / 2, -sz / 2 + door_h / 2)
    door.setMaterial(brown_material(), 1)
    windows = (
        (sx / 2 + depth / 2, 0.0, depth, 0.7, 0),
        (-sx / 2 - depth / 2, 0.0, depth, 0.7, 1),
        (0.0, sy / 2 + depth / 2, 0.7, depth, 2),
    )
    win_h = 0.7
    for px, py, panel_x, panel_y, level in windows:
        pane = box_instance(root, panel_x, panel_y, win_h)
        pane.setPos(px, py, 0.12)
        pane.setMaterial(square_material(square_lightness(level)), 1)

    porch_y = -sy / 2 - 0.35
    porch = box_instance(root, 1.5, 0.7, 0.16)
    porch.setPos(0.0, porch_y, -sz / 2 + 0.1)
    porch.setMaterial(sidewalk_material(), 1)
    for side in (-0.55, 0.55):
        col = z_cylinder_instance(root, 0.07, 1.35, segments=6)
        col.setPos(side, porch_y, -0.15)
        col.setMaterial(brick_mat, 1)
    porch_roof = root.attachNewNode(make_gable_roof(1.7, 0.85, 0.35))
    porch_roof.setPos(0.0, porch_y, sz / 2 - 0.15)
    porch_roof.setMaterial(roof_material(), 1)

    if hip:
        roof = root.attachNewNode(make_pyramid(sx + 0.4, sy + 0.5, 1.15))
        roof.setPos(0.0, 0.0, sz / 2)
    else:
        roof = root.attachNewNode(make_gable_roof(sx + 0.35, sy + 0.45, 1.05))
        roof.setPos(0.0, 0.0, sz / 2)
    roof.setMaterial(roof_material(), 1)

    if chimney:
        pot = z_cylinder_instance(root, 0.16, 0.95, segments=6)
        pot.setPos(sx * 0.28, sy * 0.05, sz / 2 + 0.85)
        pot.setMaterial(brown_material(brick_lightness * 0.85), 1)

    if garage:
        gx = sx / 2 + 0.55
        wing = chamfer_box_instance(root, 1.1, 1.5, 1.4, chamfer=0.12)
        wing.setPos(gx, 0.0, -0.15)
        wing.setMaterial(brick_mat, 1)
        garage_door = box_instance(root, 0.06, 1.1, 1.05)
        garage_door.setPos(gx, -0.78, -0.25)
        garage_door.setMaterial(brown_material(0.45), 1)
        garage_roof = root.attachNewNode(make_gable_roof(1.3, 1.7, 0.55))
        garage_roof.setPos(gx, 0.0, 0.55)
        garage_roof.setH(90.0)
        garage_roof.setMaterial(roof_material(), 1)

    root.flattenStrong()
    HOUSE_TEMPLATES[key] = root
    return root


def factory_template(
    sx: float,
    sy: float,
    height: float,
    bottom_z: float,
) -> NodePath:
    """One flattened factory. Origin at plan centre; place with ``setPos(x, y, 0)``."""
    key = (sx, sy, height, bottom_z)
    cached = FACTORY_TEMPLATES.get(key)
    if cached is not None:
        return cached

    root = NodePath("factory")
    # Stepped hall: lower wings + taller centre bay so it isn't one slab.
    wing_h = height * 0.72
    body = box_instance(root, sx, sy, wing_h)
    body.setPos(0.0, 0.0, bottom_z + wing_h / 2)
    body.setMaterial(factory_material(0.92), 1)
    centre = box_instance(root, sx * 0.45, sy * 0.7, height)
    centre.setPos(0.0, 0.0, bottom_z + height / 2)
    centre.setMaterial(factory_material(0.88), 1)

    # Cornice lip and dark roof deck on the factory hall.
    roof_z = bottom_z + height
    cornice = box_instance(root, sx * 0.5, sy * 0.75, 0.2)
    cornice.setPos(0.0, 0.0, roof_z + 0.08)
    cornice.setMaterial(factory_material(0.78), 1)
    deck = box_instance(root, sx * 0.42, sy * 0.62, 0.12)
    deck.setPos(0.0, 0.0, roof_z + 0.2)
    deck.setMaterial(roof_material(), 1)
    # Lower wing roofs.
    for sign in (-1.0, 1.0):
        wing_roof = box_instance(root, sx * 0.28, sy + 0.15, 0.14)
        wing_roof.setPos(sign * sx * 0.36, 0.0, bottom_z + wing_h + 0.05)
        wing_roof.setMaterial(roof_material(), 1)

    sooty = stack_material()
    for stack_x in (-sx / 5, sx / 5):
        stack = z_cylinder_instance(root, 0.65, 5.0, segments=8)
        stack.setPos(stack_x, sy * 0.15, roof_z + 0.3 + 2.5)
        stack.setMaterial(sooty, 1)
        cap = cone_instance(root, 0.7, 0.55, segments=8)
        cap.setPos(stack_x, sy * 0.15, roof_z + 5.3)
        cap.setMaterial(sooty, 1)

    root.flattenStrong()
    FACTORY_TEMPLATES[key] = root
    return root


def car_template() -> NodePath:
    """Sedan with tapered nose/cabin. Origin at centre; +X is forward.

    Keeps the ~2×1 footprint used by traffic spacing. Body parts are flattened;
    corner lamps stay named children so turn signals can blink independently.
    """
    global CAR_TEMPLATE
    if CAR_TEMPLATE is not None:
        return CAR_TEMPLATE

    root = NodePath("car")
    # Body stays its own node so copies can swap paint without retinting trim.
    body_np = root.attachNewNode("body")
    detail = root.attachNewNode("detail")
    body = car_material("body")
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")
    wheel = car_material("wheel")

    def part(
        parent: NodePath,
        sx: float,
        sy: float,
        sz: float,
        x: float,
        y: float,
        z: float,
        material: Material,
        name: str | None = None,
        *,
        pitch: float = 0.0,
        chamfer: float | None = None,
    ) -> NodePath:
        if chamfer is not None:
            box = chamfer_box_instance(parent, sx, sy, sz, chamfer=chamfer)
        else:
            box = box_instance(parent, sx, sy, sz)
        box.setPos(x, y, z)
        if pitch:
            box.setP(pitch)
        box.setMaterial(material, 1)
        if name is not None:
            box.setName(name)
        return box

    # Lower hull: chamfered so the rocker isn't a brick.
    part(body_np, 1.78, 0.88, 0.26, 0.04, 0.0, -0.24, body, chamfer=0.12)
    # Shoulder / belt — slightly wider, soft corners.
    part(body_np, 1.62, 0.96, 0.2, -0.02, 0.0, -0.02, body, chamfer=0.14)
    # Cabin greenhouse, inset and chamfered.
    part(body_np, 0.82, 0.82, 0.3, -0.22, 0.0, 0.22, body, chamfer=0.1)
    # Trunk deck with a soft rear taper.
    trunk = body_np.attachNewNode(make_wedge(0.5, 0.88, 0.16))
    trunk.setPos(-0.72, 0.0, 0.04)
    trunk.setH(180.0)
    trunk.setMaterial(body, 1)
    # Long hood wedge toward a pointed nose.
    hood = body_np.attachNewNode(make_wedge(0.85, 0.9, 0.24))
    hood.setPos(0.42, 0.0, 0.0)
    hood.setMaterial(body, 1)

    # Windshield / backlight as wedges so slopes don't spear through the roof.
    windshield = detail.attachNewNode(make_wedge(0.36, 0.76, 0.28))
    windshield.setPos(0.2, 0.0, 0.24)
    windshield.setMaterial(glass, 1)
    backlight = detail.attachNewNode(make_wedge(0.3, 0.76, 0.22))
    backlight.setPos(-0.56, 0.0, 0.2)
    backlight.setH(180.0)
    backlight.setMaterial(glass, 1)
    for side in (-1.0, 1.0):
        part(detail, 0.62, 0.04, 0.22, -0.2, side * 0.43, 0.22, glass)
        # Soft wheel-arch lips.
        part(detail, 0.32, 0.05, 0.16, 0.5, side * 0.47, -0.2, trim, chamfer=0.04)
        part(detail, 0.32, 0.05, 0.16, -0.48, side * 0.47, -0.2, trim, chamfer=0.04)

    # Rounded-ish bumpers (chamfered bars).
    part(detail, 0.1, 0.92, 0.14, 0.96, 0.0, -0.26, trim, chamfer=0.04)
    part(detail, 0.1, 0.92, 0.14, -0.96, 0.0, -0.26, trim, chamfer=0.04)
    part(detail, 0.05, 0.42, 0.08, 0.9, 0.0, -0.12, trim)
    for side in (-1.0, 1.0):
        part(detail, 0.1, 0.08, 0.07, 0.2, side * 0.5, 0.1, trim)

    # Cylindrical tires + hub caps.
    for wx, wy in ((0.52, 0.44), (0.52, -0.44), (-0.5, 0.44), (-0.5, -0.44)):
        tire = cylinder_instance(detail, 0.17, 0.14, segments=6)
        tire.setPos(wx, wy, -0.34)
        tire.setMaterial(wheel, 1)
        hub = cylinder_instance(detail, 0.09, 0.15, segments=6)
        hub.setPos(wx, wy, -0.34)
        hub.setMaterial(trim, 1)

    # Soft baked blob under the tires (no real-time shadow map).
    shadow = contact_shadow_instance(root, 2.05, 1.1, alpha=0.4)
    shadow.setPos(0.0, 0.0, -0.50)

    body_np.flattenStrong()
    detail.flattenStrong()

    # +Y is the car's left; -Y is right. Lamps stay unflattened for signalling.
    for side, label in ((1.0, "left"), (-1.0, "right")):
        part(
            root, 0.08, 0.14, 0.1, 0.95, side * 0.3, -0.1, headlight,
            f"headlight-{label}",
            chamfer=0.02,
        )
        part(
            root, 0.08, 0.14, 0.09, -0.95, side * 0.3, -0.08, taillight,
            f"taillight-{label}",
            chamfer=0.02,
        )

    CAR_TEMPLATE = root
    return root


def cpd_cruiser_template() -> NodePath:
    """Chicago PD interceptor at 2× world scale (L=0.142, W=0.066, H=0.052).

    Origin at body centre; +X forward. Named children stay free for strobes /
    lamps: ``lightbar-red``, ``lightbar-blue``, ``pool-red``, ``pool-blue``,
    headlights / taillights. Root name is ``cpd_cruiser_node``.
    """
    global CPD_CRUISER_TEMPLATE
    if CPD_CRUISER_TEMPLATE is not None:
        return CPD_CRUISER_TEMPLATE

    from city.materials import car_material, rgba_material

    length, width, height = 0.142, 0.066, 0.052
    root = NodePath("cpd_cruiser_node")
    body_np = root.attachNewNode("body")
    detail = root.attachNewNode("detail")

    white = rgba_material((0.94, 0.95, 0.97, 1.0), shininess=72.0)
    black = rgba_material((0.04, 0.04, 0.05, 1.0), shininess=28.0)
    stripe = rgba_material((0.04, 0.24, 0.58, 1.0), shininess=48.0)
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")
    wheel = car_material("wheel")
    led_red = _emissive_rgba((1.0, 0.08, 0.05), strength=1.4)
    led_blue = _emissive_rgba((0.1, 0.25, 1.0), strength=1.4)

    def part(
        parent: NodePath,
        sx: float,
        sy: float,
        sz: float,
        x: float,
        y: float,
        z: float,
        material,
        name: str | None = None,
    ) -> NodePath:
        box = box_instance(parent, sx, sy, sz)
        box.setPos(x, y, z)
        box.setMaterial(material, 1)
        if name is not None:
            box.setName(name)
        return box

    # Gloss white hull.
    part(body_np, length * 0.88, width * 0.92, height * 0.42, 0.0, 0.0, -height * 0.12, white)
    # Cabin.
    part(body_np, length * 0.42, width * 0.82, height * 0.38, -length * 0.04, 0.0, height * 0.18, white)
    # Black front / rear quarter panels (CPD black-and-white look).
    part(body_np, length * 0.18, width * 0.94, height * 0.4, length * 0.36, 0.0, -height * 0.1, black)
    part(body_np, length * 0.16, width * 0.94, height * 0.38, -length * 0.38, 0.0, -height * 0.1, black)
    # Dark-blue door racing stripe.
    part(detail, length * 0.28, width * 0.02, height * 0.28, 0.0, width * 0.48, 0.0, stripe)
    part(detail, length * 0.28, width * 0.02, height * 0.28, 0.0, -width * 0.48, 0.0, stripe)
    # Heavy front push-bumper (0.015 protruding forward of nose).
    nose_x = length * 0.5
    part(
        detail,
        0.015,
        width * 0.98,
        height * 0.22,
        nose_x + 0.0075,
        0.0,
        -height * 0.18,
        black,
        "push-bumper",
    )
    # Dark tinted glass.
    part(detail, length * 0.18, width * 0.78, height * 0.22, length * 0.08, 0.0, height * 0.2, glass)
    part(detail, length * 0.14, width * 0.78, height * 0.2, -length * 0.22, 0.0, height * 0.18, glass)
    for side in (-1.0, 1.0):
        part(detail, length * 0.3, 0.006, height * 0.2, -0.01, side * width * 0.42, height * 0.16, glass)

    # Wheels.
    wr = height * 0.22
    for wx, wy in (
        (length * 0.28, width * 0.42),
        (length * 0.28, -width * 0.42),
        (-length * 0.28, width * 0.42),
        (-length * 0.28, -width * 0.42),
    ):
        tire = cylinder_instance(detail, wr, width * 0.18, segments=6)
        tire.setPos(wx, wy, -height * 0.28)
        tire.setMaterial(wheel, 1)

    # Soft baked blob under the tires (no real-time shadow map).
    shadow = contact_shadow_instance(
        root, length * 1.2, width * 1.25, alpha=0.4,
    )
    shadow.setPos(0.0, 0.0, -height * 0.48)

    body_np.flattenStrong()
    detail.flattenStrong()

    # Split red/blue roof lightbar at Z = +0.056.
    bar_z = 0.056
    part(root, length * 0.22, width * 0.22, 0.008, 0.0, width * 0.18, bar_z, led_red, "lightbar-red")
    part(root, length * 0.22, width * 0.22, 0.008, 0.0, -width * 0.18, bar_z, led_blue, "lightbar-blue")

    # Asphalt light pulses (additive disks) — named children, Z ≈ world 0.039.
    pool_z = 0.013  # centre≈+0.026 above deck → world Z≈0.039
    for name, rgb, py in (
        ("pool-red", (1.0, 0.05, 0.02, 0.55), 0.04),
        ("pool-blue", (0.05, 0.2, 1.0, 0.55), -0.04),
    ):
        pool = root.attachNewNode(make_glow_disk(0.12, rgb, segments=8))
        pool.setName(name)
        pool.setPos(0.0, py, pool_z)
        pool.setLightOff(1)
        pool.setBin("fixed", 5)
        pool.setDepthWrite(False)

    # Headlights / taillights (named for day-night / brake sync).
    for side, label in ((1.0, "left"), (-1.0, "right")):
        part(
            root,
            0.012,
            0.014,
            0.01,
            length * 0.48,
            side * width * 0.28,
            -height * 0.05,
            headlight,
            f"headlight-{label}",
        )
        part(
            root,
            0.012,
            0.014,
            0.01,
            -length * 0.48,
            side * width * 0.28,
            -height * 0.04,
            taillight,
            f"taillight-{label}",
        )

    CPD_CRUISER_TEMPLATE = root
    return root


def _emissive_rgba(rgb: tuple[float, float, float], *, strength: float = 1.0):
    """Bright emissive plastic for LED lightbar halves."""
    cache: dict = getattr(_emissive_rgba, "_cache", {})
    key = (round(rgb[0], 3), round(rgb[1], 3), round(rgb[2], 3), round(strength, 2))
    cached = cache.get(key)
    if cached is not None:
        return cached
    r, g, b = rgb
    mat = Material()
    mat.setAmbient((r * 0.3, g * 0.3, b * 0.3, 1))
    mat.setDiffuse((r, g, b, 1))
    mat.setSpecular((r * 0.4, g * 0.4, b * 0.4, 1))
    mat.setShininess(32)
    mat.setEmission((r * strength, g * strength, b * strength, 1))
    cache[key] = mat
    _emissive_rgba._cache = cache
    return mat


def make_wedge(sx: float, sy: float, sz: float) -> GeomNode:
    """Hood-style wedge: full height at −X, tapers to the bottom edge at +X.

    Origin-centred; +X is forward (toward the thin nose).
    """
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    # Bottom rectangle + tall top edge at the cabin (−X).
    b0 = (-hx, -hy, -hz)
    b1 = (hx, -hy, -hz)
    b2 = (hx, hy, -hz)
    b3 = (-hx, hy, -hz)
    t0 = (-hx, -hy, hz)
    t1 = (-hx, hy, hz)

    faces: tuple[tuple[tuple[float, float, float], ...], ...] = (
        (b0, b3, t1, t0),  # tall cabin end
        (t0, t1, b2, b1),  # sloping top
        (b0, t0, b1),  # −Y side
        (b3, b2, t1),  # +Y side
        (b0, b1, b2, b3),  # bottom
    )

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("wedge", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    for face in faces:
        n = face_normal(face[0], face[1], face[2])
        start = vertex.getWriteRow()
        for corner in face:
            vertex.addData3(*corner)
            normal.addData3(*n)
        tris.addVertices(start, start + 1, start + 2)
        if len(face) == 4:
            tris.addVertices(start, start + 2, start + 3)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("wedge")
    node.addGeom(geom)
    return node


def make_gable_roof(sx: float, sy: float, height: float) -> GeomNode:
    """Gable roof: ridge along X, eaves along ±Y. Base on z = 0, centred."""
    hx, hy = sx / 2.0, sy / 2.0
    e_fl = (-hx, -hy, 0.0)
    e_fr = (hx, -hy, 0.0)
    e_bl = (-hx, hy, 0.0)
    e_br = (hx, hy, 0.0)
    r_l = (-hx, 0.0, height)
    r_r = (hx, 0.0, height)

    faces: tuple[tuple[tuple[float, float, float], ...], ...] = (
        (e_fl, e_fr, r_r, r_l),  # front slope (−Y)
        (e_br, e_bl, r_l, r_r),  # back slope (+Y)
        (e_fl, r_l, e_bl),  # −X gable
        (e_fr, e_br, r_r),  # +X gable
        (e_fl, e_bl, e_br, e_fr),  # underside
    )

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("gable", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    for face in faces:
        n = face_normal(face[0], face[1], face[2])
        start = vertex.getWriteRow()
        for corner in face:
            vertex.addData3(*corner)
            normal.addData3(*n)
        tris.addVertices(start, start + 1, start + 2)
        if len(face) == 4:
            tris.addVertices(start, start + 2, start + 3)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("gable")
    node.addGeom(geom)
    return node


def make_pyramid(sx: float, sy: float, height: float) -> GeomNode:
    """Square pyramid. The base sits on z = 0, centred on the origin, with the apex above it."""
    hx, hy = sx / 2.0, sy / 2.0
    apex = (0.0, 0.0, height)
    # Same corner order as make_box: front-left, front-right, back-right, back-left.
    base = (
        (-hx, -hy, 0.0),
        (hx, -hy, 0.0),
        (hx, hy, 0.0),
        (-hx, hy, 0.0),
    )
    # Triangles wound counter-clockwise when seen from outside.
    sides = (
        (base[1], base[2], apex),
        (base[0], apex, base[3]),
        (base[2], base[3], apex),
        (base[0], base[1], apex),
    )

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("pyramid", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_face(corners: tuple[tuple[float, float, float], ...], face_normal: tuple[float, float, float]) -> None:
        start = vertex.getWriteRow()
        for corner in corners:
            vertex.addData3(*corner)
            normal.addData3(*face_normal)
        tris.addVertices(start, start + 1, start + 2)
        if len(corners) == 4:
            tris.addVertices(start, start + 2, start + 3)

    for corners in sides:
        add_face(corners, face_normal(*corners))
    add_face((base[3], base[2], base[1], base[0]), (0.0, 0.0, -1.0))
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("pyramid")
    node.addGeom(geom)
    return node


def _equilateral_xy(side: float) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Centroid-centred equilateral triangle in XY (point toward +Y)."""
    h = math.sqrt(3.0) * 0.5 * side
    return (
        (0.0, (2.0 / 3.0) * h),
        (-0.5 * side, -(1.0 / 3.0) * h),
        (0.5 * side, -(1.0 / 3.0) * h),
    )


def make_tri_prism(
    side: float,
    height: float,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> GeomNode:
    """Equilateral triangular prism, centroid at origin, extruded ±height/2 on Z.

    Optional ``bottom_tint`` / ``top_tint`` bake a vertical V3n3c4 gradient.
    """
    hz = height / 2.0
    p0, p1, p2 = _equilateral_xy(side)
    bot = ((p0[0], p0[1], -hz), (p1[0], p1[1], -hz), (p2[0], p2[1], -hz))
    top = ((p0[0], p0[1], hz), (p1[0], p1[1], hz), (p2[0], p2[1], hz))

    faces: tuple[tuple[tuple[float, float, float], ...], ...] = (
        (bot[0], bot[2], bot[1]),  # bottom (outward −Z)
        (top[0], top[1], top[2]),  # top
        (bot[0], bot[1], top[1], top[0]),
        (bot[1], bot[2], top[2], top[1]),
        (bot[2], bot[0], top[0], top[2]),
    )

    use_color = bottom_tint != top_tint
    fmt = (
        GeomVertexFormat.getV3n3c4() if use_color else GeomVertexFormat.getV3n3()
    )
    vdata = GeomVertexData("tri_prism", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    color = GeomVertexWriter(vdata, "color") if use_color else None
    tris = GeomTriangles(Geom.UHStatic)

    for face in faces:
        n = face_normal(face[0], face[1], face[2])
        start = vertex.getWriteRow()
        for corner in face:
            vertex.addData3(*corner)
            normal.addData3(*n)
            if color is not None:
                tint = bottom_tint if corner[2] < 0.0 else top_tint
                color.addData4(tint[0], tint[1], tint[2], 1.0)
        tris.addVertices(start, start + 1, start + 2)
        if len(face) == 4:
            tris.addVertices(start, start + 2, start + 3)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("tri_prism")
    node.addGeom(geom)
    return node


def make_tri_pyramid(side: float, height: float) -> GeomNode:
    """Equilateral triangular pyramid. Base on z=0, apex at z=height."""
    p0, p1, p2 = _equilateral_xy(side)
    base = ((p0[0], p0[1], 0.0), (p1[0], p1[1], 0.0), (p2[0], p2[1], 0.0))
    apex = (0.0, 0.0, height)
    sides = (
        (base[0], base[1], apex),
        (base[1], base[2], apex),
        (base[2], base[0], apex),
    )

    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("tri_pyramid", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_face(
        corners: tuple[tuple[float, float, float], ...],
        n: tuple[float, float, float],
    ) -> None:
        start = vertex.getWriteRow()
        for corner in corners:
            vertex.addData3(*corner)
            normal.addData3(*n)
        tris.addVertices(start, start + 1, start + 2)

    for corners in sides:
        add_face(corners, face_normal(*corners))
    add_face((base[0], base[2], base[1]), (0.0, 0.0, -1.0))
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("tri_pyramid")
    node.addGeom(geom)
    return node


def tri_prism_instance(
    parent: NodePath,
    side: float,
    height: float,
    *,
    bottom_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
    top_tint: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> NodePath:
    key = (side, height, bottom_tint, top_tint)
    template = TRI_PRISM_TEMPLATES.get(key)
    if template is None:
        template = NodePath(
            make_tri_prism(
                side, height, bottom_tint=bottom_tint, top_tint=top_tint,
            )
        )
        TRI_PRISM_TEMPLATES[key] = template
    return template.copyTo(parent)


def tri_pyramid_instance(parent: NodePath, side: float, height: float) -> NodePath:
    key = (side, height)
    template = TRI_PYRAMID_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_tri_pyramid(side, height))
        TRI_PYRAMID_TEMPLATES[key] = template
    return template.copyTo(parent)


def make_glow_disk(
    radius: float,
    color: tuple[float, float, float, float],
    *,
    segments: int = 14,
) -> GeomNode:
    """Horizontal soft radial glow (centre opaque → rim transparent) for additive pools."""
    if segments < 6:
        raise ValueError("segments must be at least 6")
    r, g, b, a = color
    fmt = GeomVertexFormat.getV3c4()
    vdata = GeomVertexData("glow_disk", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    color_w = GeomVertexWriter(vdata, "color")
    tris = GeomTriangles(Geom.UHStatic)

    center = vertex.getWriteRow()
    vertex.addData3(0.0, 0.0, 0.0)
    color_w.addData4(r, g, b, a)
    rim: list[int] = []
    for i in range(segments):
        ang = (2.0 * math.pi) * (i / segments)
        rim.append(vertex.getWriteRow())
        vertex.addData3(radius * math.cos(ang), radius * math.sin(ang), 0.0)
        color_w.addData4(r, g, b, 0.0)
    for i in range(segments):
        j = (i + 1) % segments
        tris.addVertices(center, rim[i], rim[j])
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("glow_disk")
    node.addGeom(geom)
    return node


def make_contact_shadow(
    sx: float,
    sy: float,
    *,
    alpha: float = 0.42,
    feather: float = 0.35,
    name: str = "contact_shadow",
) -> GeomNode:
    """Flat soft contact shadow: opaque-ish core quad + transparent outer skirt."""
    if sx <= 0.0 or sy <= 0.0:
        raise ValueError("sx and sy must be positive")
    feather = max(0.0, min(0.95, feather))
    fmt = GeomVertexFormat.getV3c4()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    color_w = GeomVertexWriter(vdata, "color")
    tris = GeomTriangles(Geom.UHStatic)

    hx, hy = sx * 0.5, sy * 0.5
    ix, iy = hx * (1.0 - feather), hy * (1.0 - feather)
    core = (0.02, 0.02, 0.03, alpha)
    rim = (0.02, 0.02, 0.03, 0.0)

    # Inner core (CCW from +Z), then matching outer skirt corners.
    for x, y in ((-ix, -iy), (ix, -iy), (ix, iy), (-ix, iy)):
        vertex.addData3(x, y, 0.0)
        color_w.addData4(*core)
    for x, y in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)):
        vertex.addData3(x, y, 0.0)
        color_w.addData4(*rim)

    # Core quad.
    tris.addVertices(0, 1, 2)
    tris.addVertices(0, 2, 3)
    # One-ring skirt: outer[i] → outer[i+1] → inner[i+1] → inner[i].
    for i in range(4):
        j = (i + 1) % 4
        o0, o1 = 4 + i, 4 + j
        i0, i1 = i, j
        tris.addVertices(o0, o1, i1)
        tris.addVertices(o0, i1, i0)
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def make_round_contact_shadow(
    radius: float,
    *,
    alpha: float = 0.38,
    segments: int = 12,
) -> GeomNode:
    """Soft circular contact shadow (dark centre → transparent rim)."""
    if radius <= 0.0:
        raise ValueError("radius must be positive")
    if segments < 6:
        raise ValueError("segments must be at least 6")
    fmt = GeomVertexFormat.getV3c4()
    vdata = GeomVertexData("round_contact_shadow", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    color_w = GeomVertexWriter(vdata, "color")
    tris = GeomTriangles(Geom.UHStatic)

    center = vertex.getWriteRow()
    vertex.addData3(0.0, 0.0, 0.0)
    color_w.addData4(0.02, 0.03, 0.02, alpha)
    rim: list[int] = []
    for i in range(segments):
        ang = (2.0 * math.pi) * (i / segments)
        rim.append(vertex.getWriteRow())
        vertex.addData3(radius * math.cos(ang), radius * math.sin(ang), 0.0)
        color_w.addData4(0.02, 0.03, 0.02, 0.0)
    for i in range(segments):
        j = (i + 1) % segments
        tris.addVertices(center, rim[i], rim[j])
    tris.closePrimitive()

    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("round_contact_shadow")
    node.addGeom(geom)
    return node


def _configure_contact_shadow(np: NodePath) -> NodePath:
    """Alpha, unlit, no depth write — sits cleanly above asphalt/lawn."""
    np.setTransparency(TransparencyAttrib.MAlpha)
    np.setLightOff(1)
    np.setDepthWrite(False)
    np.setBin("ground", 2)
    np.setDepthOffset(1)
    return np


def contact_shadow_instance(
    parent: NodePath,
    sx: float,
    sy: float,
    alpha: float = 0.42,
    feather: float = 0.35,
) -> NodePath:
    """Copy a cached soft rectangular contact shadow into ``parent``."""
    key = (sx, sy, alpha, feather)
    template = SHADOW_QUAD_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_contact_shadow(sx, sy, alpha=alpha, feather=feather))
        SHADOW_QUAD_TEMPLATES[key] = template
    return _configure_contact_shadow(template.copyTo(parent))


def round_shadow_instance(
    parent: NodePath,
    radius: float,
    alpha: float = 0.38,
    segments: int = 12,
) -> NodePath:
    """Copy a cached soft circular contact shadow into ``parent``."""
    key = (radius, alpha, segments)
    template = SHADOW_DISC_TEMPLATES.get(key)
    if template is None:
        template = NodePath(
            make_round_contact_shadow(radius, alpha=alpha, segments=segments)
        )
        SHADOW_DISC_TEMPLATES[key] = template
    return _configure_contact_shadow(template.copyTo(parent))


def face_normal(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    c: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Unit normal of a counter-clockwise triangle."""
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = math.hypot(nx, ny, nz)
    return (nx / length, ny / length, nz / length)

