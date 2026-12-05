"""Ultra-fast pooled civilian traffic for the Chicago 2× road network.

Fixed 150-slot pool, rolling camera bubble, O(1) per-lane following, shared
low-poly hulls, and a single-batch headlight/taillight mesh. Never allocates
or destroys vehicle NodePaths during gameplay.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field

from panda3d.core import (
    ColorBlendAttrib,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
    TransparencyAttrib,
    Vec4,
)

from city.collision2d import COLLIDER_TRAFFIC, CollisionWorld2D, OBB2D, sat_overlap
from city.materials import car_material, rgba_material
from city.mesh import box_instance, cylinder_instance, make_wedge
from city.road_graph import (
    COST_ARTERIAL,
    TrafficLanesGraph,
    build_traffic_lanes_graph,
)

# ---- Pool / bubble (world units @ 42.2 u / mile) ----
POOL_SIZE = 150
SPAWN_MIN = 35.0
SPAWN_MAX = 65.0
DESPAWN_RADIUS = 75.0
SPAWN_HZ = 4.0
SPAWN_INTERVAL = 1.0 / SPAWN_HZ
CLEARANCE = 2.5
COLLISION_RADIUS = 20.0
HIT_PAUSE = 2.5

# ---- Car-following / signals ----
FOLLOW_GAP = 0.45
STOP_LOOKAHEAD = 1.2
STOP_LINE = 0.45
Z_BODY = 0.035
LIGHT_TAIL_Z = 0.045
LIGHT_HEAD_Z = 0.039

# ---- Lane offsets (right of centerline in travel direction) ----
LANES_EXPRESS = (0.14, 0.30)
LANES_ARTERIAL = (0.14,)
LANES_COLLECTOR = (0.09,)

# ---- Speeds (world u/s; exaggerated to match CPD / player feel) ----
SPEED_EXPRESS = (3.4, 4.6)
SPEED_ARTERIAL = (2.4, 3.3)
SPEED_COLLECTOR = (1.8, 2.6)

# ---- Hitbox half-extents ----
CAR_HALF_L = 0.065
CAR_HALF_W = 0.031
BUS_HALF_L = 0.170
BUS_HALF_W = 0.038

# Pool mix
KIND_SEDAN = 0
KIND_SUV = 1
KIND_BUS = 2

SEDAN_COLORS = (
    (0.72, 0.74, 0.78, 1.0),  # silver
    (0.18, 0.19, 0.22, 1.0),  # charcoal
    (0.92, 0.93, 0.95, 1.0),  # white
    (0.12, 0.18, 0.38, 1.0),  # navy
    (0.42, 0.10, 0.14, 1.0),  # burgundy
    (0.96, 0.78, 0.08, 1.0),  # Chicago cab yellow
)
SUV_COLORS = (
    (0.55, 0.58, 0.62, 1.0),
    (0.14, 0.15, 0.17, 1.0),
    (0.88, 0.90, 0.92, 1.0),
    (0.20, 0.28, 0.22, 1.0),
    (0.35, 0.22, 0.12, 1.0),
)
BUS_COLORS = (
    (0.86, 0.12, 0.10, 1.0),  # CTA red
    (0.55, 0.55, 0.52, 1.0),  # box truck grey
    (0.18, 0.32, 0.55, 1.0),  # CTA blue
)

_NODE_SNAP = 0.5
_SEG_CELL = 8.0


@dataclass
class LaneSegment:
    """Directed right-hand lane: parametric position along a straight span."""

    id: int
    x0: float
    y0: float
    x1: float
    y1: float
    length: float
    ux: float
    uy: float
    rx: float
    ry: float
    lane_offset: float
    width: float
    layer: str
    allow_bus: bool
    end_key: tuple[float, float]
    start_key: tuple[float, float]
    cruise: float = 2.5

    def world_xy(self, dist: float) -> tuple[float, float]:
        t = dist / self.length if self.length > 1e-6 else 0.0
        cx = self.x0 + (self.x1 - self.x0) * t
        cy = self.y0 + (self.y1 - self.y0) * t
        return cx + self.rx * self.lane_offset, cy + self.ry * self.lane_offset

    def heading_deg(self) -> float:
        return math.degrees(math.atan2(self.uy, self.ux))

    def approach_dir(self) -> tuple[int, int]:
        if abs(self.ux) >= abs(self.uy):
            return (1 if self.ux >= 0.0 else -1, 0)
        return (0, 1 if self.uy >= 0.0 else -1)


@dataclass
class TrafficVehicle:
    """One pre-allocated pool slot (never freed)."""

    index: int
    kind: int
    node: NodePath
    half_l: float
    half_w: float
    active: bool = False
    seg_id: int = -1
    dist: float = 0.0
    speed: float = 0.0
    cruise: float = 2.5
    heading: float = 0.0
    x: float = 0.0
    y: float = 0.0
    pause_t: float = 0.0
    braking: bool = False
    # Duck-typed for police wanted scan / Space focus.
    _car_pos: list[float] = field(default_factory=lambda: [0.0, 0.0])
    _car_heading: float = 0.0
    _car_z: float = Z_BODY
    car: NodePath | None = None

    def sync_duck(self) -> None:
        self._car_pos[0] = self.x
        self._car_pos[1] = self.y
        self._car_heading = self.heading
        self._car_z = Z_BODY
        self.car = self.node

    def ux_speed(self) -> float:
        return math.cos(math.radians(self.heading)) * self.speed

    def uy_speed(self) -> float:
        return math.sin(math.radians(self.heading)) * self.speed


def _quantize(x: float, y: float) -> tuple[float, float]:
    return (round(x / _NODE_SNAP) * _NODE_SNAP, round(y / _NODE_SNAP) * _NODE_SNAP)


def _layer_lanes(layer: str, width: float) -> tuple[float, ...]:
    if layer == "expressway" or width >= 0.80:
        return LANES_EXPRESS
    if layer == "collector" or width <= 0.40:
        return LANES_COLLECTOR
    return LANES_ARTERIAL


def _layer_speed(layer: str) -> tuple[float, float]:
    if layer == "expressway":
        return SPEED_EXPRESS
    if layer == "collector":
        return SPEED_COLLECTOR
    return SPEED_ARTERIAL


def _part(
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


def _add_wheels(
    parent: NodePath,
    *,
    length: float,
    width: float,
    height: float,
    wheel_r: float | None = None,
    truck: bool = False,
) -> None:
    """Four (or six) low-segment tires sitting under the rocker."""
    wheel = car_material("wheel")
    trim = car_material("trim")
    wr = wheel_r if wheel_r is not None else height * 0.28
    track = width * 0.42
    thick = width * 0.16
    z = -height * 0.42
    axles = (
        (length * 0.32, track),
        (length * 0.32, -track),
        (-length * 0.30, track),
        (-length * 0.30, -track),
    )
    if truck:
        axles = (
            (length * 0.38, track),
            (length * 0.38, -track),
            (-length * 0.08, track),
            (-length * 0.08, -track),
            (-length * 0.36, track),
            (-length * 0.36, -track),
        )
    for wx, wy in axles:
        tire = cylinder_instance(parent, wr, thick, segments=6)
        tire.setPos(wx, wy, z)
        tire.setMaterial(wheel, 1)
        hub = cylinder_instance(parent, wr * 0.55, thick * 1.05, segments=6)
        hub.setPos(wx, wy, z)
        hub.setMaterial(trim, 1)


def _make_sedan_template() -> NodePath:
    """Compact sedan: hood, cabin greenhouse, trunk, bumpers, wheels."""
    length, width, height = 0.13, 0.062, 0.045
    root = NodePath("traffic-sedan")
    body = root.attachNewNode("body")
    detail = root.attachNewNode("detail")
    paint = car_material("body", (0.75, 0.75, 0.78))
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")

    # Lower hull + beltline.
    _part(body, length * 0.92, width * 0.92, height * 0.38, 0.0, 0.0, -height * 0.18, paint)
    _part(body, length * 0.78, width * 0.98, height * 0.22, -length * 0.02, 0.0, 0.0, paint)
    # Cabin.
    _part(body, length * 0.42, width * 0.82, height * 0.36, -length * 0.06, 0.0, height * 0.22, paint)
    # Hood wedge (nose toward +X).
    hood = body.attachNewNode(make_wedge(length * 0.38, width * 0.9, height * 0.22))
    hood.setPos(length * 0.28, 0.0, -height * 0.02)
    hood.setMaterial(paint, 1)
    # Trunk deck.
    trunk = body.attachNewNode(make_wedge(length * 0.22, width * 0.88, height * 0.14))
    trunk.setPos(-length * 0.36, 0.0, height * 0.02)
    trunk.setH(180.0)
    trunk.setMaterial(paint, 1)

    # Glass.
    windshield = detail.attachNewNode(make_wedge(length * 0.16, width * 0.76, height * 0.26))
    windshield.setPos(length * 0.12, 0.0, height * 0.2)
    windshield.setMaterial(glass, 1)
    backlight = detail.attachNewNode(make_wedge(length * 0.12, width * 0.76, height * 0.2))
    backlight.setPos(-length * 0.28, 0.0, height * 0.18)
    backlight.setH(180.0)
    backlight.setMaterial(glass, 1)
    for side in (-1.0, 1.0):
        _part(detail, length * 0.34, 0.006, height * 0.2, -length * 0.04, side * width * 0.4, height * 0.18, glass)

    # Bumpers + lamps.
    _part(detail, 0.012, width * 0.95, height * 0.14, length * 0.48, 0.0, -height * 0.22, trim)
    _part(detail, 0.012, width * 0.95, height * 0.14, -length * 0.48, 0.0, -height * 0.22, trim)
    for side, label in ((1.0, "left"), (-1.0, "right")):
        _part(
            detail, 0.01, 0.012, 0.009, length * 0.47, side * width * 0.28, -height * 0.08,
            headlight, f"headlight-{label}",
        )
        _part(
            detail, 0.01, 0.012, 0.008, -length * 0.47, side * width * 0.28, -height * 0.06,
            taillight, f"taillight-{label}",
        )

    _add_wheels(detail, length=length, width=width, height=height)
    body.flattenStrong()
    detail.flattenStrong()
    return root


def _make_suv_template() -> NodePath:
    """Taller crossover: short hood, boxy cabin, higher ride."""
    length, width, height = 0.145, 0.068, 0.056
    root = NodePath("traffic-suv")
    body = root.attachNewNode("body")
    detail = root.attachNewNode("detail")
    paint = car_material("body", (0.45, 0.48, 0.5))
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")

    _part(body, length * 0.9, width * 0.94, height * 0.36, 0.0, 0.0, -height * 0.16, paint)
    _part(body, length * 0.82, width * 0.98, height * 0.2, -length * 0.02, 0.0, 0.02, paint)
    # Tall cabin (almost wagon).
    _part(body, length * 0.58, width * 0.86, height * 0.42, -length * 0.04, 0.0, height * 0.26, paint)
    hood = body.attachNewNode(make_wedge(length * 0.28, width * 0.92, height * 0.2))
    hood.setPos(length * 0.32, 0.0, 0.0)
    hood.setMaterial(paint, 1)
    # Roof rails.
    for side in (-1.0, 1.0):
        _part(detail, length * 0.5, 0.005, 0.006, -length * 0.04, side * width * 0.32, height * 0.48, trim)

    windshield = detail.attachNewNode(make_wedge(length * 0.14, width * 0.8, height * 0.3))
    windshield.setPos(length * 0.2, 0.0, height * 0.24)
    windshield.setMaterial(glass, 1)
    backlight = detail.attachNewNode(make_wedge(length * 0.12, width * 0.8, height * 0.28))
    backlight.setPos(-length * 0.34, 0.0, height * 0.22)
    backlight.setH(180.0)
    backlight.setMaterial(glass, 1)
    for side in (-1.0, 1.0):
        _part(detail, length * 0.48, 0.006, height * 0.26, -length * 0.04, side * width * 0.42, height * 0.22, glass)

    _part(detail, 0.014, width * 0.96, height * 0.16, length * 0.48, 0.0, -height * 0.2, trim)
    _part(detail, 0.014, width * 0.96, height * 0.16, -length * 0.48, 0.0, -height * 0.2, trim)
    for side, label in ((1.0, "left"), (-1.0, "right")):
        _part(
            detail, 0.011, 0.014, 0.01, length * 0.47, side * width * 0.3, -height * 0.06,
            headlight, f"headlight-{label}",
        )
        _part(
            detail, 0.011, 0.014, 0.01, -length * 0.47, side * width * 0.3, -height * 0.04,
            taillight, f"taillight-{label}",
        )

    _add_wheels(detail, length=length, width=width, height=height, wheel_r=height * 0.26)
    body.flattenStrong()
    detail.flattenStrong()
    return root


def _make_bus_template() -> NodePath:
    """CTA-style city bus: flat nose, long cabin, window ribbon, 6 wheels."""
    length, width, height = 0.34, 0.076, 0.088
    root = NodePath("traffic-bus")
    body = root.attachNewNode("body")
    detail = root.attachNewNode("detail")
    paint = car_material("body", (0.82, 0.12, 0.1))
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")

    # Main coach shell.
    _part(body, length * 0.96, width * 0.96, height * 0.72, 0.0, 0.0, height * 0.02, paint)
    # Slightly inset roof cap.
    _part(body, length * 0.92, width * 0.88, height * 0.08, 0.0, 0.0, height * 0.42, paint)
    # Soft front face.
    _part(body, length * 0.06, width * 0.98, height * 0.7, length * 0.45, 0.0, height * 0.02, paint)

    # Window ribbon + windshield.
    _part(detail, length * 0.78, 0.008, height * 0.28, -length * 0.02, width * 0.48, height * 0.18, glass)
    _part(detail, length * 0.78, 0.008, height * 0.28, -length * 0.02, -width * 0.48, height * 0.18, glass)
    _part(detail, 0.01, width * 0.88, height * 0.32, length * 0.46, 0.0, height * 0.16, glass)
    _part(detail, 0.01, width * 0.7, height * 0.22, -length * 0.47, 0.0, height * 0.14, glass)
    # Door crease.
    _part(detail, 0.004, width * 0.02, height * 0.55, length * 0.18, width * 0.49, 0.0, trim)

    _part(detail, 0.016, width * 0.98, height * 0.12, length * 0.49, 0.0, -height * 0.28, trim)
    _part(detail, 0.016, width * 0.98, height * 0.12, -length * 0.49, 0.0, -height * 0.28, trim)
    for side, label in ((1.0, "left"), (-1.0, "right")):
        _part(
            detail, 0.012, 0.016, 0.012, length * 0.48, side * width * 0.32, -height * 0.12,
            headlight, f"headlight-{label}",
        )
        _part(
            detail, 0.012, 0.018, 0.014, -length * 0.48, side * width * 0.32, -height * 0.08,
            taillight, f"taillight-{label}",
        )

    _add_wheels(detail, length=length, width=width, height=height, wheel_r=height * 0.2, truck=True)
    body.flattenStrong()
    detail.flattenStrong()
    return root


def _make_box_truck_template() -> NodePath:
    """Cab-over box truck: short cab + cargo box."""
    length, width, height = 0.30, 0.076, 0.088
    root = NodePath("traffic-box-truck")
    body = root.attachNewNode("body")
    detail = root.attachNewNode("detail")
    paint = car_material("body", (0.55, 0.55, 0.52))
    glass = car_material("glass")
    trim = car_material("trim")
    headlight = car_material("headlight")
    taillight = car_material("taillight")
    # Slightly darker cargo box so the silhouette reads as cab + box.
    box_paint = rgba_material((0.42, 0.43, 0.45, 1.0), shininess=28.0)

    # Cab.
    _part(body, length * 0.28, width * 0.94, height * 0.55, length * 0.32, 0.0, height * 0.02, paint)
    # Cargo box (taller / longer).
    _part(body, length * 0.62, width * 0.98, height * 0.78, -length * 0.14, 0.0, height * 0.08, box_paint)
    # Chassis rail under cargo.
    _part(body, length * 0.7, width * 0.7, height * 0.1, -length * 0.1, 0.0, -height * 0.32, trim)

    _part(detail, 0.01, width * 0.86, height * 0.28, length * 0.45, 0.0, height * 0.12, glass)
    for side in (-1.0, 1.0):
        _part(detail, length * 0.18, 0.006, height * 0.22, length * 0.32, side * width * 0.46, height * 0.12, glass)

    _part(detail, 0.014, width * 0.96, height * 0.12, length * 0.48, 0.0, -height * 0.22, trim)
    _part(detail, 0.014, width * 0.96, height * 0.14, -length * 0.46, 0.0, -height * 0.18, trim)
    for side, label in ((1.0, "left"), (-1.0, "right")):
        _part(
            detail, 0.012, 0.014, 0.011, length * 0.46, side * width * 0.3, -height * 0.08,
            headlight, f"headlight-{label}",
        )
        _part(
            detail, 0.012, 0.016, 0.012, -length * 0.45, side * width * 0.32, -height * 0.05,
            taillight, f"taillight-{label}",
        )

    _add_wheels(detail, length=length, width=width, height=height, wheel_r=height * 0.2, truck=True)
    body.flattenStrong()
    detail.flattenStrong()
    return root


_TEMPLATE_CACHE: dict[int, NodePath] = {}


def _vehicle_templates() -> dict[int, NodePath]:
    """Build once; callers copyTo each pool slot and tint the body child."""
    global _TEMPLATE_CACHE
    if _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE
    # KIND_BUS pool uses bus + box-truck alternately via copy choice at spawn.
    _TEMPLATE_CACHE = {
        KIND_SEDAN: _make_sedan_template(),
        KIND_SUV: _make_suv_template(),
        KIND_BUS: _make_bus_template(),
        -KIND_BUS: _make_box_truck_template(),  # alt heavy vehicle
    }
    return _TEMPLATE_CACHE


class TrafficLightsBatch:
    """One dynamic GeomNode for every active car's head/tail lamps."""

    # 150 cars × 4 quads × 4 verts.
    _MAX_QUADS = POOL_SIZE * 4

    def __init__(self, parent: NodePath) -> None:
        fmt = GeomVertexFormat.getV3c4()
        self.vdata = GeomVertexData("traffic-lights", fmt, Geom.UHDynamic)
        self.vdata.setNumRows(self._MAX_QUADS * 4)
        self._vertex = GeomVertexWriter(self.vdata, "vertex")
        self._color = GeomVertexWriter(self.vdata, "color")
        self._tris = GeomTriangles(Geom.UHDynamic)
        # Pre-wire index buffer for all quads; unused verts stay at origin.
        for q in range(self._MAX_QUADS):
            b = q * 4
            self._tris.addVertices(b, b + 1, b + 2)
            self._tris.addVertices(b, b + 2, b + 3)
        self._tris.closePrimitive()
        geom = Geom(self.vdata)
        geom.addPrimitive(self._tris)
        gnode = GeomNode("traffic_lights_batch_node")
        gnode.addGeom(geom)
        self.node = parent.attachNewNode(gnode)
        self.node.setLightOff(1)
        self.node.setTransparency(TransparencyAttrib.MAlpha)
        self.node.setAttrib(ColorBlendAttrib.make(ColorBlendAttrib.MAdd))
        self.node.setDepthWrite(False)
        self.node.setBin("fixed", 8)
        self._clear_all()

    def _clear_all(self) -> None:
        self._vertex.setRow(0)
        self._color.setRow(0)
        for _ in range(self._MAX_QUADS * 4):
            self._vertex.setData3(0.0, 0.0, -10.0)
            self._color.setData4(0.0, 0.0, 0.0, 0.0)

    def rewrite(self, vehicles: list[TrafficVehicle], *, night: bool) -> None:
        self._vertex.setRow(0)
        self._color.setRow(0)
        written = 0

        def quad(
            x: float,
            y: float,
            z: float,
            hx: float,
            hy: float,
            lx: float,
            ly: float,
            half_f: float,
            half_s: float,
            rgba: tuple[float, float, float, float],
        ) -> None:
            nonlocal written
            if written >= self._MAX_QUADS:
                return
            # Local forward/left offsets for a tiny ground-plane quad.
            corners = (
                (x + hx * half_f + lx * half_s, y + hy * half_f + ly * half_s, z),
                (x + hx * half_f - lx * half_s, y + hy * half_f - ly * half_s, z),
                (x - hx * half_f - lx * half_s, y - hy * half_f - ly * half_s, z),
                (x - hx * half_f + lx * half_s, y - hy * half_f + ly * half_s, z),
            )
            for cx, cy, cz in corners:
                self._vertex.setData3(cx, cy, cz)
                self._color.setData4(*rgba)
            written += 1

        for v in vehicles:
            if not v.active:
                continue
            rad = math.radians(v.heading)
            hx, hy = math.cos(rad), math.sin(rad)
            lx, ly = -hy, hx
            # Two red taillights (rear).
            brake = 1.0 if v.braking or v.pause_t > 0.0 else 0.55
            tail = (1.0, 0.05, 0.02, 0.85 * brake)
            for side in (-1.0, 1.0):
                tx = v.x - hx * v.half_l * 0.95 + lx * side * v.half_w * 0.7
                ty = v.y - hy * v.half_l * 0.95 + ly * side * v.half_w * 0.7
                quad(tx, ty, LIGHT_TAIL_Z, hx, hy, lx, ly, 0.008, 0.006, tail)
            if night:
                head = (1.0, 0.95, 0.75, 0.55)
                for side in (-1.0, 1.0):
                    fx = v.x + hx * v.half_l * 0.95 + lx * side * v.half_w * 0.55
                    fy = v.y + hy * v.half_l * 0.95 + ly * side * v.half_w * 0.55
                    # Slightly longer additive cone along forward.
                    quad(fx + hx * 0.02, fy + hy * 0.02, LIGHT_HEAD_Z, hx, hy, lx, ly, 0.035, 0.012, head)

        # Park unused quads underground.
        while written < self._MAX_QUADS:
            for _ in range(4):
                self._vertex.setData3(0.0, 0.0, -10.0)
                self._color.setData4(0.0, 0.0, 0.0, 0.0)
            written += 1


