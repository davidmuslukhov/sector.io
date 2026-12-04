"""GTA-style rotating minimap, full-screen pause map (M), and A* GPS routing.

Renders a lightweight BitMask32.bit(2) map layer (roads / parks / runways / GPS)
into orthographic render-to-texture buffers. HUD blips live on aspect2d.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from direct.gui.OnscreenText import OnscreenText
from panda3d.core import (
    BitMask32,
    CardMaker,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    KeyboardButton,
    NodePath,
    OrthographicLens,
    TextNode,
    TransparencyAttrib,
    Vec4,
    WindowProperties,
)

from city.geo import (
    GRANT_PARK_VOID,
    HUMBOLDT_PARK_VOID,
    GARFIELD_PARK_VOID,
    JACKSON_PARK_VOID,
    LINCOLN_PARK_VOID,
    PARK_VOIDS,
    UNITS_PER_MILE,
    WASHINGTON_PARK_VOID,
)
from city.materials import rgba_material
from city.mesh import make_flat_deck_batch
from city.road_graph import TrafficLanesGraph

if TYPE_CHECKING:
    from city.app import CityApp

# ---------------------------------------------------------------------------
# Camera / HUD constants
# ---------------------------------------------------------------------------
MAP_BIT = BitMask32.bit(2)
MAIN_BIT = BitMask32.bit(0)

MINIMAP_RES = 256
PAUSE_MAP_RES = 768

# aspect2d placement (bottom-left circular radar)
MINIMAP_POS = (-1.14, 0.0, -0.74)
TURN_BANNER_POS = (-1.14, 0.0, -0.49)
MINIMAP_HALF = 0.21
BEZEL_PAD = 0.018
WAYPOINT_RADIUS = 0.016

LENS_NEAR = 2.0
LENS_FAR = 200.0
CAM_HEIGHT = 120.0

LENS_ZOOM_IN = 24.0
LENS_ZOOM_OUT = 48.0
ZOOM_SPEED_LO = 4.0   # world units / s — city crawl
ZOOM_SPEED_HI = 28.0  # expressway pace
# Blips / GPS / turn banner — cam + north pip stay every frame.
OVERLAY_HZ = 15.0
OVERLAY_INTERVAL = 1.0 / OVERLAY_HZ

# Radar colours
BG_ASPHALT = (0.11, 0.12, 0.15, 1.0)
ROAD_MAJOR = (0.58, 0.61, 0.66, 1.0)
ROAD_MINOR = (0.26, 0.28, 0.32, 1.0)
ROAD_LOCAL = (0.18, 0.19, 0.22, 1.0)
PARK_GREEN = (0.18, 0.42, 0.28, 1.0)
RUNWAY_DARK = (0.16, 0.17, 0.19, 1.0)
# High-contrast Google-Maps-style gold ribbon (reads on grey roads + green parks).
GPS_CORE_RGBA = (1.0, 0.95, 0.25, 1.0)
GPS_MID_RGBA = (1.0, 0.55, 0.08, 1.0)
GPS_OUTLINE_RGBA = (0.02, 0.02, 0.05, 1.0)
GPS_RGBA = GPS_CORE_RGBA
WAYPOINT_RGBA = (1.0, 0.82, 0.12, 1.0)
BEZEL_RGBA = (0.05, 0.07, 0.10, 0.92)
BORDER_RGBA = (0.72, 0.74, 0.78, 0.95)
TURN_FG = (0.92, 0.94, 0.98, 1.0)
TURN_NEAR_FG = (1.0, 0.86, 0.18, 1.0)

POLICE_BLIP_R = 0.012
POLICE_RANGE = 85.0  # ~2 miles
POLICE_FLASH_HZ = 4.0  # 0.25 s cycle

REPAIR_BLIP_R = 0.014
REPAIR_BLIP_RGBA = (0.08, 0.95, 0.82, 1.0)
REPAIR_BLIP_COOLDOWN_RGBA = (0.48, 0.44, 0.38, 0.85)
REPAIR_PAUSE_R = 0.011
REPAIR_CLICK_SNAP_U = 18.0  # world units — pause-map icon hit radius
REPAIR_EMERGENCY_HP = 40

LANDMARK_BLIP_R = 0.013
LANDMARK_PAUSE_R = 0.010
LANDMARK_BLIP_RGBA = (1.0, 0.82, 0.18, 1.0)
LANDMARK_CLICK_SNAP_U = 18.0
LANDMARK_RADAR_RANGE = 120.0

GPS_CORE_WIDTH = 0.55
GPS_MID_WIDTH = 0.95
GPS_OUTLINE_WIDTH = 1.35
# Above radar asphalt/roads (z≈0.03). Keep depth-test ON so later road
# draws cannot paint over a depth-write-disabled ribbon.
GPS_Z = 2.5
OFF_ROUTE_DIST = 3.5
ARRIVE_DIST = 2.5
ARRIVE_FLASH = 2.5
RECALC_THROTTLE = 0.5  # max 2× / s
TURN_HIGHLIGHT_DIST = 4.0
FEET_THRESHOLD_MI = 0.15  # show feet under this
SNAP_MAX_DIST = 120.0

# Pause-map world extents (spec)
PAUSE_X0, PAUSE_X1 = -760.0, 20.0
PAUSE_Y0, PAUSE_Y1 = -760.0, 680.0
PAUSE_CX = 0.5 * (PAUSE_X0 + PAUSE_X1)
PAUSE_CY = 0.5 * (PAUSE_Y0 + PAUSE_Y1)
PAUSE_W = PAUSE_X1 - PAUSE_X0
PAUSE_H = PAUSE_Y1 - PAUSE_Y0

# Pause overlay: 80% of aspect2d height
PAUSE_FRAME_H = 1.60
PAUSE_FRAME_W = PAUSE_FRAME_H * (PAUSE_W / PAUSE_H)

def _pause_landmark_labels() -> tuple[tuple[str, float, float], ...]:
    from city.landmarks import pause_map_labels

    return pause_map_labels()

# Civic parks shown on the radar (muted emerald pads)
_RADAR_PARKS = (
    GRANT_PARK_VOID,
    LINCOLN_PARK_VOID,
    HUMBOLDT_PARK_VOID,
    GARFIELD_PARK_VOID,
    WASHINGTON_PARK_VOID,
    JACKSON_PARK_VOID,
)

# Midway + O'Hare runway centreline segments (from chicago_airports)
_RUNWAY_SEGS: tuple[tuple[float, float, float, float, float], ...] = (
    (-292.0, -329.0, -256.5, -293.5, 1.1),
    (-293.0, -323.0, -262.0, -292.0, 0.85),
    (-292.0, -293.5, -256.5, -329.0, 1.1),
    (-286.0, -292.0, -256.5, -321.5, 0.85),
    (-582.0, 372.0, -518.0, 372.0, 1.25),
    (-588.0, 358.0, -495.0, 358.0, 1.25),
    (-575.0, 346.0, -502.0, 346.0, 1.25),
    (-590.0, 312.0, -488.0, 312.0, 1.25),
    (-588.0, 296.0, -496.0, 296.0, 1.25),
    (-582.0, 280.0, -510.0, 280.0, 1.25),
    (-535.0, 318.0, -498.0, 355.0, 1.1),
    (-522.0, 276.0, -485.0, 312.0, 1.1),
)


def _make_disc(
    radius: float,
    *,
    segments: int = 48,
    name: str = "disc",
) -> GeomNode:
    """Textured unit disc in the XZ plane (aspect2d / CardMaker convention)."""
    fmt = GeomVertexFormat.getV3t2()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    texcoord = GeomVertexWriter(vdata, "texcoord")
    tris = GeomTriangles(Geom.UHStatic)

    vertex.addData3(0.0, 0.0, 0.0)
    texcoord.addData2(0.5, 0.5)
    for i in range(segments):
        a = (2.0 * math.pi * i) / segments
        c, s = math.cos(a), math.sin(a)
        vertex.addData3(radius * c, 0.0, radius * s)
        texcoord.addData2(0.5 + 0.5 * c, 0.5 + 0.5 * s)
    for i in range(segments):
        tris.addVertices(0, 1 + i, 1 + ((i + 1) % segments))
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def _make_ring(
    inner: float,
    outer: float,
    *,
    segments: int = 64,
    name: str = "ring",
) -> GeomNode:
    """Annulus in the XZ plane."""
    fmt = GeomVertexFormat.getV3()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    tris = GeomTriangles(Geom.UHStatic)
    for i in range(segments):
        a0 = (2.0 * math.pi * i) / segments
        a1 = (2.0 * math.pi * (i + 1)) / segments
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        base = vertex.getWriteRow()
        vertex.addData3(inner * c0, 0.0, inner * s0)
        vertex.addData3(outer * c0, 0.0, outer * s0)
        vertex.addData3(outer * c1, 0.0, outer * s1)
        vertex.addData3(inner * c1, 0.0, inner * s1)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def _make_chevron(size: float = 0.028) -> GeomNode:
    """White player arrow pointing +Z (up on aspect2d)."""
    fmt = GeomVertexFormat.getV3()
    vdata = GeomVertexData("player-chevron", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    # Tip up, base left/right.
    vertex.addData3(0.0, 0.0, size)
    vertex.addData3(-size * 0.55, 0.0, -size * 0.55)
    vertex.addData3(size * 0.55, 0.0, -size * 0.55)
    tris = GeomTriangles(Geom.UHStatic)
    tris.addVertices(0, 1, 2)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("player-chevron")
    node.addGeom(geom)
    return node


def _make_cross(size: float = 0.018, thick: float = 0.004) -> NodePath:
    root = NodePath("waypoint-cross")
    cm = CardMaker("arm-h")
    cm.setFrame(-size, size, -thick, thick)
    h = root.attachNewNode(cm.generate())
    cm2 = CardMaker("arm-v")
    cm2.setFrame(-thick, thick, -size, size)
    v = root.attachNewNode(cm2.generate())
    for np in (h, v):
        np.setColor(*WAYPOINT_RGBA)
        np.setTransparency(TransparencyAttrib.MAlpha)
    return root


def _make_repair_blip(size: float = REPAIR_BLIP_R) -> NodePath:
    """Cyan-teal wrench / gas-pump icon for repair stations (aspect2d XZ)."""
    root = NodePath("repair-blip")
    # Pump body
    cm = CardMaker("pump-body")
    cm.setFrame(-size * 0.35, size * 0.35, -size * 0.55, size * 0.35)
    body = root.attachNewNode(cm.generate())
    # Wrench handle (diagonal accent)
    cm2 = CardMaker("wrench-arm")
    cm2.setFrame(-size * 0.12, size * 0.12, -size * 0.15, size * 0.85)
    arm = root.attachNewNode(cm2.generate())
    arm.setR(35.0)
    # Fuel nozzle tip
    cm3 = CardMaker("nozzle")
    cm3.setFrame(size * 0.15, size * 0.55, size * 0.15, size * 0.45)
    tip = root.attachNewNode(cm3.generate())
    for np in (body, arm, tip):
        np.setColor(*REPAIR_BLIP_RGBA)
        np.setTransparency(TransparencyAttrib.MAlpha)
    root.setTransparency(TransparencyAttrib.MAlpha)
    return root


def _make_landmark_blip(size: float = LANDMARK_BLIP_R) -> NodePath:
    """Gold diamond POI marker (aspect2d XZ) — distinct from cyan repair icons."""
    root = NodePath("landmark-blip")
    cm = CardMaker("lm-diamond")
    cm.setFrame(-size, size, -size, size)
    card = root.attachNewNode(cm.generate())
    card.setColor(*LANDMARK_BLIP_RGBA)
    card.setTransparency(TransparencyAttrib.MAlpha)
    card.setR(45.0)
    # Inner darker diamond for contrast on the radar asphalt.
    cm2 = CardMaker("lm-core")
    s = size * 0.45
    cm2.setFrame(-s, s, -s, s)
    core = root.attachNewNode(cm2.generate())
    core.setColor(0.15, 0.12, 0.05, 0.95)
    core.setTransparency(TransparencyAttrib.MAlpha)
    core.setR(45.0)
    root.setTransparency(TransparencyAttrib.MAlpha)
    return root


def _make_target_ring(radius: float = WAYPOINT_RADIUS) -> NodePath:
    """Pulsing circular destination marker (aspect2d XZ)."""
    root = NodePath("waypoint-target")
    outer = root.attachNewNode(
        _make_ring(radius * 0.55, radius, segments=32, name="wp-ring")
    )
    outer.setColor(*WAYPOINT_RGBA)
    outer.setTransparency(TransparencyAttrib.MAlpha)
    cm = CardMaker("wp-dot")
    r = radius * 0.28
    cm.setFrame(-r, r, -r, r)
    dot = root.attachNewNode(cm.generate())
    dot.setColor(*WAYPOINT_RGBA)
    dot.setTransparency(TransparencyAttrib.MAlpha)
    return root


def _signed_delta_deg(ax: float, ay: float, bx: float, by: float) -> float:
    """Signed heading change from vector A → vector B (−180..180, + = left)."""
    a_ang = math.atan2(ay, ax)
    b_ang = math.atan2(by, bx)
    d = math.degrees(b_ang - a_ang)
    while d > 180.0:
        d -= 360.0
    while d < -180.0:
        d += 360.0
    return d


def _format_dist(units: float) -> str:
    miles = units / UNITS_PER_MILE
    if miles < FEET_THRESHOLD_MI:
        feet = max(10, int(round(miles * 5280.0 / 10.0) * 10))
        return f"IN {feet} FT"
    if miles < 10.0:
        return f"IN {miles:.1f} MI"
    return f"IN {miles:.0f} MI"


def _format_trip(units: float) -> str:
    miles = units / UNITS_PER_MILE
    if miles < FEET_THRESHOLD_MI:
        feet = max(10, int(round(miles * 5280.0 / 10.0) * 10))
        return f"{feet} FT"
    if miles < 10.0:
        return f"{miles:.1f} MI"
    return f"{miles:.0f} MI"


class GPSNavigationController:
    """A* route state, live trim / reroute, and turn-by-turn readout."""

    def __init__(self, graph: TrafficLanesGraph | None) -> None:
        self.graph = graph
        self.waypoint: tuple[float, float] | None = None
        self.route_nodes: list[int] = []
        self.route_pts: list[tuple[float, float]] = []
        self.recalc_cd = 0.0

    def clear(self) -> None:
        self.waypoint = None
        self.route_nodes = []
        self.route_pts = []

    def set_destination(self, x: float, y: float) -> bool:
        graph = self.graph
        if graph is None:
            return False
        # Snap the pin onto the nearest road centerline (Google Maps style).
        snap = graph.nearest_road_point(x, y, max_dist=SNAP_MAX_DIST)
        if snap is None:
            nid = graph.nearest_node(x, y, max_dist=SNAP_MAX_DIST)
            if nid is None:
                return False
            node = graph.nodes[nid]
            self.waypoint = (node.x, node.y)
        else:
            self.waypoint = (snap.x, snap.y)
        self.route_nodes = []
        self.route_pts = []
        return True

    def compute_route(
        self, px: float, py: float, heading: float
    ) -> list[tuple[float, float]]:
        """A* along road centerlines → ribbon polyline (no cross-block beelines)."""
        if self.waypoint is None:
            return []
        graph = self.graph
        wx, wy = self.waypoint
        if graph is None:
            self.route_nodes = []
            self.route_pts = []
            return []
        poly = graph.route_polyline(
            px, py, wx, wy, heading_deg=heading, max_snap=SNAP_MAX_DIST
        )
        if not poly:
            self.route_nodes = []
            self.route_pts = []
            return []
        self.route_pts = list(poly)
        # Approximate node list from snapped polyline endpoints for trim logic.
        self.route_nodes = []
        for qx, qy in poly:
            nid = graph.nearest_node(qx, qy, max_dist=2.5)
            if nid is not None and (not self.route_nodes or self.route_nodes[-1] != nid):
                self.route_nodes.append(nid)
        return list(poly)

    def trim(self, px: float, py: float) -> list[tuple[float, float]]:
        """Advance along the road polyline; keep the ribbon glued to centerlines."""
        if len(self.route_pts) < 2:
            return list(self.route_pts)
        while len(self.route_pts) >= 2:
            ax, ay = self.route_pts[0]
            bx, by = self.route_pts[1]
            abx, aby = bx - ax, by - ay
            apx, apy = px - ax, py - ay
            ab2 = abx * abx + aby * aby
            if ab2 < 1e-8:
                self.route_pts.pop(0)
                if self.route_nodes:
                    self.route_nodes.pop(0)
                continue
            t = (apx * abx + apy * aby) / ab2
            # Lateral distance to the infinite line / clamped segment.
            t_clamp = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
            qx = ax + abx * t_clamp
            qy = ay + aby * t_clamp
            lateral = math.hypot(px - qx, py - qy)
            # Only consume a waypoint when the car has actually driven past it
            # near the road — never eat the whole route from a far projection.
            if t < 0.85 or lateral > OFF_ROUTE_DIST * 1.25:
                return [(qx, qy)] + self.route_pts[1:]
            self.route_pts.pop(0)
            if self.route_nodes:
                self.route_nodes.pop(0)
        return list(self.route_pts)

    def dist_to_route(self, px: float, py: float) -> float:
        best = 1e9
        pts = self.route_pts
        if len(pts) < 2:
            if pts:
                return math.hypot(pts[0][0] - px, pts[0][1] - py)
            return best
        for i in range(len(pts) - 1):
            ax, ay = pts[i]
            bx, by = pts[i + 1]
            abx, aby = bx - ax, by - ay
            ab2 = abx * abx + aby * aby or 1.0
            t = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / ab2))
            qx, qy = ax + abx * t, ay + aby * t
            d = math.hypot(px - qx, py - qy)
            if d < best:
                best = d
        return best

    def remaining_trip(self, px: float, py: float) -> float:
        pts = self.route_pts
        if not pts:
            if self.waypoint:
                return math.hypot(self.waypoint[0] - px, self.waypoint[1] - py)
            return 0.0
        total = math.hypot(pts[0][0] - px, pts[0][1] - py)
        for i in range(len(pts) - 1):
            total += math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
        return total

    def next_turn(
        self, px: float, py: float, heading: float
    ) -> tuple[str, str, float, float, float] | None:
        """Return (icon, verb, dist_units, turn_x, turn_y) for the banner.

        Upcoming turns are detected from consecutive *route* segment bearings
        only. Car heading is used solely to detect a true reverse-onto-route
        case (facing opposite the active path), not by comparing the player to
        a stale route_pts[0] behind the bumper (that always looked like 180°).
        """
        pts = self.route_pts
        if len(pts) < 2:
            return None

        # Collapse micro-segments so dense stitch nodes don't create false turns.
        simplified: list[tuple[float, float]] = [pts[0]]
        for p in pts[1:]:
            if math.hypot(p[0] - simplified[-1][0], p[1] - simplified[-1][1]) >= 1.0:
                simplified.append(p)
        if simplified[-1] != pts[-1]:
            simplified.append(pts[-1])
        if len(simplified) < 2:
            return None

        hx = math.cos(math.radians(heading))
        hy = math.sin(math.radians(heading))

        # Forward direction of the route at the car's nearest point (not the
        # possibly-stale polyline head behind the bumper).
        best_lat = 1e9
        best_fwd = (simplified[1][0] - simplified[0][0], simplified[1][1] - simplified[0][1])
        best_along = 0.0
        for i in range(len(simplified) - 1):
            ax0, ay0 = simplified[i]
            bx0, by0 = simplified[i + 1]
            abx, aby = bx0 - ax0, by0 - ay0
            ab2 = abx * abx + aby * aby
            if ab2 < 1e-8:
                continue
            t = ((px - ax0) * abx + (py - ay0) * aby) / ab2
            t_cl = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
            qx, qy = ax0 + abx * t_cl, ay0 + aby * t_cl
            lat = math.hypot(px - qx, py - qy)
            if lat < best_lat:
                best_lat = lat
                best_fwd = (abx, aby)
                # Distance along simplified route to this projection.
                best_along = 0.0
                for j in range(i):
                    best_along += math.hypot(
                        simplified[j + 1][0] - simplified[j][0],
                        simplified[j + 1][1] - simplified[j][1],
                    )
                best_along += math.hypot(qx - ax0, qy - ay0)

        fwd_len = math.hypot(best_fwd[0], best_fwd[1]) or 1.0
        align = (hx * best_fwd[0] + hy * best_fwd[1]) / fwd_len
        # Only call a U-turn when the car is on/near the ribbon and facing
        # clearly opposite the route direction.
        if align < -0.55 and best_lat <= OFF_ROUTE_DIST * 1.5:
            return "↶", "MAKE U-TURN", best_along, simplified[0][0], simplified[0][1]

        # Scan path corners: compare consecutive route segment bearings.
        icon = "↑"
        verb = "CONTINUE STRAIGHT"
        corner_i = len(simplified) - 1
        for i in range(1, len(simplified) - 1):
            ax = simplified[i][0] - simplified[i - 1][0]
            ay = simplified[i][1] - simplified[i - 1][1]
            bx = simplified[i + 1][0] - simplified[i][0]
            by = simplified[i + 1][1] - simplified[i][1]
            if math.hypot(ax, ay) < 1e-6 or math.hypot(bx, by) < 1e-6:
                continue
            delta = _signed_delta_deg(ax, ay, bx, by)
            ad = abs(delta)
            if ad < 25.0:
                continue
            if 25.0 <= delta <= 135.0:
                icon, verb = "←", "TURN LEFT"
            elif -135.0 <= delta <= -25.0:
                icon, verb = "→", "TURN RIGHT"
            else:
                icon, verb = "↶", "MAKE U-TURN"
            corner_i = i
            break
        else:
            icon, verb = "↑", "ARRIVE"

        corner = simplified[corner_i]
        # Distance along the full route polyline to the corner vertex.
        dist = math.hypot(pts[0][0] - px, pts[0][1] - py)
        reached = math.hypot(pts[0][0] - corner[0], pts[0][1] - corner[1]) <= 1.25
        if not reached:
            for i in range(len(pts) - 1):
                dist += math.hypot(
                    pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
                )
                if math.hypot(pts[i + 1][0] - corner[0], pts[i + 1][1] - corner[1]) <= 1.25:
                    reached = True
                    break
        if not reached:
            dist = math.hypot(corner[0] - px, corner[1] - py)
        return icon, verb, dist, corner[0], corner[1]


class MinimapSystem:
    """Rotating circular minimap + M-key pause map + A* GPS ribbon."""

    def __init__(self, app: CityApp, arterials: list[dict]) -> None:
        self.app = app
        self.arterials = arterials
        self.paused = False
        self._lens_width = LENS_ZOOM_IN
        self._cursor_mode = False
        self._arrive_flash_t = 0.0
        self._police_flash_t = 0.0
        self._pulse_t = 0.0
        self._turn_banner_text = ""
        self._gps_landmark_key: str | None = None
        self._overlay_accum = OVERLAY_INTERVAL

        self.graph: TrafficLanesGraph | None = getattr(
            app, "_traffic_lanes_graph", None
        )
        police = getattr(app, "_police", None)
        if self.graph is None and police is not None:
            self.graph = getattr(police, "graph", None)
        self.gps = GPSNavigationController(self.graph)

        # Main cam defaults to ~all bits; clear MAP_BIT so radar geometry
        # (show-only on bit 2) never composites into the 3D view.
        cam_node = app.camNode
        cam_node.setCameraMask(cam_node.getCameraMask() & ~MAP_BIT)

        self._build_map_layer()
        self._setup_minimap_rtt()
        self._setup_pause_rtt()
        self._setup_minimap_hud()
        self._setup_pause_hud()
        self._setup_turn_banner()
        self._bind_keys()
        app.taskMgr.add(self._update_task, "minimap-update", sort=45)

        # Show radar only in car mode (Enter).
        self._hud_root.hide()
        self._pause_root.hide()
        self._turn_banner_root.hide()

    # ------------------------------------------------------------------ scene
    def _mask_map_only(self, np: NodePath) -> None:
        """Visible only to minimap / pause-map cameras (MAP_BIT)."""
        np.hide(BitMask32.allOn())
        np.show(MAP_BIT)

    @staticmethod
    def _paint_map_geom(np: NodePath, rgba: tuple[float, float, float, float]) -> None:
        """Flat cartography colour under lightOff (materials alone stay white)."""
        np.setColor(*rgba)
        np.setMaterial(rgba_material(rgba), 1)

    def _build_map_layer(self) -> None:
        root = self.app.render.attachNewNode("radar_map_layer")
        root.setLightOff(1)
        self._mask_map_only(root)
        self.map_root = root

        # Asphalt backdrop covering the Chicagoland plate.
        pad = root.attachNewNode(
            make_flat_deck_batch(
                [
                    (
                        PAUSE_CX,
                        PAUSE_Y0,
                        PAUSE_CX,
                        PAUSE_Y1,
                        PAUSE_W,
                        -0.02,
                    )
                ],
                0.02,
                name="radar_asphalt",
                top_only=True,
            )
        )
        self._paint_map_geom(pad, BG_ASPHALT)

        # Park pads
        park_segs: list[tuple[float, float, float, float, float, float]] = []
        for x0, y0, x1, y1 in _RADAR_PARKS:
            cx = 0.5 * (x0 + x1)
            park_segs.append((cx, y0, cx, y1, abs(x1 - x0), 0.01))
        # Also include remaining PARK_VOIDS not already listed.
        for void in PARK_VOIDS:
            if void in _RADAR_PARKS:
                continue
            x0, y0, x1, y1 = void
            cx = 0.5 * (x0 + x1)
            park_segs.append((cx, y0, cx, y1, abs(x1 - x0), 0.01))
        if park_segs:
            parks = root.attachNewNode(
                make_flat_deck_batch(
                    park_segs, 0.02, name="radar_parks", top_only=True
                )
            )
            self._paint_map_geom(parks, PARK_GREEN)

        # Runways
        rwy = [
            (ax, ay, bx, by, w, 0.02) for ax, ay, bx, by, w in _RUNWAY_SEGS
        ]
        if rwy:
            runways = root.attachNewNode(
                make_flat_deck_batch(rwy, 0.02, name="radar_runways", top_only=True)
            )
            self._paint_map_geom(runways, RUNWAY_DARK)

        # Road ribbons by layer (local under collectors under arterials).
        major_segs: list[tuple[float, float, float, float, float, float]] = []
        collector_segs: list[tuple[float, float, float, float, float, float]] = []
        local_segs: list[tuple[float, float, float, float, float, float]] = []
        for arterial in self.arterials:
            layer = str(arterial.get("layer", "arterial"))
            if layer not in ("arterial", "collector", "expressway", "minor"):
                continue
            pts = list(arterial.get("points") or ())
            if len(pts) < 2:
                continue
            if layer == "expressway":
                width = 0.55
                bucket = major_segs
            elif layer == "arterial":
                width = 0.38
                bucket = major_segs
            elif layer == "collector":
                width = 0.22
                bucket = collector_segs
            else:
                width = 0.12
                bucket = local_segs
            for i in range(len(pts) - 1):
                bucket.append(
                    (
                        float(pts[i][0]),
                        float(pts[i][1]),
                        float(pts[i + 1][0]),
                        float(pts[i + 1][1]),
                        width,
                        0.03,
                    )
                )
        chunk = 4000
        if local_segs:
            for i in range(0, len(local_segs), chunk):
                node = root.attachNewNode(
                    make_flat_deck_batch(
                        local_segs[i : i + chunk],
                        0.02,
                        name=f"radar_local_{i}",
                        top_only=True,
                    )
                )
                self._paint_map_geom(node, ROAD_LOCAL)
        if collector_segs:
            for i in range(0, len(collector_segs), chunk):
                node = root.attachNewNode(
                    make_flat_deck_batch(
                        collector_segs[i : i + chunk],
                        0.02,
                        name=f"radar_collector_{i}",
                        top_only=True,
                    )
                )
                self._paint_map_geom(node, ROAD_MINOR)
        if major_segs:
            for i in range(0, len(major_segs), chunk):
                node = root.attachNewNode(
                    make_flat_deck_batch(
                        major_segs[i : i + chunk],
                        0.02,
                        name=f"radar_major_{i}",
                        top_only=True,
                    )
                )
                self._paint_map_geom(node, ROAD_MAJOR)

        # Flatten static map children only — keep GPS root dynamic.
        for child in list(root.getChildren()):
            child.flattenStrong()
        self._gps_root = root.attachNewNode("gps_route_node")
        self._mask_map_only(self._gps_root)

    # ------------------------------------------------------------------ RTT
    def _setup_minimap_rtt(self) -> None:
        buf = self.app.win.makeTextureBuffer("minimap-rtt", MINIMAP_RES, MINIMAP_RES)
        buf.setSort(-100)
        buf.setClearColor(Vec4(*BG_ASPHALT))
        self._minimap_tex = buf.getTexture()
        lens = OrthographicLens()
        lens.setFilmSize(LENS_ZOOM_IN, LENS_ZOOM_IN)
        lens.setNearFar(LENS_NEAR, LENS_FAR)
        cam = self.app.makeCamera(
            buf,
            lens=lens,
            scene=self.app.render,
            camName="minimap_cam",
            mask=MAP_BIT,
            clearColor=Vec4(*BG_ASPHALT),
        )
        cam.reparentTo(self.app.render)
        cam.node().setCameraMask(MAP_BIT)
        self.minimap_cam = cam
        self._minimap_lens = lens
        self._minimap_buf = buf

    def _setup_pause_rtt(self) -> None:
        # Non-square film: map plate is taller than wide — square buffer letterboxes.
        buf = self.app.win.makeTextureBuffer("pause-map-rtt", PAUSE_MAP_RES, PAUSE_MAP_RES)
        buf.setSort(-99)
        buf.setClearColor(Vec4(*BG_ASPHALT))
        self._pause_tex = buf.getTexture()
        # Film matches the larger plate axis so the full map fits.
        film = max(PAUSE_W, PAUSE_H) * 1.02
        lens = OrthographicLens()
        lens.setFilmSize(film, film)
        lens.setNearFar(LENS_NEAR, LENS_FAR)
        cam = self.app.makeCamera(
            buf,
            lens=lens,
            scene=self.app.render,
            camName="pause_map_cam",
            mask=MAP_BIT,
            clearColor=Vec4(*BG_ASPHALT),
        )
        cam.reparentTo(self.app.render)
        cam.node().setCameraMask(MAP_BIT)
        # North-up fixed: looking straight down, H so +Y (north) is up on texture.
        cam.setPos(PAUSE_CX, PAUSE_CY, CAM_HEIGHT)
        cam.setHpr(0.0, -90.0, 0.0)
        self.pause_cam = cam
        self._pause_lens = lens
        self._pause_buf = buf
        self._pause_film = film
        # Disable pause buffer until the map is open (saves GPU).
        buf.setActive(False)

    # ------------------------------------------------------------------ HUD
    def _setup_minimap_hud(self) -> None:
        a2d = self.app.aspect2d
        self._hud_root = a2d.attachNewNode("minimap-hud")
        self._hud_root.setPos(*MINIMAP_POS)
        self._hud_root.setBin("fixed", 55)

        # Outer dark bezel (slightly larger disc)
        bezel = self._hud_root.attachNewNode(
            _make_disc(MINIMAP_HALF + BEZEL_PAD, name="minimap-bezel")
        )
        bezel.setColor(*BEZEL_RGBA)
        bezel.setTransparency(TransparencyAttrib.MAlpha)
        bezel.setBin("fixed", 55)

        # Map disc with RTT
        disc = self._hud_root.attachNewNode(
            _make_disc(MINIMAP_HALF, name="minimap-disc")
        )
        disc.setTexture(self._minimap_tex, 1)
        disc.setTransparency(TransparencyAttrib.MAlpha)
        disc.setBin("fixed", 56)
        self._minimap_disc = disc

        # Silver border ring
        ring = self._hud_root.attachNewNode(
            _make_ring(MINIMAP_HALF - 0.004, MINIMAP_HALF + 0.006, name="minimap-ring")
        )
        ring.setColor(*BORDER_RGBA)
        ring.setTransparency(TransparencyAttrib.MAlpha)
        ring.setBin("fixed", 57)

        # North pip (orbits as map rotates). Holder NodePath so we can
        # move it with 3-arg setPos; OnscreenText.setPos is 2D-only and
        # breaks when mayChange=False (TextNode is generate()'d away).
        self._north_pip_root = self._hud_root.attachNewNode("north-pip")
        self._north_pip_root.setPos(0.0, 0.0, MINIMAP_HALF + 0.012)
        self._north_pip = OnscreenText(
            text="N",
            parent=self._north_pip_root,
            pos=(0.0, 0.0),
            scale=0.032,
            fg=(0.92, 0.94, 0.96, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._north_pip.setBin("fixed", 58)

        # Player chevron (fixed center, always up)
        chev = self._hud_root.attachNewNode(_make_chevron())
        chev.setColor(1.0, 1.0, 1.0, 1.0)
        chev.setBin("fixed", 60)
        self._player_blip = chev

        # Blip pools
        self._police_blips: list[NodePath] = []
        for i in range(8):
            cm = CardMaker(f"cop-blip-{i}")
            r = POLICE_BLIP_R
            cm.setFrame(-r, r, -r, r)
            blip = self._hud_root.attachNewNode(cm.generate())
            blip.setTransparency(TransparencyAttrib.MAlpha)
            blip.setBin("fixed", 59)
            blip.hide()
            self._police_blips.append(blip)

        self._wp_blip = _make_target_ring(WAYPOINT_RADIUS)
        self._wp_blip.reparentTo(self._hud_root)
        self._wp_blip.setBin("fixed", 59)
        self._wp_blip.hide()

        # Rim pointer when waypoint is off-radar
        cm = CardMaker("wp-pointer")
        cm.setFrame(-0.008, 0.008, 0.0, 0.022)
        self._wp_pointer = self._hud_root.attachNewNode(cm.generate())
        self._wp_pointer.setColor(*WAYPOINT_RGBA)
        self._wp_pointer.setTransparency(TransparencyAttrib.MAlpha)
        self._wp_pointer.setBin("fixed", 59)
        self._wp_pointer.hide()

        # NFS repair / gas station blips (one per station).
        self._repair_blips: list[NodePath] = []
        system = getattr(self.app, "_repair_stations", None)
        n_stations = len(getattr(system, "stations", ()) or ())
        # Pool sized for catalogue even if system installs after minimap ctor.
        from city.repair_stations import station_sites

        n_stations = max(n_stations, len(station_sites()))
        for i in range(n_stations):
            blip = _make_repair_blip(REPAIR_BLIP_R)
            blip.reparentTo(self._hud_root)
            blip.setBin("fixed", 58)
            blip.hide()
            self._repair_blips.append(blip)

        # Landmark destination diamonds (one per catalog entry).
        from city.landmarks import landmark_sites

        self._landmark_blips: list[NodePath] = []
        self._landmark_sites = landmark_sites()
        for _ in self._landmark_sites:
            blip = _make_landmark_blip(LANDMARK_BLIP_R)
            blip.reparentTo(self._hud_root)
            blip.setBin("fixed", 57)
            blip.hide()
            self._landmark_blips.append(blip)

        self._arrive_text = OnscreenText(
            text="ARRIVED AT DESTINATION",
            parent=a2d,
            pos=(0.0, 0.35),
            scale=0.055,
            fg=(1.0, 0.88, 0.35, 1),
            shadow=(0.0, 0.0, 0.0, 0.85),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._arrive_text.setBin("fixed", 70)
        self._arrive_text.hide()

    def _setup_turn_banner(self) -> None:
        a2d = self.app.aspect2d
        self._turn_banner_root = a2d.attachNewNode("gps-turn-banner")
        self._turn_banner_root.setPos(*TURN_BANNER_POS)
        self._turn_banner_root.setBin("fixed", 62)

        cm = CardMaker("turn-banner-bg")
        cm.setFrame(-0.28, 0.28, -0.055, 0.055)
        bg = self._turn_banner_root.attachNewNode(cm.generate())
        bg.setColor(0.04, 0.05, 0.08, 0.82)
        bg.setTransparency(TransparencyAttrib.MAlpha)
        bg.setBin("fixed", 62)

        self._turn_icon = OnscreenText(
            text="↑",
            parent=self._turn_banner_root,
            pos=(-0.22, -0.018),
            scale=0.055,
            fg=TURN_FG,
            shadow=(0.0, 0.0, 0.0, 0.85),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._turn_icon.setBin("fixed", 63)

        self._turn_main = OnscreenText(
            text="",
            parent=self._turn_banner_root,
            pos=(-0.14, 0.008),
            scale=0.032,
            fg=TURN_FG,
            shadow=(0.0, 0.0, 0.0, 0.85),
            align=TextNode.ALeft,
            mayChange=True,
        )
        self._turn_main.setBin("fixed", 63)

        self._turn_street = OnscreenText(
            text="",
            parent=self._turn_banner_root,
            pos=(-0.14, -0.028),
            scale=0.026,
            fg=(0.75, 0.80, 0.88, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ALeft,
            mayChange=True,
        )
        self._turn_street.setBin("fixed", 63)

        self._turn_trip = OnscreenText(
            text="",
            parent=self._turn_banner_root,
            pos=(0.26, -0.008),
            scale=0.024,
            fg=(0.70, 0.86, 1.0, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._turn_trip.setBin("fixed", 63)

    def _setup_pause_hud(self) -> None:
        a2d = self.app.aspect2d
        self._pause_root = a2d.attachNewNode("pause-map-hud")
        self._pause_root.setBin("fixed", 65)

        # Dim overlay
        cm = CardMaker("pause-dim")
        cm.setFrame(-2.0, 2.0, -2.0, 2.0)
        dim = self._pause_root.attachNewNode(cm.generate())
        dim.setColor(0.02, 0.03, 0.05, 0.72)
        dim.setTransparency(TransparencyAttrib.MAlpha)
        dim.setBin("fixed", 65)

        half_w = PAUSE_FRAME_W * 0.5
        half_h = PAUSE_FRAME_H * 0.5

        # Bezel
        cm_b = CardMaker("pause-bezel")
        pad = 0.02
        cm_b.setFrame(-half_w - pad, half_w + pad, -half_h - pad, half_h + pad)
        bezel = self._pause_root.attachNewNode(cm_b.generate())
        bezel.setColor(*BEZEL_RGBA)
        bezel.setTransparency(TransparencyAttrib.MAlpha)
        bezel.setBin("fixed", 66)

        cm_m = CardMaker("pause-map-card")
        cm_m.setFrame(-half_w, half_w, -half_h, half_h)
        self._pause_card = self._pause_root.attachNewNode(cm_m.generate())
        self._pause_card.setTexture(self._pause_tex, 1)
        self._pause_card.setBin("fixed", 67)
        # UV letterbox: map plate is taller — crop horizontal margins of square tex.
        # Film is square on max(W,H); plate is taller so width is letterboxed.
        # Texture U from (1 - W/film)/2 ... 
        # CardMaker UVs are 0..1 full texture; accept letterboxing visually.
        self._pause_half_w = half_w
        self._pause_half_h = half_h

        # Landmark labels (aspect2d overlays on the pause card)
        self._pause_labels: list[OnscreenText] = []
        for title, wx, wy in _pause_landmark_labels():
            u, v = self._world_to_pause_uv(wx, wy)
            # Only label if roughly on the plate.
            if abs(u) > half_w * 0.98 or abs(v) > half_h * 0.98:
                continue
            lab = OnscreenText(
                text=title,
                parent=self._pause_root,
                pos=(u, v),
                scale=0.028,
                fg=(0.92, 0.94, 0.98, 0.92),
                shadow=(0.0, 0.0, 0.0, 0.75),
                align=TextNode.ACenter,
                mayChange=False,
            )
            lab.setBin("fixed", 68)
            self._pause_labels.append(lab)

        self._pause_hint = OnscreenText(
            text="LMB set GPS  |  RMB / C clear  |  M close",
            parent=self._pause_root,
            pos=(0.0, -half_h - 0.06),
            scale=0.034,
            fg=(0.85, 0.88, 0.92, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._pause_hint.setBin("fixed", 68)

        # Pause-map player + waypoint markers
        chev = self._pause_root.attachNewNode(_make_chevron(0.022))
        chev.setColor(1.0, 1.0, 1.0, 1.0)
        chev.setBin("fixed", 69)
        self._pause_player = chev

        self._pause_wp = _make_cross(0.016, 0.0035)
        self._pause_wp.reparentTo(self._pause_root)
        self._pause_wp.setBin("fixed", 69)
        self._pause_wp.hide()

        # Pause-map repair station icons (click → GPS).
        self._pause_repair_blips: list[NodePath] = []
        from city.repair_stations import station_sites

        for i, site in enumerate(station_sites()):
            blip = _make_repair_blip(REPAIR_PAUSE_R)
            blip.reparentTo(self._pause_root)
            u, v = self._world_to_pause_uv(site.cx, site.cy)
            blip.setPos(u, 0.0, v)
            blip.setBin("fixed", 69)
            blip.setColorScale(*REPAIR_BLIP_RGBA)
            self._pause_repair_blips.append(blip)

        # Pause-map landmark diamonds (click → GPS).
        self._pause_landmark_blips: list[NodePath] = []
        from city.landmarks import landmark_sites

        for lm in landmark_sites():
            blip = _make_landmark_blip(LANDMARK_PAUSE_R)
            blip.reparentTo(self._pause_root)
            u, v = self._world_to_pause_uv(lm.gps_x, lm.gps_y)
            blip.setPos(u, 0.0, v)
            blip.setBin("fixed", 69)
            blip.setColorScale(*LANDMARK_BLIP_RGBA)
            self._pause_landmark_blips.append(blip)

    def _world_to_pause_uv(self, wx: float, wy: float) -> tuple[float, float]:
        """Map world XY → pause-card local XZ (aspect2d card space)."""
        # Square film centred on plate; card shows full film (letterboxed plate).
        film = self._pause_film
        u = (wx - PAUSE_CX) / film * PAUSE_FRAME_W
        v = (wy - PAUSE_CY) / film * PAUSE_FRAME_H
        return u, v

    def _pause_click_to_world(self, mx: float, my: float) -> tuple[float, float] | None:
        """aspect2d mouse (x,z) → world XY if inside the pause map card."""
        # mouseWatcher gives coords in the render2d / aspect2d space.
        u = mx
        v = my
        if abs(u) > self._pause_half_w or abs(v) > self._pause_half_h:
            return None
        film = self._pause_film
        wx = PAUSE_CX + (u / PAUSE_FRAME_W) * film
        wy = PAUSE_CY + (v / PAUSE_FRAME_H) * film
        return wx, wy

    # ------------------------------------------------------------------ input
    def _bind_keys(self) -> None:
        self.app.accept("m", self.toggle_pause_map)
        self.app.accept("M", self.toggle_pause_map)
        self.app.accept("tab", self.toggle_cursor_mode)
        self.app.accept("mouse3", self._on_right_click)
        # LMB on pause map / Alt-minimap handled via app._start_drag → try_map_click.

    def show_hud(self) -> None:
        self._hud_root.show()

    def hide_hud(self) -> None:
        self._hud_root.hide()
        self._turn_banner_root.hide()
        if self._cursor_mode:
            self._cursor_mode = False
            props = WindowProperties()
            props.setCursorHidden(False)
            self.app.win.requestProperties(props)
        if self.paused:
            self.toggle_pause_map()

    def toggle_cursor_mode(self) -> None:
        """Tab: free cursor for quick-click GPS on the corner minimap."""
        if not getattr(self.app, "_car_mode", False):
            return
        if self.paused:
            return
        self._cursor_mode = not self._cursor_mode
        props = WindowProperties()
        props.setCursorHidden(not self._cursor_mode)
        self.app.win.requestProperties(props)

    def _alt_held(self) -> bool:
        return bool(self.app.mouseWatcherNode.isButtonDown(KeyboardButton.alt()))

    def toggle_pause_map(self) -> None:
        if not getattr(self.app, "_car_mode", False) and not self.paused:
            # Allow opening only in car mode; closing always ok.
            return
        self.paused = not self.paused
        self.app._sim_paused = self.paused
        if self.paused:
            self._pause_buf.setActive(True)
            self._pause_root.show()
            self._refresh_pause_markers()
        else:
            self._pause_buf.setActive(False)
            self._pause_root.hide()

    def try_map_click(self) -> bool:
        """LMB: pause-map GPS, or corner-minimap GPS (direct / Alt / Tab)."""
        if self.paused:
            return self.try_pause_map_click()
        # Prefer a hit on the radar disc so a plain LMB sets the waypoint.
        if self.try_minimap_click():
            return True
        return False

    def try_pause_map_click(self) -> bool:
        """LMB on pause map → set GPS. Returns True if the click was consumed."""
        if not self.paused:
            return False
        if not self.app.mouseWatcherNode.hasMouse():
            return False
        mx = self.app.mouseWatcherNode.getMouseX()
        my = self.app.mouseWatcherNode.getMouseY()
        pt = self.app.aspect2d.getRelativePoint(self.app.render2d, (mx, 0, my))
        hit = self._pause_click_to_world(pt[0], pt[2])
        if hit is None:
            return True  # consumed (clicked dimmer / bezel, not world)
        wx, wy = hit
        # Prefer landmark POIs, then repair / gas stations, else free GPS.
        from city.landmarks import landmark_at_world

        lm = landmark_at_world(wx, wy, radius=LANDMARK_CLICK_SNAP_U)
        if lm is not None:
            self.set_waypoint(lm.gps_x, lm.gps_y, landmark=lm)
            return True
        system = getattr(self.app, "_repair_stations", None)
        if system is not None:
            station = system.station_at_world(wx, wy, radius=REPAIR_CLICK_SNAP_U)
            if station is not None:
                wx, wy = station.site.cx, station.site.cy
        self.set_waypoint(wx, wy)
        return True

    def try_minimap_click(self) -> bool:
        """Alt/Tab + LMB inside corner minimap disc → set GPS destination."""
        if self._hud_root.isHidden():
            return False
        if not getattr(self.app, "_car_mode", False):
            return False
        if not self.app.mouseWatcherNode.hasMouse():
            return False
        player = getattr(self.app, "_player_car", None)
        if player is None:
            return False
        mx = self.app.mouseWatcherNode.getMouseX()
        my = self.app.mouseWatcherNode.getMouseY()
        pt = self.app.aspect2d.getRelativePoint(self.app.render2d, (mx, 0, my))
        lx = pt[0] - MINIMAP_POS[0]
        lz = pt[2] - MINIMAP_POS[2]
        if lx * lx + lz * lz > MINIMAP_HALF * MINIMAP_HALF:
            return False
        wx, wy = self._minimap_to_world(
            player._car_pos[0],
            player._car_pos[1],
            float(player._car_heading),
            lx,
            lz,
        )
        from city.landmarks import landmark_at_world

        lm = landmark_at_world(wx, wy, radius=LANDMARK_CLICK_SNAP_U * 0.45)
        if lm is not None:
            self.set_waypoint(lm.gps_x, lm.gps_y, landmark=lm)
        else:
            self.set_waypoint(wx, wy)
        return True

    def _minimap_to_world(
        self,
        px: float,
        py: float,
        heading: float,
        bx: float,
        bz: float,
    ) -> tuple[float, float]:
        """Inverse of _world_to_minimap: disc-local → Chicago XY."""
        scale = (MINIMAP_HALF * 2.0) / max(self._lens_width, 1e-3)
        rx = bx / scale
        ry = bz / scale
        rad = math.radians(-(heading - 90.0))
        c, s = math.cos(rad), math.sin(rad)
        dx = c * rx + s * ry
        dy = -s * rx + c * ry
        return px + dx, py + dy

    def _on_right_click(self) -> None:
        if self.gps.waypoint is not None or self.paused:
            self.clear_waypoint()

    def clear_waypoint_key(self) -> bool:
        """C-key clears active GPS (pause map or live route)."""
        if self.gps.waypoint is not None or self.paused:
            self.clear_waypoint()
            return True
        return False

    # ------------------------------------------------------------------ GPS
    def _ensure_graph(self) -> None:
        if self.gps.graph is not None:
            return
        graph = getattr(self.app, "_traffic_lanes_graph", None)
        if graph is None:
            police = getattr(self.app, "_police", None)
            if police is not None:
                graph = getattr(police, "graph", None)
        if graph is not None:
            self.graph = graph
            self.gps.graph = graph

    def set_waypoint(self, x: float, y: float, landmark=None) -> None:
        self._ensure_graph()
        if not self.gps.set_destination(x, y):
            return
        self._gps_landmark_key = None if landmark is None else landmark.key
        landmarks = getattr(self.app, "_landmarks", None)
        if landmarks is not None:
            landmarks.set_active(landmark)
        self._compute_route()
        self._refresh_pause_markers()

    def clear_waypoint(self) -> None:
        self.gps.clear()
        self._gps_landmark_key = None
        landmarks = getattr(self.app, "_landmarks", None)
        if landmarks is not None:
            landmarks.clear_active()
        self._gps_mesh_pts = []
        self._rebuild_gps_mesh([])
        self._wp_blip.hide()
        self._wp_pointer.hide()
        self._pause_wp.hide()
        self._turn_banner_root.hide()
        self._turn_banner_text = ""

    def _compute_route(self) -> None:
        self._ensure_graph()
        player = getattr(self.app, "_player_car", None)
        if player is None or self.gps.waypoint is None:
            return
        px, py = player._car_pos[0], player._car_pos[1]
        heading = float(player._car_heading)
        pts = self.gps.compute_route(px, py, heading)
        self._gps_mesh_pts = list(pts)
        self._rebuild_gps_mesh(pts)

    def _rebuild_gps_mesh(self, pts: list[tuple[float, float]]) -> None:
        for child in self._gps_root.getChildren():
            child.removeNode()
        if len(pts) < 2:
            return

        def _segs(width: float, z: float) -> list[tuple[float, float, float, float, float, float]]:
            out: list[tuple[float, float, float, float, float, float]] = []
            for i in range(len(pts) - 1):
                out.append(
                    (
                        pts[i][0],
                        pts[i][1],
                        pts[i + 1][0],
                        pts[i + 1][1],
                        width,
                        z,
                    )
                )
            return out

        def _style_gps(np: NodePath, rgba: tuple[float, float, float, float]) -> None:
            np.setMaterial(rgba_material(rgba), 1)
            np.setColor(*rgba)
            np.setLightOff(1)
            # Depth ON at GPS_Z ≫ road Z so the ribbon stays on top in the RTT.
            np.setDepthTest(True)
            np.setDepthWrite(True)
            self._mask_map_only(np)

        # Triple-stroke ribbon: black outline → orange body → bright gold core.
        outline = self._gps_root.attachNewNode(
            make_flat_deck_batch(
                _segs(GPS_OUTLINE_WIDTH, GPS_Z - 0.08),
                0.1,
                name="gps_route_outline",
                top_only=True,
            )
        )
        _style_gps(outline, GPS_OUTLINE_RGBA)

        mid = self._gps_root.attachNewNode(
            make_flat_deck_batch(
                _segs(GPS_MID_WIDTH, GPS_Z - 0.04),
                0.1,
                name="gps_route_mid",
                top_only=True,
            )
        )
        _style_gps(mid, GPS_MID_RGBA)

        node = self._gps_root.attachNewNode(
            make_flat_deck_batch(
                _segs(GPS_CORE_WIDTH, GPS_Z),
                0.1,
                name="gps_route_geom",
                top_only=True,
            )
        )
        _style_gps(node, GPS_CORE_RGBA)

    # ------------------------------------------------------------------ update
    def _update_task(self, task):
        dt = self.app.clock.getDt()
        player = getattr(self.app, "_player_car", None)
        car_mode = getattr(self.app, "_car_mode", False)

        if car_mode and not self._hud_root.isHidden():
            pass
        elif car_mode:
            self._hud_root.show()
        else:
            if not self._hud_root.isHidden():
                self._hud_root.hide()
            if self.paused:
                self.toggle_pause_map()
            return task.cont

        if player is None:
            return task.cont

        px, py = player._car_pos[0], player._car_pos[1]
        heading = float(player._car_heading)
        speed = abs(float(player._car_speed))

        # Speed zoom (smoothed)
        t = (speed - ZOOM_SPEED_LO) / max(1e-3, ZOOM_SPEED_HI - ZOOM_SPEED_LO)
        t = max(0.0, min(1.0, t))
        target = LENS_ZOOM_IN + t * (LENS_ZOOM_OUT - LENS_ZOOM_IN)
        self._lens_width += (target - self._lens_width) * min(1.0, 3.0 * dt)
        self._minimap_lens.setFilmSize(self._lens_width, self._lens_width)

        # Heading-up camera: pitch -90 looks down; H aligns player forward to +screen-Y.
        # Player heading 0 = +X, 90 = +Y. Camera H=0 with pitch=-90 has +Y toward top.
        self.minimap_cam.setPos(px, py, CAM_HEIGHT)
        self.minimap_cam.setHpr(heading - 90.0, -90.0, 0.0)

        # North pip orbits so geographic north stays correct on the rim.
        n_ang = math.radians(90.0 - (heading - 90.0))
        nr = MINIMAP_HALF + 0.012
        self._north_pip_root.setPos(nr * math.cos(n_ang), 0.0, nr * math.sin(n_ang))

        self._overlay_accum += dt
        if self._overlay_accum >= OVERLAY_INTERVAL:
            overlay_dt = self._overlay_accum
            self._overlay_accum = 0.0
            self._update_blips(px, py, heading, overlay_dt)
            self._update_gps(px, py, heading, overlay_dt)
            self._update_turn_banner(px, py, heading)
            if self.paused:
                self._refresh_pause_markers()

        if self._arrive_flash_t > 0.0:
            self._arrive_flash_t -= dt
            if self._arrive_flash_t <= 0.0:
                self._arrive_text.hide()

        return task.cont

    def _world_to_minimap(
        self, px: float, py: float, heading: float, wx: float, wy: float
    ) -> tuple[float, float, float]:
        """World → minimap local (x, z, dist). Heading-up frame."""
        dx = wx - px
        dy = wy - py
        # Rotate by -(heading-90) so player forward → +local Z (up).
        rad = math.radians(-(heading - 90.0))
        c, s = math.cos(rad), math.sin(rad)
        lx = dx * c - dy * s
        ly = dx * s + dy * c
        # Ortho film → aspect2d disc
        scale = (MINIMAP_HALF * 2.0) / max(self._lens_width, 1e-3)
        return lx * scale, ly * scale, math.hypot(dx, dy)

    def _update_blips(
        self, px: float, py: float, heading: float, dt: float
    ) -> None:
        police = getattr(self.app, "_police", None)
        wanted = 0
        if police is not None:
            wanted = int(getattr(police.wanted, "wanted_stars", 0))

        self._police_flash_t += dt
        flash_red = (int(self._police_flash_t * POLICE_FLASH_HZ) % 2) == 0

        used = 0
        if wanted >= 1 and police is not None:
            for cruiser in police.cruisers:
                if not cruiser.active or used >= len(self._police_blips):
                    continue
                dist = math.hypot(cruiser.pos[0] - px, cruiser.pos[1] - py)
                if dist > POLICE_RANGE:
                    continue
                bx, bz, _d = self._world_to_minimap(
                    px, py, heading, cruiser.pos[0], cruiser.pos[1]
                )
                r = math.hypot(bx, bz)
                rim = MINIMAP_HALF - POLICE_BLIP_R
                if r > rim and r > 1e-6:
                    bx *= rim / r
                    bz *= rim / r
                blip = self._police_blips[used]
                blip.setPos(bx, 0.0, bz)
                if flash_red:
                    blip.setColor(0.95, 0.12, 0.12, 1.0)
                else:
                    blip.setColor(0.15, 0.35, 1.0, 1.0)
                blip.show()
                used += 1
        for i in range(used, len(self._police_blips)):
            self._police_blips[i].hide()

        self._update_repair_blips(px, py, heading)
        self._update_landmark_blips(px, py, heading)

        # Waypoint — pulsing ring; clamp to bezel rim when off-radar.
        if self.gps.waypoint is None:
            self._wp_blip.hide()
            self._wp_pointer.hide()
            return
        self._pulse_t += dt
        pulse = 1.0 + 0.18 * math.sin(self._pulse_t * 5.5)
        self._wp_blip.setScale(pulse)
        wx, wy = self.gps.waypoint
        bx, bz, _d = self._world_to_minimap(px, py, heading, wx, wy)
        r = math.hypot(bx, bz)
        rim = MINIMAP_HALF - WAYPOINT_RADIUS
        if r > rim and r > 1e-6:
            sx, sz = bx * rim / r, bz * rim / r
            self._wp_blip.setPos(sx, 0.0, sz)
            self._wp_blip.show()
            ang = math.degrees(math.atan2(bx, bz))
            self._wp_pointer.setPos(sx, 0.0, sz)
            self._wp_pointer.setR(-ang)
            self._wp_pointer.show()
        else:
            self._wp_blip.setPos(bx, 0.0, bz)
            self._wp_blip.show()
            self._wp_pointer.hide()

    def _update_repair_blips(self, px: float, py: float, heading: float) -> None:
        """Cyan wrench icons; rim-clamp nearest ready station when HP is critical."""
        system = getattr(self.app, "_repair_stations", None)
        stations = list(getattr(system, "stations", ()) or ())
        if not stations:
            for blip in self._repair_blips:
                blip.hide()
            return

        police = getattr(self.app, "_police", None)
        hp = float(getattr(police, "player_health", 100)) if police else 100.0
        emergency = hp <= REPAIR_EMERGENCY_HP

        # Find nearest ready station for emergency rim clamp.
        nearest_i = -1
        nearest_d = float("inf")
        if emergency:
            for i, station in enumerate(stations):
                if not station.ready:
                    continue
                d = math.hypot(station.site.cx - px, station.site.cy - py)
                if d < nearest_d:
                    nearest_d = d
                    nearest_i = i

        rim = MINIMAP_HALF - REPAIR_BLIP_R
        for i, blip in enumerate(self._repair_blips):
            if i >= len(stations):
                blip.hide()
                continue
            station = stations[i]
            bx, bz, dist = self._world_to_minimap(
                px, py, heading, station.site.cx, station.site.cy
            )
            r = math.hypot(bx, bz)
            # Only draw stations inside the radar, unless emergency nearest.
            if r > rim:
                if emergency and i == nearest_i and r > 1e-6:
                    bx *= rim / r
                    bz *= rim / r
                else:
                    blip.hide()
                    continue
            blip.setPos(bx, 0.0, bz)
            rgba = REPAIR_BLIP_RGBA if station.ready else REPAIR_BLIP_COOLDOWN_RGBA
            blip.setColorScale(*rgba)
            # Slight pulse when ready + emergency so the rim icon pops.
            if emergency and i == nearest_i and station.ready:
                pulse = 1.0 + 0.22 * abs(math.sin(self.app.clock.getFrameTime() * 6.0))
                blip.setScale(pulse)
            else:
                blip.setScale(1.0)
            blip.show()

    def _update_landmark_blips(
        self, px: float, py: float, heading: float
    ) -> None:
        sites = getattr(self, "_landmark_sites", ()) or ()
        blips = getattr(self, "_landmark_blips", []) or []
        rim = MINIMAP_HALF - LANDMARK_BLIP_R
        for i, blip in enumerate(blips):
            if i >= len(sites):
                blip.hide()
                continue
            lm = sites[i]
            bx, bz, dist = self._world_to_minimap(
                px, py, heading, lm.gps_x, lm.gps_y
            )
            if dist > LANDMARK_RADAR_RANGE:
                blip.hide()
                continue
            r = math.hypot(bx, bz)
            if r > rim:
                if r > 1e-6:
                    bx *= rim / r
                    bz *= rim / r
                else:
                    blip.hide()
                    continue
            blip.setPos(bx, 0.0, bz)
            blip.setColorScale(*LANDMARK_BLIP_RGBA)
            blip.show()

    def _gps_landmark_title(self) -> str | None:
        key = self._gps_landmark_key
        if not key:
            return None
        for lm in getattr(self, "_landmark_sites", ()) or ():
            if lm.key == key:
                return lm.title
        return None

    def _update_gps(
        self, px: float, py: float, heading: float, dt: float
    ) -> None:
        if self.gps.waypoint is None:
            return
        wx, wy = self.gps.waypoint
        # Landmark arrivals use the catalog radius when GPS targets a POI.
        arrive_r = ARRIVE_DIST
        title = self._gps_landmark_title()
        if self._gps_landmark_key:
            for lm in getattr(self, "_landmark_sites", ()) or ():
                if lm.key == self._gps_landmark_key:
                    arrive_r = max(ARRIVE_DIST, lm.arrive_r * 0.85)
                    break
        if math.hypot(wx - px, wy - py) <= arrive_r:
            label = f"ARRIVED: {title.upper()}" if title else "ARRIVED AT DESTINATION"
            self.clear_waypoint()
            self._arrive_text.setText(label)
            self._arrive_flash_t = ARRIVE_FLASH
            self._arrive_text.show()
            return

        self.gps.recalc_cd = max(0.0, self.gps.recalc_cd - dt)
        if self.gps.route_pts:
            pts = self.gps.trim(px, py)
            # Only rebuild when the drawable polyline actually changed.
            if pts != getattr(self, "_gps_mesh_pts", None):
                self._gps_mesh_pts = list(pts)
                self._rebuild_gps_mesh(pts)
            if (
                self.gps.dist_to_route(px, py) > OFF_ROUTE_DIST
                and self.gps.recalc_cd <= 0.0
            ):
                self._compute_route()
                self.gps.recalc_cd = RECALC_THROTTLE
        elif self.gps.recalc_cd <= 0.0:
            self._compute_route()
            self.gps.recalc_cd = RECALC_THROTTLE

    def _update_turn_banner(
        self, px: float, py: float, heading: float
    ) -> None:
        if self.gps.waypoint is None:
            if not self._turn_banner_root.isHidden():
                self._turn_banner_root.hide()
            return

        # Always show guidance while a destination is set — even before the
        # first turn, or if the route is still computing.
        dest_title = self._gps_landmark_title()
        info = self.gps.next_turn(px, py, heading)
        if info is None:
            trip = _format_trip(
                math.hypot(
                    self.gps.waypoint[0] - px, self.gps.waypoint[1] - py
                )
            )
            if dest_title:
                icon, main, sub = "◆", f"GPS → {dest_title.upper()}", ""
            else:
                icon, main, sub = "↑", "HEAD TO DESTINATION", ""
            dist = math.hypot(
                self.gps.waypoint[0] - px, self.gps.waypoint[1] - py
            )
            tx, ty = self.gps.waypoint
        else:
            icon, verb, dist, tx, ty = info
            street = ""
            street_fn = getattr(self.app, "_street_at", None)
            if callable(street_fn):
                street = str(street_fn(tx, ty) or "")
                if street in ("Off road", "Local street"):
                    street = ""
            if verb == "ARRIVE":
                main = f"{_format_dist(dist)}"
                sub = dest_title.upper() if dest_title else "DESTINATION"
            elif street:
                main = f"{verb}  {_format_dist(dist)}"
                sub = f"ONTO {street.upper()}"
            else:
                main = f"{verb}  {_format_dist(dist)}"
                sub = dest_title.upper() if dest_title else ""
            trip = _format_trip(self.gps.remaining_trip(px, py))

        near = dist <= TURN_HIGHLIGHT_DIST
        fg = TURN_NEAR_FG if near else TURN_FG
        key = f"{icon}|{main}|{sub}|{trip}|{int(near)}"
        if key != self._turn_banner_text:
            self._turn_banner_text = key
            self._turn_icon.setText(icon)
            self._turn_icon.setFg(fg)
            self._turn_main.setText(main)
            self._turn_main.setFg(fg)
            self._turn_street.setText(sub)
            self._turn_trip.setText(trip)
        self._turn_banner_root.show()

    def _refresh_pause_markers(self) -> None:
        player = getattr(self.app, "_player_car", None)
        if player is None:
            return
        px, py = player._car_pos[0], player._car_pos[1]
        u, v = self._world_to_pause_uv(px, py)
        self._pause_player.setPos(u, 0.0, v)
        # Rotate chevron by player heading (north-up map: heading 90 = up).
        self._pause_player.setR(-(player._car_heading - 90.0))
        if self.gps.waypoint is not None:
            wu, wv = self._world_to_pause_uv(*self.gps.waypoint)
            self._pause_wp.setPos(wu, 0.0, wv)
            self._pause_wp.show()
        else:
            self._pause_wp.hide()

        # Tint pause-map repair icons by cooldown state.
        system = getattr(self.app, "_repair_stations", None)
        stations = list(getattr(system, "stations", ()) or ())
        for i, blip in enumerate(getattr(self, "_pause_repair_blips", []) or ()):
            if i >= len(stations):
                continue
            rgba = (
                REPAIR_BLIP_RGBA if stations[i].ready else REPAIR_BLIP_COOLDOWN_RGBA
            )
            blip.setColorScale(*rgba)
