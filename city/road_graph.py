"""Traffic-lane intersection graph for pursuit pathfinding + GPS A* (2× Chicago)."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

from city.mesh import arterial_junctions

# GPS traversal multipliers — prefer expressways / mile arterials over collectors.
COST_EXPRESSWAY = 0.55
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

    # Spatial hash for nearest queries.
    cell = graph._cell
    for n in graph.nodes:
        i = int(math.floor(n.x / cell))
        j = int(math.floor(n.y / cell))
        graph._grid.setdefault((i, j), []).append(n.id)

    return graph
