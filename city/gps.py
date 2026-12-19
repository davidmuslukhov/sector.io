"""Road-based waypoint GPS for a Z-up, +Y-forward Panda3D taxi game.

Routes along a street graph (intersection nodes + road edges) with A*, then
draws a glowing LineSegs path snapped to road centerlines. Pure Python
pathfinding — no networkx or other heavy deps.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Iterable

from panda3d.core import (
    LineSegs,
    Material,
    NodePath,
    TransparencyAttrib,
    Vec3,
    Vec4,
)

from city.mesh import box_instance, cylinder_instance


# ---------------------------------------------------------------------------
# Road graph
# ---------------------------------------------------------------------------


@dataclass
class RoadGraph:
    """Undirected street network: intersections are nodes, roads are edges.

    ``nodes`` maps node id → world position (Z-up).
    ``edges`` maps node id → list of (neighbor_id, travel_cost).
    """

    nodes: dict[str, Vec3] = field(default_factory=dict)
    edges: dict[str, list[tuple[str, float]]] = field(default_factory=dict)
    # Cached undirected segments for O(E) road snaps without rebuilding keys.
    _segments: list[tuple[Vec3, Vec3]] | None = field(default=None, repr=False)

    def add_node(self, node_id: str, pos: Vec3) -> None:
        """Register an intersection. Existing ids are overwritten."""
        self.nodes[node_id] = Vec3(pos)
        self.edges.setdefault(node_id, [])
        self._segments = None

    def add_edge(
        self,
        a: str,
        b: str,
        *,
        cost: float | None = None,
        bidirectional: bool = True,
    ) -> None:
        """Connect two intersections. Cost defaults to Euclidean XY distance."""
        if a not in self.nodes or b not in self.nodes:
            raise KeyError(f"Unknown node in edge {a!r}–{b!r}")
        if cost is None:
            cost = _xy_distance(self.nodes[a], self.nodes[b])
        self.edges.setdefault(a, []).append((b, cost))
        if bidirectional:
            self.edges.setdefault(b, []).append((a, cost))
        self._segments = None

    def finalize(self) -> None:
        """Bake the undirected edge list used by road snaps."""
        segs: list[tuple[Vec3, Vec3]] = []
        seen: set[tuple[str, str]] = set()
        for a, neighbors in self.edges.items():
            pa = self.nodes[a]
            for b, _cost in neighbors:
                key = (a, b) if a < b else (b, a)
                if key in seen:
                    continue
                seen.add(key)
                segs.append((pa, self.nodes[b]))
        self._segments = segs

    def nearest_node(self, pos: Vec3) -> str:
        """Return the intersection closest to ``pos`` in the XY plane."""
        if not self.nodes:
            raise ValueError("RoadGraph has no nodes")
        best_id = ""
        best_d2 = float("inf")
        px, py = pos.x, pos.y
        for node_id, node_pos in self.nodes.items():
            dx = node_pos.x - px
            dy = node_pos.y - py
            d2 = dx * dx + dy * dy
            if d2 < best_d2:
                best_d2 = d2
                best_id = node_id
        return best_id

    def closest_point_on_roads(self, pos: Vec3) -> Vec3:
        """Project ``pos`` onto the nearest road centerline (graph edge)."""
        if not self.nodes:
            raise ValueError("RoadGraph has no nodes")
        if self._segments is None:
            self.finalize()
        best_pt = next(iter(self.nodes.values()))
        best_d2 = float("inf")
        for a, b in self._segments or ():
            pt, _t, d2 = _closest_on_segment(pos, a, b)
            if d2 < best_d2:
                best_d2 = d2
                best_pt = pt
        return best_pt

    def neighbors(self, node_id: str) -> Iterable[tuple[str, float]]:
        return self.edges.get(node_id, ())

def make_grid_graph(
    cols: int,
    rows: int,
    spacing: float,
    *,
    z: float = 0.0,
    origin_xy: tuple[float, float] = (0.0, 0.0),
) -> RoadGraph:
    """Axis-aligned city-block grid of intersections.

    Node ids are ``\"r{row}c{col}\"``. The grid is centered on ``origin_xy``
    unless you pass a corner origin via a shifted ``origin_xy``.
    """
    if cols < 2 or rows < 2:
        raise ValueError("Grid needs at least 2×2 intersections")

    ox, oy = origin_xy
    # Center the grid on origin by default.
    x0 = ox - (cols - 1) * spacing * 0.5
    y0 = oy - (rows - 1) * spacing * 0.5

    graph = RoadGraph()
    for r in range(rows):
        for c in range(cols):
            nid = f"r{r}c{c}"
            graph.add_node(nid, Vec3(x0 + c * spacing, y0 + r * spacing, z))

    for r in range(rows):
        for c in range(cols):
            nid = f"r{r}c{c}"
            if c + 1 < cols:
                graph.add_edge(nid, f"r{r}c{c + 1}")
            if r + 1 < rows:
                graph.add_edge(nid, f"r{r + 1}c{c}")
    graph.finalize()
    return graph


def make_graph_from_centers(
    centers: list[float],
    *,
    z: float = 0.0,
) -> RoadGraph:
    """Build a full cross-street graph from N–S / E–W road centerline lists.

    Useful for wiring GPS into the real city grid where both axes share the
    same ``centers`` list.
    """
    n = len(centers)
    graph = RoadGraph()
    for iy, y in enumerate(centers):
        for ix, x in enumerate(centers):
            graph.add_node(f"r{iy}c{ix}", Vec3(x, y, z))
    for iy in range(n):
        for ix in range(n):
            nid = f"r{iy}c{ix}"
            if ix + 1 < n:
                graph.add_edge(nid, f"r{iy}c{ix + 1}")
            if iy + 1 < n:
                graph.add_edge(nid, f"r{iy + 1}c{ix}")
    graph.finalize()
    return graph


def attach_highway_loop(
    graph: RoadGraph,
    *,
    highway_half: float,
    corner_r: float,
    arterial_x: float,
    arterial_y: float,
    grid_centers: list[float],
    arterial_index: int,
    z: float = 0.0,
    corner_segs: int = 8,
) -> RoadGraph:
    """Add the rounded-rect highway ring and link it to the arterial grid.

    Matches the visual loop: straight legs at ``±highway_half`` with quarter-
    circle corners of radius ``corner_r``. Arterial N–S / E–W roads connect at
    the four junctions so GPS can route onto and around the ring.
    """
    half = float(highway_half)
    cr = min(float(corner_r), half * 0.45)
    if cr <= 1e-6 or half <= cr:
        raise ValueError("highway_half / corner_r leave no valid loop")
    segs = max(2, int(corner_segs))
    # Straight centerline runs from -s..+s; corners occupy the remaining bulge.
    s = half - cr

    def ensure(nid: str, x: float, y: float) -> str:
        if nid not in graph.nodes:
            graph.add_node(nid, Vec3(x, y, z))
        return nid

    ring: list[str] = []

    def push(nid: str, x: float, y: float) -> None:
        ring.append(ensure(nid, x, y))

    def maybe_arterial(
        nid: str,
        x: float,
        y: float,
        along: float,
        limit: float,
    ) -> None:
        # Only insert a junction when it sits on the straight, not in a corner.
        if abs(along) < limit - 0.05:
            push(nid, x, y)

    # Walk the loop CCW: north → NE → east → SE → south → SW → west → NW.
    push("hwy-n-w", -s, half)
    maybe_arterial("hwy-n-art", arterial_x, half, arterial_x, s)
    push("hwy-n-e", s, half)

    cx, cy = s, s  # NE corner centre
    for i in range(1, segs):
        a = math.pi * 0.5 * (1.0 - i / segs)  # π/2 → 0
        push(f"hwy-ne-{i}", cx + cr * math.cos(a), cy + cr * math.sin(a))

    push("hwy-e-n", half, s)
    maybe_arterial("hwy-e-art", half, arterial_y, arterial_y, s)
    push("hwy-e-s", half, -s)

    cx, cy = s, -s  # SE
    for i in range(1, segs):
        a = math.pi * 2.0 - math.pi * 0.5 * (i / segs)  # 2π → 3π/2
        push(f"hwy-se-{i}", cx + cr * math.cos(a), cy + cr * math.sin(a))

    push("hwy-s-e", s, -half)
    maybe_arterial("hwy-s-art", arterial_x, -half, arterial_x, s)
    push("hwy-s-w", -s, -half)

    cx, cy = -s, -s  # SW
    for i in range(1, segs):
        a = math.pi * 1.5 - math.pi * 0.5 * (i / segs)  # 3π/2 → π
        push(f"hwy-sw-{i}", cx + cr * math.cos(a), cy + cr * math.sin(a))

    push("hwy-w-s", -half, -s)
    maybe_arterial("hwy-w-art", -half, arterial_y, arterial_y, s)
    push("hwy-w-n", -half, s)

    cx, cy = -s, s  # NW
    for i in range(1, segs):
        a = math.pi - math.pi * 0.5 * (i / segs)  # π → π/2
        push(f"hwy-nw-{i}", cx + cr * math.cos(a), cy + cr * math.sin(a))

    for a, b in zip(ring, ring[1:]):
        graph.add_edge(a, b)
    if len(ring) >= 2:
        graph.add_edge(ring[-1], ring[0])

    # Spur from the outer arterial grid intersections onto the ring.
    n = len(grid_centers)
    ai = arterial_index
    for grid_id, hwy_id in (
        (f"r{n - 1}c{ai}", "hwy-n-art"),
        (f"r{0}c{ai}", "hwy-s-art"),
        (f"r{ai}c{n - 1}", "hwy-e-art"),
        (f"r{ai}c{0}", "hwy-w-art"),
    ):
        if grid_id in graph.nodes and hwy_id in graph.nodes:
            graph.add_edge(grid_id, hwy_id)

    graph.finalize()
    return graph


def is_city_cruise_node(node_id: str) -> bool:
    """True for inner-grid and highway nodes used by ambient traffic."""
    return node_id.startswith("r") or node_id.startswith("hwy")


def city_cruise_node_ids(graph: RoadGraph) -> list[str]:
    """Node ids NPC traffic and patrols should spawn / cruise on."""
    return [nid for nid in graph.nodes if is_city_cruise_node(nid)]


def attach_outer_roads(
    graph: RoadGraph,
    *,
    highway_half: float,
    highway_width: float,
    arterial_x: float,
    arterial_y: float,
    north_extend: float,
    south_extend: float,
    east_extend: float,
    west_extend: float,
    spur_highway_gap: float,
    collector_offset: float,
    cross_spacing: float,
    south_loop_r: float,
    south_loop_segs: int = 16,
    z: float = 0.0,
) -> RoadGraph:
    """Add airport, university, and east/west spur streets past the highway.

    Matches the visual arterials: N–S road to the airport / campus loop, and
    E–W ladders whose collectors stop short of the ring so only the arterial
    crosses the highway.
    """
    half = float(highway_half)
    ax = float(arterial_x)
    ay = float(arterial_y)

    def ensure(nid: str, x: float, y: float) -> str:
        if nid not in graph.nodes:
            graph.add_node(nid, Vec3(x, y, z))
        return nid

    def link(a: str, b: str) -> None:
        if a in graph.nodes and b in graph.nodes and a != b:
            graph.add_edge(a, b)

    # North arterial → airport tip.
    north_tip = ensure("out-n-tip", ax, half + float(north_extend))
    if "hwy-n-art" in graph.nodes:
        link("hwy-n-art", north_tip)

    # South arterial → university loop (north point of the ring).
    south_tip_y = -(half + float(south_extend))
    loop_r = float(south_loop_r)
    loop_cx = ax
    loop_cy = south_tip_y - loop_r
    south_tip = ensure("out-s-tip", ax, south_tip_y)
    if "hwy-s-art" in graph.nodes:
        link("hwy-s-art", south_tip)

    segs = max(8, int(south_loop_segs))
    loop_ids = [south_tip]
    for i in range(1, segs):
        ang = math.pi * 0.5 - (2.0 * math.pi * i / segs)
        nid = ensure(
            f"loop-{i}",
            loop_cx + loop_r * math.cos(ang),
            loop_cy + loop_r * math.sin(ang),
        )
        loop_ids.append(nid)
    for a, b in zip(loop_ids, loop_ids[1:]):
        link(a, b)
    if len(loop_ids) >= 2:
        link(loop_ids[-1], loop_ids[0])

    hwy_outer = half + float(highway_width) * 0.5
    spur_start = hwy_outer + float(spur_highway_gap)
    spacing = max(1.0, float(cross_spacing))
    offset_y = float(collector_offset)

    def add_spur(*, sign: float, extend: float, tag: str, hwy_id: str) -> None:
        tip = half + float(extend)
        crosses: list[float] = []
        offset = spur_start + spacing * 0.5
        while offset < tip - spacing:
            crosses.append(sign * offset)
            offset += spacing
        crosses.append(sign * tip)

        art_ids: list[str] = []
        north_ids: list[str] = []
        south_ids: list[str] = []
        for i, x in enumerate(crosses):
            art_ids.append(ensure(f"spur-{tag}-a{i}", x, ay))
            north_ids.append(ensure(f"spur-{tag}-n{i}", x, ay + offset_y))
            south_ids.append(ensure(f"spur-{tag}-s{i}", x, ay - offset_y))
            link(north_ids[-1], art_ids[-1])
            link(art_ids[-1], south_ids[-1])
        for i in range(len(crosses) - 1):
            link(art_ids[i], art_ids[i + 1])
            link(north_ids[i], north_ids[i + 1])
            link(south_ids[i], south_ids[i + 1])
        if hwy_id in graph.nodes and art_ids:
            link(hwy_id, art_ids[0])

    add_spur(sign=1.0, extend=east_extend, tag="e", hwy_id="hwy-e-art")
    add_spur(sign=-1.0, extend=west_extend, tag="w", hwy_id="hwy-w-art")

    graph.finalize()
    return graph


# ---------------------------------------------------------------------------
# Pathfinding (A* / Dijkstra)
# ---------------------------------------------------------------------------


def _xy_distance(a: Vec3, b: Vec3) -> float:
    dx = a.x - b.x
    dy = a.y - b.y
    return math.hypot(dx, dy)


def _closest_on_segment(p: Vec3, a: Vec3, b: Vec3) -> tuple[Vec3, float, float]:
    """Closest point on segment AB to P. Returns (point, t in [0,1], dist²)."""
    abx = b.x - a.x
    aby = b.y - a.y
    ab_len2 = abx * abx + aby * aby
    if ab_len2 < 1e-12:
        dx = p.x - a.x
        dy = p.y - a.y
        return Vec3(a), 0.0, dx * dx + dy * dy
    t = ((p.x - a.x) * abx + (p.y - a.y) * aby) / ab_len2
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    pt = Vec3(a.x + abx * t, a.y + aby * t, a.z + (b.z - a.z) * t)
    dx = p.x - pt.x
    dy = p.y - pt.y
    return pt, t, dx * dx + dy * dy


def snap_to_polyline(pos: Vec3, points: list[Vec3]) -> list[Vec3]:
    """Start a polyline at the closest point on ``points`` to ``pos``.

    The result lies on the road centerline chain (no diagonal shortcuts).
    """
    if not points:
        return []
    if len(points) == 1:
        return [Vec3(points[0])]

    best_d2 = float("inf")
    best_i = 0
    best_pt = Vec3(points[0])
    for i in range(len(points) - 1):
        pt, _t, d2 = _closest_on_segment(pos, points[i], points[i + 1])
        if d2 < best_d2:
            best_d2 = d2
            best_i = i
            best_pt = pt

    out = [best_pt]
    for p in points[best_i + 1 :]:
        if _xy_distance(out[-1], p) > 0.05:
            out.append(Vec3(p))
    return out


# One turn outweighs a long city detour so A* prefers few bends, then length.
_TURN_PENALTY = 5000.0
# Dot product below this (~32°) counts as a turn; soft highway arcs stay straight.
_TURN_DOT_THRESHOLD = 0.85


def _is_turn(prev_pos: Vec3, curr_pos: Vec3, next_pos: Vec3) -> bool:
    """True when the heading change at ``curr_pos`` is a real corner, not a bend."""
    ax = curr_pos.x - prev_pos.x
    ay = curr_pos.y - prev_pos.y
    bx = next_pos.x - curr_pos.x
    by = next_pos.y - curr_pos.y
    la = math.hypot(ax, ay)
    lb = math.hypot(bx, by)
    if la < 1e-6 or lb < 1e-6:
        return False
    dot = (ax * bx + ay * by) / (la * lb)
    return dot < _TURN_DOT_THRESHOLD


def _step_cost(
    graph: RoadGraph,
    prev_id: str | None,
    current_id: str,
    neighbor_id: str,
    edge_cost: float,
) -> float:
    """Edge length plus a heavy penalty when ``current_id`` is a turning corner."""
    cost = edge_cost
    if prev_id is not None and _is_turn(
        graph.nodes[prev_id], graph.nodes[current_id], graph.nodes[neighbor_id]
    ):
        cost += _TURN_PENALTY
    return cost


def find_path_astar(graph: RoadGraph, start_id: str, goal_id: str) -> list[str]:
    """A* path that prefers fewer turns, then shorter distance.

    Search state is ``(node, prev)`` so arrival heading is known when scoring
    the next corner. Turn cost dominates length so grid routes favor long
    straight runs (typically one bend) over stair-step zigzags. Empty list
    means no path / missing nodes.
    """
    if start_id not in graph.nodes or goal_id not in graph.nodes:
        return []
    if start_id == goal_id:
        return [start_id]

    goal_pos = graph.nodes[goal_id]
    # State: (node_id, prev_id). prev_id is None only at the start.
    start_state = (start_id, None)
    # (f_score, tie_breaker, node_id, prev_id)
    open_heap: list[tuple[float, int, str, str | None]] = []
    tie = 0
    g_score: dict[tuple[str, str | None], float] = {start_state: 0.0}
    came_from: dict[tuple[str, str | None], tuple[str, str | None]] = {}
    closed: set[tuple[str, str | None]] = set()

    h0 = _xy_distance(graph.nodes[start_id], goal_pos)
    heapq.heappush(open_heap, (h0, tie, start_id, None))

    while open_heap:
        _, _, current, prev = heapq.heappop(open_heap)
        state = (current, prev)
        if state in closed:
            continue
        if current == goal_id:
            return _reconstruct_turn_aware(came_from, state)
        closed.add(state)

        for neighbor, edge_cost in graph.neighbors(current):
            if neighbor == prev:
                continue
            nstate = (neighbor, current)
            if nstate in closed:
                continue
            tentative = g_score[state] + _step_cost(
                graph, prev, current, neighbor, edge_cost
            )
            if tentative >= g_score.get(nstate, float("inf")):
                continue
            came_from[nstate] = state
            g_score[nstate] = tentative
            f = tentative + _xy_distance(graph.nodes[neighbor], goal_pos)
            tie += 1
            heapq.heappush(open_heap, (f, tie, neighbor, current))

    return []


def find_path_dijkstra(
    graph: RoadGraph, start_id: str, goal_id: str
) -> list[str]:
    """Dijkstra fallback with the same fewest-turns-then-shortest cost."""
    if start_id not in graph.nodes or goal_id not in graph.nodes:
        return []
    if start_id == goal_id:
        return [start_id]

    start_state = (start_id, None)
    open_heap: list[tuple[float, int, str, str | None]] = []
    tie = 0
    dist: dict[tuple[str, str | None], float] = {start_state: 0.0}
    came_from: dict[tuple[str, str | None], tuple[str, str | None]] = {}
    heapq.heappush(open_heap, (0.0, tie, start_id, None))

    while open_heap:
        d, _, current, prev = heapq.heappop(open_heap)
        state = (current, prev)
        if current == goal_id:
            return _reconstruct_turn_aware(came_from, state)
        if d > dist.get(state, float("inf")):
            continue
        for neighbor, edge_cost in graph.neighbors(current):
            if neighbor == prev:
                continue
            nstate = (neighbor, current)
            nd = d + _step_cost(graph, prev, current, neighbor, edge_cost)
            if nd < dist.get(nstate, float("inf")):
                dist[nstate] = nd
                came_from[nstate] = state
                tie += 1
                heapq.heappush(open_heap, (nd, tie, neighbor, current))
    return []


def _reconstruct_turn_aware(
    came_from: dict[tuple[str, str | None], tuple[str, str | None]],
    state: tuple[str, str | None],
) -> list[str]:
    path = [state[0]]
    while state in came_from:
        state = came_from[state]
        path.append(state[0])
    path.reverse()
    return path


def _reconstruct(came_from: dict[str, str], current: str) -> list[str]:
    """Legacy parent-map walk (kept for any call sites / demos)."""
    path = [current]
    while current in came_from:
        current = came_from[current]
        path.append(current)
    path.reverse()
    return path


# ---------------------------------------------------------------------------
# Navigation logic
# ---------------------------------------------------------------------------


@dataclass
class RouteState:
    """Live GPS route: remaining intersection waypoints + final destination."""

    node_ids: list[str]
    waypoints: list[Vec3]
    destination: Vec3
    index: int = 0  # index into waypoints of the *next* target
    arrived: bool = False


class Navigator:
    """Snap taxi/destination to the road graph and keep the route live.

    Call ``set_destination`` when a fare is accepted, then ``update`` each
    frame with the taxi's world position. ``update`` advances along the
    locked route and only replans when the taxi leaves the active corridor
    (missed turns, wrong streets, U-turns) — not every frame.
    """

    def __init__(
        self,
        graph: RoadGraph,
        *,
        arrival_radius: float = 3.0,
        replan_radius: float = 14.0,
        use_astar: bool = True,
    ) -> None:
        self.graph = graph
        self.arrival_radius = arrival_radius
        self.replan_radius = replan_radius
        self.use_astar = use_astar
        self._route: RouteState | None = None
        # Bumps when the waypoint chain changes so visuals can skip redraws.
        self._route_version = 0

    @property
    def active(self) -> bool:
        return self._route is not None and not self._route.arrived

    @property
    def arrived(self) -> bool:
        return self._route is not None and self._route.arrived

    @property
    def next_waypoint(self) -> Vec3 | None:
        route = self._route
        if route is None or route.arrived:
            return None
        if route.index >= len(route.waypoints):
            return None
        return route.waypoints[route.index]

    @property
    def remaining_waypoints(self) -> list[Vec3]:
        route = self._route
        if route is None or route.arrived:
            return []
        return list(route.waypoints[route.index :])

    @property
    def full_path(self) -> list[Vec3]:
        if self._route is None:
            return []
        return list(self._route.waypoints)

    @property
    def destination(self) -> Vec3 | None:
        if self._route is None:
            return None
        return Vec3(self._route.destination)

    def clear(self) -> None:
        self._route = None
        self._route_version += 1

    @property
    def route_version(self) -> int:
        return self._route_version

    @property
    def route_index(self) -> int:
        route = self._route
        return 0 if route is None else route.index

    def set_destination(self, taxi_pos: Vec3, destination: Vec3) -> list[Vec3]:
        """Plan a road-following route from the taxi to ``destination``.

        Snaps both ends to the road network, runs A*/Dijkstra along
        intersections, then finishes at the destination's road projection so
        the guidance line never cuts through a block.
        """
        start_id = self.graph.nearest_node(taxi_pos)
        goal_on_road = self.graph.closest_point_on_roads(destination)
        goal_id = self.graph.nearest_node(goal_on_road)
        finder = find_path_astar if self.use_astar else find_path_dijkstra
        node_ids = finder(self.graph, start_id, goal_id)
        if not node_ids:
            self._route = None
            self._route_version += 1
            return []

        # Keep the full node chain so the active road segment stays available
        # for centerline snapping even after the taxi leaves the first node.
        waypoints = [Vec3(self.graph.nodes[nid]) for nid in node_ids]
        if _xy_distance(waypoints[-1], goal_on_road) > 0.05:
            waypoints.append(Vec3(goal_on_road))

        index = 0
        while (
            index < len(waypoints)
            and _xy_distance(taxi_pos, waypoints[index]) <= self.arrival_radius
        ):
            index += 1

        self._route = RouteState(
            node_ids=list(node_ids),
            waypoints=waypoints,
            destination=Vec3(goal_on_road),
            index=index,
            arrived=index >= len(waypoints),
        )
        self._route_version += 1
        return self.full_path

    def update(self, taxi_pos: Vec3) -> Vec3 | None:
        """Advance along the route; replan only when the taxi leaves the corridor.

        Missed turns and detours still get a fresh A* path; staying on-route
        only updates the waypoint index (no pathfinding cost per frame).
        """
        route = self._route
        if route is None or route.arrived:
            return None

        # Consume waypoints the taxi has reached.
        while (
            route.index < len(route.waypoints)
            and _xy_distance(taxi_pos, route.waypoints[route.index])
            <= self.arrival_radius
        ):
            route.index += 1
        if route.index >= len(route.waypoints):
            route.arrived = True
            self._route_version += 1
            return None

        if self._off_corridor(taxi_pos, route):
            self.set_destination(taxi_pos, route.destination)
            route = self._route
            if route is None or route.arrived:
                return None

        return route.waypoints[route.index]

    def _off_corridor(self, taxi_pos: Vec3, route: RouteState) -> bool:
        """True when the taxi has left the active road segment by too far."""
        i = route.index
        wps = route.waypoints
        limit2 = self.replan_radius * self.replan_radius
        if i > 0:
            _pt, _t, d2 = _closest_on_segment(taxi_pos, wps[i - 1], wps[i])
            return d2 > limit2
        # First leg: only the upcoming node exists — use distance to it.
        return _xy_distance(taxi_pos, wps[i]) > self.replan_radius * 2.5

    def road_snapped_path(self, taxi_pos: Vec3) -> list[Vec3]:
        """Live polyline from the taxi's road projection to the destination.

        Projects onto the remaining centerline chain (including the previous
        node) so the lead vertex slides continuously through intersections
        instead of jumping when a waypoint is consumed.
        """
        route = self._route
        if route is None or route.arrived:
            return []
        wps = route.waypoints
        i = route.index
        if i >= len(wps):
            return []

        # Keep the prior node so corner approaches stay on the active segment
        # until the taxi has truly moved onto the next leg.
        start_i = max(0, i - 1)
        return snap_to_polyline(taxi_pos, wps[start_i:])


# ---------------------------------------------------------------------------
# Visual guidance
# ---------------------------------------------------------------------------


def _emissive_material(
    rgb: tuple[float, float, float],
    *,
    emission_scale: float = 0.55,
) -> Material:
    r, g, b = rgb
    mat = Material()
    mat.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
    mat.setDiffuse((r, g, b, 1))
    mat.setSpecular((0.35, 0.35, 0.35, 1))
    mat.setShininess(40.0)
    mat.setEmission((r * emission_scale, g * emission_scale, b * emission_scale, 1))
    return mat


class GuidanceVisuals:
    """Glowing ground polyline snapped to road centerlines.

    Attach once to the scene, then call ``update`` every frame with the taxi
    NodePath and the live ``Navigator``. The lead vertex is exponentially
    smoothed so the route slides with the car instead of stepping.
    """

    def __init__(
        self,
        parent: NodePath,
        *,
        line_color: tuple[float, float, float] = (0.2, 0.85, 1.0),
        line_thickness: float = 3.5,
        line_z_lift: float = 0.12,
        # Higher = snappier lead tracking; lower = softer glide.
        smooth_hz: float = 22.0,
    ) -> None:
        self.line_color = line_color
        self.line_thickness = line_thickness
        self.line_z_lift = line_z_lift
        self.smooth_hz = smooth_hz

        self.root = parent.attachNewNode("gps-guidance")
        self._line_holder = self.root.attachNewNode("gps-path-line")
        self._drawn_version = -1
        self._smooth_start: Vec3 | None = None
        self._has_line = False

    def set_line_color(self, rgb: tuple[float, float, float]) -> None:
        """Change the route line tint (e.g. green pickup / orange drop-off)."""
        self.line_color = rgb

    def clear(self) -> None:
        self._line_holder.removeNode()
        self._line_holder = self.root.attachNewNode("gps-path-line")
        self._drawn_version = -1
        self._smooth_start = None
        self._has_line = False

    def update(
        self,
        taxi: NodePath,
        navigator: Navigator,
        *,
        dt: float = 0.0,
    ) -> None:
        """Refresh the ground path from the taxi's current road position."""
        if not navigator.active:
            if self._has_line:
                self.clear()
            return

        points = navigator.road_snapped_path(taxi.getPos())
        if len(points) < 2:
            if self._has_line:
                self.clear()
            return

        target = points[0]
        version = navigator.route_version
        # New fare / replan: snap immediately so the line doesn't lag onto
        # the old corridor for a beat.
        if version != self._drawn_version or self._smooth_start is None:
            self._smooth_start = Vec3(target)
            self._drawn_version = version
        else:
            # Frame-rate independent exponential chase toward the road snap.
            hz = self.smooth_hz
            if hz <= 0.0 or dt <= 0.0:
                self._smooth_start = Vec3(target)
            else:
                alpha = 1.0 - math.exp(-hz * dt)
                s = self._smooth_start
                self._smooth_start = Vec3(
                    s.x + (target.x - s.x) * alpha,
                    s.y + (target.y - s.y) * alpha,
                    s.z + (target.z - s.z) * alpha,
                )

        display = [Vec3(self._smooth_start)]
        for p in points[1:]:
            if _xy_distance(display[-1], p) > 0.05:
                display.append(Vec3(p))
        if len(display) < 2:
            if self._has_line:
                self.clear()
            return

        self._redraw_path(display)
        self._has_line = True

    def _redraw_path(self, points: list[Vec3]) -> None:
        self._line_holder.removeNode()
        self._line_holder = self.root.attachNewNode("gps-path-line")
        if len(points) < 2:
            return

        segs = LineSegs("gps-route")
        segs.setThickness(self.line_thickness)
        r, g, b = self.line_color
        segs.setColor(Vec4(r, g, b, 0.95))

        p0 = points[0]
        segs.moveTo(p0.x, p0.y, p0.z + self.line_z_lift)
        for wp in points[1:]:
            segs.drawTo(wp.x, wp.y, wp.z + self.line_z_lift)

        node = segs.create()
        np = self._line_holder.attachNewNode(node)
        np.setTransparency(TransparencyAttrib.MAlpha)
        np.setLightOff(1)
        # Keep the route visible on top of asphalt as it tracks the taxi.
        np.setBin("fixed", 40)
        np.setDepthWrite(False)
        np.setDepthTest(False)

