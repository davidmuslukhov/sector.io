"""Ultra-fast pooled civilian traffic for the Chicago 2× road network.

Fixed-slot pool, rolling camera bubble, O(1) per-lane following, shared
low-poly hulls, and a single-batch headlight/taillight/blinker mesh. Never
allocates or destroys vehicle NodePaths during gameplay.

Upgrades: lightweight IDM accel/brake, amber turn signals, Bezier corner arcs,
expressway passing, CTA curb stops, district density weighting, and police
siren yield — all kept inside the existing pool + batch light path.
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
POOL_SIZE = 120
SPAWN_MIN = 35.0
SPAWN_MAX = 65.0
DESPAWN_RADIUS = 75.0
SPAWN_HZ = 4.0
SPAWN_INTERVAL = 1.0 / SPAWN_HZ
CLEARANCE = 2.5
COLLISION_RADIUS = 18.0
HIT_PAUSE = 2.5
# Mesh writes: near every frame; mid/far throttled (sim state still per-frame).
PLACE_NEAR_R = 22.0
PLACE_MID_R = 45.0
PLACE_MID_INTERVAL = 1.0 / 24.0
PLACE_FAR_INTERVAL = 1.0 / 12.0
# Lamp batch rewrite — blinkers are ~2.2 Hz, 20 Hz is plenty.
LIGHTS_HZ = 20.0
LIGHTS_INTERVAL = 1.0 / LIGHTS_HZ

# ---- IDM / car-following / signals ----
FOLLOW_GAP = 0.45
DESIRED_GAP0 = 0.28
DESIRED_GAP_T = 0.14
STOP_LOOKAHEAD = 1.2
STOP_LINE = 0.45
GREEN_WAVE_STAGGER = 0.18
TURN_COMMIT_DIST = 3.0
TURN_ENTER_SPEED = 1.1
TURN_ARC_LEN = 0.45
LEFT_YIELD_DIST = 1.8
BLINKER_HZ = 2.2
AMBER = (1.0, 0.62, 0.04, 1.0)
Z_BODY = 0.035
LIGHT_TAIL_Z = 0.045
LIGHT_HEAD_Z = 0.039
LIGHT_SIGNAL_Z = 0.047

# ---- Lane offsets (right of centerline in travel direction) ----
LANES_EXPRESS = (0.14, 0.30)  # inner fast, outer cruise
LANES_ARTERIAL = (0.14,)
LANES_COLLECTOR = (0.09,)
LANE_INNER = 0.14
LANE_OUTER = 0.30

# ---- Expressway passing / curb stops ----
PASS_GAP = 1.2
PASS_CLEAR = 2.2
PASS_BLEND_T = 0.7
BUS_CURB_OFFSET = 0.05
BUS_STOP_HOLD = 2.5
POLICE_YIELD_DIST = 4.5
POLICE_YIELD_SLOW = 0.45
POLICE_YIELD_SHIFT = 0.06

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
KIND_BUS = 2  # roster bucket for heavy vehicles (CTA bus + semi)

BODY_SEDAN = 0
BODY_SUV = 1
BODY_BUS = 2
BODY_SEMI = 3

SIGNAL_NONE = 0
SIGNAL_LEFT = 1
SIGNAL_RIGHT = 2
SIGNAL_HAZARD = 3

TURN_NONE = 0
TURN_STRAIGHT = 1
TURN_LEFT = 2
TURN_RIGHT = 3

# Density-weighted spawn corridors (names from arterial YAML keys).
_HIGH_DENSITY_NAMES = frozenset(
    {
        "michigan",
        "western",
        "kennedy",
        "kennedy_ohare",
        "dan_ryan",
        "eisenhower",
        "stevenson",
        "edens",
        "bishop_ford",
        "i57",
        "tri_state",
        "state",
        "wacker",
        "lake_shore",
        "lsd",
    }
)
_MED_DENSITY_NAMES = frozenset(
    {
        "cicero",
        "pulaski",
        "kedzie",
        "north",
        "belmont",
        "st_79th",
        "ashland",
        "halsted",
        "central",
        "austin",
        "harlem",
        "mannheim",
        "river_rd",
        "cumberland",
        "midway_entrance",
        "higgins",
        "northwest_hwy",
        "milwaukee",
        "milwaukee_nw",
    }
)

# Downtown Loop AABB (State & Madison origin).
_LOOP_X0, _LOOP_X1 = -42.2, 16.0
_LOOP_Y0, _LOOP_Y1 = -63.3, 42.2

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
    density: str = "light"  # high | medium | light
    route: str = ""
    heading: float = 0.0  # cached degrees

    def world_xy(self, dist: float, lateral_extra: float = 0.0) -> tuple[float, float]:
        t = dist / self.length if self.length > 1e-6 else 0.0
        cx = self.x0 + (self.x1 - self.x0) * t
        cy = self.y0 + (self.y1 - self.y0) * t
        off = self.lane_offset + lateral_extra
        return cx + self.rx * off, cy + self.ry * off

    def heading_deg(self) -> float:
        return self.heading

    def approach_dir(self) -> tuple[int, int]:
        if abs(self.ux) >= abs(self.uy):
            return (1 if self.ux >= 0.0 else -1, 0)
        return (0, 1 if self.uy >= 0.0 else -1)


@dataclass
class TrafficVehicle:
    """One pre-allocated pool slot (never freed)."""

    index: int
    kind: int
    body: int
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
    # Driver personality / IDM
    driver_aggression: float = 1.0
    accel_rate: float = 1.6
    decel_rate: float = 2.8
    reaction: float = 0.25
    go_delay: float = 0.0
    held_red: bool = False
    # Blinkers / route commitment
    signal: int = SIGNAL_NONE
    turn_kind: int = TURN_NONE
    committed_out: int = -1
    # Bezier intersection arc
    turning: bool = False
    turn_u: float = 0.0
    turn_len: float = TURN_ARC_LEN
    p0x: float = 0.0
    p0y: float = 0.0
    p1x: float = 0.0
    p1y: float = 0.0
    p2x: float = 0.0
    p2y: float = 0.0
    h0: float = 0.0
    h1: float = 0.0
    waiting_left: bool = False
    # Lateral / lane-change / curb
    lateral: float = 0.0
    lane_change_t: float = 0.0
    lane_change_from: float = 0.0
    lane_change_to: float = 0.0
    lane_change_target: int = -1
    # CTA bus stops
    stops_until_pull: int = 0
    bus_stop_t: float = 0.0
    # Police yield
    yielding: bool = False
    # Duck-typed for police wanted scan / Space focus.
    _car_pos: list[float] = field(default_factory=lambda: [0.0, 0.0])
    _car_heading: float = 0.0
    _car_z: float = Z_BODY
    car: NodePath | None = None
    _place_age: float = 1e9
    _vis_heading: float = 1e9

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

    def reset_motion_flags(self) -> None:
        self.signal = SIGNAL_NONE
        self.turn_kind = TURN_NONE
        self.committed_out = -1
        self.turning = False
        self.turn_u = 0.0
        self.waiting_left = False
        self.lateral = 0.0
        self.lane_change_t = 0.0
        self.lane_change_target = -1
        self.bus_stop_t = 0.0
        self.yielding = False
        self.go_delay = 0.0
        self.held_red = False
        self.braking = False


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


def _route_density(name: str, layer: str, mx: float, my: float) -> str:
    if _LOOP_X0 <= mx <= _LOOP_X1 and _LOOP_Y0 <= my <= _LOOP_Y1:
        return "high"
    if layer == "expressway" or name in _HIGH_DENSITY_NAMES:
        return "high"
    if name in _MED_DENSITY_NAMES:
        return "medium"
    if layer == "collector":
        return "light"
    return "medium" if layer == "arterial" else "light"


def _angle_lerp_deg(a: float, b: float, t: float) -> float:
    d = (b - a + 180.0) % 360.0 - 180.0
    return (a + d * t) % 360.0


def _bezier2(
    u: float, p0x: float, p0y: float, p1x: float, p1y: float, p2x: float, p2y: float
) -> tuple[float, float]:
    omu = 1.0 - u
    x = omu * omu * p0x + 2.0 * omu * u * p1x + u * u * p2x
    y = omu * omu * p0y + 2.0 * omu * u * p1y + u * u * p2y
    return x, y


def _bezier2_tangent(
    u: float, p0x: float, p0y: float, p1x: float, p1y: float, p2x: float, p2y: float
) -> tuple[float, float]:
    # dB/du = 2(1-u)(P1-P0) + 2u(P2-P1)
    tx = 2.0 * (1.0 - u) * (p1x - p0x) + 2.0 * u * (p2x - p1x)
    ty = 2.0 * (1.0 - u) * (p1y - p0y) + 2.0 * u * (p2y - p1y)
    return tx, ty


def _turn_side(ux: float, uy: float, vx: float, vy: float) -> int:
    """Classify outgoing branch relative to incoming heading."""
    cross = ux * vy - uy * vx
    dot = ux * vx + uy * vy
    if dot > 0.72:
        return TURN_STRAIGHT
    if cross > 0.15:
        return TURN_LEFT
    if cross < -0.15:
        return TURN_RIGHT
    return TURN_STRAIGHT if dot > 0.0 else TURN_NONE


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
    _TEMPLATE_CACHE = {
        KIND_SEDAN: _make_sedan_template(),
        KIND_SUV: _make_suv_template(),
        KIND_BUS: _make_bus_template(),
        -KIND_BUS: _make_box_truck_template(),
    }
    return _TEMPLATE_CACHE


class TrafficLightsBatch:
    """One dynamic GeomNode for every active car's head/tail/blinker lamps."""

    # Pool × (2 tail + 2 head + 4 signal corners).
    _MAX_QUADS = POOL_SIZE * 8

    def __init__(self, parent: NodePath) -> None:
        fmt = GeomVertexFormat.getV3c4()
        self.vdata = GeomVertexData("traffic-lights", fmt, Geom.UHDynamic)
        self.vdata.setNumRows(self._MAX_QUADS * 4)
        self._vertex = GeomVertexWriter(self.vdata, "vertex")
        self._color = GeomVertexWriter(self.vdata, "color")
        self._tris = GeomTriangles(Geom.UHDynamic)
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
        self._prev_written = 0
        self._clear_all()

    def _clear_all(self) -> None:
        self._vertex.setRow(0)
        self._color.setRow(0)
        for _ in range(self._MAX_QUADS * 4):
            self._vertex.setData3(0.0, 0.0, -10.0)
            self._color.setData4(0.0, 0.0, 0.0, 0.0)
        self._prev_written = 0

    def rewrite(self, vehicles: list[TrafficVehicle], *, night: bool, t: float) -> None:
        self._vertex.setRow(0)
        self._color.setRow(0)
        written = 0
        blink_on = math.sin(t * BLINKER_HZ * math.tau) > 0.0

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
            brake = 1.0 if v.braking or v.pause_t > 0.0 or v.bus_stop_t > 0.0 else 0.55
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
                    quad(fx + hx * 0.02, fy + hy * 0.02, LIGHT_HEAD_Z, hx, hy, lx, ly, 0.035, 0.012, head)

            # Amber turn / hazard blinkers (front + rear corners).
            if v.signal != SIGNAL_NONE and blink_on:
                sides: tuple[float, ...]
                if v.signal == SIGNAL_HAZARD:
                    sides = (-1.0, 1.0)
                elif v.signal == SIGNAL_LEFT:
                    sides = (1.0,)  # local +left
                else:
                    sides = (-1.0,)  # right = curb side
                for side in sides:
                    # Front corner.
                    fx = v.x + hx * v.half_l * 0.92 + lx * side * v.half_w * 0.78
                    fy = v.y + hy * v.half_l * 0.92 + ly * side * v.half_w * 0.78
                    quad(fx, fy, LIGHT_SIGNAL_Z, hx, hy, lx, ly, 0.007, 0.006, AMBER)
                    # Rear corner.
                    rx = v.x - hx * v.half_l * 0.92 + lx * side * v.half_w * 0.78
                    ry = v.y - hy * v.half_l * 0.92 + ly * side * v.half_w * 0.78
                    quad(rx, ry, LIGHT_SIGNAL_Z, hx, hy, lx, ly, 0.007, 0.006, AMBER)

        # Only clear quads that were live last frame but unused now.
        active = written
        clear_until = max(active, self._prev_written)
        while written < clear_until:
            for _ in range(4):
                self._vertex.setData3(0.0, 0.0, -10.0)
                self._color.setData4(0.0, 0.0, 0.0, 0.0)
            written += 1
        self._prev_written = active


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
        self._out_by_start: dict[tuple[float, float], list[int]] = defaultdict(list)
        self._siblings: dict[tuple[tuple[float, float], tuple[float, float]], list[int]] = defaultdict(list)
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
                body = BODY_SEDAN
            elif kind == KIND_SUV:
                tmpl = templates[KIND_SUV]
                color = random.choice(SUV_COLORS)
                half_l, half_w = CAR_HALF_L, CAR_HALF_W
                body = BODY_SUV
            else:
                is_bus = (bus_alt % 2 == 0)
                tmpl = templates[KIND_BUS if is_bus else -KIND_BUS]
                bus_alt += 1
                color = random.choice(BUS_COLORS)
                half_l, half_w = BUS_HALF_L, BUS_HALF_W
                body = BODY_BUS if is_bus else BODY_SEMI
            node = tmpl.copyTo(self.root)
            node.setName(f"traffic-{i}")
            body_np = node.find("**/body")
            if not body_np.isEmpty():
                body_np.setColorScale(Vec4(*color))
            else:
                node.setColorScale(Vec4(*color))
            node.hide()
            slot = TrafficVehicle(
                index=i,
                kind=kind,
                body=body,
                node=node,
                half_l=half_l,
                half_w=half_w,
            )
            slot.sync_duck()
            self.vehicles.append(slot)
            self._free.append(i)

        self._spawn_accum = SPAWN_INTERVAL
        self._hit_this_frame = False
        self._sim_t = 0.0
        self._lights_accum = LIGHTS_INTERVAL
        self._view_xy = (0.0, 0.0)
        app._cars = self.vehicles
        app._civilian_traffic = self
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
        """Directed lane spans from the junction-stitched traffic graph."""
        hints: list[tuple[float, float, float, float, float, str, str]] = []
        for arterial in arterials:
            layer = str(arterial.get("layer", "arterial"))
            if layer not in ("arterial", "collector", "expressway"):
                continue
            pts = list(arterial.get("points") or ())
            if len(pts) < 2:
                continue
            width = float(arterial.get("width", 0.55))
            name = str(arterial.get("name") or arterial.get("id") or "").lower()
            for i in range(len(pts) - 1):
                ax, ay = float(pts[i][0]), float(pts[i][1])
                bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
                hints.append((ax, ay, bx, by, width, layer, name))

        def classify(edge) -> tuple[str, float]:
            if edge.expressway:
                return "expressway", 0.85
            if edge.cost_mult <= COST_ARTERIAL + 1e-6:
                return "arterial", 0.55
            return "collector", 0.35

        def refine(x0: float, y0: float, x1: float, y1: float, layer: str, width: float):
            mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            best_d2 = 2.5 * 2.5
            route = ""
            for ax, ay, bx, by, w, lay, name in hints:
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
                    layer, width, route = lay, w, name
            dens = _route_density(route, layer, mx, my)
            return layer, width, dens, route

        for edge in self.graph.edges:
            na = self.graph.nodes[edge.a]
            nb = self.graph.nodes[edge.b]
            layer, width = classify(edge)
            layer, width, dens, route = refine(na.x, na.y, nb.x, nb.y, layer, width)
            offsets = _layer_lanes(layer, width)
            lo, hi = _layer_speed(layer)
            allow_bus = width >= 0.55 or layer == "expressway"
            self._add_directed(
                na.x, na.y, nb.x, nb.y, width, layer, offsets, lo, hi, allow_bus, dens, route
            )
            self._add_directed(
                nb.x, nb.y, na.x, na.y, width, layer, offsets, lo, hi, allow_bus, dens, route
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
        dens: str,
        route: str,
    ) -> None:
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length < 0.35:
            return
        ux, uy = dx / length, dy / length
        rx, ry = uy, -ux
        start_key = _quantize(x0, y0)
        end_key = _quantize(x1, y1)
        sibling_key = (start_key, end_key)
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
                density=dens,
                route=route,
                heading=math.degrees(math.atan2(uy, ux)),
            )
            self.segments.append(seg)
            self._out_by_start[start_key].append(sid)
            self._siblings[sibling_key].append(sid)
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
                    mx = 0.5 * (seg.x0 + seg.x1) + seg.rx * seg.lane_offset
                    my = 0.5 * (seg.y0 + seg.y1) + seg.ry * seg.lane_offset
                    d2 = (mx - px) * (mx - px) + (my - py) * (my - py)
                    if r_min2 <= d2 <= r_max2:
                        out.append(sid)
        return out

    def _sibling_lane(self, seg: LaneSegment, target_offset: float) -> LaneSegment | None:
        for sid in self._siblings.get((seg.start_key, seg.end_key), ()):
            other = self.segments[sid]
            if abs(other.lane_offset - target_offset) < 0.02:
                return other
        return None

    # ------------------------------------------------------------------ update
    def update(self, task):
        dt = min(self.app.clock.getDt(), 0.05)
        if dt <= 0.0:
            return task.cont
        if getattr(self.app, "_sim_paused", False):
            return task.cont

        player = getattr(self.app, "_player_car", None)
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
        self._sim_t += dt
        self._view_xy = (px, py)
        self._spawn_accum += dt
        if self._spawn_accum >= SPAWN_INTERVAL:
            self._spawn_accum = 0.0
            self._recycle_bubble(px, py, hx, hy)

        self._simulate(dt)
        if player is not None and getattr(self.app, "_car_mode", False):
            self._sync_collision(player, px, py)
        self._lights_accum += dt
        if self._lights_accum >= LIGHTS_INTERVAL:
            self._lights_accum = 0.0
            night = bool(getattr(self.app, "_vehicle_lights_on", False))
            self.lights.rewrite(self.vehicles, night=night, t=self._sim_t)
        return task.cont

    def _deactivate(self, slot: TrafficVehicle) -> None:
        if not slot.active:
            return
        slot.active = False
        slot.seg_id = -1
        slot.pause_t = 0.0
        slot.reset_motion_flags()
        slot.node.hide()
        self._free.append(slot.index)

    def _spawn_tier(self) -> str:
        r = random.random()
        if r < 0.55:
            return "high"
        if r < 0.90:
            return "medium"
        return "light"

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

        by_dens: dict[str, list[tuple[float, int]]] = {
            "high": [],
            "medium": [],
            "light": [],
        }
        for sid in candidates:
            seg = self.segments[sid]
            mx = 0.5 * (seg.x0 + seg.x1) + seg.rx * seg.lane_offset
            my = 0.5 * (seg.y0 + seg.y1) + seg.ry * seg.lane_offset
            dx, dy = mx - px, my - py
            d = math.hypot(dx, dy) or 1.0
            ahead = (dx * hx + dy * hy) / d
            by_dens.setdefault(seg.density, by_dens["light"]).append(
                (-ahead + random.uniform(-0.15, 0.15), sid)
            )
        for bucket in by_dens.values():
            bucket.sort()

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

        target_active = min(self.pool_size, 150)
        active_n = self.pool_size - len(self._free)
        attempts = 0
        dens_ptrs = {"high": 0, "medium": 0, "light": 0}
        while self._free and active_n < target_active and attempts < 64:
            attempts += 1
            tier = self._spawn_tier()
            ranked = by_dens.get(tier) or by_dens["medium"] or by_dens["high"] or by_dens["light"]
            if not ranked:
                # Fall back across tiers so the bubble still fills.
                ranked = by_dens["high"] or by_dens["medium"] or by_dens["light"]
                if not ranked:
                    break
                tier = "high" if by_dens["high"] else ("medium" if by_dens["medium"] else "light")
            ri = dens_ptrs[tier] % len(ranked)
            dens_ptrs[tier] = ri + 1
            sid = ranked[ri][1]
            seg = self.segments[sid]
            slot_i = self._free[-1]
            slot = self.vehicles[slot_i]
            if slot.body == BODY_BUS and not seg.allow_bus:
                continue
            if slot.body == BODY_SEMI and seg.layer == "expressway":
                # Keep semis on the outer cruise lane.
                outer = self._sibling_lane(seg, LANE_OUTER)
                if outer is not None:
                    seg = outer
                elif abs(seg.lane_offset - LANE_OUTER) > 0.05:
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

    def _roll_personality(self, slot: TrafficVehicle, seg: LaneSegment) -> None:
        slot.driver_aggression = random.uniform(0.85, 1.18)
        slot.reaction = random.uniform(0.15, 0.35)
        if slot.body in (BODY_BUS, BODY_SEMI):
            slot.accel_rate = 0.85
            slot.decel_rate = 2.8
            slot.cruise = seg.cruise * random.uniform(0.82, 0.95) * slot.driver_aggression
        else:
            slot.accel_rate = random.uniform(1.4, 1.9) * (0.85 + 0.15 * slot.driver_aggression)
            slot.decel_rate = 2.8
            slot.cruise = seg.cruise * random.uniform(0.92, 1.08) * slot.driver_aggression
        if slot.body == BODY_BUS:
            slot.stops_until_pull = random.randint(2, 3)
        else:
            slot.stops_until_pull = 0

    def _activate(
        self, slot: TrafficVehicle, seg: LaneSegment, dist: float, x: float, y: float
    ) -> None:
        slot.active = True
        slot.seg_id = seg.id
        slot.dist = dist
        slot.reset_motion_flags()
        self._roll_personality(slot, seg)
        # Spawn below cruise so cars visibly accelerate into the bubble.
        slot.speed = slot.cruise * random.uniform(0.35, 0.70)
        slot.heading = seg.heading
        slot.x, slot.y = x, y
        slot.pause_t = 0.0
        slot._place_age = 0.0
        slot._vis_heading = slot.heading
        slot.node.setPos(x, y, self.road_top + Z_BODY)
        slot.node.setH(slot.heading)
        slot.node.show()
        slot.sync_duck()

    def _desired_speed(
        self,
        slot: TrafficVehicle,
        cruise: float,
        lead: TrafficVehicle | None,
        gap: float,
    ) -> float:
        """Target speed from cruise + IDM gap following (before accel/decel ramp)."""
        desired = max(0.0, cruise)
        if lead is None:
            return desired

        clear = gap - slot.half_l - lead.half_l
        need = DESIRED_GAP0 + slot.speed * DESIRED_GAP_T
        if clear <= 0.02:
            return 0.0
        if clear < need:
            # Close on a leader: bleed toward their speed, then stop if packed.
            blend = max(0.0, clear / max(need, 1e-3))
            return min(desired, max(0.0, lead.speed) * blend)
        if clear < need * 1.8:
            # Soft catch-up / match in the following envelope.
            return min(desired, max(0.0, lead.speed) + 0.35 * (clear - need))
        return desired

    def _apply_accel_decel(self, slot: TrafficVehicle, desired: float, dt: float) -> None:
        """Ramp speed toward desired using per-driver accel / comfortable brake rates."""
        if slot.speed < desired:
            slot.speed = min(desired, slot.speed + slot.accel_rate * dt)
            slot.braking = False
        elif slot.speed > desired:
            # Use full decel when stopping hard; slightly softer when just trimming.
            rate = slot.decel_rate if desired < slot.speed * 0.55 else slot.decel_rate * 0.75
            slot.speed = max(desired, slot.speed - rate * dt)
            slot.braking = True
        else:
            slot.braking = False
        if slot.speed < 1e-4:
            slot.speed = 0.0

    def _outgoing_choices(
        self, slot: TrafficVehicle, seg: LaneSegment
    ) -> list[LaneSegment]:
        outs = self._out_by_start.get(seg.end_key, ())
        choices: list[LaneSegment] = []
        for oid in outs:
            nxt = self.segments[oid]
            if nxt.end_key == seg.start_key:
                continue
            if slot.body == BODY_BUS and not nxt.allow_bus:
                continue
            if slot.body == BODY_SEMI and nxt.layer == "expressway":
                if abs(nxt.lane_offset - LANE_OUTER) > 0.05:
                    continue
            dot = seg.ux * nxt.ux + seg.uy * nxt.uy
            if dot < -0.55:
                continue
            choices.append(nxt)
        return choices

    def _pick_outgoing(
        self, slot: TrafficVehicle, seg: LaneSegment, choices: list[LaneSegment]
    ) -> LaneSegment | None:
        if not choices:
            return None
        weights = []
        for nxt in choices:
            dot = max(0.05, seg.ux * nxt.ux + seg.uy * nxt.uy)
            lane_bonus = 1.35 if abs(nxt.lane_offset - seg.lane_offset) < 0.02 else 1.0
            # Mild bias: aggressive drivers take turns a bit more often on arterials.
            turn = _turn_side(seg.ux, seg.uy, nxt.ux, nxt.uy)
            if turn != TURN_STRAIGHT and slot.driver_aggression > 1.05:
                lane_bonus *= 1.1
            weights.append(dot * dot * lane_bonus)
        return random.choices(choices, weights=weights, k=1)[0]

    def _commit_route(self, slot: TrafficVehicle, seg: LaneSegment) -> None:
        if slot.committed_out >= 0 or slot.turning:
            return
        choices = self._outgoing_choices(slot, seg)
        nxt = self._pick_outgoing(slot, seg, choices)
        if nxt is None:
            slot.turn_kind = TURN_STRAIGHT
            slot.committed_out = -1
            return
        slot.committed_out = nxt.id
        slot.turn_kind = _turn_side(seg.ux, seg.uy, nxt.ux, nxt.uy)
        if slot.turn_kind == TURN_LEFT:
            slot.signal = SIGNAL_LEFT
        elif slot.turn_kind == TURN_RIGHT:
            slot.signal = SIGNAL_RIGHT
        elif slot.signal not in (SIGNAL_HAZARD,):
            # Keep bus-stop / yield blinkers if already set.
            if slot.bus_stop_t <= 0.0 and not slot.yielding and slot.lane_change_t <= 0.0:
                slot.signal = SIGNAL_NONE

    def _oncoming_clear(
        self,
        end_key: tuple[float, float],
        ux: float,
        uy: float,
        by_seg: dict[int, list[TrafficVehicle]],
    ) -> bool:
        """True if no opposite-approach vehicle is within LEFT_YIELD_DIST of the box."""
        for other_id, bucket in by_seg.items():
            other_seg = self.segments[other_id]
            if other_seg.end_key != end_key:
                continue
            if other_seg.ux * ux + other_seg.uy * uy > -0.65:
                continue
            for lead in reversed(bucket):
                remain = other_seg.length - lead.dist
                if remain < LEFT_YIELD_DIST and lead.speed > 0.05:
                    return False
                break
        return True

    def _begin_turn_arc(self, slot: TrafficVehicle, seg: LaneSegment, nxt: LaneSegment) -> None:
        stop_bar = max(0.0, seg.length - STOP_LINE)
        p0x, p0y = seg.world_xy(stop_bar, slot.lateral)
        # Intersection center with a soft offset toward the turn.
        cx = 0.5 * (seg.x1 + nxt.x0)
        cy = 0.5 * (seg.y1 + nxt.y0)
        cross = seg.ux * nxt.uy - seg.uy * nxt.ux
        p1x = cx + seg.rx * (0.08 if cross >= 0.0 else -0.08)
        p1y = cy + seg.ry * (0.08 if cross >= 0.0 else -0.08)
        p2x, p2y = nxt.world_xy(0.08, 0.0)
        slot.turning = True
        slot.turn_u = 0.0
        slot.turn_len = TURN_ARC_LEN
        slot.p0x, slot.p0y = p0x, p0y
        slot.p1x, slot.p1y = p1x, p1y
        slot.p2x, slot.p2y = p2x, p2y
        slot.h0 = seg.heading_deg()
        slot.h1 = nxt.heading_deg()
        slot.seg_id = nxt.id
        slot.dist = 0.08
        slot.waiting_left = False
        slot.x, slot.y = p0x, p0y
        slot.heading = slot.h0
        slot.speed = min(slot.speed, TURN_ENTER_SPEED)
        slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
        slot.node.setH(slot.heading)
        slot.sync_duck()
        if slot.body == BODY_BUS and seg.layer == "arterial":
            slot.stops_until_pull = max(0, slot.stops_until_pull - 1)

    def _finish_turn(self, slot: TrafficVehicle, nxt: LaneSegment) -> None:
        slot.turning = False
        slot.turn_u = 0.0
        slot.committed_out = -1
        slot.turn_kind = TURN_NONE
        if slot.signal in (SIGNAL_LEFT, SIGNAL_RIGHT) and not slot.yielding:
            slot.signal = SIGNAL_NONE
        slot.lateral = 0.0
        slot.cruise = nxt.cruise * random.uniform(0.92, 1.08) * slot.driver_aggression
        if slot.body in (BODY_BUS, BODY_SEMI):
            slot.cruise = nxt.cruise * random.uniform(0.82, 0.95) * slot.driver_aggression
        slot.heading = nxt.heading_deg()
        slot.x, slot.y = nxt.world_xy(slot.dist)
        slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
        slot.node.setH(slot.heading)
        slot.sync_duck()

    def _lane_clear(
        self,
        target: LaneSegment,
        dist: float,
        by_seg: dict[int, list[TrafficVehicle]],
        ignore: int,
    ) -> bool:
        bucket = by_seg.get(target.id)
        if not bucket:
            return True
        for other in bucket:
            if other.index == ignore:
                continue
            if abs(other.dist - dist) < PASS_CLEAR:
                return False
        return True

    def _try_expressway_pass(
        self,
        slot: TrafficVehicle,
        seg: LaneSegment,
        lead: TrafficVehicle | None,
        gap: float,
        by_seg: dict[int, list[TrafficVehicle]],
    ) -> None:
        if (
            seg.layer != "expressway"
            or slot.body in (BODY_BUS, BODY_SEMI)
            or slot.lane_change_t > 0.0
            or slot.turning
            or lead is None
        ):
            return
        # Only pass from outer cruise into inner fast lane.
        if abs(seg.lane_offset - LANE_OUTER) > 0.05:
            return
        if gap >= PASS_GAP:
            return
        if lead.speed >= slot.cruise * 0.92:
            return
        inner = self._sibling_lane(seg, LANE_INNER)
        if inner is None:
            return
        if not self._lane_clear(inner, slot.dist, by_seg, slot.index):
            return
        if not self._lane_clear(inner, slot.dist + PASS_CLEAR * 0.5, by_seg, slot.index):
            return
        slot.lane_change_t = PASS_BLEND_T
        slot.lane_change_from = 0.0
        slot.lane_change_to = LANE_INNER - seg.lane_offset
        slot.lane_change_target = inner.id
        slot.signal = SIGNAL_LEFT

    def _update_lane_change(self, slot: TrafficVehicle, seg: LaneSegment, dt: float) -> LaneSegment:
        if slot.lane_change_t <= 0.0:
            return seg
        slot.lane_change_t = max(0.0, slot.lane_change_t - dt)
        blend = 1.0 - (slot.lane_change_t / PASS_BLEND_T)
        slot.lateral = slot.lane_change_from + (slot.lane_change_to - slot.lane_change_from) * blend
        if slot.lane_change_t <= 0.0 and slot.lane_change_target >= 0:
            nxt = self.segments[slot.lane_change_target]
            # Preserve fractional progress along the parallel lane.
            frac = slot.dist / seg.length if seg.length > 1e-6 else 0.0
            slot.seg_id = nxt.id
            slot.dist = frac * nxt.length
            slot.lateral = 0.0
            slot.lane_change_target = -1
            if slot.signal == SIGNAL_LEFT and not slot.yielding:
                slot.signal = SIGNAL_NONE
            return nxt
        return seg

    def _update_bus_stop(self, slot: TrafficVehicle, seg: LaneSegment, dt: float) -> str:
        """CTA curb pull-over.

        Returns ``hold`` while boarded, ``pull`` while decelerating to the curb,
        or empty string when not in a stop cycle.
        """
        if slot.body != BODY_BUS or seg.layer == "expressway":
            return ""
        if slot.bus_stop_t > 0.0:
            slot.bus_stop_t = max(0.0, slot.bus_stop_t - dt)
            slot.speed = 0.0
            slot.braking = True
            slot.signal = SIGNAL_HAZARD
            slot.lateral = BUS_CURB_OFFSET
            if slot.bus_stop_t <= 0.0:
                slot.signal = SIGNAL_NONE
                slot.lateral = 0.0
                slot.stops_until_pull = random.randint(2, 3)
            return "hold"
        # Arm a stop near the end of a major arterial span every 2–3 intersections.
        if (
            slot.stops_until_pull <= 0
            and seg.layer == "arterial"
            and seg.length >= 5.0
            and (seg.length - slot.dist) < 2.2
            and not slot.turning
        ):
            slot.signal = SIGNAL_RIGHT
            slot.lateral = min(BUS_CURB_OFFSET, slot.lateral + 0.10 * dt)
            if slot.speed < 0.15:
                slot.bus_stop_t = BUS_STOP_HOLD
                slot.signal = SIGNAL_HAZARD
                slot.speed = 0.0
                return "hold"
            return "pull"
        return ""

    def _apply_police_yield(self, slot: TrafficVehicle, seg: LaneSegment) -> None:
        police = getattr(self.app, "_police", None)
        if police is None:
            slot.yielding = False
            return
        wanted = getattr(police, "wanted", None)
        stars = int(getattr(wanted, "wanted_stars", 0) or 0) if wanted else 0
        if stars < 1:
            if slot.yielding and slot.signal == SIGNAL_RIGHT:
                slot.signal = SIGNAL_NONE
                slot.lateral = 0.0
            slot.yielding = False
            return
        cruisers = getattr(police, "cruisers", None) or ()
        yielding = False
        for cruiser in cruisers:
            if not getattr(cruiser, "active", False):
                continue
            cx, cy = cruiser.pos[0], cruiser.pos[1]
            dx, dy = slot.x - cx, slot.y - cy
            d2 = dx * dx + dy * dy
            if d2 > POLICE_YIELD_DIST * POLICE_YIELD_DIST:
                continue
            # Behind the civilian along its travel axis.
            back = -(dx * seg.ux + dy * seg.uy)
            if back < 0.2 or back > POLICE_YIELD_DIST:
                continue
            yielding = True
            break
        slot.yielding = yielding
        if yielding:
            slot.signal = SIGNAL_RIGHT
            slot.lateral = max(slot.lateral, POLICE_YIELD_SHIFT)
        elif slot.signal == SIGNAL_RIGHT and slot.turn_kind != TURN_RIGHT and slot.bus_stop_t <= 0.0:
            slot.signal = SIGNAL_NONE
            if abs(slot.lateral - POLICE_YIELD_SHIFT) < 0.02:
                slot.lateral = 0.0

    def _place_slot(
        self, slot: TrafficVehicle, seg: LaneSegment, *, force: bool = False
    ) -> None:
        if slot.turning:
            slot.sync_duck()
            slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
            if abs(slot.heading - slot._vis_heading) > 0.4:
                slot._vis_heading = slot.heading
                slot.node.setH(slot.heading)
            slot._place_age = 0.0
            return

        slot.x, slot.y = seg.world_xy(slot.dist, slot.lateral)
        slot.heading = seg.heading
        slot.sync_duck()

        vx, vy = self._view_xy
        dx, dy = slot.x - vx, slot.y - vy
        d2 = dx * dx + dy * dy
        if d2 <= PLACE_NEAR_R * PLACE_NEAR_R:
            interval = 0.0
        elif d2 <= PLACE_MID_R * PLACE_MID_R:
            interval = PLACE_MID_INTERVAL
        else:
            interval = PLACE_FAR_INTERVAL
        if not force and slot._place_age < interval:
            return
        slot._place_age = 0.0
        slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
        if abs(slot.heading - slot._vis_heading) > 0.4:
            slot._vis_heading = slot.heading
            slot.node.setH(slot.heading)

    def _simulate(self, dt: float) -> None:
        by_seg: dict[int, list[TrafficVehicle]] = defaultdict(list)
        for slot in self.vehicles:
            if slot.active:
                slot._place_age += dt
            if slot.active and slot.seg_id >= 0 and not slot.turning:
                by_seg[slot.seg_id].append(slot)
        for bucket in by_seg.values():
            if len(bucket) > 1:
                bucket.sort(key=lambda c: c.dist)

        signals = getattr(self.app, "_signals", None)

        # Second pass list — turning cars updated after lane buckets.
        turning: list[TrafficVehicle] = [
            s for s in self.vehicles if s.active and s.turning
        ]

        for seg_id, bucket in list(by_seg.items()):
            seg = self.segments[seg_id]
            n = len(bucket)
            for i, slot in enumerate(bucket):
                if slot.pause_t > 0.0:
                    slot.pause_t = max(0.0, slot.pause_t - dt)
                    slot.speed = 0.0
                    slot.braking = True
                    self._place_slot(slot, seg)
                    continue

                # Active segment may change mid-tick via lane change.
                cur = self.segments[slot.seg_id] if slot.seg_id >= 0 else seg
                cur = self._update_lane_change(slot, cur, dt)
                seg_for_slot = cur

                bus_mode = self._update_bus_stop(slot, seg_for_slot, dt)
                if bus_mode == "hold":
                    self._place_slot(slot, seg_for_slot)
                    continue

                self._apply_police_yield(slot, seg_for_slot)

                # Pre-commit turn + blinkers.
                remain = seg_for_slot.length - slot.dist
                if (
                    remain < TURN_COMMIT_DIST
                    and seg_for_slot.layer != "expressway"
                    and slot.committed_out < 0
                    and not slot.turning
                    and bus_mode != "pull"
                ):
                    self._commit_route(slot, seg_for_slot)

                lead = bucket[i + 1] if i + 1 < n else None
                # If we lane-changed, re-resolve leader from destination bucket.
                if slot.seg_id != seg_id:
                    dest_bucket = by_seg.get(slot.seg_id, ())
                    lead = None
                    for other in dest_bucket:
                        if other.dist > slot.dist and other.index != slot.index:
                            lead = other
                            break
                    gap = (lead.dist - slot.dist) if lead else 99.0
                else:
                    gap = (lead.dist - slot.dist) if lead else 99.0

                self._try_expressway_pass(slot, seg_for_slot, lead, gap, by_seg)

                cruise = slot.cruise
                if slot.yielding:
                    cruise *= POLICE_YIELD_SLOW
                if bus_mode == "pull":
                    cruise = 0.0

                # Signal / stop-bar handling.
                colour = "green"
                if remain < STOP_LOOKAHEAD and seg_for_slot.layer != "expressway":
                    if signals is not None:
                        colour = signals.approach_colour(
                            seg_for_slot.approach_dir(),
                            x=seg_for_slot.x1,
                            y=seg_for_slot.y1,
                        )
                    if colour in ("red", "amber"):
                        slot.held_red = True
                        stop_at = max(0.0, seg_for_slot.length - STOP_LINE)
                        dist_to_stop = stop_at - slot.dist
                        if dist_to_stop <= 0.02:
                            cruise = 0.0
                        else:
                            # Comfortable brake into the bar (v² = 2 a d).
                            comfort = math.sqrt(max(0.0, 2.0 * slot.decel_rate * dist_to_stop))
                            cruise = min(cruise, max(0.0, comfort))
                    elif slot.held_red and colour == "green":
                        # Green wave: stagger release down the queue.
                        queue_back = n - 1 - i
                        slot.go_delay = slot.reaction + queue_back * GREEN_WAVE_STAGGER
                        slot.held_red = False

                if slot.go_delay > 0.0:
                    slot.go_delay = max(0.0, slot.go_delay - dt)
                    if slot.speed < 0.05:
                        cruise = 0.0

                # Turning cars decelerate into the arc.
                if slot.turn_kind in (TURN_LEFT, TURN_RIGHT) and remain < TURN_COMMIT_DIST:
                    cruise = min(cruise, TURN_ENTER_SPEED)

                desired = self._desired_speed(slot, cruise, lead, gap)
                self._apply_accel_decel(slot, desired, dt)
                if lead is not None and gap < FOLLOW_GAP:
                    slot.braking = True

                # Advance along lane; hand off into Bezier at the stop bar / end.
                slot.dist += slot.speed * dt
                stop_gate = seg_for_slot.length - (
                    STOP_LINE if seg_for_slot.layer != "expressway" else 0.02
                )
                if slot.dist >= stop_gate and not slot.turning and bus_mode != "pull":
                    self._advance_segment(slot, seg_for_slot, signals, by_seg)
                else:
                    if bus_mode == "pull" and slot.dist > stop_gate:
                        slot.dist = stop_gate
                    self._place_slot(
                        slot,
                        self.segments[slot.seg_id] if slot.seg_id >= 0 else seg_for_slot,
                    )

        # Bezier intersection arcs (independent of lane buckets).
        for slot in turning:
            if not slot.turning:
                continue
            nxt = self.segments[slot.seg_id]
            # Unprotected left: pause mid-box if oncoming traffic is close.
            if slot.turn_kind == TURN_LEFT and slot.turn_u < 0.55:
                in_ux = math.cos(math.radians(slot.h0))
                in_uy = math.sin(math.radians(slot.h0))
                if 0.35 <= slot.turn_u <= 0.55 and not self._oncoming_clear(
                    nxt.start_key, in_ux, in_uy, by_seg
                ):
                    slot.waiting_left = True
                    slot.speed = max(0.0, slot.speed - slot.decel_rate * dt)
                    slot.braking = True
                    slot.x, slot.y = _bezier2(
                        slot.turn_u, slot.p0x, slot.p0y, slot.p1x, slot.p1y, slot.p2x, slot.p2y
                    )
                    slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
                    slot.sync_duck()
                    continue
                slot.waiting_left = False

            target = TURN_ENTER_SPEED
            if slot.speed < target:
                slot.speed = min(target, slot.speed + slot.accel_rate * dt)
            else:
                slot.speed = max(target, slot.speed - slot.decel_rate * dt)
            slot.braking = False
            slot.turn_u += (slot.speed * dt) / max(slot.turn_len, 1e-3)
            u = min(1.0, slot.turn_u)
            slot.x, slot.y = _bezier2(
                u, slot.p0x, slot.p0y, slot.p1x, slot.p1y, slot.p2x, slot.p2y
            )
            tx, ty = _bezier2_tangent(
                u, slot.p0x, slot.p0y, slot.p1x, slot.p1y, slot.p2x, slot.p2y
            )
            if abs(tx) + abs(ty) > 1e-6:
                slot.heading = math.degrees(math.atan2(ty, tx))
            else:
                slot.heading = _angle_lerp_deg(slot.h0, slot.h1, u)
            slot.node.setPos(slot.x, slot.y, self.road_top + Z_BODY)
            slot.node.setH(slot.heading)
            slot.sync_duck()
            if slot.turn_u >= 1.0:
                self._finish_turn(slot, nxt)

    def _advance_segment(
        self,
        slot: TrafficVehicle,
        seg: LaneSegment,
        signals,
        by_seg: dict[int, list[TrafficVehicle]],
    ) -> None:
        # Resolve committed outgoing, or pick now.
        nxt: LaneSegment | None = None
        if slot.committed_out >= 0:
            nxt = self.segments[slot.committed_out]
        else:
            choices = self._outgoing_choices(slot, seg)
            nxt = self._pick_outgoing(slot, seg, choices)

        if nxt is None:
            self._deactivate(slot)
            return

        if seg.layer != "expressway" and signals is not None:
            colour = signals.approach_colour(seg.approach_dir(), x=seg.x1, y=seg.y1)
            if colour in ("red", "amber"):
                slot.dist = max(0.0, seg.length - STOP_LINE)
                slot.speed = 0.0
                slot.braking = True
                slot.held_red = True
                self._place_slot(slot, seg)
                return

        turn = _turn_side(seg.ux, seg.uy, nxt.ux, nxt.uy)
        slot.turn_kind = turn
        if turn in (TURN_LEFT, TURN_RIGHT) and seg.layer != "expressway":
            if turn == TURN_LEFT:
                slot.signal = SIGNAL_LEFT
                # Yield at the box entrance if oncoming is already close.
                if not self._oncoming_clear(seg.end_key, seg.ux, seg.uy, by_seg):
                    slot.dist = max(0.0, seg.length - STOP_LINE)
                    slot.speed = min(slot.speed, 0.15)
                    slot.braking = True
                    slot.waiting_left = True
                    self._place_slot(slot, seg)
                    return
            else:
                slot.signal = SIGNAL_RIGHT
            self._begin_turn_arc(slot, seg, nxt)
            return

        # Straight / expressway: snap onto outgoing lane (same geometry family).
        slot.seg_id = nxt.id
        slot.dist = 0.05
        slot.committed_out = -1
        slot.turn_kind = TURN_NONE
        if slot.signal in (SIGNAL_LEFT, SIGNAL_RIGHT) and not slot.yielding:
            slot.signal = SIGNAL_NONE
        slot.cruise = nxt.cruise * random.uniform(0.92, 1.08) * slot.driver_aggression
        if slot.body in (BODY_BUS, BODY_SEMI):
            slot.cruise = nxt.cruise * random.uniform(0.82, 0.95) * slot.driver_aggression
        slot.heading = nxt.heading
        self._place_slot(slot, nxt, force=True)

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
            player._car_pos[0] += nx * min(pen, 0.08)
            player._car_pos[1] += ny * min(pen, 0.08)
            player._car_speed *= 0.55
            slot.pause_t = HIT_PAUSE
            slot.speed = 0.0
            slot.braking = True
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
