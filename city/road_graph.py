"""Traffic-lane intersection graph for pursuit pathfinding + GPS A* (2× Chicago)."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

from city.mesh import arterial_junctions

# GPS traversal multipliers — prefer expressways / mile arterials over collectors.
COST_EXPRESSWAY = 0.50
COST_ARTERIAL = 0.80
COST_COLLECTOR = 1.0


@dataclass
class LaneNode:
    id: int
    x: float
    y: float


@dataclass
class LaneEdge:
    a: int
    b: int
    length: float
    expressway: bool = False
    cost_mult: float = COST_COLLECTOR


@dataclass
class RoadSnap:
    """Projection of a world point onto the nearest graph edge."""

    x: float
    y: float
    a: int
    b: int
    t: float  # 0 at node a, 1 at node b
    dist: float


@dataclass
class TrafficLanesGraph:
    """Undirected intersection graph extracted from arterial polylines."""

    nodes: list[LaneNode] = field(default_factory=list)
    edges: list[LaneEdge] = field(default_factory=list)
    # adj: neighbor_id, length, expressway (police-compatible 3-tuple)
    adj: dict[int, list[tuple[int, float, bool]]] = field(default_factory=dict)
    # GPS edge weights keyed by frozenset({a, b}) → traversal cost (length * mult)
    gps_cost: dict[frozenset[int], float] = field(default_factory=dict)
    _cell: float = 5.275
    _grid: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    _edge_grid: dict[tuple[int, int], list[int]] = field(default_factory=dict)

    def neighbors(self, node_id: int) -> list[tuple[int, float, bool]]:
        return self.adj.get(node_id, [])

    def nearest_node(
        self, x: float, y: float, *, max_dist: float = 40.0
    ) -> int | None:
        cell = self._cell
        best_i: int | None = None
        best_d2 = max_dist * max_dist
        if self._grid and cell > 0.0:
            pad = max_dist
            i0 = int(math.floor((x - pad) / cell))
            i1 = int(math.floor((x + pad) / cell))
            j0 = int(math.floor((y - pad) / cell))
            j1 = int(math.floor((y + pad) / cell))
            seen: set[int] = set()
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    for idx in self._grid.get((i, j), ()):
                        if idx in seen:
                            continue
                        seen.add(idx)
                        n = self.nodes[idx]
                        d2 = (n.x - x) * (n.x - x) + (n.y - y) * (n.y - y)
                        if d2 < best_d2:
                            best_d2 = d2
                            best_i = idx
        else:
            for n in self.nodes:
                d2 = (n.x - x) * (n.x - x) + (n.y - y) * (n.y - y)
                if d2 < best_d2:
                    best_d2 = d2
                    best_i = n.id
        return best_i

    def nearest_forward_node(
        self,
        x: float,
        y: float,
        heading_deg: float,
        *,
        max_dist: float = 60.0,
    ) -> int | None:
        """Nearest intersection ahead of the car (fallback: plain nearest)."""
        rad = math.radians(heading_deg)
        fx, fy = math.cos(rad), math.sin(rad)
        cell = self._cell
        best_i: int | None = None
        best_score = 1e18
        pad = max_dist
        candidates: list[int] = []
        if self._grid and cell > 0.0:
            i0 = int(math.floor((x - pad) / cell))
            i1 = int(math.floor((x + pad) / cell))
            j0 = int(math.floor((y - pad) / cell))
            j1 = int(math.floor((y + pad) / cell))
            seen: set[int] = set()
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    for idx in self._grid.get((i, j), ()):
                        if idx not in seen:
                            seen.add(idx)
                            candidates.append(idx)
        else:
            candidates = [n.id for n in self.nodes]

        max_d2 = max_dist * max_dist
        for idx in candidates:
            n = self.nodes[idx]
            dx, dy = n.x - x, n.y - y
            d2 = dx * dx + dy * dy
            if d2 > max_d2 or d2 < 1e-6:
                continue
            along = dx * fx + dy * fy
            if along < -0.35 * math.sqrt(d2):
                continue  # mostly behind the car
            # Prefer forward nodes; slight distance penalty.
            score = d2 - 2.5 * along
            if score < best_score:
                best_score = score
                best_i = idx
        if best_i is not None:
            return best_i
        return self.nearest_node(x, y, max_dist=max_dist)

    def nodes_in_ring(
        self,
        x: float,
        y: float,
        r_min: float,
        r_max: float,
    ) -> list[int]:
        r_min2 = r_min * r_min
        r_max2 = r_max * r_max
        out: list[int] = []
        for n in self.nodes:
            d2 = (n.x - x) * (n.x - x) + (n.y - y) * (n.y - y)
            if r_min2 <= d2 <= r_max2:
                out.append(n.id)
        return out

    def edge_gps_cost(self, a: int, b: int) -> float:
        key = frozenset((a, b))
        cached = self.gps_cost.get(key)
        if cached is not None:
            return cached
        na, nb = self.nodes[a], self.nodes[b]
        return math.hypot(nb.x - na.x, nb.y - na.y)

    def path_cost(self, path: list[int]) -> float:
        if len(path) < 2:
            return 0.0
        total = 0.0
        for i in range(len(path) - 1):
            total += self.edge_gps_cost(path[i], path[i + 1])
        return total

    def nearest_road_point(
        self, x: float, y: float, *, max_dist: float = 40.0
    ) -> RoadSnap | None:
        """Snap (x, y) to the nearest point on any road-graph edge."""
        cell = self._cell
        best: RoadSnap | None = None
        best_d2 = max_dist * max_dist
        edge_ids: list[int]
        if self._edge_grid and cell > 0.0:
            pad = max_dist
            i0 = int(math.floor((x - pad) / cell))
            i1 = int(math.floor((x + pad) / cell))
            j0 = int(math.floor((y - pad) / cell))
            j1 = int(math.floor((y + pad) / cell))
            seen: set[int] = set()
            edge_ids = []
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    for ei in self._edge_grid.get((i, j), ()):
                        if ei not in seen:
                            seen.add(ei)
                            edge_ids.append(ei)
        else:
            edge_ids = list(range(len(self.edges)))

        for ei in edge_ids:
            edge = self.edges[ei]
            na, nb = self.nodes[edge.a], self.nodes[edge.b]
            abx, aby = nb.x - na.x, nb.y - na.y
            ab2 = abx * abx + aby * aby
            if ab2 < 1e-8:
                continue
            t = ((x - na.x) * abx + (y - na.y) * aby) / ab2
            t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
            qx = na.x + abx * t
            qy = na.y + aby * t
            d2 = (qx - x) * (qx - x) + (qy - y) * (qy - y)
            if d2 < best_d2:
                best_d2 = d2
                best = RoadSnap(qx, qy, edge.a, edge.b, t, math.sqrt(d2))
        return best

    def route_polyline(
        self,
        ox: float,
        oy: float,
        dx: float,
        dy: float,
        *,
        heading_deg: float | None = None,
        max_snap: float = 80.0,
    ) -> list[tuple[float, float]] | None:
        """Google-Maps-style path: snap to roads, A* along centerlines.

        Returns world-space polyline following graph edges (never a beeline
        across blocks). ``None`` if either end cannot snap or no path exists.
        """
        origin = self.nearest_road_point(ox, oy, max_dist=max_snap)
        dest = self.nearest_road_point(dx, dy, max_dist=max_snap)
        if origin is None or dest is None:
            return None

        # Candidate terminals: both endpoints of the snapped edges.
        starts = (origin.a, origin.b)
        goals = (dest.a, dest.b)

        # Prefer a forward start node when heading is known.
        if heading_deg is not None:
            fx = math.cos(math.radians(heading_deg))
            fy = math.sin(math.radians(heading_deg))
            scored: list[tuple[float, int]] = []
            for s in starts:
                n = self.nodes[s]
                scored.append(
                    (-((n.x - origin.x) * fx + (n.y - origin.y) * fy), s)
                )
            scored.sort()
            starts = tuple(s for _neg, s in scored)

        best_path: list[int] | None = None
        best_cost = 1e100
        tried: set[tuple[int, int]] = set()
        for s in starts:
            for g in goals:
                key = (s, g)
                if key in tried:
                    continue
                tried.add(key)
                path = self.astar(s, g)
                if not path:
                    continue
                cost = (
                    self.path_cost(path)
                    + math.hypot(
                        self.nodes[s].x - origin.x, self.nodes[s].y - origin.y
                    )
                    + math.hypot(
                        self.nodes[g].x - dest.x, self.nodes[g].y - dest.y
                    )
                )
                if cost < best_cost:
                    best_cost = cost
                    best_path = path

        if best_path is None:
            return None

        # Assemble centerline polyline: origin snap → nodes → dest snap.
        pts: list[tuple[float, float]] = [(origin.x, origin.y)]
        for nid in best_path:
            n = self.nodes[nid]
            px, py = n.x, n.y
            if math.hypot(px - pts[-1][0], py - pts[-1][1]) > 0.05:
                pts.append((px, py))

        if math.hypot(dest.x - pts[-1][0], dest.y - pts[-1][1]) > 0.05:
            pts.append((dest.x, dest.y))

        # Drop tiny wobbles / duplicates.
        cleaned: list[tuple[float, float]] = [pts[0]]
        for p in pts[1:]:
            if math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > 0.08:
                cleaned.append(p)
        return cleaned if len(cleaned) >= 2 else None

    def astar(self, start: int, goal: int) -> list[int] | None:
        """Weighted A* shortest path (node id list inclusive). None if unreachable."""
        if start == goal:
            return [start]
        if start < 0 or goal < 0 or start >= len(self.nodes) or goal >= len(self.nodes):
            return None

        gx = self.nodes[goal].x
        gy = self.nodes[goal].y

        def h(nid: int) -> float:
            n = self.nodes[nid]
            # Admissible: straight-line at cheapest expressway rate.
            return math.hypot(n.x - gx, n.y - gy) * COST_EXPRESSWAY

        open_heap: list[tuple[float, int, float]] = []  # f, id, g
        heapq.heappush(open_heap, (h(start), start, 0.0))
        came: dict[int, int] = {}
        g_score: dict[int, float] = {start: 0.0}
        closed: set[int] = set()

        while open_heap:
            _f, current, g_cur = heapq.heappop(open_heap)
            if current in closed:
                continue
            if current == goal:
                path = [current]
                while current in came:
                    current = came[current]
                    path.append(current)
                path.reverse()
                return path
            closed.add(current)
            for nbr, _length, _ex in self.adj.get(current, ()):
                if nbr in closed:
                    continue
                tentative = g_cur + self.edge_gps_cost(current, nbr)
                prev = g_score.get(nbr)
                if prev is not None and tentative >= prev:
                    continue
                came[nbr] = current
                g_score[nbr] = tentative
                heapq.heappush(open_heap, (tentative + h(nbr), nbr, tentative))
        return None


def _quantize(x: float, y: float, step: float = 0.5) -> tuple[float, float]:
    return (round(x / step) * step, round(y / step) * step)


def _layer_cost(layer: str) -> tuple[bool, float]:
    if layer == "expressway":
        return True, COST_EXPRESSWAY
    if layer == "arterial":
        return False, COST_ARTERIAL
    return False, COST_COLLECTOR


def build_traffic_lanes_graph(
    arterials: list[dict],
    *,
    layers: tuple[str, ...] = ("arterial", "collector", "expressway"),
    merge: float = 1.25,
) -> TrafficLanesGraph:
    """Build ``traffic_lanes_graph`` from highway arterial polylines + junctions."""
    routes = [a for a in arterials if str(a.get("layer", "arterial")) in layers]
    graph = TrafficLanesGraph()
    key_to_id: dict[tuple[float, float], int] = {}
    snap_cell = max(merge, 0.5)
    snap_grid: dict[tuple[int, int], list[tuple[tuple[float, float], int]]] = {}

    def ensure_node(x: float, y: float) -> int:
        key = _quantize(x, y)
        existing = key_to_id.get(key)
        if existing is not None:
            return existing
        nid = len(graph.nodes)
        graph.nodes.append(LaneNode(nid, key[0], key[1]))
        key_to_id[key] = nid
        gi = int(math.floor(key[0] / snap_cell))
        gj = int(math.floor(key[1] / snap_cell))
        snap_grid.setdefault((gi, gj), []).append((key, nid))
        return nid

    def snap_node(x: float, y: float) -> int:
        key = _quantize(x, y)
        existing = key_to_id.get(key)
        if existing is not None:
            return existing
        # Nearby junction within merge radius (spatial hash, not O(n)).
        best_d2 = merge * merge
        best_id: int | None = None
        gi = int(math.floor(key[0] / snap_cell))
        gj = int(math.floor(key[1] / snap_cell))
        for ii in range(gi - 1, gi + 2):
            for jj in range(gj - 1, gj + 2):
                for jkey, jid in snap_grid.get((ii, jj), ()):
                    d2 = (jkey[0] - key[0]) ** 2 + (jkey[1] - key[1]) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best_id = jid
        if best_id is not None:
            return best_id
        return ensure_node(x, y)

    # Seed with detected junctions so crossings share a node.
    for junc in arterial_junctions(routes, merge=merge):
        ensure_node(float(junc["x"]), float(junc["y"]))

    linked: set[tuple[int, int]] = set()

    def link(a: int, b: int, *, expressway: bool, cost_mult: float) -> None:
        if a == b:
            return
        edge = (a, b) if a < b else (b, a)
        if edge in linked:
            # Prefer cheaper GPS weight if the same geometric edge reappears.
            key = frozenset((a, b))
            na, nb = graph.nodes[a], graph.nodes[b]
            length = math.hypot(nb.x - na.x, nb.y - na.y)
            new_cost = length * cost_mult
            old = graph.gps_cost.get(key)
            if old is None or new_cost < old:
                graph.gps_cost[key] = new_cost
            return
        linked.add(edge)
        na, nb = graph.nodes[a], graph.nodes[b]
        length = math.hypot(nb.x - na.x, nb.y - na.y)
        if length < 0.05:
            return
        graph.edges.append(
            LaneEdge(a, b, length, expressway=expressway, cost_mult=cost_mult)
        )
        graph.adj.setdefault(a, []).append((b, length, expressway))
        graph.adj.setdefault(b, []).append((a, length, expressway))
        graph.gps_cost[frozenset((a, b))] = length * cost_mult

    for route in routes:
        pts = list(route.get("points") or ())
        if len(pts) < 2:
            continue
        layer = str(route.get("layer", "arterial"))
        expressway, cost_mult = _layer_cost(layer)
        snapped: list[int] = []
        for px, py in pts:
            nid = snap_node(float(px), float(py))
            if not snapped or snapped[-1] != nid:
                snapped.append(nid)
        for i in range(len(snapped) - 1):
            link(snapped[i], snapped[i + 1], expressway=expressway, cost_mult=cost_mult)

    # Arterials are often 2-point city-spanning polylines. Junction seeds would
    # stay degree-0 on those spans, so A* could never turn at a crossing.
    # Split every edge through nodes that lie on the segment.
    _stitch_edges_through_nodes(graph, tol=max(merge, 1.5))

    # Spatial hash for nearest node / edge queries.
    cell = graph._cell
    for n in graph.nodes:
        i = int(math.floor(n.x / cell))
        j = int(math.floor(n.y / cell))
        graph._grid.setdefault((i, j), []).append(n.id)

    for ei, edge in enumerate(graph.edges):
        na, nb = graph.nodes[edge.a], graph.nodes[edge.b]
        # Stamp every cell the segment covers (axis-aligned bounds is enough
        # at block scale — GPS snap radius covers residual misses).
        i0 = int(math.floor(min(na.x, nb.x) / cell))
        i1 = int(math.floor(max(na.x, nb.x) / cell))
        j0 = int(math.floor(min(na.y, nb.y) / cell))
        j1 = int(math.floor(max(na.y, nb.y) / cell))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                graph._edge_grid.setdefault((i, j), []).append(ei)

    return graph


def _stitch_edges_through_nodes(
    graph: TrafficLanesGraph, *, tol: float = 1.5
) -> None:
    """Split long edges at nodes that lie on them (wire up Chicago crossings)."""
    if not graph.edges or not graph.nodes:
        return

    # Temporary node grid (final _grid is built after stitching).
    cell = max(graph._cell, tol)
    node_grid: dict[tuple[int, int], list[int]] = {}
    for n in graph.nodes:
        i = int(math.floor(n.x / cell))
        j = int(math.floor(n.y / cell))
        node_grid.setdefault((i, j), []).append(n.id)

    old_edges = list(graph.edges)
    graph.edges.clear()
    graph.adj.clear()
    graph.gps_cost.clear()
    linked: set[tuple[int, int]] = set()

    def link(a: int, b: int, *, expressway: bool, cost_mult: float) -> None:
        if a == b:
            return
        edge_key = (a, b) if a < b else (b, a)
        if edge_key in linked:
            key = frozenset((a, b))
            na, nb = graph.nodes[a], graph.nodes[b]
            length = math.hypot(nb.x - na.x, nb.y - na.y)
            new_cost = length * cost_mult
            old = graph.gps_cost.get(key)
            if old is None or new_cost < old:
                graph.gps_cost[key] = new_cost
            return
        linked.add(edge_key)
        na, nb = graph.nodes[a], graph.nodes[b]
        length = math.hypot(nb.x - na.x, nb.y - na.y)
        if length < 0.05:
            return
        graph.edges.append(
            LaneEdge(a, b, length, expressway=expressway, cost_mult=cost_mult)
        )
        graph.adj.setdefault(a, []).append((b, length, expressway))
        graph.adj.setdefault(b, []).append((a, length, expressway))
        graph.gps_cost[frozenset((a, b))] = length * cost_mult

    tol2 = tol * tol
    pad = int(math.ceil(tol / cell)) + 1
    for edge in old_edges:
        a, b = edge.a, edge.b
        na, nb = graph.nodes[a], graph.nodes[b]
        abx, aby = nb.x - na.x, nb.y - na.y
        ab2 = abx * abx + aby * aby
        if ab2 < 1e-8:
            continue
        i0 = int(math.floor(min(na.x, nb.x) / cell)) - pad
        i1 = int(math.floor(max(na.x, nb.x) / cell)) + pad
        j0 = int(math.floor(min(na.y, nb.y) / cell)) - pad
        j1 = int(math.floor(max(na.y, nb.y) / cell)) + pad
        mids: list[tuple[float, int]] = []
        seen: set[int] = {a, b}
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                for nid in node_grid.get((i, j), ()):
                    if nid in seen:
                        continue
                    n = graph.nodes[nid]
                    t = ((n.x - na.x) * abx + (n.y - na.y) * aby) / ab2
                    if t <= 0.02 or t >= 0.98:
                        continue
                    qx = na.x + abx * t
                    qy = na.y + aby * t
                    d2 = (n.x - qx) * (n.x - qx) + (n.y - qy) * (n.y - qy)
                    if d2 <= tol2:
                        seen.add(nid)
                        mids.append((t, nid))
        mids.sort()
        # Drop near-duplicate splitters along the span.
        chain = [a]
        last_t = 0.0
        for t, nid in mids:
            if t - last_t < 0.002:
                continue
            chain.append(nid)
            last_t = t
        chain.append(b)
        for i in range(len(chain) - 1):
            link(
                chain[i],
                chain[i + 1],
                expressway=edge.expressway,
                cost_mult=edge.cost_mult,
            )