class CivilianTrafficManager:
    """Rolling-bubble pooled traffic across Chicago arterials / expressways."""

    def __init__(
        self,
        app,
        arterials: list[dict],
        road_top: float,
        *,
        pool_size: int = POOL_SIZE,
        collision_world: CollisionWorld2D | None = None,
        graph: TrafficLanesGraph | None = None,
    ) -> None:
        self.app = app
        self.road_top = float(road_top)
        self.pool_size = int(pool_size)
        self.collision = collision_world or getattr(app, "collision_world", None) or CollisionWorld2D()
        self.graph = graph or getattr(app, "_traffic_lanes_graph", None)
        if self.graph is None:
            self.graph = build_traffic_lanes_graph(arterials)
            app._traffic_lanes_graph = self.graph

        parent = getattr(app, "_fleet_root", None) or app.render
        self.root = parent.attachNewNode("traffic_pool_node")
        self.lights = TrafficLightsBatch(parent)

        self.segments: list[LaneSegment] = []
        # Outgoing directed lanes keyed by quantized start node.
        self._out_by_start: dict[tuple[float, float], list[int]] = defaultdict(list)
        self._seg_grid: dict[tuple[int, int], list[int]] = {}
        self._build_segments_from_graph(arterials)

        templates = _vehicle_templates()
        kinds = self._kind_roster(self.pool_size)
        self.vehicles: list[TrafficVehicle] = []
        self._free: list[int] = []
        bus_alt = 0
        for i, kind in enumerate(kinds):
            if kind == KIND_SEDAN:
                tmpl = templates[KIND_SEDAN]
                color = random.choice(SEDAN_COLORS)
                half_l, half_w = CAR_HALF_L, CAR_HALF_W
            elif kind == KIND_SUV:
                tmpl = templates[KIND_SUV]
                color = random.choice(SUV_COLORS)
                half_l, half_w = CAR_HALF_L, CAR_HALF_W
            else:
                # Alternate CTA bus / box truck among the heavy slots.
                tmpl = templates[KIND_BUS if (bus_alt % 2 == 0) else -KIND_BUS]
                bus_alt += 1
                color = random.choice(BUS_COLORS)
                half_l, half_w = BUS_HALF_L, BUS_HALF_W
            node = tmpl.copyTo(self.root)
            node.setName(f"traffic-{i}")
            # Tint paint only — glass / tires / lamps keep their materials.
            body = node.find("**/body")
            if not body.isEmpty():
                body.setColorScale(Vec4(*color))
            else:
                node.setColorScale(Vec4(*color))
            node.hide()
            slot = TrafficVehicle(
                index=i,
                kind=kind,
                node=node,
                half_l=half_l,
                half_w=half_w,
            )
            slot.sync_duck()
            self.vehicles.append(slot)
            self._free.append(i)

        self._spawn_accum = SPAWN_INTERVAL  # fill bubble on the first tick
        self._hit_this_frame = False
        # Compatibility for police wanted scan + Space focus cycling.
        app._cars = self.vehicles
        app._civilian_traffic = self
        # Before police-pursuit-ai (sort 0) so wanted scan sees same-frame hits.
        app.taskMgr.add(self.update, "civilian-traffic", sort=-5)

    @staticmethod
    def _kind_roster(n: int) -> list[int]:
        n_sedan = int(round(n * 0.65))
        n_suv = int(round(n * 0.25))
        n_bus = max(0, n - n_sedan - n_suv)
        roster = [KIND_SEDAN] * n_sedan + [KIND_SUV] * n_suv + [KIND_BUS] * n_bus
        random.shuffle(roster)
        return roster[:n]

    def _build_segments_from_graph(self, arterials: list[dict]) -> None:
        """Directed lane spans from the junction-stitched traffic graph.

        Using graph edges (not raw multi-mile polylines) means cars meet a real
        intersection — and the signal controller — at every node.
        """
        # Optional width hints from named routes (nearest mid-point match).
        hints: list[tuple[float, float, float, float, float, str]] = []
        for arterial in arterials:
            layer = str(arterial.get("layer", "arterial"))
            if layer not in ("arterial", "collector", "expressway"):
                continue
            pts = list(arterial.get("points") or ())
            if len(pts) < 2:
                continue
            width = float(arterial.get("width", 0.55))
            for i in range(len(pts) - 1):
                ax, ay = float(pts[i][0]), float(pts[i][1])
                bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
                hints.append((ax, ay, bx, by, width, layer))

        def classify(edge) -> tuple[str, float]:
            if edge.expressway:
                return "expressway", 0.85
            if edge.cost_mult <= COST_ARTERIAL + 1e-6:
                return "arterial", 0.55
            return "collector", 0.35

        def refine(x0: float, y0: float, x1: float, y1: float, layer: str, width: float):
            mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            best_d2 = 2.5 * 2.5
            for ax, ay, bx, by, w, lay in hints:
                # Distance from mid-point to hint segment.
                abx, aby = bx - ax, by - ay
                ab2 = abx * abx + aby * aby
                if ab2 < 1e-8:
                    continue
                t = ((mx - ax) * abx + (my - ay) * aby) / ab2
                if t < -0.05 or t > 1.05:
                    continue
                qx, qy = ax + abx * t, ay + aby * t
                d2 = (mx - qx) * (mx - qx) + (my - qy) * (my - qy)
                if d2 < best_d2:
                    best_d2 = d2
                    layer, width = lay, w
            return layer, width

        for edge in self.graph.edges:
            na = self.graph.nodes[edge.a]
            nb = self.graph.nodes[edge.b]
            layer, width = classify(edge)
            layer, width = refine(na.x, na.y, nb.x, nb.y, layer, width)
            offsets = _layer_lanes(layer, width)
            lo, hi = _layer_speed(layer)
            allow_bus = width >= 0.55 or layer == "expressway"
            self._add_directed(
                na.x, na.y, nb.x, nb.y, width, layer, offsets, lo, hi, allow_bus
            )
            self._add_directed(
                nb.x, nb.y, na.x, na.y, width, layer, offsets, lo, hi, allow_bus
            )

    def _add_directed(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        width: float,
        layer: str,
        offsets: tuple[float, ...],
        speed_lo: float,
        speed_hi: float,
        allow_bus: bool,
    ) -> None:
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length < 0.35:
            return
        ux, uy = dx / length, dy / length
        rx, ry = uy, -ux  # right-hand perpendicular
        start_key = _quantize(x0, y0)
        end_key = _quantize(x1, y1)
        for off in offsets:
            sid = len(self.segments)
            seg = LaneSegment(
                id=sid,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                length=length,
                ux=ux,
                uy=uy,
                rx=rx,
                ry=ry,
                lane_offset=off,
                width=width,
                layer=layer,
                allow_bus=allow_bus,
                end_key=end_key,
                start_key=start_key,
                cruise=random.uniform(speed_lo, speed_hi),
            )
            self.segments.append(seg)
            self._out_by_start[start_key].append(sid)
            self._stamp_seg(seg)

    def _stamp_seg(self, seg: LaneSegment) -> None:
        cell = _SEG_CELL
        i0 = int(math.floor(min(seg.x0, seg.x1) / cell))
        i1 = int(math.floor(max(seg.x0, seg.x1) / cell))
        j0 = int(math.floor(min(seg.y0, seg.y1) / cell))
        j1 = int(math.floor(max(seg.y0, seg.y1) / cell))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                self._seg_grid.setdefault((i, j), []).append(seg.id)

    def _segments_in_ring(
        self, px: float, py: float, r_min: float, r_max: float
    ) -> list[int]:
        cell = _SEG_CELL
        pad = r_max
        i0 = int(math.floor((px - pad) / cell))
        i1 = int(math.floor((px + pad) / cell))
        j0 = int(math.floor((py - pad) / cell))
        j1 = int(math.floor((py + pad) / cell))
        r_min2 = r_min * r_min
        r_max2 = r_max * r_max
        seen: set[int] = set()
        out: list[int] = []
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                for sid in self._seg_grid.get((i, j), ()):
                    if sid in seen:
                        continue
                    seen.add(sid)
                    seg = self.segments[sid]
                    # Sample mid-point of lane centreline.
                    mx = 0.5 * (seg.x0 + seg.x1) + seg.rx * seg.lane_offset
                    my = 0.5 * (seg.y0 + seg.y1) + seg.ry * seg.lane_offset
                    d2 = (mx - px) * (mx - px) + (my - py) * (my - py)
                    if r_min2 <= d2 <= r_max2:
                        out.append(sid)
        return out

    # ------------------------------------------------------------------ update
    def update(self, task):
        dt = min(self.app.clock.getDt(), 0.05)
        if dt <= 0.0:
            return task.cont
        if getattr(self.app, "_sim_paused", False):
            return task.cont

        player = getattr(self.app, "_player_car", None)
        # Bubble tracks the player when present; otherwise the free-cam look point.
        if player is not None:
            px, py = player._car_pos[0], player._car_pos[1]
            rad = math.radians(player._car_heading)
            hx, hy = math.cos(rad), math.sin(rad)
        else:
            look = getattr(self.app, "look_at", None)
            if look is None:
                return task.cont
            px, py = float(look[0]), float(look[1])
            hx, hy = 0.0, 1.0

        self._hit_this_frame = False
        self._spawn_accum += dt
        if self._spawn_accum >= SPAWN_INTERVAL:
            self._spawn_accum = 0.0
            self._recycle_bubble(px, py, hx, hy)

        self._simulate(dt)
        if player is not None and getattr(self.app, "_car_mode", False):
            self._sync_collision(player, px, py)
        night = bool(getattr(self.app, "_vehicle_lights_on", False))
        self.lights.rewrite(self.vehicles, night=night)
        return task.cont

    def _deactivate(self, slot: TrafficVehicle) -> None:
        if not slot.active:
            return
        slot.active = False
        slot.seg_id = -1
        slot.pause_t = 0.0
        slot.braking = False
        slot.node.hide()
        self._free.append(slot.index)

    def _recycle_bubble(self, px: float, py: float, hx: float, hy: float) -> None:
        despawn2 = DESPAWN_RADIUS * DESPAWN_RADIUS
        for slot in self.vehicles:
            if not slot.active:
                continue
            dx, dy = slot.x - px, slot.y - py
            if dx * dx + dy * dy > despawn2:
                self._deactivate(slot)

        if not self.segments or not self._free:
            return
        candidates = self._segments_in_ring(px, py, SPAWN_MIN, SPAWN_MAX)
        if not candidates:
            return

        # Rank: prefer segments ahead of the player.
        ranked: list[tuple[float, int]] = []
        for sid in candidates:
            seg = self.segments[sid]
            mx = 0.5 * (seg.x0 + seg.x1) + seg.rx * seg.lane_offset
            my = 0.5 * (seg.y0 + seg.y1) + seg.ry * seg.lane_offset
            dx, dy = mx - px, my - py
            d = math.hypot(dx, dy) or 1.0
            ahead = (dx * hx + dy * hy) / d
            ranked.append((-ahead + random.uniform(-0.15, 0.15), sid))
        ranked.sort()

        # Clearance probe against active cars (bucket by coarse cell).
        occ: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
        for slot in self.vehicles:
            if not slot.active:
                continue
            occ[(int(slot.x // 3.0), int(slot.y // 3.0))].append((slot.x, slot.y))

        def clear(x: float, y: float) -> bool:
            ci, cj = int(x // 3.0), int(y // 3.0)
            for ii in range(ci - 1, ci + 2):
                for jj in range(cj - 1, cj + 2):
                    for ox, oy in occ.get((ii, jj), ()):
                        if (ox - x) * (ox - x) + (oy - y) * (oy - y) < CLEARANCE * CLEARANCE:
                            return False
            return True

        # Fill free slots toward a dense bubble (~120–180, pool caps at 150).
        target_active = min(self.pool_size, 150)
        active_n = self.pool_size - len(self._free)
        attempts = 0
        ri = 0
        while self._free and active_n < target_active and attempts < 48:
            attempts += 1
            if ri >= len(ranked):
                ri = 0
            sid = ranked[ri][1]
            ri += 1
            seg = self.segments[sid]
            slot_i = self._free[-1]
            slot = self.vehicles[slot_i]
            if slot.kind == KIND_BUS and not seg.allow_bus:
                continue
            dist = random.uniform(0.2, max(0.25, seg.length - 0.3))
            x, y = seg.world_xy(dist)
            d2 = (x - px) * (x - px) + (y - py) * (y - py)
            if d2 < SPAWN_MIN * SPAWN_MIN or d2 > SPAWN_MAX * SPAWN_MAX:
                continue
            if not clear(x, y):
                continue
            self._free.pop()
            self._activate(slot, seg, dist, x, y)
            occ[(int(x // 3.0), int(y // 3.0))].append((x, y))
            active_n += 1

    def _activate(
        self, slot: TrafficVehicle, seg: LaneSegment, dist: float, x: float, y: float
    ) -> None:
        slot.active = True
        slot.seg_id = seg.id
        slot.dist = dist
        slot.cruise = seg.cruise * random.uniform(0.92, 1.08)
        slot.speed = slot.cruise
        slot.heading = seg.heading_deg()
        slot.x, slot.y = x, y
        slot.pause_t = 0.0
        slot.braking = False
        slot.node.setPos(x, y, self.road_top + Z_BODY)
        slot.node.setHpr(slot.heading, 0.0, 0.0)
        slot.node.show()
        slot.sync_duck()

    def _simulate(self, dt: float) -> None:
        # Bucket active cars by segment (unsorted insert, then sort once).
        by_seg: dict[int, list[TrafficVehicle]] = defaultdict(list)
        for slot in self.vehicles:
            if slot.active and slot.seg_id >= 0:
                by_seg[slot.seg_id].append(slot)
        for bucket in by_seg.values():
            bucket.sort(key=lambda c: c.dist)

        signals = getattr(self.app, "_signals", None)

        for seg_id, bucket in by_seg.items():
            seg = self.segments[seg_id]
            n = len(bucket)
            for i, slot in enumerate(bucket):
                if slot.pause_t > 0.0:
                    slot.pause_t = max(0.0, slot.pause_t - dt)
                    slot.speed = 0.0
                    slot.braking = True
                    continue

                target = slot.cruise
                slot.braking = False

                # Leader in same lane bucket (O(1) neighbor).
                if i + 1 < n:
                    lead = bucket[i + 1]
                    gap = lead.dist - slot.dist
                    if gap < FOLLOW_GAP + slot.half_l + lead.half_l:
                        slot.braking = True
                        if gap < (slot.half_l + lead.half_l) * 1.05:
                            target = min(target, 0.0)
                        else:
                            target = min(target, max(0.0, lead.speed * 0.95))

                # Red / yellow stop at segment end (skip expressways).
                remain = seg.length - slot.dist
                if remain < STOP_LOOKAHEAD and seg.layer != "expressway":
                    colour = "green"
                    if signals is not None:
                        colour = signals.approach_colour(
                            seg.approach_dir(), x=seg.x1, y=seg.y1
                        )
                    if colour in ("red", "amber"):
                        stop_at = max(0.0, seg.length - STOP_LINE)
                        if slot.dist >= stop_at - 0.02:
                            target = 0.0
                            slot.braking = True
                        else:
                            # Smooth decel into the stop line.
                            dist_to_stop = stop_at - slot.dist
                            if dist_to_stop < 0.8:
                                target = min(target, max(0.15, dist_to_stop * 2.5))
                                slot.braking = True

                # Integrate speed.
                if slot.speed < target:
                    slot.speed = min(target, slot.speed + 2.8 * dt)
                elif slot.speed > target:
                    slot.speed = max(target, slot.speed - 5.5 * dt)

                slot.dist += slot.speed * dt
                if slot.dist >= seg.length - 0.02:
                    self._advance_segment(slot, seg, signals)
                else:
                    slot.x, slot.y = seg.world_xy(slot.dist)
                    slot.heading = seg.heading_deg()
                    slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
                    slot.node.setH(slot.heading)
                    slot.sync_duck()

    def _advance_segment(self, slot: TrafficVehicle, seg: LaneSegment, signals) -> None:
        # Choose a random outgoing lane at the end intersection.
        outs = self._out_by_start.get(seg.end_key, ())
        choices: list[LaneSegment] = []
        for oid in outs:
            nxt = self.segments[oid]
            # Skip sharp U-turn back onto the reverse of this edge.
            if nxt.end_key == seg.start_key:
                continue
            if slot.kind == KIND_BUS and not nxt.allow_bus:
                continue
            # Prefer continuing roughly forward.
            dot = seg.ux * nxt.ux + seg.uy * nxt.uy
            if dot < -0.55:
                continue
            choices.append(nxt)
        if not choices:
            # Soft recycle: deactivate; bubble tick will respawn.
            self._deactivate(slot)
            return

        # Signal gate for non-expressway.
        if seg.layer != "expressway" and signals is not None:
            colour = signals.approach_colour(seg.approach_dir(), x=seg.x1, y=seg.y1)
            if colour in ("red", "amber"):
                slot.dist = max(0.0, seg.length - STOP_LINE)
                slot.speed = 0.0
                slot.braking = True
                slot.x, slot.y = seg.world_xy(slot.dist)
                slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
                slot.sync_duck()
                return

        # Weight straight ahead higher; keep lane offset when possible.
        weights = []
        for nxt in choices:
            dot = max(0.05, seg.ux * nxt.ux + seg.uy * nxt.uy)
            lane_bonus = 1.35 if abs(nxt.lane_offset - seg.lane_offset) < 0.02 else 1.0
            weights.append(dot * dot * lane_bonus)
        nxt = random.choices(choices, weights=weights, k=1)[0]
        slot.seg_id = nxt.id
        slot.dist = 0.05
        slot.cruise = nxt.cruise * random.uniform(0.92, 1.08)
        slot.heading = nxt.heading_deg()
        slot.x, slot.y = nxt.world_xy(slot.dist)
        slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
        slot.node.setH(slot.heading)
        slot.sync_duck()

    def _sync_collision(self, player, px: float, py: float) -> None:
        world = self.collision
        world.clear_dynamics()
        rad = math.radians(getattr(player, "_car_heading", 0.0))
        speed_u = float(getattr(player, "_car_speed", 0.0)) * (26.4 / 1000.0)
        pvx = math.cos(rad) * speed_u
        pvy = math.sin(rad) * speed_u
        player_obb = OBB2D(
            px,
            py,
            0.068,
            0.032,
            float(player._car_heading),
            pvx,
            pvy,
            tag=player,
        )

        r2 = COLLISION_RADIUS * COLLISION_RADIUS
        nearby: list[TrafficVehicle] = []
        for slot in self.vehicles:
            if not slot.active:
                continue
            dx, dy = slot.x - px, slot.y - py
            if dx * dx + dy * dy > r2:
                continue
            nearby.append(slot)
            world.register_dynamic(
                OBB2D(
                    slot.x,
                    slot.y,
                    slot.half_l,
                    slot.half_w,
                    slot.heading,
                    slot.ux_speed(),
                    slot.uy_speed(),
                    tag=("traffic", slot.index),
                )
            )

        # Player ↔ traffic SAT (only nearby).
        for slot in nearby:
            traffic = OBB2D(
                slot.x,
                slot.y,
                slot.half_l,
                slot.half_w,
                slot.heading,
                tag=COLLIDER_TRAFFIC,
            )
            hit = sat_overlap(player_obb, traffic)
            if hit is None:
                continue
            nx, ny, pen = hit
            # Knock player back slightly; pause the civilian.
            player._car_pos[0] += nx * min(pen, 0.08)
            player._car_pos[1] += ny * min(pen, 0.08)
            # Bleed speed / shove opposite the contact.
            player._car_speed *= 0.55
            slot.pause_t = HIT_PAUSE
            slot.speed = 0.0
            slot.braking = True
            # Nudge civilian along MTV away from player.
            slot.x -= nx * min(pen, 0.06)
            slot.y -= ny * min(pen, 0.06)
            slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
            slot.sync_duck()
            self._hit_this_frame = True
            police = getattr(self.app, "_police", None)
            if police is not None and getattr(police, "wanted", None) is not None:
                police.wanted.notify_traffic_collision(self.app.clock.getFrameTime())
            break

    def consumed_hit(self) -> bool:
        """True if this frame already escalated a traffic collision."""
        return self._hit_this_frame
