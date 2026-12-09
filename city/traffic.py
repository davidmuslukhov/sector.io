"""Spline-based urban traffic: IDM following, MOBIL lane changes, signal waves.

Builds a directed multi-lane graph from ``CityPlan.highway_geometry`` /
``street_geometry`` plus ``arterial_topology`` Bezier connectors, then
simulates 200+ vehicles with spatial hashing under ~1.5 ms/frame.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from panda3d.core import NodePath

from city.collision2d import COLLIDER_TRAFFIC, CollisionWorld2D, OBB2D, sat_overlap
from city.materials import (
    SIGNAL_WAVE_GROUPS,
    apply_signal_wave,
    car_material,
)
from city.mesh import (
    arterial_topology,
    car_template,
    cpd_cruiser_template,
    flat_deck_surface_z,
    offset_polyline,
)

# ---------------------------------------------------------------------------
# Tunables (world units @ Chicago 2× plate)
# ---------------------------------------------------------------------------
CELL_SIZE = 16.0
# Mast ``half`` from arterial_topology is ~4u (signal clearance) — NOT the
# paved box. Traffic stop-bars use road-width curb radius instead.
STOP_BAR_PAD = 0.12
VEHICLE_LENGTH = 2.0 * (1.8 * 26.4 / 1000.0)  # scaled sedan
VEHICLE_WIDTH = 1.0 * (1.8 * 26.4 / 1000.0)
CAR_SCALE = 1.8 * 26.4 / 1000.0
CAR_BODY_HALF_Z = 0.51 * CAR_SCALE
CPD_BODY_HALF_Z = 0.052 * 0.28

SPEED_EXPRESS = 22.0
SPEED_ARTERIAL = 13.0
SPEED_STREET = 8.0
SPEED_JITTER = 0.15

IDM_S0 = 1.6
IDM_T = 1.2
IDM_A = 5.5
IDM_B = 7.0

LANE_CHANGE_T = 1.4
LANE_CHANGE_SLOW = 0.78
LANE_CHANGE_TURN_CLEAR = 8.0
LANE_CHANGE_MIN_GAP = 1.2
LANE_CHANGE_TIME_GAP = 0.6

SIGNAL_LOOKAHEAD = 8.0
EXIT_CLEAR = 1.0
YIELD_CRUISER_DIST = 8.0
YIELD_LATERAL = 0.05  # nudge within a lane (roads are ~0.55 wide)
TURN_SIGNAL_DIST = 6.0
BLINKER_HZ = 2.2
STROBE_HZ = 6.5
BRAKE_ACCEL = -1.2
# Reject Bezier connectors longer than this (bad junction pairing).
MAX_CONNECTOR_LEN = 2.8
SOFT_CHAIN_GAP = 0.75

# Camera / player bubble — keep the fleet visible around the focus.
BUBBLE_SPAWN_MIN = 8.0
BUBBLE_SPAWN_MAX = 55.0
BUBBLE_DESPAWN = 70.0
BUBBLE_RECYCLE_HZ = 4.0
SPAWN_CLEARANCE = 2.2  # centre-to-centre along an edge

# Fleet mix
MIX_SEDAN = 0.78
MIX_CAB = 0.14
MIX_SUV = 0.05
MIX_CPD = 0.03

SEDAN_PAINTS = (
    (0.72, 0.74, 0.78),  # silver
    (0.18, 0.19, 0.22),  # charcoal
    (0.92, 0.93, 0.95),  # white
    (0.12, 0.18, 0.38),  # navy
    (0.42, 0.10, 0.14),  # burgundy
    (0.14, 0.32, 0.18),  # forest green
    (0.55, 0.38, 0.18),  # bronze
)
CAB_PAINT = (0.96, 0.78, 0.08)
SUV_PAINTS = (
    (0.12, 0.12, 0.14),
    (0.18, 0.18, 0.20),
    (0.22, 0.24, 0.26),
)

KIND_SEDAN = 0
KIND_CAB = 1
KIND_SUV = 2
KIND_CPD = 3

TURN_NONE = 0
TURN_STRAIGHT = 1
TURN_LEFT = 2
TURN_RIGHT = 3

# Signal cycle (matches city.signals)
_PHASE_S = 12.0
_YELLOW_S = 2.0
_GREEN_S = _PHASE_S - _YELLOW_S
_CYCLE_S = 2.0 * _PHASE_S

_LAMP_OFF = 0.12
_LAMP_ON = 1.0
_LAMP_BRAKE = 1.55
_LAMP_AMBER = (1.0, 0.62, 0.04, 1.0)


# ---------------------------------------------------------------------------
# Math helpers
# ---------------------------------------------------------------------------
def idm_accel(
    v: float,
    v0: float,
    gap: float,
    v_lead: float,
    *,
    s0: float = IDM_S0,
    T: float = IDM_T,
    a: float = IDM_A,
    b: float = IDM_B,
) -> float:
    """Intelligent Driver Model longitudinal acceleration."""
    v0 = max(0.1, v0)
    gap = max(0.05, gap)
    dv = v - v_lead
    s_star = s0 + max(0.0, v * T + (v * dv) / (2.0 * math.sqrt(a * b)))
    return a * (1.0 - (v / v0) ** 4 - (s_star / gap) ** 2)


def stopping_distance(v: float, b: float = IDM_B) -> float:
    """Comfortable stopping distance from speed ``v``."""
    return (v * v) / (2.0 * max(0.1, b))


def smoothstep5(t: float) -> float:
    """Quintic smoothstep ``6t^5 - 15t^4 + 10t^3`` on [0, 1]."""
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def signal_wave_bucket(x: float, y: float) -> int:
    return int((x + y) * 0.04) % SIGNAL_WAVE_GROUPS


def signal_phase_colours(local_t: float) -> tuple[str, str]:
    t = local_t % _CYCLE_S
    if t < _GREEN_S:
        return ("green", "red")
    if t < _PHASE_S:
        return ("amber", "red")
    if t < _PHASE_S + _GREEN_S:
        return ("red", "green")
    return ("red", "amber")


def approach_signal_colour(
    axis: str, x: float, y: float, time_s: float
) -> str:
    wave = signal_wave_bucket(x, y)
    ns, ew = signal_phase_colours(time_s + float(wave))
    return ns if axis == "ns" else ew


def _polyline_length(pts: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(pts) - 1):
        total += math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
    return total


def _unit(dx: float, dy: float) -> tuple[float, float]:
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return 1.0, 0.0
    return dx / length, dy / length


def _right_normal(tx: float, ty: float) -> tuple[float, float]:
    # Right-hand traffic: curb is to the right of travel.
    return ty, -tx


def _turn_kind(ux: float, uy: float, vx: float, vy: float) -> int:
    cross = ux * vy - uy * vx
    dot = ux * vx + uy * vy
    if dot > 0.72:
        return TURN_STRAIGHT
    if cross > 0.12:
        return TURN_LEFT
    if cross < -0.12:
        return TURN_RIGHT
    return TURN_STRAIGHT if dot > 0.0 else TURN_NONE


def _quadratic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    steps: int = 12,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for i in range(steps + 1):
        u = i / steps
        omu = 1.0 - u
        x = omu * omu * p0[0] + 2.0 * omu * u * p1[0] + u * u * p2[0]
        y = omu * omu * p0[1] + 2.0 * omu * u * p1[1] + u * u * p2[1]
        out.append((x, y))
    return out


def _cubic_bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 14,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for i in range(steps + 1):
        u = i / steps
        omu = 1.0 - u
        x = (
            omu**3 * p0[0]
            + 3.0 * omu**2 * u * p1[0]
            + 3.0 * omu * u**2 * p2[0]
            + u**3 * p3[0]
        )
        y = (
            omu**3 * p0[1]
            + 3.0 * omu**2 * u * p1[1]
            + 3.0 * omu * u**2 * p2[1]
            + u**3 * p3[1]
        )
        out.append((x, y))
    return out


def _trim_polyline_ends(
    pts: list[tuple[float, float]], trim_start: float, trim_end: float
) -> list[tuple[float, float]] | None:
    """Drop ``trim_*`` arc-length from each end of a polyline."""
    if len(pts) < 2:
        return None
    total = _polyline_length(pts)
    if total <= trim_start + trim_end + 0.5:
        return None

    def cut(points: list[tuple[float, float]], trim: float, reverse: bool):
        seq = list(reversed(points)) if reverse else list(points)
        if trim <= 1e-6:
            return seq
        walked = 0.0
        out: list[tuple[float, float]] = []
        for i in range(len(seq) - 1):
            ax, ay = seq[i]
            bx, by = seq[i + 1]
            seg = math.hypot(bx - ax, by - ay)
            if walked + seg >= trim:
                t = (trim - walked) / max(seg, 1e-9)
                cut_pt = (ax + (bx - ax) * t, ay + (by - ay) * t)
                out.append(cut_pt)
                out.extend(seq[i + 1 :])
                break
            walked += seg
        return out

    forward = cut(pts, trim_start, reverse=False)
    if len(forward) < 2:
        return None
    trimmed = cut(forward, trim_end, reverse=True)
    trimmed.reverse()
    return trimmed if len(trimmed) >= 2 else None


def _sample_arc(
    pts: list[tuple[float, float]],
) -> tuple[list[float], list[tuple[float, float, float, float]], float]:
    """Cumulative arc-length table → ``(s, (x,y,tx,ty))`` samples."""
    if len(pts) < 2:
        x, y = pts[0] if pts else (0.0, 0.0)
        return [0.0], [(x, y, 1.0, 0.0)], 0.0
    s_vals = [0.0]
    samples = []
    total = 0.0
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        tx, ty = _unit(bx - ax, by - ay)
        samples.append((ax, ay, tx, ty))
        total += math.hypot(bx - ax, by - ay)
        s_vals.append(total)
    bx, by = pts[-1]
    tx, ty = _unit(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
    samples.append((bx, by, tx, ty))
    return s_vals, samples, total


def lookup_arc(
    s_vals: list[float],
    samples: list[tuple[float, float, float, float]],
    s: float,
) -> tuple[float, float, float, float]:
    """Constant-speed pose lookup along a precomputed arc table."""
    if not samples:
        return 0.0, 0.0, 1.0, 0.0
    if s <= 0.0:
        return samples[0]
    if s >= s_vals[-1]:
        return samples[-1]
    # Binary search segment.
    lo, hi = 0, len(s_vals) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if s_vals[mid] <= s:
            lo = mid
        else:
            hi = mid
    s0, s1 = s_vals[lo], s_vals[hi]
    t = 0.0 if s1 <= s0 else (s - s0) / (s1 - s0)
    x0, y0, tx0, ty0 = samples[lo]
    x1, y1, tx1, ty1 = samples[hi]
    x = x0 + (x1 - x0) * t
    y = y0 + (y1 - y0) * t
    tx, ty = _unit(tx0 + (tx1 - tx0) * t, ty0 + (ty1 - ty0) * t)
    return x, y, tx, ty


# ---------------------------------------------------------------------------
# Road graph
# ---------------------------------------------------------------------------
@dataclass
class LaneEdge:
    """Directed lane centreline or intersection connector."""

    id: int
    points: list[tuple[float, float]]
    s_vals: list[float]
    samples: list[tuple[float, float, float, float]]
    length: float
    layer: str
    lanes: int
    lane_index: int  # 0 = innermost of this direction
    speed_limit: float
    axis: str  # "ns" | "ew"
    road_z: float
    top_only: bool
    width: float = 0.55
    is_connector: bool = False
    turn: int = TURN_NONE
    next_ids: list[int] = field(default_factory=list)
    sibling_ids: list[int] = field(default_factory=list)
    yields_to: list[int] = field(default_factory=list)
    stop_bar_s: float | None = None  # distance along edge to stop bar (connectors None)
    approach_end: bool = True

    def pose(self, s: float) -> tuple[float, float, float, float]:
        return lookup_arc(self.s_vals, self.samples, s)


@dataclass
class RoadGraph:
    edges: list[LaneEdge] = field(default_factory=list)
    # endpoint spatial buckets → edge ids that start / end nearby
    start_cells: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    end_cells: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    # Midpoint hash for camera-bubble spawn queries (cell → edge ids).
    mid_cells: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    mid_cell: float = 16.0


def _lane_offsets(lanes: int, width: float) -> list[float]:
    """Right-hand offsets (negative = right of centreline travel) for one direction."""
    n = max(1, lanes // 2)
    lane_w = width / max(2, lanes)
    # Inner (index 0) nearest centreline, outer nearest curb.
    return [-(i + 0.5) * lane_w for i in range(n)]


def _axis_of(tx: float, ty: float) -> str:
    return "ns" if abs(ty) >= abs(tx) else "ew"


def _speed_for_layer(layer: str) -> float:
    if layer == "expressway":
        return SPEED_EXPRESS
    if layer in ("arterial", "collector"):
        return SPEED_ARTERIAL
    return SPEED_STREET


def _junction_curb_radius(junc: dict, width_by_road: dict[str, float]) -> float:
    """Paved intersection half-size from road widths (not mast ``half``)."""
    max_w = 0.55
    for name in junc.get("roads") or ():
        max_w = max(max_w, float(width_by_road.get(str(name), 0.55)))
    return max(0.35, max_w * 0.55) + STOP_BAR_PAD


def _project_s_on_polyline(
    pts: list[tuple[float, float]], jx: float, jy: float, radius: float
) -> float | None:
    """Arc-length of closest point on polyline within ``radius``, or None."""
    best_s: float | None = None
    best_d2 = radius * radius
    total = 0.0
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        abx, aby = bx - ax, by - ay
        seg_len2 = abx * abx + aby * aby
        if seg_len2 < 1e-12:
            continue
        t = ((jx - ax) * abx + (jy - ay) * aby) / seg_len2
        if t < -0.05 or t > 1.05:
            total += math.sqrt(seg_len2)
            continue
        t_clamped = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
        qx, qy = ax + abx * t_clamped, ay + aby * t_clamped
        d2 = (qx - jx) * (qx - jx) + (qy - jy) * (qy - jy)
        if d2 <= best_d2:
            best_d2 = d2
            best_s = total + t_clamped * math.sqrt(seg_len2)
        total += math.sqrt(seg_len2)
    return best_s


def _split_polyline_at_junctions(
    pts: list[tuple[float, float]],
    road_junctions: list[dict],
    width_by_road: dict[str, float],
) -> list[list[tuple[float, float]]]:
    """Trim polyline into spans between stop-bars around junctions."""
    if len(pts) < 2:
        return []
    if not road_junctions:
        return [pts]

    total = _polyline_length(pts)
    cuts: list[tuple[float, float]] = []
    for junc in road_junctions:
        jx, jy = float(junc["x"]), float(junc["y"])
        curb = _junction_curb_radius(junc, width_by_road)
        s = _project_s_on_polyline(pts, jx, jy, curb + 0.5)
        if s is None:
            continue
        cuts.append((max(0.0, s - curb), min(total, s + curb)))
    if not cuts:
        return [pts]
    cuts.sort()
    merged: list[list[float]] = []
    for a, b in cuts:
        if not merged or a > merged[-1][1] + 0.01:
            merged.append([a, b])
        else:
            merged[-1][1] = max(merged[-1][1], b)

    spans: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in merged:
        if a - cursor > 0.6:
            spans.append((cursor, a))
        cursor = b
    if total - cursor > 0.6:
        spans.append((cursor, total))

    def slice_span(s0: float, s1: float) -> list[tuple[float, float]] | None:
        chunk: list[tuple[float, float]] = []
        walked = 0.0
        started = False
        for i in range(len(pts) - 1):
            ax, ay = pts[i]
            bx, by = pts[i + 1]
            seg = math.hypot(bx - ax, by - ay)
            seg_end = walked + seg
            if seg_end < s0 - 1e-6:
                walked = seg_end
                continue
            if walked > s1 + 1e-6:
                break
            t0 = 0.0 if walked >= s0 else (s0 - walked) / max(seg, 1e-9)
            t1 = 1.0 if seg_end <= s1 else (s1 - walked) / max(seg, 1e-9)
            t0 = max(0.0, min(1.0, t0))
            t1 = max(0.0, min(1.0, t1))
            if t1 <= t0:
                walked = seg_end
                continue
            p0 = (ax + (bx - ax) * t0, ay + (by - ay) * t0)
            p1 = (ax + (bx - ax) * t1, ay + (by - ay) * t1)
            if not started:
                chunk.append(p0)
                started = True
            elif math.hypot(chunk[-1][0] - p0[0], chunk[-1][1] - p0[1]) > 1e-4:
                chunk.append(p0)
            if math.hypot(chunk[-1][0] - p1[0], chunk[-1][1] - p1[1]) > 1e-4:
                chunk.append(p1)
            walked = seg_end
        return chunk if len(chunk) >= 2 else None

    out: list[list[tuple[float, float]]] = []
    for s0, s1 in spans:
        piece = slice_span(s0, s1)
        if piece is not None:
            out.append(piece)
    return out


def build_road_graph(
    plan,
    *,
    road_z: float | None = None,
    road_thickness: float | None = None,
) -> RoadGraph:
    """Directed multi-lane graph with Bezier intersection connectors."""
    hwy = plan.highway_geometry()
    streets = plan.street_geometry()
    arterials = list(hwy.get("arterials") or ())
    rz = float(hwy["road_z"] if road_z is None else road_z)
    _ = road_thickness  # callers may pass it; Z uses flat_deck_surface_z at place time
    _gaps, junctions = arterial_topology(arterials)

    graph = RoadGraph()
    lane_records: list[dict[str, Any]] = []

    width_by_road: dict[str, float] = {}
    for arterial in arterials:
        name = str(arterial.get("name") or "")
        if not name:
            continue
        lanes = max(2, int(arterial.get("lanes") or 2))
        width_by_road[name] = float(
            arterial.get("width") or lanes * float(hwy.get("lane_width", 0.14))
        )
    street_w = float(streets.get("street_width") or float(getattr(plan, "road_width", 0.275)))
    for route in streets.get("routes") or ():
        name = str(route.get("name") or "")
        if name:
            width_by_road[name] = street_w

    # Junctions indexed by road name (avoids scanning all 1800+ per polyline).
    junctions_by_road: dict[str, list[dict]] = defaultdict(list)
    for junc in junctions:
        junc["curb"] = _junction_curb_radius(junc, width_by_road)
        for name in junc["roads"]:
            junctions_by_road[str(name)].append(junc)

    def add_lane_span(
        pts: list[tuple[float, float]],
        *,
        layer: str,
        lanes: int,
        width: float,
        lane_index: int,
        offset: float,
        z_off: float,
    ) -> None:
        if len(pts) < 2:
            return
        offset_pts = offset_polyline(pts, offset)
        if len(offset_pts) < 2:
            return
        s_vals, samples, length = _sample_arc(offset_pts)
        if length < 0.5:
            return
        tx, ty = samples[0][2], samples[0][3]
        edge = LaneEdge(
            id=len(graph.edges),
            points=offset_pts,
            s_vals=s_vals,
            samples=samples,
            length=length,
            layer=layer,
            lanes=lanes,
            lane_index=lane_index,
            speed_limit=_speed_for_layer(layer),
            axis=_axis_of(tx, ty),
            road_z=rz + z_off,
            top_only=True,
            width=width,
            stop_bar_s=length,
            approach_end=True,
        )
        graph.edges.append(edge)
        lane_records.append({"edge": edge, "width": width})

    def add_directed_road(
        pts: list[tuple[float, float]],
        *,
        layer: str,
        lanes: int,
        width: float,
        name: str,
        z_off: float,
    ) -> None:
        if len(pts) < 2:
            return
        if layer == "minor":
            return
        spans = _split_polyline_at_junctions(
            pts, junctions_by_road.get(name, []), width_by_road
        )
        if not spans:
            spans = [pts]
        offsets = _lane_offsets(lanes, width)
        for span in spans:
            for idx, off in enumerate(offsets):
                add_lane_span(
                    span,
                    layer=layer,
                    lanes=lanes,
                    width=width,
                    lane_index=idx,
                    offset=off,
                    z_off=z_off,
                )
            rev = list(reversed(span))
            for idx, off in enumerate(offsets):
                add_lane_span(
                    rev,
                    layer=layer,
                    lanes=lanes,
                    width=width,
                    lane_index=idx,
                    offset=off,
                    z_off=z_off,
                )

    for arterial in arterials:
        pts = [(float(p[0]), float(p[1])) for p in (arterial.get("points") or ())]
        if len(pts) < 2:
            continue
        layer = str(arterial.get("layer") or "arterial")
        if layer == "minor":
            continue
        lanes = max(2, int(arterial.get("lanes") or 2))
        lanes = min(lanes, 6)
        name = str(arterial.get("name") or "")
        width = width_by_road.get(name, float(arterial.get("width") or 0.55))
        z_off = float(arterial.get("z_offset") or 0.0)
        add_directed_road(
            pts, layer=layer, lanes=lanes, width=width, name=name, z_off=z_off
        )

    for route in streets.get("routes") or ():
        pts = [(float(p[0]), float(p[1])) for p in (route.get("points") or ())]
        if len(pts) < 2:
            continue
        name = str(route.get("name") or "")
        add_directed_road(
            pts,
            layer="street",
            lanes=2,
            width=street_w,
            name=name,
            z_off=0.0,
        )

    # Sibling lanes (same direction, parallel).
    by_key: dict[tuple, list[LaneEdge]] = defaultdict(list)
    for rec in lane_records:
        edge: LaneEdge = rec["edge"]
        x0, y0 = edge.points[0]
        x1, y1 = edge.points[-1]
        key = (
            round(x0 * 2) / 2,
            round(y0 * 2) / 2,
            round(x1 * 2) / 2,
            round(y1 * 2) / 2,
            edge.layer,
        )
        by_key[key].append(edge)
    for group in by_key.values():
        ids = [e.id for e in group]
        for e in group:
            e.sibling_ids = [i for i in ids if i != e.id]

    # Endpoint spatial hash for O(1) junction / chain queries.
    cell = 4.0
    starts: dict[tuple[int, int], list[int]] = defaultdict(list)
    ends: dict[tuple[int, int], list[int]] = defaultdict(list)
    for edge in graph.edges:
        sx, sy = edge.points[0]
        ex, ey = edge.points[-1]
        starts[(int(math.floor(sx / cell)), int(math.floor(sy / cell)))].append(edge.id)
        ends[(int(math.floor(ex / cell)), int(math.floor(ey / cell)))].append(edge.id)
    graph.start_cells = dict(starts)
    graph.end_cells = dict(ends)

    def nearby_ids(
        buckets: dict[tuple[int, int], list[int]],
        x: float,
        y: float,
        radius: float,
        *,
        at_start: bool,
    ) -> list[int]:
        pad = int(math.ceil(radius / cell)) + 1
        ci, cj = int(math.floor(x / cell)), int(math.floor(y / cell))
        out: list[int] = []
        r2 = radius * radius
        for di in range(-pad, pad + 1):
            for dj in range(-pad, pad + 1):
                for eid in buckets.get((ci + di, cj + dj), ()):
                    e = graph.edges[eid]
                    px, py = e.points[0] if at_start else e.points[-1]
                    if (px - x) ** 2 + (py - y) ** 2 <= r2:
                        out.append(eid)
        return out

    def nearby_starts(x: float, y: float, radius: float) -> list[int]:
        return nearby_ids(starts, x, y, radius, at_start=True)

    def nearby_ends(x: float, y: float, radius: float) -> list[int]:
        return nearby_ids(ends, x, y, radius, at_start=False)

    # Intersection Bezier connectors — local endpoint queries only.
    for junc in junctions:
        jx, jy = float(junc["x"]), float(junc["y"])
        curb = float(junc.get("curb") or _junction_curb_radius(junc, width_by_road))
        radius = curb + 0.85
        incoming = [
            graph.edges[eid]
            for eid in nearby_ends(jx, jy, radius)
            if not graph.edges[eid].is_connector
        ]
        outgoing = [
            graph.edges[eid]
            for eid in nearby_starts(jx, jy, radius)
            if not graph.edges[eid].is_connector
        ]
        if not incoming or not outgoing:
            continue

        new_connectors: list[LaneEdge] = []
        for inn in incoming:
            _ix, _iy, itx, ity = inn.samples[-1]
            # End must actually sit near this junction curb ring.
            if math.hypot(inn.points[-1][0] - jx, inn.points[-1][1] - jy) > radius:
                continue
            best_straight: LaneEdge | None = None
            best_right: LaneEdge | None = None
            best_left: LaneEdge | None = None
            best_s_dot = -1.0
            best_r_score = 1e9
            best_l_score = 1e9
            for oute in outgoing:
                if oute.id == inn.id:
                    continue
                if math.hypot(oute.points[0][0] - jx, oute.points[0][1] - jy) > radius:
                    continue
                _ox, _oy, otx, oty = oute.samples[0]
                kind = _turn_kind(itx, ity, otx, oty)
                if kind == TURN_NONE:
                    continue
                # Keep connectors inside the intersection footprint.
                chord = math.hypot(
                    oute.points[0][0] - inn.points[-1][0],
                    oute.points[0][1] - inn.points[-1][1],
                )
                if chord > MAX_CONNECTOR_LEN * 1.15:
                    continue
                if kind == TURN_STRAIGHT:
                    dot = itx * otx + ity * oty
                    score = dot - 0.05 * abs(oute.lane_index - inn.lane_index)
                    if score > best_s_dot:
                        best_s_dot = score
                        best_straight = oute
                elif kind == TURN_RIGHT:
                    score = float(abs(oute.lane_index - max(0, (oute.lanes // 2) - 1)))
                    if score < best_r_score:
                        best_r_score = score
                        best_right = oute
                elif kind == TURN_LEFT:
                    score = float(oute.lane_index)
                    if score < best_l_score:
                        best_l_score = score
                        best_left = oute

            targets: list[tuple[LaneEdge, int]] = []
            if best_straight is not None:
                targets.append((best_straight, TURN_STRAIGHT))
            if best_right is not None:
                targets.append((best_right, TURN_RIGHT))
            if best_left is not None:
                targets.append((best_left, TURN_LEFT))

            for oute, turn in targets:
                p0 = inn.points[-1]
                p3 = oute.points[0]
                itx, ity = inn.samples[-1][2], inn.samples[-1][3]
                otx, oty = oute.samples[0][2], oute.samples[0][3]
                handle = max(0.2, min(0.55, curb * 0.65))
                if turn == TURN_STRAIGHT:
                    p1 = (p0[0] + itx * handle, p0[1] + ity * handle)
                    p2 = (p3[0] - otx * handle, p3[1] - oty * handle)
                    curve = _cubic_bezier(p0, p1, p2, p3, steps=6)
                else:
                    # Keep the control point inside the paved box.
                    cx = 0.45 * jx + 0.30 * p0[0] + 0.25 * p3[0]
                    cy = 0.45 * jy + 0.30 * p0[1] + 0.25 * p3[1]
                    curve = _quadratic_bezier(p0, (cx, cy), p3, steps=6)
                if len(curve) < 2:
                    continue
                s_vals, samples, length = _sample_arc(curve)
                if length < 0.15 or length > MAX_CONNECTOR_LEN:
                    continue
                conn = LaneEdge(
                    id=len(graph.edges),
                    points=curve,
                    s_vals=s_vals,
                    samples=samples,
                    length=length,
                    layer=inn.layer,
                    lanes=inn.lanes,
                    lane_index=inn.lane_index,
                    speed_limit=min(inn.speed_limit, oute.speed_limit) * 0.7,
                    axis=inn.axis,
                    road_z=inn.road_z,
                    top_only=True,
                    width=inn.width,
                    is_connector=True,
                    turn=turn,
                    next_ids=[oute.id],
                    stop_bar_s=None,
                    approach_end=False,
                )
                graph.edges.append(conn)
                inn.next_ids.append(conn.id)
                new_connectors.append(conn)
                csx, csy = conn.points[0]
                cex, cey = conn.points[-1]
                starts.setdefault(
                    (int(math.floor(csx / cell)), int(math.floor(csy / cell))), []
                ).append(conn.id)
                ends.setdefault(
                    (int(math.floor(cex / cell)), int(math.floor(cey / cell))), []
                ).append(conn.id)

        straights = [c for c in new_connectors if c.turn == TURN_STRAIGHT]
        for left in new_connectors:
            if left.turn != TURN_LEFT:
                continue
            ltx, lty = left.samples[0][2], left.samples[0][3]
            for st in straights:
                stx, sty = st.samples[0][2], st.samples[0][3]
                if ltx * stx + lty * sty < -0.55:
                    left.yields_to.append(st.id)

    # Chain lane→lane where no connector was attached (expressway / soft joints).
    for edge in graph.edges:
        if edge.is_connector or edge.next_ids:
            continue
        ex, ey = edge.points[-1]
        etx, ety = edge.samples[-1][2], edge.samples[-1][3]
        best_id = -1
        best_score = -1.0
        for oid in nearby_starts(ex, ey, SOFT_CHAIN_GAP + 0.35):
            other = graph.edges[oid]
            if other.id == edge.id or other.is_connector:
                continue
            ox, oy, otx, oty = other.samples[0]
            if math.hypot(ox - ex, oy - ey) > SOFT_CHAIN_GAP:
                continue
            dot = etx * otx + ety * oty
            if dot < 0.85:
                continue
            score = dot - 0.08 * abs(other.lane_index - edge.lane_index)
            if score > best_score:
                best_score = score
                best_id = other.id
        if best_id >= 0:
            edge.next_ids.append(best_id)

    # Midpoint spatial hash for bubble spawn (skip connectors).
    mid_cell = 16.0
    mid_cells: dict[tuple[int, int], list[int]] = defaultdict(list)
    for edge in graph.edges:
        if edge.is_connector or edge.length < 1.0:
            continue
        mx = 0.5 * (edge.points[0][0] + edge.points[-1][0])
        my = 0.5 * (edge.points[0][1] + edge.points[-1][1])
        mid_cells[
            (int(math.floor(mx / mid_cell)), int(math.floor(my / mid_cell)))
        ].append(edge.id)
    graph.mid_cells = dict(mid_cells)
    graph.mid_cell = mid_cell

    return graph


# ---------------------------------------------------------------------------
# Spatial hash
# ---------------------------------------------------------------------------
class SpatialHash2D:
    def __init__(self, cell: float = CELL_SIZE) -> None:
        self.cell = cell
        self.buckets: dict[tuple[int, int], list[int]] = {}

    def clear(self) -> None:
        self.buckets.clear()

    def _key(self, x: float, y: float) -> tuple[int, int]:
        return (int(math.floor(x / self.cell)), int(math.floor(y / self.cell)))

    def insert(self, index: int, x: float, y: float) -> None:
        self.buckets.setdefault(self._key(x, y), []).append(index)

    def query(self, x: float, y: float, radius: float) -> list[int]:
        pad = int(math.ceil(radius / self.cell)) + 1
        ci, cj = self._key(x, y)
        out: list[int] = []
        r2 = radius * radius
        for di in range(-pad, pad + 1):
            for dj in range(-pad, pad + 1):
                for idx in self.buckets.get((ci + di, cj + dj), ()):
                    out.append(idx)
        return out

    def query_filter(
        self,
        x: float,
        y: float,
        radius: float,
        xy_of: Callable[[int], tuple[float, float]],
    ) -> list[int]:
        r2 = radius * radius
        hits: list[int] = []
        for idx in self.query(x, y, radius):
            ox, oy = xy_of(idx)
            if (ox - x) ** 2 + (oy - y) ** 2 <= r2:
                hits.append(idx)
        return hits


# ---------------------------------------------------------------------------
# Vehicle
# ---------------------------------------------------------------------------
@dataclass
class Vehicle:
    index: int
    kind: int
    node: NodePath
    length: float
    width: float
    edge_id: int = -1
    s: float = 0.0
    v: float = 0.0
    v0: float = SPEED_ARTERIAL
    accel: float = 0.0
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    heading: float = 0.0
    tx: float = 1.0
    ty: float = 0.0
    lateral: float = 0.0
    lane_change_t: float = 0.0
    lane_change_from: float = 0.0
    lane_change_to: float = 0.0
    lane_change_target: int = -1
    signal_turn: int = TURN_NONE
    braking: bool = False
    active: bool = True
    is_cruiser: bool = False
    # Duck-typed for police / focus systems.
    _car_pos: list[float] = field(default_factory=lambda: [0.0, 0.0])
    _car_heading: float = 0.0
    _car_z: float = 0.0
    car: NodePath | None = None
    # Cached lamp NodePaths
    head_l: NodePath | None = None
    head_r: NodePath | None = None
    tail_l: NodePath | None = None
    tail_r: NodePath | None = None
    bar_red: NodePath | None = None
    bar_blue: NodePath | None = None
    pool_red: NodePath | None = None
    pool_blue: NodePath | None = None
    body_half_z: float = CAR_BODY_HALF_Z

    @property
    def half_l(self) -> float:
        return self.length * 0.5

    @property
    def half_w(self) -> float:
        return self.width * 0.5

    def sync_duck(self) -> None:
        self._car_pos[0] = self.x
        self._car_pos[1] = self.y
        self._car_heading = self.heading
        self._car_z = self.z
        self.car = self.node


def _paint_body(node: NodePath, colour: tuple[float, float, float]) -> None:
    body = node.find("**/body")
    if body.isEmpty():
        return
    body.replaceMaterial(car_material("body"), car_material("body", colour))


def _cache_lamps(veh: Vehicle) -> None:
    n = veh.node
    veh.head_l = n.find("**/headlight-left")
    veh.head_r = n.find("**/headlight-right")
    veh.tail_l = n.find("**/taillight-left")
    veh.tail_r = n.find("**/taillight-right")
    veh.bar_red = n.find("**/lightbar-red")
    veh.bar_blue = n.find("**/lightbar-blue")
    veh.pool_red = n.find("**/pool-red")
    veh.pool_blue = n.find("**/pool-blue")


def _set_lamp_rgb(lamp: NodePath | None, r: float, g: float, b: float, a: float = 1.0) -> None:
    if lamp is None or lamp.isEmpty():
        return
    lamp.setColorScale(r, g, b, a)


def _set_lamp_scale(lamp: NodePath | None, intensity: float) -> None:
    if lamp is None or lamp.isEmpty():
        return
    lamp.setColorScale(intensity, intensity, intensity, 1.0)


# ---------------------------------------------------------------------------
# TrafficManager
# ---------------------------------------------------------------------------
class TrafficManager:
    """City-wide traffic simulation with IDM, MOBIL-lite, and signal waves."""

    def __init__(
        self,
        city_np: NodePath,
        plan,
        lighting_preset: str = "day",
    ) -> None:
        self.city_np = city_np
        self.plan = plan
        self.lighting_preset = lighting_preset
        self.root = city_np.attachNewNode("traffic")
        hwy = plan.highway_geometry()
        self._road_z = float(hwy["road_z"])
        self._road_thickness = float(hwy["road_thickness"])
        self.graph = build_road_graph(
            plan, road_z=self._road_z, road_thickness=self._road_thickness
        )
        self.vehicles: list[Vehicle] = []
        self.spatial = SpatialHash2D(CELL_SIZE)
        self._time = 0.0
        self._phase_cache: list[tuple[str, str] | None] = [None] * SIGNAL_WAVE_GROUPS
        self._hit_this_frame = False
        self._app = None
        self._collision: CollisionWorld2D | None = None
        self._templates_ready = False
        self._sedan_tmpl: NodePath | None = None
        self._cpd_tmpl: NodePath | None = None
        self._pool_target = 220
        self._recycle_accum = 0.0
        self._free: list[int] = []
        self._focus_xy = (0.0, 0.0)
        self._apply_signal_waves(force=True)

    # -- optional runtime binding (collision / pause / player) ---------------
    def attach_app(self, app, *, collision_world: CollisionWorld2D | None = None) -> None:
        self._app = app
        self._collision = collision_world or getattr(app, "collision_world", None)
        # Prefer the fleet root so traffic shares the player/police scene branch.
        fleet = getattr(app, "_fleet_root", None)
        if fleet is not None and not self.root.isEmpty():
            self.root.reparentTo(fleet)
        app._civilian_traffic = self
        app._cars = self.vehicles

    def set_lighting_preset(self, preset: str) -> None:
        self.lighting_preset = str(preset)

    def _focus_point(self) -> tuple[float, float]:
        app = self._app
        if app is not None:
            player = getattr(app, "_player_car", None)
            if player is not None:
                return float(player._car_pos[0]), float(player._car_pos[1])
            look = getattr(app, "look_at", None)
            if look is not None and len(look) >= 2:
                return float(look[0]), float(look[1])
        return self._focus_xy

    def _edges_in_ring(
        self, px: float, py: float, r_min: float, r_max: float
    ) -> list[LaneEdge]:
        cell = self.graph.mid_cell or 16.0
        pad = r_max
        i0 = int(math.floor((px - pad) / cell))
        i1 = int(math.floor((px + pad) / cell))
        j0 = int(math.floor((py - pad) / cell))
        j1 = int(math.floor((py + pad) / cell))
        r_min2 = r_min * r_min
        r_max2 = r_max * r_max
        out: list[LaneEdge] = []
        seen: set[int] = set()
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                for eid in self.graph.mid_cells.get((i, j), ()):
                    if eid in seen:
                        continue
                    seen.add(eid)
                    edge = self.graph.edges[eid]
                    if edge.is_connector:
                        continue
                    mx = 0.5 * (edge.points[0][0] + edge.points[-1][0])
                    my = 0.5 * (edge.points[0][1] + edge.points[-1][1])
                    d2 = (mx - px) * (mx - px) + (my - py) * (my - py)
                    if r_min2 <= d2 <= r_max2:
                        out.append(edge)
        return out

    def spawn_initial_traffic(self, count: int = 220) -> None:
        """Instantiate the urban fleet in a bubble around the current focus."""
        if not self.graph.edges:
            return
        self._ensure_templates()
        for veh in self.vehicles:
            veh.node.removeNode()
        self.vehicles.clear()
        self._free.clear()
        self._pool_target = int(count)

        roster = self._kind_roster(count)
        px, py = self._focus_point()
        self._focus_xy = (px, py)

        # Prefer arterials near the player / downtown; fall back outward.
        candidates = self._edges_in_ring(px, py, 0.0, BUBBLE_SPAWN_MAX)
        if len(candidates) < 12:
            candidates = self._edges_in_ring(px, py, 0.0, BUBBLE_SPAWN_MAX * 2.5)
        if not candidates:
            candidates = [
                e
                for e in self.graph.edges
                if not e.is_connector and e.length > 2.0
            ]
        # Weight downtown arterials first.
        candidates.sort(
            key=lambda e: (
                0 if e.layer == "arterial" else 1 if e.layer == "collector" else 2,
                -e.length,
            )
        )
        if not candidates:
            return

        occupied: dict[int, list[float]] = defaultdict(list)
        for i, kind in enumerate(roster):
            placed = False
            for attempt in range(40):
                edge = candidates[(i * 5 + attempt * 3) % len(candidates)]
                if kind == KIND_CPD and edge.layer == "street":
                    continue
                if edge.length < 1.5:
                    continue
                s = random.uniform(0.3, max(0.4, edge.length - 0.3))
                if any(abs(s - os) < SPAWN_CLEARANCE for os in occupied[edge.id]):
                    continue
                x, y, _tx, _ty = edge.pose(s)
                # Keep initial fleet inside the visible bubble.
                d2 = (x - px) * (x - px) + (y - py) * (y - py)
                if d2 > BUBBLE_SPAWN_MAX * BUBBLE_SPAWN_MAX:
                    continue
                veh = self._make_vehicle(i, kind, edge, s)
                veh.node.show()
                self.vehicles.append(veh)
                occupied[edge.id].append(s)
                placed = True
                break
            if not placed:
                edge = candidates[i % len(candidates)]
                s = random.uniform(0.2, max(0.3, edge.length - 0.2))
                veh = self._make_vehicle(i, kind, edge, s)
                veh.node.show()
                self.vehicles.append(veh)

        if self._app is not None:
            self._app._cars = self.vehicles

    def _kind_roster(self, n: int) -> list[int]:
        n_cpd = max(1, int(round(n * MIX_CPD))) if n >= 20 else 0
        n_suv = max(0, int(round(n * MIX_SUV)))
        n_cab = max(0, int(round(n * MIX_CAB)))
        n_sedan = max(0, n - n_cpd - n_suv - n_cab)
        roster = (
            [KIND_SEDAN] * n_sedan
            + [KIND_CAB] * n_cab
            + [KIND_SUV] * n_suv
            + [KIND_CPD] * n_cpd
        )
        random.shuffle(roster)
        return roster[:n]

    def _ensure_templates(self) -> None:
        if self._templates_ready:
            return
        self._sedan_tmpl = car_template()
        self._cpd_tmpl = cpd_cruiser_template()
        self._templates_ready = True

    def _make_vehicle(
        self, index: int, kind: int, edge: LaneEdge, s: float
    ) -> Vehicle:
        assert self._sedan_tmpl is not None and self._cpd_tmpl is not None
        if kind == KIND_CPD:
            node = self._cpd_tmpl.copyTo(self.root)
            length, width = 0.142, 0.066
            body_half_z = CPD_BODY_HALF_Z
            is_cruiser = True
        else:
            node = self._sedan_tmpl.copyTo(self.root)
            node.setScale(CAR_SCALE)
            length, width = VEHICLE_LENGTH, VEHICLE_WIDTH
            body_half_z = CAR_BODY_HALF_Z
            is_cruiser = False
            if kind == KIND_CAB:
                _paint_body(node, CAB_PAINT)
            elif kind == KIND_SUV:
                _paint_body(node, random.choice(SUV_PAINTS))
                node.setScale(CAR_SCALE * 1.12, CAR_SCALE * 1.08, CAR_SCALE * 1.22)
                length *= 1.12
                width *= 1.08
                body_half_z *= 1.22
            else:
                _paint_body(node, random.choice(SEDAN_PAINTS))

        node.setName(f"traffic-{index}")
        # Flatten static parts; keep named lamps free.
        body = node.find("**/body")
        detail = node.find("**/detail")
        if not body.isEmpty() and not detail.isEmpty():
            static = node.attachNewNode("static")
            body.wrtReparentTo(static)
            detail.wrtReparentTo(static)
            static.flattenStrong()

        jitter = 1.0 + random.uniform(-SPEED_JITTER, SPEED_JITTER)
        v0 = edge.speed_limit * jitter
        if is_cruiser:
            v0 *= 1.35

        veh = Vehicle(
            index=index,
            kind=kind,
            node=node,
            length=length,
            width=width,
            edge_id=edge.id,
            s=s,
            v=v0 * random.uniform(0.55, 0.95),
            v0=v0,
            is_cruiser=is_cruiser,
            body_half_z=body_half_z,
        )
        _cache_lamps(veh)
        self._place_vehicle(veh, edge, force_pose=True)
        return veh

    def _surface_z(self, edge: LaneEdge) -> float:
        return (
            flat_deck_surface_z(edge.road_z, self._road_thickness, top_only=edge.top_only)
            + 0.0
        )

    def _place_vehicle(
        self, veh: Vehicle, edge: LaneEdge, *, force_pose: bool = False
    ) -> None:
        x, y, tx, ty = edge.pose(veh.s)
        rx, ry = _right_normal(tx, ty)
        # Blend lateral during lane change + yield nudge.
        lat = veh.lateral
        x += rx * lat
        y += ry * lat
        # Heading from trajectory tangent including lateral motion.
        if veh.lane_change_t > 0.0 and LANE_CHANGE_T > 1e-6:
            # Approximate lateral velocity contribution.
            u = 1.0 - veh.lane_change_t / LANE_CHANGE_T
            du = (30.0 * u * u - 60.0 * u + 30.0) * u * u  # d(smoothstep5)/dt proxy
            lat_speed = (veh.lane_change_to - veh.lane_change_from) * du / LANE_CHANGE_T
            vx = tx * max(veh.v, 0.05) + rx * lat_speed
            vy = ty * max(veh.v, 0.05) + ry * lat_speed
            heading = math.degrees(math.atan2(vy, vx))
        else:
            heading = math.degrees(math.atan2(ty, tx))

        z = self._surface_z(edge) + veh.body_half_z
        veh.x, veh.y, veh.z = x, y, z
        veh.tx, veh.ty = tx, ty
        veh.heading = heading
        veh.sync_duck()

        # Pitch from accel, roll from curvature * speed.
        curvature = 0.0
        if edge.is_connector and edge.length > 1e-3:
            # Finite-difference curvature along connector.
            s0 = max(0.0, veh.s - 0.4)
            s1 = min(edge.length, veh.s + 0.4)
            _x0, _y0, t0x, t0y = edge.pose(s0)
            _x1, _y1, t1x, t1y = edge.pose(s1)
            dtx, dty = t1x - t0x, t1y - t0y
            ds = max(1e-3, s1 - s0)
            curvature = math.hypot(dtx, dty) / ds
            # Signed by turn direction.
            if edge.turn == TURN_LEFT:
                curvature = abs(curvature)
            elif edge.turn == TURN_RIGHT:
                curvature = -abs(curvature)

        pitch = -veh.accel * 0.45
        roll = curvature * veh.v * 0.35
        veh.node.setPos(x, y, z)
        veh.node.setHpr(heading, pitch, roll)

    # -- frame update --------------------------------------------------------
    def update(self, task_or_dt=None):
        """Simulate one tick. Accepts a Panda task or a raw ``dt`` seconds."""
        if task_or_dt is not None and hasattr(task_or_dt, "cont"):
            app = self._app
            if app is not None and getattr(app, "_sim_paused", False):
                return task_or_dt.cont
            dt = 0.016
            if app is not None:
                dt = min(float(app.clock.getDt()), 0.05)
            self._simulate(dt)
            return task_or_dt.cont
        dt = 0.016 if task_or_dt is None else float(task_or_dt)
        self._simulate(dt)
        return None

    def _simulate(self, dt: float) -> None:
        if dt <= 0.0:
            return
        self._time += dt
        # Prefer the app clock so signal lenses stay locked to TrafficLightController.
        if self._app is not None:
            try:
                self._time = float(self._app.clock.getFrameTime())
            except Exception:
                pass
        self._hit_this_frame = False
        self._apply_signal_waves()
        if not self.vehicles:
            return
        self._focus_xy = self._focus_point()
        self._recycle_accum += dt
        if self._recycle_accum >= 1.0 / BUBBLE_RECYCLE_HZ:
            self._recycle_accum = 0.0
            self._recycle_bubble()
        self._rebuild_spatial()
        self._update_vehicles(dt)
        self._update_lights()
        player = getattr(self._app, "_player_car", None) if self._app else None
        if player is not None and getattr(self._app, "_car_mode", False):
            self._sync_player_collision(player)

    def _deactivate(self, veh: Vehicle) -> None:
        if not veh.active:
            return
        veh.active = False
        veh.edge_id = -1
        veh.node.hide()
        self._free.append(veh.index)

    def _reactivate(self, veh: Vehicle, edge: LaneEdge, s: float) -> None:
        veh.active = True
        veh.edge_id = edge.id
        veh.s = s
        veh.lateral = 0.0
        veh.lane_change_t = 0.0
        veh.lane_change_target = -1
        veh.signal_turn = TURN_NONE
        jitter = 1.0 + random.uniform(-SPEED_JITTER, SPEED_JITTER)
        veh.v0 = edge.speed_limit * jitter * (1.35 if veh.is_cruiser else 1.0)
        veh.v = veh.v0 * random.uniform(0.45, 0.85)
        veh.accel = 0.0
        self._place_vehicle(veh, edge, force_pose=True)
        veh.node.show()

    def _recycle_bubble(self) -> None:
        """Despawn far vehicles and refill the ring around the focus."""
        px, py = self._focus_xy
        despawn2 = BUBBLE_DESPAWN * BUBBLE_DESPAWN
        for veh in self.vehicles:
            if not veh.active:
                continue
            dx, dy = veh.x - px, veh.y - py
            if dx * dx + dy * dy > despawn2:
                self._deactivate(veh)

        active_n = sum(1 for v in self.vehicles if v.active)
        if active_n >= self._pool_target or not self._free:
            return

        candidates = self._edges_in_ring(px, py, BUBBLE_SPAWN_MIN, BUBBLE_SPAWN_MAX)
        if not candidates:
            candidates = self._edges_in_ring(px, py, 0.0, BUBBLE_SPAWN_MAX)
        if not candidates:
            return
        random.shuffle(candidates)

        occupied: dict[int, list[float]] = defaultdict(list)
        for veh in self.vehicles:
            if veh.active and veh.edge_id >= 0:
                occupied[veh.edge_id].append(veh.s)

        attempts = 0
        while self._free and active_n < self._pool_target and attempts < 48:
            attempts += 1
            edge = candidates[attempts % len(candidates)]
            slot_i = self._free[-1]
            veh = self.vehicles[slot_i]
            if veh.is_cruiser and edge.layer == "street":
                continue
            if edge.length < 1.5:
                continue
            s = random.uniform(0.3, max(0.4, edge.length - 0.3))
            if any(abs(s - os) < SPAWN_CLEARANCE for os in occupied[edge.id]):
                continue
            x, y, _tx, _ty = edge.pose(s)
            d2 = (x - px) * (x - px) + (y - py) * (y - py)
            if d2 < BUBBLE_SPAWN_MIN * BUBBLE_SPAWN_MIN or d2 > BUBBLE_SPAWN_MAX * BUBBLE_SPAWN_MAX:
                continue
            self._free.pop()
            self._reactivate(veh, edge, s)
            occupied[edge.id].append(s)
            active_n += 1

    def _apply_signal_waves(self, *, force: bool = False) -> None:
        t = self._time
        for wave in range(SIGNAL_WAVE_GROUPS):
            colours = signal_phase_colours(t + float(wave))
            if not force and colours == self._phase_cache[wave]:
                continue
            self._phase_cache[wave] = colours
            apply_signal_wave(wave, colours[0], colours[1])

    def _rebuild_spatial(self) -> None:
        self.spatial.clear()
        for veh in self.vehicles:
            if veh.active:
                self.spatial.insert(veh.index, veh.x, veh.y)

    def _edge(self, edge_id: int) -> LaneEdge | None:
        if 0 <= edge_id < len(self.graph.edges):
            return self.graph.edges[edge_id]
        return None

    def _leader_on_edge(
        self, veh: Vehicle, edge: LaneEdge
    ) -> tuple[Vehicle | None, float]:
        """Nearest vehicle ahead on same edge (by arc-length)."""
        best: Vehicle | None = None
        best_gap = 1e9
        for idx in self.spatial.query(veh.x, veh.y, max(24.0, edge.length)):
            other = self.vehicles[idx]
            if other.index == veh.index or not other.active:
                continue
            if other.edge_id != edge.id:
                continue
            if other.s <= veh.s + 1e-4:
                continue
            gap = other.s - veh.s - 0.5 * (veh.length + other.length)
            if gap < best_gap:
                best_gap = gap
                best = other
        return best, best_gap

    def _leader_on_connector_path(
        self, veh: Vehicle, edge: LaneEdge
    ) -> tuple[Vehicle | None, float]:
        lead, gap = self._leader_on_edge(veh, edge)
        if lead is not None:
            return lead, gap
        # Look onto first successor a short distance.
        remain = edge.length - veh.s
        for nid in edge.next_ids[:1]:
            nxt = self._edge(nid)
            if nxt is None:
                continue
            for idx in self.spatial.query(
                nxt.points[0][0], nxt.points[0][1], 20.0
            ):
                other = self.vehicles[idx]
                if other.index == veh.index or other.edge_id != nid:
                    continue
                gap2 = remain + other.s - 0.5 * (veh.length + other.length)
                if gap2 < gap:
                    gap = gap2
                    lead = other
        return lead, gap

    def _virtual_signal_gap(self, veh: Vehicle, edge: LaneEdge) -> float | None:
        """Return gap to a stationary red/amber stop-bar obstacle, or None."""
        if edge.is_connector or edge.layer == "expressway":
            return None
        stop_s = edge.stop_bar_s if edge.stop_bar_s is not None else edge.length
        dist = stop_s - veh.s
        if dist > SIGNAL_LOOKAHEAD or dist < -0.5:
            return None
        colour = approach_signal_colour(edge.axis, veh.x, veh.y, self._time)
        if colour == "green":
            return None
        if colour == "red":
            return max(0.05, dist)
        # Amber: stop only if comfortable.
        if stopping_distance(veh.v) < dist:
            return max(0.05, dist)
        return None

    def _exit_blocked(self, connector: LaneEdge) -> bool:
        """True if outgoing lane lacks clear space past the connector exit."""
        if not connector.next_ids:
            return False
        oute = self._edge(connector.next_ids[0])
        if oute is None:
            return False
        need = VEHICLE_LENGTH + EXIT_CLEAR
        for idx in self.spatial.query(oute.points[0][0], oute.points[0][1], need + 4.0):
            other = self.vehicles[idx]
            if other.edge_id != oute.id:
                continue
            if other.s < need:
                return True
        return False

    def _oncoming_gap_ok(self, connector: LaneEdge) -> bool:
        for yid in connector.yields_to:
            for veh in self.vehicles:
                if not veh.active or veh.edge_id != yid:
                    continue
                # Vehicle still on the opposing straight connector.
                if veh.v > 0.5 and veh.s < connector.length * 0.85:
                    return False
                # Also check approaching feeders of that straight connector.
        # Broader: any vehicle on a yields_to edge or about to enter it.
        for yid in connector.yields_to:
            yedge = self._edge(yid)
            if yedge is None:
                continue
            mx = 0.5 * (yedge.points[0][0] + yedge.points[-1][0])
            my = 0.5 * (yedge.points[0][1] + yedge.points[-1][1])
            for idx in self.spatial.query(mx, my, 20.0):
                other = self.vehicles[idx]
                if other.edge_id == yid and other.v > 0.4:
                    return False
        return True

    def _cruiser_yield(self, veh: Vehicle, edge: LaneEdge) -> tuple[float, float]:
        """Return (v0_scale, lateral_nudge) when a CPD cruiser is behind."""
        if veh.is_cruiser:
            return 1.0, 0.0
        for idx in self.spatial.query(veh.x, veh.y, YIELD_CRUISER_DIST):
            other = self.vehicles[idx]
            if not other.is_cruiser or not other.active:
                continue
            dx, dy = veh.x - other.x, veh.y - other.y
            ahead = dx * other.tx + dy * other.ty
            if ahead < 0.2 or ahead > YIELD_CRUISER_DIST:
                continue
            lane_w = edge.width / max(2, edge.lanes)
            nudge = min(YIELD_LATERAL, lane_w * 0.35)
            return 0.55, nudge
        return 1.0, 0.0

    def _try_lane_change(self, veh: Vehicle, edge: LaneEdge) -> None:
        if (
            edge.is_connector
            or edge.lanes < 4
            or veh.lane_change_t > 0.0
            or not edge.sibling_ids
        ):
            return
        # Near a turn? Don't change.
        remain = edge.length - veh.s
        if remain < LANE_CHANGE_TURN_CLEAR and edge.next_ids:
            # Upcoming connector turn?
            for nid in edge.next_ids:
                nxt = self._edge(nid)
                if nxt is not None and nxt.is_connector and nxt.turn in (TURN_LEFT, TURN_RIGHT):
                    return

        lead, gap = self._leader_on_edge(veh, edge)
        if lead is None or lead.v >= veh.v0 * LANE_CHANGE_SLOW:
            return
        if veh.v >= veh.v0 * LANE_CHANGE_SLOW:
            return

        # Prefer passing on the inside (lower lane_index).
        candidates = sorted(
            (self._edge(sid) for sid in edge.sibling_ids),
            key=lambda e: (e.lane_index if e else 99),
        )
        for target in candidates:
            if target is None:
                continue
            # Map fractional progress.
            frac = veh.s / edge.length if edge.length > 1e-6 else 0.0
            target_s = frac * target.length
            # Forward / rear gaps on target lane.
            fwd_ok = True
            rear_ok = True
            min_gap = max(LANE_CHANGE_MIN_GAP, veh.v * LANE_CHANGE_TIME_GAP)
            for idx in self.spatial.query(veh.x, veh.y, 30.0):
                other = self.vehicles[idx]
                if other.edge_id != target.id:
                    continue
                ds = other.s - target_s
                if ds >= 0.0 and ds < min_gap + 0.5 * (veh.length + other.length):
                    fwd_ok = False
                if ds < 0.0 and -ds < min_gap + 0.5 * (veh.length + other.length):
                    rear_ok = False
            if not (fwd_ok and rear_ok):
                continue
            # Faster leader gap?
            t_lead = None
            t_gap = 1e9
            for idx in self.spatial.query(veh.x, veh.y, 40.0):
                other = self.vehicles[idx]
                if other.edge_id != target.id or other.s <= target_s:
                    continue
                g = other.s - target_s
                if g < t_gap:
                    t_gap = g
                    t_lead = other
            if t_lead is not None and t_lead.v <= lead.v + 0.3 and t_gap < gap:
                continue
            # Lateral in right-normal frame: higher lane_index = further right.
            lane_w = edge.width / max(2, edge.lanes)
            lat = (target.lane_index - edge.lane_index) * lane_w
            veh.lane_change_t = LANE_CHANGE_T
            veh.lane_change_from = veh.lateral
            veh.lane_change_to = lat
            veh.lane_change_target = target.id
            veh.signal_turn = TURN_LEFT if lat < 0.0 else TURN_RIGHT
            return

    def _pick_next_edge(self, edge: LaneEdge) -> LaneEdge | None:
        if not edge.next_ids:
            return None
        # Weighted: prefer straight.
        choices: list[tuple[LaneEdge, float]] = []
        for nid in edge.next_ids:
            nxt = self._edge(nid)
            if nxt is None:
                continue
            w = 1.0
            if nxt.is_connector:
                if nxt.turn == TURN_STRAIGHT:
                    w = 3.0
                elif nxt.turn == TURN_RIGHT:
                    w = 1.2
                else:
                    w = 0.8
            choices.append((nxt, w))
        if not choices:
            return None
        weights = [w for _, w in choices]
        return random.choices([c for c, _ in choices], weights=weights, k=1)[0]

    def _advance_edge(self, veh: Vehicle, edge: LaneEdge) -> LaneEdge:
        """Move onto a successor when past the end of ``edge``."""
        # Before entering a connector, check exit clearance + left yield.
        nxt = self._pick_next_edge(edge)
        if nxt is None:
            # Loop in place (dead-end): reverse speed soft stop / wrap.
            veh.s = max(0.0, edge.length - 0.05)
            veh.v = 0.0
            return edge
        if nxt.is_connector:
            if self._exit_blocked(nxt):
                veh.s = max(0.0, edge.length - 0.05)
                veh.v = min(veh.v, 0.1)
                veh.accel = -IDM_B
                return edge
            if nxt.turn == TURN_LEFT and not self._oncoming_gap_ok(nxt):
                veh.s = max(0.0, edge.length - 0.05)
                veh.v = min(veh.v, 0.1)
                veh.accel = -IDM_B
                veh.signal_turn = TURN_LEFT
                return edge
            veh.signal_turn = nxt.turn if nxt.turn in (TURN_LEFT, TURN_RIGHT) else TURN_NONE
        else:
            if veh.signal_turn in (TURN_LEFT, TURN_RIGHT) and veh.lane_change_t <= 0.0:
                veh.signal_turn = TURN_NONE

        overshoot = veh.s - edge.length
        veh.edge_id = nxt.id
        veh.s = max(0.0, overshoot)
        # Soft-match desired speed to new edge.
        jitter = 1.0 + random.uniform(-0.05, 0.05)
        base = nxt.speed_limit * jitter
        if veh.is_cruiser:
            base *= 1.35
        veh.v0 = base
        return nxt

    def _update_vehicles(self, dt: float) -> None:
        for veh in self.vehicles:
            if not veh.active:
                continue
            edge = self._edge(veh.edge_id)
            if edge is None:
                continue

            # Lane-change blend.
            if veh.lane_change_t > 0.0:
                veh.lane_change_t = max(0.0, veh.lane_change_t - dt)
                u = 1.0 - veh.lane_change_t / LANE_CHANGE_T
                veh.lateral = veh.lane_change_from + (
                    veh.lane_change_to - veh.lane_change_from
                ) * smoothstep5(u)
                if veh.lane_change_t <= 0.0 and veh.lane_change_target >= 0:
                    target = self._edge(veh.lane_change_target)
                    if target is not None:
                        frac = veh.s / edge.length if edge.length > 1e-6 else 0.0
                        veh.edge_id = target.id
                        veh.s = frac * target.length
                        edge = target
                    veh.lateral = 0.0
                    veh.lane_change_target = -1
                    if veh.signal_turn in (TURN_LEFT, TURN_RIGHT):
                        veh.signal_turn = TURN_NONE

            self._try_lane_change(veh, edge)

            # Upcoming turn blinkers.
            remain = edge.length - veh.s
            if remain < TURN_SIGNAL_DIST and edge.next_ids:
                for nid in edge.next_ids:
                    nxt = self._edge(nid)
                    if nxt is not None and nxt.is_connector and nxt.turn in (
                        TURN_LEFT,
                        TURN_RIGHT,
                    ):
                        # Commit early if only one turning option is likely.
                        if len(edge.next_ids) == 1 or remain < TURN_SIGNAL_DIST * 0.5:
                            veh.signal_turn = nxt.turn
                        break

            v_scale, yield_lat = self._cruiser_yield(veh, edge)
            if yield_lat > 0.0 and veh.lane_change_t <= 0.0:
                veh.lateral = max(veh.lateral, yield_lat)

            lead, gap = self._leader_on_connector_path(veh, edge)
            v_lead = lead.v if lead is not None else veh.v
            if lead is None:
                gap = 1e9

            sig_gap = self._virtual_signal_gap(veh, edge)
            if sig_gap is not None and sig_gap < gap:
                gap = sig_gap
                v_lead = 0.0

            # Approaching connector entrance: treat blocked exit as obstacle.
            if (
                not edge.is_connector
                and remain < 6.0
                and edge.next_ids
            ):
                # Peek at committed / preferred next.
                for nid in edge.next_ids:
                    nxt = self._edge(nid)
                    if nxt is not None and nxt.is_connector and self._exit_blocked(nxt):
                        gap = min(gap, max(0.05, remain))
                        v_lead = 0.0
                        break
                    if (
                        nxt is not None
                        and nxt.is_connector
                        and nxt.turn == TURN_LEFT
                        and not self._oncoming_gap_ok(nxt)
                    ):
                        gap = min(gap, max(0.05, remain))
                        v_lead = 0.0
                        break

            v0 = veh.v0 * v_scale
            accel = idm_accel(veh.v, v0, gap, v_lead)
            accel = max(-IDM_B * 1.35, min(IDM_A, accel))
            veh.accel = accel
            veh.v = max(0.0, veh.v + accel * dt)
            veh.braking = accel < BRAKE_ACCEL or veh.v < 0.3
            veh.s += veh.v * dt

            # Edge transitions.
            guard = 0
            while veh.s >= edge.length and guard < 4:
                guard += 1
                prev_id = edge.id
                edge = self._advance_edge(veh, edge)
                if edge.id == prev_id:
                    break

            self._place_vehicle(veh, edge)

    def _headlights_on(self) -> bool:
        if self.lighting_preset in ("golden_hour", "dusk"):
            return True
        app = self._app
        if app is not None and bool(getattr(app, "_vehicle_lights_on", False)):
            return True
        return False

    def _update_lights(self) -> None:
        t = self._time
        blink = math.sin(t * BLINKER_HZ * 2.0 * math.pi) > 0.0
        strobe_phase = t * STROBE_HZ
        heads_default = self._headlights_on()

        for veh in self.vehicles:
            if not veh.active:
                continue
            edge = self._edge(veh.edge_id)
            heads_on = heads_default or (edge is not None and edge.layer == "expressway")

            # Brake / running taillights.
            if veh.braking:
                _set_lamp_scale(veh.tail_l, _LAMP_BRAKE)
                _set_lamp_scale(veh.tail_r, _LAMP_BRAKE)
            else:
                _set_lamp_scale(veh.tail_l, 0.45)
                _set_lamp_scale(veh.tail_r, 0.45)

            # Headlights.
            _set_lamp_scale(veh.head_l, _LAMP_ON if heads_on else _LAMP_OFF)
            _set_lamp_scale(veh.head_r, _LAMP_ON if heads_on else _LAMP_OFF)

            # Turn signals override side lamps to amber blink.
            if veh.signal_turn == TURN_LEFT and blink:
                _set_lamp_rgb(veh.head_l, *_LAMP_AMBER)
                _set_lamp_rgb(veh.tail_l, *_LAMP_AMBER)
            elif veh.signal_turn == TURN_RIGHT and blink:
                _set_lamp_rgb(veh.head_r, *_LAMP_AMBER)
                _set_lamp_rgb(veh.tail_r, *_LAMP_AMBER)

            # CPD strobe double-flash.
            if veh.is_cruiser:
                phase = strobe_phase % 1.0
                red_on = phase < 0.15 or 0.25 < phase < 0.40
                blue_on = 0.50 < phase < 0.65 or 0.75 < phase < 0.90
                for lamp, on in (
                    (veh.bar_red, red_on),
                    (veh.pool_red, red_on),
                    (veh.bar_blue, blue_on),
                    (veh.pool_blue, blue_on),
                ):
                    if lamp is None or lamp.isEmpty():
                        continue
                    if on:
                        lamp.show()
                        lamp.setScale(1.0)
                    else:
                        lamp.setScale(0.05)
                        lamp.hide()

    def _sync_player_collision(self, player) -> None:
        world = self._collision
        if world is None:
            return
        world.clear_dynamics()
        px, py = player._car_pos[0], player._car_pos[1]
        rad = math.radians(getattr(player, "_car_heading", 0.0))
        speed_u = float(getattr(player, "_car_speed", 0.0)) * (26.4 / 1000.0)
        pvx = math.cos(rad) * speed_u
        pvy = math.sin(rad) * speed_u
        player_obb = OBB2D(
            px, py, 0.068, 0.032, float(player._car_heading), pvx, pvy, tag=player
        )
        r2 = 18.0 * 18.0
        for veh in self.vehicles:
            if not veh.active:
                continue
            dx, dy = veh.x - px, veh.y - py
            if dx * dx + dy * dy > r2:
                continue
            world.register_dynamic(
                OBB2D(
                    veh.x,
                    veh.y,
                    veh.length * 0.5,
                    veh.width * 0.5,
                    veh.heading,
                    veh.tx * veh.v,
                    veh.ty * veh.v,
                    tag=("traffic", veh.index),
                )
            )
            traffic = OBB2D(
                veh.x,
                veh.y,
                veh.length * 0.5,
                veh.width * 0.5,
                veh.heading,
                tag=COLLIDER_TRAFFIC,
            )
            hit = sat_overlap(player_obb, traffic)
            if hit is None:
                continue
            nx, ny, pen = hit
            player._car_pos[0] += nx * min(pen, 0.08)
            player._car_pos[1] += ny * min(pen, 0.08)
            player._car_speed *= 0.55
            veh.v = 0.0
            veh.accel = -IDM_B
            self._hit_this_frame = True
            police = getattr(self._app, "_police", None) if self._app else None
            if police is not None and getattr(police, "wanted", None) is not None:
                police.wanted.notify_traffic_collision(self._app.clock.getFrameTime())
            break

    def consumed_hit(self) -> bool:
        return self._hit_this_frame


# Backward-compatible constructor used by CityApp.
class CivilianTrafficManager(TrafficManager):
    """Adapter: legacy ``(app, arterials, road_top)`` → ``TrafficManager``."""

    def __init__(
        self,
        app,
        arterials: list[dict],
        road_top: float,
        *,
        pool_size: int = 220,
        collision_world: CollisionWorld2D | None = None,
        graph=None,
        **_kwargs,
    ) -> None:
        del arterials, graph  # graph rebuilt from plan
        plan = getattr(app, "plan", None)
        if plan is None:
            raise RuntimeError("CivilianTrafficManager requires app.plan")
        city_np = getattr(app, "city", None) or app.render
        super().__init__(city_np, plan, lighting_preset="day")
        self.attach_app(app, collision_world=collision_world)
        self.spawn_initial_traffic(count=int(pool_size))
        app.taskMgr.add(self.update, "traffic-update", sort=-5)
