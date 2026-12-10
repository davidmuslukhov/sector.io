"""Procedural mesh primitives."""

from __future__ import annotations

import math

from panda3d.core import (
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
)


def make_box(
    sx: float,
    sy: float,
    sz: float,
    top: bool = True,
    bottom: bool = True,
) -> GeomNode:
    """Closed box centred on the origin, with a flat outward normal on each face."""
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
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


BOX_TEMPLATES: dict[tuple[float, float, float, bool, bool], NodePath] = {}
CYLINDER_TEMPLATES: dict[tuple[float, float, int], NodePath] = {}

# Snap procedural sizes so city buildings reuse the same cached box geoms.
_BOX_QUANT = 0.05


def quantize(value: float, step: float = _BOX_QUANT) -> float:
    """Round a signed length/position to ``step``."""
    return round(value / step) * step


def quantize_size(value: float, step: float = _BOX_QUANT) -> float:
    """Round a positive extent to ``step``, never collapsing it to zero."""
    if value <= 0.0:
        return 0.0
    snapped = quantize(value, step)
    return step if snapped < step else snapped


def box_instance(
    parent: NodePath,
    sx: float,
    sy: float,
    sz: float,
    top: bool = True,
    bottom: bool = True,
) -> NodePath:
    """Copy a cached box Geom into ``parent`` instead of rebuilding vertices."""
    sx = quantize_size(abs(sx))
    sy = quantize_size(abs(sy))
    sz = quantize_size(abs(sz))
    key = (sx, sy, sz, top, bottom)
    template = BOX_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_box(sx, sy, sz, top=top, bottom=bottom))
        BOX_TEMPLATES[key] = template
    return template.copyTo(parent)


def make_cylinder(radius: float, length: float, segments: int = 16) -> GeomNode:
    """Cylinder along +X (good for wheels after a 90° roll)."""
    hz = length * 0.5
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("cylinder", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    # Side wall.
    base = vertex.getWriteRow()
    for i in range(segments):
        a0 = 2.0 * math.pi * i / segments
        a1 = 2.0 * math.pi * (i + 1) / segments
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        vertex.addData3(-hz, radius * c0, radius * s0)
        normal.addData3(0.0, c0, s0)
        vertex.addData3(hz, radius * c0, radius * s0)
        normal.addData3(0.0, c0, s0)
        vertex.addData3(hz, radius * c1, radius * s1)
        normal.addData3(0.0, c1, s1)
        vertex.addData3(-hz, radius * c1, radius * s1)
        normal.addData3(0.0, c1, s1)
        i0 = base + 4 * i
        tris.addVertices(i0, i0 + 1, i0 + 2)
        tris.addVertices(i0, i0 + 2, i0 + 3)

    # Caps.
    for x, nx in ((-hz, -1.0), (hz, 1.0)):
        center = vertex.getWriteRow()
        vertex.addData3(x, 0.0, 0.0)
        normal.addData3(nx, 0.0, 0.0)
        rim = vertex.getWriteRow()
        for i in range(segments):
            a = 2.0 * math.pi * i / segments
            vertex.addData3(x, radius * math.cos(a), radius * math.sin(a))
            normal.addData3(nx, 0.0, 0.0)
        for i in range(segments):
            i1 = rim + i
            i2 = rim + ((i + 1) % segments)
            if nx > 0:
                tris.addVertices(center, i1, i2)
            else:
                tris.addVertices(center, i2, i1)

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("cylinder")
    node.addGeom(geom)
    return node


def cylinder_instance(
    parent: NodePath,
    radius: float,
    length: float,
    segments: int = 16,
) -> NodePath:
    key = (radius, length, segments)
    template = CYLINDER_TEMPLATES.get(key)
    if template is None:
        template = NodePath(make_cylinder(radius, length, segments))
        CYLINDER_TEMPLATES[key] = template
    return template.copyTo(parent)


RING_SECTOR_TEMPLATES: dict[tuple[float, float, float, float, float, int], NodePath] = {}


def make_ring_sector(
    inner_r: float,
    outer_r: float,
    angle0: float,
    angle1: float,
    thickness: float,
    segments: int = 12,
) -> GeomNode:
    """Flat annular sector in XY, thickness along Z, centred on the origin."""
    if outer_r <= inner_r or segments < 1:
        raise ValueError("ring sector needs outer_r > inner_r and segments >= 1")
    hz = thickness * 0.5
    fmt = GeomVertexFormat.getV3n3()
    vdata = GeomVertexData("ring_sector", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    tris = GeomTriangles(Geom.UHStatic)

    def add_quad(p0, p1, p2, p3, n):
        base = vertex.getWriteRow()
        for p in (p0, p1, p2, p3):
            vertex.addData3(*p)
            normal.addData3(*n)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)

    for i in range(segments):
        t0 = i / segments
        t1 = (i + 1) / segments
        a0 = angle0 + (angle1 - angle0) * t0
        a1 = angle0 + (angle1 - angle0) * t1
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        # Top / bottom (outward +Z / -Z).
        add_quad(
            (inner_r * c0, inner_r * s0, hz),
            (outer_r * c0, outer_r * s0, hz),
            (outer_r * c1, outer_r * s1, hz),
            (inner_r * c1, inner_r * s1, hz),
            (0.0, 0.0, 1.0),
        )
        add_quad(
            (inner_r * c0, inner_r * s0, -hz),
            (inner_r * c1, inner_r * s1, -hz),
            (outer_r * c1, outer_r * s1, -hz),
            (outer_r * c0, outer_r * s0, -hz),
            (0.0, 0.0, -1.0),
        )
        # Outer wall.
        add_quad(
            (outer_r * c0, outer_r * s0, -hz),
            (outer_r * c1, outer_r * s1, -hz),
            (outer_r * c1, outer_r * s1, hz),
            (outer_r * c0, outer_r * s0, hz),
            (c0, s0, 0.0),
        )
        # Inner wall (inward normal).
        add_quad(
            (inner_r * c0, inner_r * s0, -hz),
            (inner_r * c0, inner_r * s0, hz),
            (inner_r * c1, inner_r * s1, hz),
            (inner_r * c1, inner_r * s1, -hz),
            (-c0, -s0, 0.0),
        )

    # Radial end caps at angle0 / angle1.
    for a, outward in ((angle0, -1.0), (angle1, 1.0)):
        c, s = math.cos(a), math.sin(a)
        # Tangent pointing toward increasing angle, then flip for start cap.
        tx, ty = -s * outward, c * outward
        add_quad(
            (inner_r * c, inner_r * s, -hz),
            (outer_r * c, outer_r * s, -hz),
            (outer_r * c, outer_r * s, hz),
            (inner_r * c, inner_r * s, hz),
            (tx, ty, 0.0),
        )

    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("ring_sector")
    node.addGeom(geom)
    return node


def ring_sector_instance(
    parent: NodePath,
    inner_r: float,
    outer_r: float,
    angle0: float,
    angle1: float,
    thickness: float,
    segments: int = 12,
) -> NodePath:
    key = (inner_r, outer_r, angle0, angle1, thickness, segments)
    template = RING_SECTOR_TEMPLATES.get(key)
    if template is None:
        template = NodePath(
            make_ring_sector(inner_r, outer_r, angle0, angle1, thickness, segments)
        )
        RING_SECTOR_TEMPLATES[key] = template
    return template.copyTo(parent)
