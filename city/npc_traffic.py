"""Kinematic NPC cars that cruise the GPS road graph."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import NodePath, Vec3

from city.car import make_npc_car, npc_headlight_material
from city.gps import RoadGraph, find_path_astar

_NPC_COLOURS: tuple[tuple[float, float, float], ...] = (
    (0.75, 0.2, 0.18),
    (0.18, 0.32, 0.62),
    (0.92, 0.92, 0.9),
    (0.12, 0.12, 0.14),
    (0.2, 0.55, 0.35),
    (0.55, 0.3, 0.55),
    (0.85, 0.55, 0.15),
    (0.35, 0.55, 0.7),
    (0.6, 0.15, 0.2),
    (0.45, 0.45, 0.42),
)

_MIN_GOAL_DIST = 55.0
_REPLANS_PER_FRAME = 2
_LANE_OFFSET = 0.38


@dataclass
class NpcCar:
    node: NodePath
    speed: float
    lane: float
    path: list[Vec3] = field(default_factory=list)
    path_nodes: list[str] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    needs_replan: bool = False


class NpcTraffic:
    """Fleet of simplified cars following A* routes on ``RoadGraph``."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        count: int = 14,
        surface_z: float = 0.0,
        seed: int = 7,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("npc-traffic")
        self._node_ids = list(graph.nodes.keys())
        self.cars: list[NpcCar] = []
        self.headlight_material = npc_headlight_material()

        n = max(0, min(count, len(self._node_ids)))
        for i in range(n):
            colour = _NPC_COLOURS[i % len(_NPC_COLOURS)]
            mesh = make_npc_car(self._root, colour=colour)
            lane = _LANE_OFFSET if (i % 2 == 0) else -_LANE_OFFSET
            speed = self._rng.uniform(9.5, 14.5)
            car = NpcCar(node=mesh, speed=speed, lane=lane, needs_replan=True)
            self.cars.append(car)
            self._assign_route(car)
            self._place(car)

    def update(self, dt: float) -> None:
        if dt <= 0.0 or not self.cars:
            return
        replans = 0
        for car in self.cars:
            if car.needs_replan or len(car.path) < 2:
                if replans < _REPLANS_PER_FRAME:
                    self._assign_route(car)
                    replans += 1
                continue
            self._advance(car, dt)

    def soft_push_player(
        self,
        x: float,
        y: float,
        radius: float,
    ) -> tuple[float, float]:
        """Nudge the player out of overlapping NPC circles (NPCs stay on path)."""
        r2 = (radius * 2.0) ** 2
        for car in self.cars:
            cx = car.node.getX()
            cy = car.node.getY()
            dx = x - cx
            dy = y - cy
            d2 = dx * dx + dy * dy
            if d2 >= r2 or d2 < 1e-8:
                continue
            d = math.sqrt(d2)
            overlap = radius * 2.0 - d
            x += (dx / d) * overlap
            y += (dy / d) * overlap
        return x, y

    def _assign_route(self, car: NpcCar) -> None:
        if not self._node_ids:
            car.needs_replan = True
            return
        if car.path_nodes:
            start_id = car.path_nodes[-1]
        else:
            start_id = self._rng.choice(self._node_ids)

        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            car.needs_replan = True
            return
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            car.needs_replan = True
            return
        points = [Vec3(self._graph.nodes[nid]) for nid in node_path]
        car.path = points
        car.path_nodes = node_path
        car.seg_i = 0
        car.dist = 0.0
        car.needs_replan = False

    def _pick_goal(self, start_id: str) -> str | None:
        start = self._graph.nodes[start_id]
        for _ in range(24):
            goal_id = self._rng.choice(self._node_ids)
            if goal_id == start_id:
                continue
            g = self._graph.nodes[goal_id]
            if math.hypot(g.x - start.x, g.y - start.y) >= _MIN_GOAL_DIST:
                return goal_id
        # Fallback: any other node.
        others = [n for n in self._node_ids if n != start_id]
        return self._rng.choice(others) if others else None

    def _advance(self, car: NpcCar, dt: float) -> None:
        remaining = car.speed * dt
        while remaining > 0.0 and car.seg_i < len(car.path) - 1:
            a = car.path[car.seg_i]
            b = car.path[car.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                car.seg_i += 1
                car.dist = 0.0
                continue
            left = seg_len - car.dist
            if remaining < left:
                car.dist += remaining
                remaining = 0.0
            else:
                remaining -= left
                car.seg_i += 1
                car.dist = 0.0
        if car.seg_i >= len(car.path) - 1:
            car.needs_replan = True
            # Sit on the final node until a new route is assigned.
            end = car.path[-1]
            car.node.setPos(end.x + car.lane, end.y, self._surface_z)
            return
        self._place(car)

    def _place(self, car: NpcCar) -> None:
        if len(car.path) < 2:
            return
        i = min(car.seg_i, len(car.path) - 2)
        a = car.path[i]
        b = car.path[i + 1]
        dx = b.x - a.x
        dy = b.y - a.y
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            px, py = a.x, a.y
            heading = car.node.getH()
        else:
            t = max(0.0, min(1.0, car.dist / seg_len))
            px = a.x + dx * t
            py = a.y + dy * t
            # Perpendicular lane offset (left of travel direction).
            nx = -dy / seg_len
            ny = dx / seg_len
            px += nx * car.lane
            py += ny * car.lane
            # +Y forward → heading 0 faces +Y; atan2(-dx, dy) matches player drive.
            heading = math.degrees(math.atan2(-dx, dy))
        car.node.setPos(px, py, self._surface_z)
        car.node.setH(heading)
