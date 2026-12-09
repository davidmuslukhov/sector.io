"""Pooled sidewalk pedestrians for the Chicago 2× road network.

Fixed slot pool, rolling camera bubble, low-poly human templates, and
sidewalk paths offset from arterial / collector centreline ribbons. Never
allocates or destroys pedestrian NodePaths during gameplay.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass

from panda3d.core import NodePath, Vec4

from city.collision2d import CollisionWorld2D, OBB2D, sat_overlap
from city.materials import rgba_material
from city.mesh import (
    SIDEWALK_WALK_WIDTH,
    SIDEWALK_Z_LIFT,
    _gaps_near_aabb,
    _index_gap_discs,
    box_instance,
    sidewalk_gap_discs,
    split_polyline_for_sidewalks,
    z_cylinder_instance,
)

# ---- Pool / bubble (world units @ 42.2 u / mile) ----
POOL_SIZE = 72
SPAWN_MIN = 12.0
SPAWN_MAX = 42.0
DESPAWN_RADIUS = 52.0
SPAWN_HZ = 6.0
SPAWN_INTERVAL = 1.0 / SPAWN_HZ
CLEARANCE = 0.55
COLLISION_RADIUS = 12.0
HIT_STUN = 1.6
# Mesh setPos/setH — near keeps bob; mid/far throttle (sim still every frame).
PLACE_NEAR_R = 18.0
PLACE_MID_R = 34.0
PLACE_MID_INTERVAL = 1.0 / 20.0
PLACE_FAR_INTERVAL = 1.0 / 12.0
COLLISION_HZ = 30.0
COLLISION_INTERVAL = 1.0 / COLLISION_HZ

# ---- Sidewalk geometry ----
# Center of the concrete strip from make_sidewalk_deck_batch / ribbon.
SIDEWALK_PAD = SIDEWALK_WALK_WIDTH * 0.5
CURB_Z = SIDEWALK_Z_LIFT
FOLLOW_GAP = 0.38
CROSS_CHANCE = 0.14
# Arterials + collectors only. Minor-grid paths exploded to ~90k directed
# segments and dominated traffic init; the 72-slot pool never needed them.
# Visual curb sidewalks on minors still come from CityApp highway mesh.
_WALK_LAYERS = frozenset({"arterial", "collector"})

# ---- Speeds (world u/s) ----
SPEED_WALK = (0.32, 0.48)
SPEED_HURRY = (0.52, 0.68)

# ---- Hitbox ----
PED_HALF_L = 0.018
PED_HALF_W = 0.012

_NODE_SNAP = 0.5
_SEG_CELL = 8.0

# Foot-traffic zones (State & Madison origin, 42.2 u / mile).
# Core = The Loop; downtown ≈ River North / West Loop / South Loop;
# inner ≈ ~5 mi; urban = city proper east of Harlem / south of Howard.
_CORE_X0, _CORE_X1 = -42.2, 16.0
_CORE_Y0, _CORE_Y1 = -63.3, 42.2
_DOWNTOWN_X0, _DOWNTOWN_X1 = -84.4, 16.0
_DOWNTOWN_Y0, _DOWNTOWN_Y1 = -126.6, 126.6
_INNER_X0, _INNER_X1 = -168.8, 16.0
_INNER_Y0, _INNER_Y1 = -211.0, 211.0
_URBAN_X_MIN = -379.8  # Harlem
_URBAN_Y_MAX = 400.9  # Howard
_URBAN_Y_MIN = -422.0  # ~10 mi south of Madison

# Active pool caps + spawn-tier weights by camera/player zone.
_ZONE_SPAWN = {
    # zone: (target_active, spawn_hz, high%, medium%)  remainder → light
    "core": (72, 9.0, 0.88, 0.10),
    "downtown": (56, 7.0, 0.72, 0.22),
    "inner": (32, 4.5, 0.18, 0.52),
    "urban": (14, 2.5, 0.04, 0.22),
    "suburb": (6, 1.4, 0.00, 0.08),
}

# Named spines only boost density inside the inner city (not out in the burbs).
_HIGH_DENSITY_NAMES = frozenset(
    {
        "michigan",
        "state",
        "wacker",
        "lake_shore",
        "lsd",
        "madison",
        "washington",
        "randolph",
        "clark",
        "lasalle",
        "dearborn",
        "milwaukee",
    }
)
_MED_DENSITY_NAMES = frozenset(
    {
        "halsted",
        "ashland",
        "western",
        "north",
        "roosevelt",
        "chicago",
        "division",
        "cermak",
        "archer",
        "belmont",
    }
)

CLOTHING = (
    (0.18, 0.22, 0.38, 1.0),  # navy coat
    (0.42, 0.12, 0.12, 1.0),  # burgundy
    (0.22, 0.28, 0.22, 1.0),  # olive
    (0.55, 0.55, 0.58, 1.0),  # grey hoodie
    (0.12, 0.12, 0.14, 1.0),  # black
    (0.72, 0.55, 0.22, 1.0),  # tan jacket
    (0.15, 0.35, 0.48, 1.0),  # teal
    (0.48, 0.32, 0.55, 1.0),  # plum
)
SKIN = (
    (0.92, 0.78, 0.66, 1.0),
    (0.78, 0.58, 0.42, 1.0),
    (0.55, 0.38, 0.26, 1.0),
    (0.35, 0.24, 0.16, 1.0),
    (0.88, 0.72, 0.58, 1.0),
)
PANTS = (
    (0.14, 0.16, 0.2, 1.0),
    (0.22, 0.24, 0.32, 1.0),
    (0.32, 0.28, 0.22, 1.0),
    (0.1, 0.1, 0.12, 1.0),
)


@dataclass
class WalkSegment:
    """Directed sidewalk span parallel to a road centreline."""

    id: int
    x0: float
    y0: float
    x1: float
    y1: float
    length: float
    ux: float
    uy: float
    side: float  # +1 / -1 relative to centreline travel a→b when built
    start_key: tuple[float, float]
    end_key: tuple[float, float]
    cruise: float = 0.4
    density: str = "light"
    route: str = ""
    crossable: bool = False  # short curb-to-curb crosswalk
    heading: float = 0.0  # cached degrees — avoid atan2 every place

    def world_xy(self, dist: float, lateral: float = 0.0) -> tuple[float, float]:
        t = dist / self.length if self.length > 1e-6 else 0.0
        cx = self.x0 + (self.x1 - self.x0) * t
        cy = self.y0 + (self.y1 - self.y0) * t
        # Lateral is perpendicular to travel (right-hand).
        rx, ry = self.uy, -self.ux
        return cx + rx * lateral, cy + ry * lateral

    def heading_deg(self) -> float:
        return self.heading


@dataclass
class Pedestrian:
    """One pre-allocated pool slot (never freed)."""

    index: int
    node: NodePath
    body: NodePath
    active: bool = False
    seg_id: int = -1
    dist: float = 0.0
    speed: float = 0.0
    cruise: float = 0.4
    heading: float = 0.0
    x: float = 0.0
    y: float = 0.0
    pause_t: float = 0.0
    lateral: float = 0.0
    stride_phase: float = 0.0
    hurry: bool = False
    _place_age: float = 1e9
    _vis_heading: float = 1e9


def _quantize(x: float, y: float) -> tuple[float, float]:
    return (round(x / _NODE_SNAP) * _NODE_SNAP, round(y / _NODE_SNAP) * _NODE_SNAP)


def _zone_at(x: float, y: float) -> str:
    """Geographic foot-traffic zone for spawn caps and sidewalk density."""
    if _CORE_X0 <= x <= _CORE_X1 and _CORE_Y0 <= y <= _CORE_Y1:
        return "core"
    if _DOWNTOWN_X0 <= x <= _DOWNTOWN_X1 and _DOWNTOWN_Y0 <= y <= _DOWNTOWN_Y1:
        return "downtown"
    if _INNER_X0 <= x <= _INNER_X1 and _INNER_Y0 <= y <= _INNER_Y1:
        return "inner"
    if x >= _URBAN_X_MIN and _URBAN_Y_MIN <= y <= _URBAN_Y_MAX:
        return "urban"
    return "suburb"


def _route_density(name: str, layer: str, mx: float, my: float) -> str:
    """Classify a sidewalk span — geography first, street names only near downtown."""
    zone = _zone_at(mx, my)
    if zone == "core":
        # Packed Loop sidewalks, including residential alleys / minors.
        return "high"
    if zone == "downtown":
        if layer == "minor":
            return "medium"
        return "high"
    if zone == "inner":
        if layer == "minor":
            return "light"
        if name in _HIGH_DENSITY_NAMES:
            return "high"
        if name in _MED_DENSITY_NAMES or layer == "arterial":
            return "medium"
        return "light"
    if zone == "urban":
        # Outer city neighborhoods — sparse foot traffic.
        if layer == "minor":
            return "light"
        if name in _HIGH_DENSITY_NAMES or name in _MED_DENSITY_NAMES:
            return "medium"
        return "light"
    # Suburbs / far west / far north — almost empty sidewalks.
    return "light"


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


def _make_pedestrian_template() -> NodePath:
    """Low-poly standing figure: legs, torso, head, arms. Faces +X."""
    root = NodePath("pedestrian")
    body = root.attachNewNode("body")
    # Neutral grey materials; pool slots recolour via setColorScale.
    cloth = rgba_material((0.45, 0.45, 0.48, 1.0))
    skin = rgba_material((0.85, 0.7, 0.58, 1.0))
    pants = rgba_material((0.18, 0.2, 0.24, 1.0))
    hair = rgba_material((0.12, 0.1, 0.09, 1.0))

    # Legs (slightly apart).
    for side in (-1.0, 1.0):
        _part(body, 0.008, 0.009, 0.018, -0.002, side * 0.008, 0.01, pants)
    # Torso.
    _part(body, 0.016, 0.022, 0.022, 0.0, 0.0, 0.028, cloth, "torso")
    # Arms.
    for side in (-1.0, 1.0):
        _part(body, 0.007, 0.007, 0.018, 0.0, side * 0.016, 0.026, cloth)
    # Head + hair cap (min 5 segments required by make_z_cylinder).
    head = z_cylinder_instance(body, 0.008, 0.012, segments=5)
    head.setPos(0.0, 0.0, 0.044)
    head.setMaterial(skin, 1)
    _part(body, 0.015, 0.015, 0.005, 0.0, 0.0, 0.051, hair)

    body.flattenStrong()
    return root


class PedestrianManager:
    """Rolling bubble of sidewalk walkers around the player / camera."""

    def __init__(
        self,
        app,
        arterials: list[dict],
        road_top: float,
        *,
        pool_size: int = POOL_SIZE,
        collision_world: CollisionWorld2D | None = None,
    ) -> None:
        self.app = app
        self.road_top = float(road_top)
        self.pool_size = int(pool_size)
        self.collision = (
            collision_world
            or getattr(app, "collision_world", None)
            or CollisionWorld2D()
        )

        parent = getattr(app, "_fleet_root", None) or app.render
        self.root = parent.attachNewNode("pedestrian_pool")

        self.segments: list[WalkSegment] = []
        self._out_by_start: dict[tuple[float, float], list[int]] = defaultdict(list)
        self._seg_grid: dict[tuple[int, int], list[int]] = {}
        self._build_sidewalks(arterials)

        template = _make_pedestrian_template()
        self.people: list[Pedestrian] = []
        self._free: list[int] = []
        for i in range(self.pool_size):
            node = template.copyTo(self.root)
            node.setName(f"ped-{i}")
            body = node.find("**/body")
            if body.isEmpty():
                body = node
            cloth = random.choice(CLOTHING)
            skin = random.choice(SKIN)
            pants = random.choice(PANTS)
            # Colour the whole figure with a clothing-dominant scale; skin/pants
            # stay readable enough at city scale via the shared tint.
            mix = (
                cloth[0] * 0.55 + skin[0] * 0.25 + pants[0] * 0.2,
                cloth[1] * 0.55 + skin[1] * 0.25 + pants[1] * 0.2,
                cloth[2] * 0.55 + skin[2] * 0.25 + pants[2] * 0.2,
                1.0,
            )
            body.setColorScale(Vec4(*mix))
            node.hide()
            self.people.append(Pedestrian(index=i, node=node, body=body))
            self._free.append(i)

        self._spawn_accum = SPAWN_INTERVAL
        self._hit_this_frame = False
        self._sim_t = 0.0
        self._collision_accum = 0.0
        self._view_xy = (0.0, 0.0)
        app._pedestrians = self
        app.taskMgr.add(self.update, "pedestrians", sort=-4)

    def _build_sidewalks(self, arterials: list[dict]) -> None:
        """Parallel sidewalk ribbons + short crosswalks at intersection edges.

        Covers arterial / collector / minor surface streets. Expressways and
        freeways are skipped — no sidewalks there. Centreline runs are split
        around crossing discs so walkers never path through the asphalt pad.
        """
        # Prefer the discs CityApp already computed for the visual sidewalks.
        gaps = getattr(self.app, "_sidewalk_gaps", None)
        if gaps is None:
            gaps = sidewalk_gap_discs(arterials)
        gap_index = _index_gap_discs(gaps) if gaps else ({}, 8.0)
        gap_grid, gap_cell = gap_index

        for arterial in arterials:
            layer = str(arterial.get("layer", "arterial"))
            if layer not in _WALK_LAYERS:
                continue
            pts = [(float(p[0]), float(p[1])) for p in (arterial.get("points") or ())]
            if len(pts) < 2:
                continue
            width = float(arterial.get("width", 0.55))
            name = str(arterial.get("name") or arterial.get("id") or "").lower()
            offset = width * 0.5 + SIDEWALK_PAD
            min_len = 0.4
            pieces = split_polyline_for_sidewalks(pts, gaps, gap_index=gap_index)
            for piece in pieces:
                for i in range(len(piece) - 1):
                    ax, ay = piece[i]
                    bx, by = piece[i + 1]
                    dx, dy = bx - ax, by - ay
                    length = math.hypot(dx, dy)
                    if length < min_len:
                        continue
                    ux, uy = dx / length, dy / length
                    rx, ry = uy, -ux
                    dens = _route_density(name, layer, 0.5 * (ax + bx), 0.5 * (ay + by))
                    lo, hi = SPEED_WALK
                    for side in (1.0, -1.0):
                        ox, oy = rx * side * offset, ry * side * offset
                        sx0, sy0 = ax + ox, ay + oy
                        sx1, sy1 = bx + ox, by + oy
                        cruise = random.uniform(lo, hi)
                        self._add_directed(
                            sx0, sy0, sx1, sy1, side, dens, name, cruise, crossable=False
                        )
                        self._add_directed(
                            sx1, sy1, sx0, sy0, -side, dens, name, cruise, crossable=False
                        )

                # Curb-to-curb crosswalk at gap cuts (intersection edges only).
                # Skip dense minor grid — corner stitch links block corners.
                if layer == "minor" or len(piece) < 2:
                    continue
                half = width * 0.5 + SIDEWALK_PAD
                for tip, inward in ((piece[0], piece[1]), (piece[-1], piece[-2])):
                    tx, ty = tip
                    # Only tips that sit on a gap rim (cut by intersection open).
                    near = _gaps_near_aabb(
                        gaps, gap_grid, gap_cell, tx, ty, tx, ty, pad=1.5
                    )
                    on_gap = False
                    for gx, gy, radius in near:
                        d2 = (tx - gx) * (tx - gx) + (ty - gy) * (ty - gy)
                        # Rim band around the disc — skip deep interior / far tips.
                        if (radius * 0.85) ** 2 <= d2 <= (radius + 0.12) ** 2:
                            on_gap = True
                            break
                    if not on_gap:
                        continue
                    ix, iy = inward
                    dx, dy = tx - ix, ty - iy
                    length = math.hypot(dx, dy) or 1.0
                    ux, uy = dx / length, dy / length
                    rx, ry = uy, -ux
                    dens = _route_density(name, layer, tx, ty)
                    c0x, c0y = tx + rx * half, ty + ry * half
                    c1x, c1y = tx - rx * half, ty - ry * half
                    if math.hypot(c1x - c0x, c1y - c0y) < 0.2:
                        continue
                    cruise = random.uniform(*SPEED_WALK) * 0.85
                    self._add_directed(
                        c0x, c0y, c1x, c1y, 0.0, dens, name, cruise, crossable=True
                    )
                    self._add_directed(
                        c1x, c1y, c0x, c0y, 0.0, dens, name, cruise, crossable=True
                    )

        self._stitch_corners()

    def _stitch_corners(self, radius: float = 0.55) -> None:
        """Link nearby sidewalk endpoints so walkers can turn between streets.

        Spatial hash — a naive ends×starts scan is O(n²) and hung startup on
        the Chicago minor grid (tens of thousands of quantized keys).
        """
        starts = list(self._out_by_start.keys())
        if not starts:
            return
        cell = max(radius, 0.25)
        grid: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
        for sk in starts:
            grid[(int(math.floor(sk[0] / cell)), int(math.floor(sk[1] / cell)))].append(
                sk
            )
        r2 = radius * radius
        ends = {seg.end_key for seg in self.segments}
        for ek in ends:
            i0 = int(math.floor((ek[0] - radius) / cell))
            i1 = int(math.floor((ek[0] + radius) / cell))
            j0 = int(math.floor((ek[1] - radius) / cell))
            j1 = int(math.floor((ek[1] + radius) / cell))
            dest = self._out_by_start[ek]
            seen = set(dest)
            for ci in range(i0, i1 + 1):
                for cj in range(j0, j1 + 1):
                    for sk in grid.get((ci, cj), ()):
                        if sk == ek:
                            continue
                        dx = sk[0] - ek[0]
                        dy = sk[1] - ek[1]
                        if dx * dx + dy * dy > r2:
                            continue
                        for sid in self._out_by_start[sk]:
                            if sid not in seen:
                                dest.append(sid)
                                seen.add(sid)

    def _add_directed(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        side: float,
        dens: str,
        route: str,
        cruise: float,
        *,
        crossable: bool,
    ) -> None:
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length < 0.25:
            return
        ux, uy = dx / length, dy / length
        start_key = _quantize(x0, y0)
        end_key = _quantize(x1, y1)
        sid = len(self.segments)
        seg = WalkSegment(
            id=sid,
            x0=x0,
            y0=y0,
            x1=x1,
            y1=y1,
            length=length,
            ux=ux,
            uy=uy,
            side=side,
            start_key=start_key,
            end_key=end_key,
            cruise=cruise,
            density=dens,
            route=route,
            crossable=crossable,
            heading=math.degrees(math.atan2(uy, ux)),
        )
        self.segments.append(seg)
        self._out_by_start[start_key].append(sid)
        self._stamp_seg(seg)

    def _stamp_seg(self, seg: WalkSegment) -> None:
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
                    if seg.crossable:
                        continue  # spawn on sidewalks, cross only mid-route
                    mx = 0.5 * (seg.x0 + seg.x1)
                    my = 0.5 * (seg.y0 + seg.y1)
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
        zone = _zone_at(px, py)
        target, spawn_hz, _hi, _med = _ZONE_SPAWN[zone]
        interval = 1.0 / max(spawn_hz, 0.5)
        self._spawn_accum += dt
        if self._spawn_accum >= interval:
            self._spawn_accum = 0.0
            self._recycle_bubble(px, py, hx, hy, zone=zone, target_active=target)

        self._simulate(dt)
        if player is not None and getattr(self.app, "_car_mode", False):
            # Full SAT when moving; idle crawl at 30 Hz.
            speed_u = abs(float(getattr(player, "_car_speed", 0.0)))
            self._collision_accum += dt
            if speed_u > 0.4 or self._collision_accum >= COLLISION_INTERVAL:
                self._collision_accum = 0.0
                self._sync_collision(player, px, py)
        return task.cont

    def _deactivate(self, slot: Pedestrian) -> None:
        if not slot.active:
            return
        slot.active = False
        slot.seg_id = -1
        slot.pause_t = 0.0
        slot.node.hide()
        self._free.append(slot.index)

    def _spawn_tier(self, zone: str) -> str:
        _target, _hz, high_p, med_p = _ZONE_SPAWN[zone]
        r = random.random()
        if r < high_p:
            return "high"
        if r < high_p + med_p:
            return "medium"
        return "light"

    def _recycle_bubble(
        self,
        px: float,
        py: float,
        hx: float,
        hy: float,
        *,
        zone: str,
        target_active: int,
    ) -> None:
        despawn2 = DESPAWN_RADIUS * DESPAWN_RADIUS
        for slot in self.people:
            if not slot.active:
                continue
            dx, dy = slot.x - px, slot.y - py
            if dx * dx + dy * dy > despawn2:
                self._deactivate(slot)

        # Trim excess when leaving downtown so suburbs don't keep a packed crowd.
        active_n = self.pool_size - len(self._free)
        target_active = min(self.pool_size, int(target_active))
        if active_n > target_active:
            extras = [
                s
                for s in self.people
                if s.active
            ]
            extras.sort(
                key=lambda s: (s.x - px) * (s.x - px) + (s.y - py) * (s.y - py),
                reverse=True,
            )
            for slot in extras[: active_n - target_active]:
                self._deactivate(slot)
            active_n = self.pool_size - len(self._free)

        if not self.segments or not self._free or active_n >= target_active:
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
            mx = 0.5 * (seg.x0 + seg.x1)
            my = 0.5 * (seg.y0 + seg.y1)
            dx, dy = mx - px, my - py
            d = math.hypot(dx, dy) or 1.0
            ahead = (dx * hx + dy * hy) / d
            by_dens.setdefault(seg.density, by_dens["light"]).append(
                (-ahead + random.uniform(-0.2, 0.2), sid)
            )
        for bucket in by_dens.values():
            bucket.sort()

        # Wider personal space outside downtown so suburbs stay sparse.
        cell = 1.1 if zone in ("core", "downtown") else (1.6 if zone == "inner" else 2.4)
        gap = CLEARANCE * (0.85 if zone in ("core", "downtown") else (1.35 if zone == "inner" else 2.0))
        gap2 = gap * gap

        occ: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
        for slot in self.people:
            if not slot.active:
                continue
            occ[(int(slot.x // cell), int(slot.y // cell))].append((slot.x, slot.y))

        def clear(x: float, y: float) -> bool:
            ci, cj = int(x // cell), int(y // cell)
            for ii in range(ci - 1, ci + 2):
                for jj in range(cj - 1, cj + 2):
                    for ox, oy in occ.get((ii, jj), ()):
                        if (ox - x) * (ox - x) + (oy - y) * (oy - y) < gap2:
                            return False
            return True

        attempts = 0
        dens_ptrs = {"high": 0, "medium": 0, "light": 0}
        max_attempts = 96 if zone in ("core", "downtown") else 48
        while self._free and active_n < target_active and attempts < max_attempts:
            attempts += 1
            tier = self._spawn_tier(zone)
            ranked = by_dens.get(tier) or ()
            # Prefer denser sidewalks; only fall back toward lighter when needed.
            if not ranked:
                if tier == "high":
                    ranked = by_dens["medium"] or by_dens["light"]
                elif tier == "medium":
                    # In suburbs / outer city, don't fill the bubble from sparse
                    # light sidewalks just because medium was empty.
                    if zone in ("urban", "suburb"):
                        continue
                    ranked = by_dens["high"] or by_dens["light"]
                else:
                    ranked = by_dens["medium"] or by_dens["high"]
            if not ranked:
                break
            # Resolve which bucket we actually drew from for the pointer.
            if ranked is by_dens["high"]:
                tier = "high"
            elif ranked is by_dens["medium"]:
                tier = "medium"
            else:
                tier = "light"
            ri = dens_ptrs[tier] % len(ranked)
            dens_ptrs[tier] = ri + 1
            sid = ranked[ri][1]
            seg = self.segments[sid]
            # Outside downtown, skip most light residential minors.
            if zone in ("urban", "suburb") and seg.density == "light":
                if random.random() > (0.35 if zone == "urban" else 0.15):
                    continue
            dist = random.uniform(0.1, max(0.15, seg.length - 0.15))
            x, y = seg.world_xy(dist)
            d2 = (x - px) * (x - px) + (y - py) * (y - py)
            if d2 < SPAWN_MIN * SPAWN_MIN or d2 > SPAWN_MAX * SPAWN_MAX:
                continue
            if not clear(x, y):
                continue
            slot = self.people[self._free.pop()]
            self._activate(slot, seg, dist, x, y)
            occ[(int(x // cell), int(y // cell))].append((x, y))
            active_n += 1

    def _activate(
        self, slot: Pedestrian, seg: WalkSegment, dist: float, x: float, y: float
    ) -> None:
        slot.active = True
        slot.seg_id = seg.id
        slot.dist = dist
        slot.hurry = random.random() < 0.18
        if slot.hurry:
            slot.cruise = random.uniform(*SPEED_HURRY)
        else:
            slot.cruise = seg.cruise * random.uniform(0.9, 1.1)
        slot.speed = slot.cruise * random.uniform(0.7, 1.0)
        slot.heading = seg.heading
        slot.x, slot.y = x, y
        slot.pause_t = 0.0
        slot.lateral = random.uniform(-0.04, 0.04)
        slot.stride_phase = random.uniform(0.0, math.tau)
        slot._place_age = 1e9
        slot._vis_heading = 1e9
        slot.node.setPos(x, y, self.road_top + CURB_Z)
        slot.node.setH(slot.heading)
        slot.node.setR(0.0)
        slot.node.show()

    def _outgoing(self, seg: WalkSegment) -> list[WalkSegment]:
        choices: list[WalkSegment] = []
        for sid in self._out_by_start.get(seg.end_key, ()):
            nxt = self.segments[sid]
            if nxt.id == seg.id:
                continue
            # Don't U-turn back onto the same span.
            if nxt.end_key == seg.start_key and not nxt.crossable:
                continue
            choices.append(nxt)
        return choices

    def _pick_outgoing(self, seg: WalkSegment, choices: list[WalkSegment]) -> WalkSegment | None:
        if not choices:
            return None
        # Prefer continuing along the sidewalk; occasionally take a crosswalk.
        cont: list[WalkSegment] = []
        cross: list[WalkSegment] = []
        turns: list[WalkSegment] = []
        for nxt in choices:
            if nxt.crossable:
                cross.append(nxt)
                continue
            dot = seg.ux * nxt.ux + seg.uy * nxt.uy
            if dot > 0.55:
                cont.append(nxt)
            elif abs(seg.side) > 0.0 and abs(nxt.side) > 0.0 and seg.side * nxt.side > 0.0:
                turns.append(nxt)
            else:
                turns.append(nxt)

        if cross and random.random() < CROSS_CHANCE:
            return random.choice(cross)
        if cont:
            return random.choice(cont)
        if turns:
            return random.choice(turns)
        return random.choice(choices)

    def _place(self, slot: Pedestrian, seg: WalkSegment, *, force: bool = False) -> None:
        """Update sim xy always; throttle NodePath writes by camera distance."""
        slot.x, slot.y = seg.world_xy(slot.dist, slot.lateral)
        slot.heading = seg.heading
        vx, vy = self._view_xy
        dx, dy = slot.x - vx, slot.y - vy
        d2 = dx * dx + dy * dy
        near2 = PLACE_NEAR_R * PLACE_NEAR_R
        mid2 = PLACE_MID_R * PLACE_MID_R
        if d2 <= near2:
            interval = 0.0
            bob = 0.004 * abs(math.sin(slot.stride_phase))
        elif d2 <= mid2:
            interval = PLACE_MID_INTERVAL
            bob = 0.0
        else:
            interval = PLACE_FAR_INTERVAL
            bob = 0.0
        if not force and slot._place_age < interval:
            return
        slot._place_age = 0.0
        slot.node.setPos(slot.x, slot.y, self.road_top + CURB_Z + bob)
        if abs(slot.heading - slot._vis_heading) > 0.5:
            slot._vis_heading = slot.heading
            slot.node.setH(slot.heading)

    def _simulate(self, dt: float) -> None:
        by_seg: dict[int, list[Pedestrian]] = defaultdict(list)
        for slot in self.people:
            if slot.active and slot.seg_id >= 0:
                by_seg[slot.seg_id].append(slot)
                slot._place_age += dt
        for bucket in by_seg.values():
            if len(bucket) > 1:
                bucket.sort(key=lambda p: p.dist)

        for seg_id, bucket in by_seg.items():
            seg = self.segments[seg_id]
            n = len(bucket)
            for i, slot in enumerate(bucket):
                if slot.pause_t > 0.0:
                    slot.pause_t = max(0.0, slot.pause_t - dt)
                    slot.speed = 0.0
                    if slot.pause_t <= 0.0:
                        # Stand back up after the hit stun.
                        slot.node.setR(0.0)
                        self._place(slot, seg, force=True)
                    continue

                lead = bucket[i + 1] if i + 1 < n else None
                desired = slot.cruise
                if lead is not None:
                    gap = lead.dist - slot.dist - PED_HALF_L * 2
                    if gap < FOLLOW_GAP * 0.35:
                        desired = 0.0
                    elif gap < FOLLOW_GAP:
                        desired = min(desired, lead.speed * 0.9)

                if slot.speed < desired:
                    slot.speed = min(desired, slot.speed + 1.2 * dt)
                else:
                    slot.speed = max(desired, slot.speed - 2.0 * dt)

                slot.dist += slot.speed * dt
                slot.stride_phase += slot.speed * 14.0 * dt

                if slot.dist >= seg.length - 0.02:
                    choices = self._outgoing(seg)
                    nxt = self._pick_outgoing(seg, choices)
                    if nxt is None:
                        self._deactivate(slot)
                        continue
                    slot.seg_id = nxt.id
                    slot.dist = 0.04
                    if nxt.crossable:
                        slot.cruise = random.uniform(*SPEED_WALK) * 0.9
                    elif not slot.hurry:
                        slot.cruise = nxt.cruise * random.uniform(0.9, 1.1)
                    self._place(slot, nxt, force=True)
                else:
                    self._place(slot, seg)

    def _sync_collision(self, player, px: float, py: float) -> None:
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
        for slot in self.people:
            if not slot.active or slot.pause_t > 0.0:
                continue
            dx, dy = slot.x - px, slot.y - py
            if dx * dx + dy * dy > r2:
                continue
            ped = OBB2D(slot.x, slot.y, PED_HALF_L, PED_HALF_W, slot.heading)
            hit = sat_overlap(player_obb, ped)
            if hit is None:
                continue
            nx, ny, pen = hit
            # Nudge the player lightly; stun / shove the pedestrian aside.
            player._car_pos[0] += nx * min(pen, 0.04)
            player._car_pos[1] += ny * min(pen, 0.04)
            player._car_speed *= 0.72
            slot.pause_t = HIT_STUN
            slot.speed = 0.0
            slot.x -= nx * min(pen + 0.08, 0.18)
            slot.y -= ny * min(pen + 0.08, 0.18)
            slot.node.setPos(slot.x, slot.y, self.road_top + CURB_Z)
            # Tumble visually — tip sideways for the stun window.
            slot.node.setR(55.0 if nx >= 0.0 else -55.0)
            self._hit_this_frame = True
            police = getattr(self.app, "_police", None)
            if police is not None and getattr(police, "wanted", None) is not None:
                police.wanted.notify_traffic_collision(self.app.clock.getFrameTime())
            break

    def consumed_hit(self) -> bool:
        return self._hit_this_frame
