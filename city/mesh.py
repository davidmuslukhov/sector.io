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