class FareZone:
    """Glowing ground pad marking a passenger pickup or drop-off spot.

    ``contains`` is true when the taxi is within ``radius`` in the XY plane.
    """

    def __init__(
        self,
        parent: NodePath,
        *,
        kind: str = "pickup",
        radius: float = 4.5,
        color: tuple[float, float, float] | None = None,
    ) -> None:
        if color is None:
            color = (0.2, 0.95, 0.45) if kind == "pickup" else (1.0, 0.4, 0.12)
        self.kind = kind
        self.radius = radius
        self.pos = Vec3(0, 0, 0)

        self.root = parent.attachNewNode(f"fare-zone-{kind}")
        mat = _emissive_material(color, emission_scale=0.75)
        dim = _emissive_material(
            (color[0] * 0.55, color[1] * 0.55, color[2] * 0.55),
            emission_scale=0.35,
        )

        # Wide pad so the zone reads clearly from the chase camera.
        pad_size = radius * 1.55
        pad = box_instance(self.root, pad_size, pad_size, 0.06)
        pad.setPos(0.0, 0.0, 0.03)
        pad.setMaterial(mat, 1)

        # Inner square so it looks like a marked curb bay, not a solid blob.
        inner = box_instance(self.root, pad_size * 0.55, pad_size * 0.55, 0.07)
        inner.setPos(0.0, 0.0, 0.04)
        inner.setMaterial(dim, 1)

        # Beacon pole + flag.
        pole = cylinder_instance(self.root, 0.07, 2.0, 10)
        pole.setPos(0.0, 0.0, 1.05)
        pole.setR(90.0)
        pole.setMaterial(mat, 1)

        flag = box_instance(self.root, 0.7, 0.1, 0.42)
        flag.setPos(0.38, 0.0, 1.85)
        flag.setMaterial(mat, 1)

        # Small roof board: "P" vs "D" silhouette via a second block.
        board = box_instance(self.root, 0.55, 0.12, 0.55)
        board.setPos(0.0, 0.0, 2.25)
        board.setMaterial(mat, 1)
        if kind == "pickup":
            # Vertical bar of a stylized P.
            glyph = box_instance(self.root, 0.12, 0.14, 0.38)
            glyph.setPos(-0.08, 0.0, 2.25)
            glyph.setMaterial(dim, 1)
        else:
            # Vertical bar of a stylized D.
            glyph = box_instance(self.root, 0.12, 0.14, 0.38)
            glyph.setPos(-0.1, 0.0, 2.25)
            glyph.setMaterial(dim, 1)

        self.root.setLightOff(1)
        self.hide()

    def set_pos(self, pos: Vec3) -> None:
        self.pos = Vec3(pos)
        self.root.setPos(self.pos)
        self.root.show()

    def hide(self) -> None:
        self.root.hide()

    def show(self) -> None:
        self.root.show()

    def contains(self, pos: Vec3) -> bool:
        """True when ``pos`` is inside the zone radius (XY only)."""
        return _xy_distance(pos, self.pos) <= self.radius


# Back-compat alias used by older call sites / demos.
class DestinationMarker(FareZone):
    """Orange drop-off marker (alias of ``FareZone``)."""

    def __init__(
        self,
        parent: NodePath,
        *,
        color: tuple[float, float, float] = (1.0, 0.35, 0.15),
    ) -> None:
        super().__init__(parent, kind="dropoff", radius=4.0, color=color)


# Line colors for the two fare legs.
PICKUP_LINE_COLOR = (0.25, 0.95, 0.5)
DROPOFF_LINE_COLOR = (1.0, 0.55, 0.15)


__all__ = [
    "DROPOFF_LINE_COLOR",
    "DestinationMarker",
    "FareZone",
    "GuidanceVisuals",
    "Navigator",
    "PICKUP_LINE_COLOR",
    "RoadGraph",
    "RouteState",
    "attach_highway_loop",
    "attach_outer_roads",
    "city_cruise_node_ids",
    "find_path_astar",
    "find_path_dijkstra",
    "is_city_cruise_node",
    "make_graph_from_centers",
    "make_grid_graph",
    "snap_to_polyline",
]
