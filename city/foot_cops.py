"""On-foot Free Roam cops: sidewalk patrol, chase, and close-range arrest."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import NodePath, Vec3

from city.collision import CollisionWorld
from city.gps import RoadGraph, find_path_astar
from city.npc_traffic import _fillet_path, _offset_polyline
from city.parked_cars import ParkedCar, resolve_against_parked
from city.pedestrians import (
    _grid_only_graph,
    make_walker,
    update_walker_anim,
)

_SIDEWALK_OFFSET = 1.72
_FILLET_RADIUS = 1.4
_FILLET_SAMPLES = 6
_PATROL_SPEED = 2.15
_CHASE_SPEED = 7.6
_MIN_GOAL_DIST = 28.0
_REPLANS_PER_FRAME = 4
_EXTEND_REMAINING = 10.0
_COLLIDE_RADIUS = 0.22
_MIN_SPAWN_DIST = 36.0
_DESPAWN_DIST = 220.0
_TURN_RATE = 240.0
_ARREST_STOP_DIST = 1.15

# Navy uniform so they read as police next to civilian crowds.
_SHIRT = (0.12, 0.18, 0.38)
_PANTS = (0.08, 0.09, 0.12)
_SKIN_TONES: tuple[tuple[float, float, float], ...] = (
    (0.92, 0.74, 0.58),
    (0.82, 0.62, 0.48),
    (0.55, 0.38, 0.28),
)


def _heading_xy(heading_deg: float) -> tuple[float, float]:
    radians = math.radians(heading_deg)
    return -math.sin(radians), math.cos(radians)


def _angle_delta(from_deg: float, to_deg: float) -> float:
    return (to_deg - from_deg + 180.0) % 360.0 - 180.0


@dataclass
class FootCop:
    node: NodePath
    speed: float = _PATROL_SPEED
    heading: float = 0.0
    side: float = _SIDEWALK_OFFSET
    path: list[Vec3] = field(default_factory=list)
    path_nodes: list[str] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    needs_replan: bool = True
    pause_t: float = 0.0
    chasing: bool = False


class FootCopManager:
    """Small sidewalk fleet that patrols until CrimeWatch flags a suspect."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        count: int = 3,
        max_count: int = 8,
        surface_z: float = 0.0,
        seed: int = 77,
        colliders: CollisionWorld | None = None,
        sidewalk_offset: float = _SIDEWALK_OFFSET,
        bounds: tuple[float, float, float, float] | None = None,
    ) -> None:
        self._surface_z = surface_z
        self._sidewalk = sidewalk_offset
        self._colliders = colliders
        self._bounds = bounds
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("foot-cops")
        self._graph = _grid_only_graph(graph)
        self._node_ids = list(self._graph.nodes.keys())
        self._count = max(0, count)
        self._max_count = max(self._count, max_count)
        self._chase_speed = _CHASE_SPEED
        self.cops: list[FootCop] = []
        self._parked: list[ParkedCar] = []
        self._root.hide()

    def set_parked_cars(self, cars: list[ParkedCar]) -> None:
        self._parked = cars

    def show(self) -> None:
        self._root.show()

    def hide(self) -> None:
        self._root.hide()

    def reset_session(self, player_x: float, player_y: float) -> None:
        """Rebuild the sidewalk fleet for a new Free Roam run."""
        self.clear()
        self.show()
        self._player_spawn = (player_x, player_y)
        self.ensure_count(self._count, player_x, player_y)

    def clear(self) -> None:
        for cop in self.cops:
            cop.node.removeNode()
        self.cops.clear()

    def cop_positions(self) -> list[tuple[float, float]]:
        return [(c.node.getX(), c.node.getY()) for c in self.cops]

    def pursuing_nodes(self) -> list[NodePath]:
        return [cop.node for cop in self.cops if cop.chasing]

    def ensure_count(self, count: int, player_x: float, player_y: float) -> None:
        """Grow or shrink the sidewalk fleet toward ``count``."""
        target = max(0, min(self._max_count, int(count)))
        while len(self.cops) < target:
            if not self._spawn_one(player_x, player_y):
                break
        if len(self.cops) <= target:
            return
        # Drop idle / farthest extras first so nearby chasers stay in the fight.
        while len(self.cops) > target:
            idle = [c for c in self.cops if not c.chasing]
            pool = idle if idle else list(self.cops)
            victim = max(
                pool,
                key=lambda c: math.hypot(
                    c.node.getX() - player_x, c.node.getY() - player_y
                ),
            )
            self.cops.remove(victim)
            victim.node.removeNode()

    def update(
        self,
        dt: float,
        *,
        wanted: bool,
        chase_x: float,
        chase_y: float,
        player_x: float,
        player_y: float,
        chase_count: int = 0,
        wanted_level: int = 0,
    ) -> None:
        if dt <= 0.0:
            return
        target = self._count
        if wanted:
            target = max(self._count, chase_count)
        self.ensure_count(target, player_x, player_y)
        if not self.cops:
            return
        self._chase_speed = _CHASE_SPEED + 0.28 * max(0, wanted_level)
        self._recycle_distant(player_x, player_y)
        responders = self._responders(chase_count if wanted else 0, chase_x, chase_y)
        replans = 0
        for cop in self.cops:
            if cop in responders:
                self._tick_chase(cop, dt, chase_x, chase_y)
                continue
            if cop.chasing:
                cop.chasing = False
                cop.needs_replan = True
                cop.path = []
                cop.path_nodes = []
            if cop.pause_t > 0.0:
                cop.pause_t = max(0.0, cop.pause_t - dt)
                update_walker_anim(
                    cop.node,
                    dt,
                    moving=False,
                    surface_z=self._surface_z,
                )
                continue
            if cop.needs_replan or len(cop.path) < 2:
                if replans < _REPLANS_PER_FRAME:
                    self._assign_route(cop)
                    replans += 1
                update_walker_anim(
                    cop.node,
                    dt,
                    moving=False,
                    surface_z=self._surface_z,
                )
                continue
            remaining = self._remaining_path(cop)
            if remaining < _EXTEND_REMAINING and replans < _REPLANS_PER_FRAME:
                if self._extend_route(cop):
                    replans += 1
            self._step_patrol(cop, dt)

    def soft_push_player(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        cop_radius: float | None = None,
    ) -> tuple[float, float]:
        other_r = _COLLIDE_RADIUS if cop_radius is None else cop_radius
        for cop in self.cops:
            cx = cop.node.getX()
            cy = cop.node.getY()
            dx = x - cx
            dy = y - cy
            d2 = dx * dx + dy * dy
            min_dist = radius + other_r
            if d2 >= min_dist * min_dist or d2 < 1e-8:
                continue
            d = math.sqrt(d2)
            overlap = min_dist - d
            x += (dx / d) * overlap
            y += (dy / d) * overlap
        return x, y

    # ------------------------------------------------------------------
    # Spawn / recycle
    # ------------------------------------------------------------------

    def _spawn_one(self, player_x: float, player_y: float) -> bool:
        if not self._node_ids:
            return False
        mesh = make_walker(
            self._root,
            shirt=_SHIRT,
            pants=_PANTS,
            skin=self._rng.choice(_SKIN_TONES),
        )
        cop = FootCop(
            node=mesh,
            speed=_PATROL_SPEED * self._rng.uniform(0.92, 1.08),
            side=self._rng.choice((-self._sidewalk, self._sidewalk)),
            needs_replan=True,
            pause_t=self._rng.uniform(0.0, 1.2),
        )
        self._place_away_from(cop, player_x, player_y)
        self.cops.append(cop)
        self._assign_route(cop)
        self._snap_to_path(cop)
        return True

    def _responders(
        self, chase_n: int, chase_x: float, chase_y: float
    ) -> list[FootCop]:
        if chase_n <= 0 or not self.cops:
            return []
        ranked = sorted(
            self.cops,
            key=lambda c: math.hypot(
                c.node.getX() - chase_x, c.node.getY() - chase_y
            ),
        )
        return ranked[:chase_n]

    def _place_away_from(self, cop: FootCop, player_x: float, player_y: float) -> None:
        start_id = self._pick_spawn_node(player_x, player_y)
        if start_id is None:
            start_id = self._rng.choice(self._node_ids) if self._node_ids else None
        if start_id is None:
            return
        pos = self._graph.nodes[start_id]
        cop.node.setPos(pos.x, pos.y, self._surface_z)
        cop.path_nodes = [start_id]

    def _pick_spawn_node(self, player_x: float, player_y: float) -> str | None:
        if not self._node_ids:
            return None
        for _ in range(32):
            nid = self._rng.choice(self._node_ids)
            pos = self._graph.nodes[nid]
            if math.hypot(pos.x - player_x, pos.y - player_y) >= _MIN_SPAWN_DIST:
                return nid
        best_id = None
        best_d = -1.0
        for nid in self._node_ids:
            pos = self._graph.nodes[nid]
            d = math.hypot(pos.x - player_x, pos.y - player_y)
            if d > best_d:
                best_d = d
                best_id = nid
        return best_id

    def _recycle_distant(self, player_x: float, player_y: float) -> None:
        for cop in self.cops:
            if cop.chasing:
                continue
            cx = cop.node.getX()
            cy = cop.node.getY()
            if math.hypot(cx - player_x, cy - player_y) <= _DESPAWN_DIST:
                continue
            self._place_away_from(cop, player_x, player_y)
            cop.needs_replan = True
            cop.path = []
            cop.path_nodes = cop.path_nodes[:1]
            self._assign_route(cop)
            self._snap_to_path(cop)

    # ------------------------------------------------------------------
    # Chase / patrol movement
    # ------------------------------------------------------------------

    def _tick_chase(self, cop: FootCop, dt: float, chase_x: float, chase_y: float) -> None:
        cop.chasing = True
        cop.pause_t = 0.0
        x = cop.node.getX()
        y = cop.node.getY()
        dx = chase_x - x
        dy = chase_y - y
        dist = math.hypot(dx, dy)
        desired = math.degrees(math.atan2(-dx, dy)) if dist > 1e-4 else cop.heading
        delta = _angle_delta(cop.heading, desired)
        max_step = _TURN_RATE * dt
        if abs(delta) <= max_step:
            cop.heading = desired
        else:
            cop.heading = (cop.heading + math.copysign(max_step, delta)) % 360.0

        speed = 0.0 if dist <= _ARREST_STOP_DIST else self._chase_speed
        hx, hy = _heading_xy(cop.heading)
        nx = x + hx * speed * dt
        ny = y + hy * speed * dt
        nx, ny = self._resolve_body(nx, ny)
        cop.node.setPos(nx, ny, self._surface_z)
        cop.node.setH(cop.heading)
        update_walker_anim(
            cop.node,
            dt,
            moving=speed > 0.2,
            surface_z=self._surface_z,
            speed_scale=1.45,
        )

    def _resolve_body(self, x: float, y: float) -> tuple[float, float]:
        if self._colliders is not None:
            x, y, _ = self._colliders.resolve_circle(x, y, _COLLIDE_RADIUS)
        if self._parked:
            x, y, _ = resolve_against_parked(x, y, _COLLIDE_RADIUS, self._parked)
        if self._bounds is not None:
            x_lo, x_hi, y_lo, y_hi = self._bounds
            x = max(x_lo, min(x_hi, x))
            y = max(y_lo, min(y_hi, y))
        return x, y

    def _step_patrol(self, cop: FootCop, dt: float) -> None:
        travel = cop.speed * dt
        self._advance(cop, travel)
        if len(cop.path) < 2:
            cop.needs_replan = True
            update_walker_anim(
                cop.node,
                dt,
                moving=False,
                surface_z=self._surface_z,
            )
            return
        x, y, heading, moving = self._path_pose(cop)
        cop.heading = heading
        cop.node.setPos(x, y, self._surface_z)
        cop.node.setH(heading)
        update_walker_anim(
            cop.node,
            dt,
            moving=moving,
            surface_z=self._surface_z,
        )

    def _assign_route(self, cop: FootCop) -> None:
        if not self._node_ids:
            cop.needs_replan = True
            return
        if cop.path_nodes:
            start_id = cop.path_nodes[-1]
            if start_id not in self._graph.nodes:
                start_id = self._graph.nearest_node(cop.node.getPos())
        else:
            start_id = self._graph.nearest_node(cop.node.getPos())
        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            cop.needs_replan = True
            return
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            cop.needs_replan = True
            return
        cop.path_nodes = node_path
        cop.side = self._rng.choice((-self._sidewalk, self._sidewalk))
        self._rebuild_path(cop)
        self._project_progress(cop, cop.node.getX(), cop.node.getY())
        cop.needs_replan = False
        if self._rng.random() < 0.12:
            cop.pause_t = self._rng.uniform(0.4, 1.6)

    def _extend_route(self, cop: FootCop) -> bool:
        if not cop.path_nodes:
            return False
        start_id = cop.path_nodes[-1]
        if start_id not in self._graph.nodes:
            return False
        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            return False
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            return False
        s = self._arc_length_progress(cop)
        for nid in node_path[1:]:
            cop.path_nodes.append(nid)
        self._rebuild_path(cop)
        self._set_arc_progress(cop, s)
        return True

    def _rebuild_path(self, cop: FootCop) -> None:
        if len(cop.path_nodes) < 2:
            cop.path = []
            cop.seg_i = 0
            cop.dist = 0.0
            return
        centerline = [Vec3(self._graph.nodes[nid]) for nid in cop.path_nodes]
        filleted = _fillet_path(centerline, _FILLET_RADIUS, _FILLET_SAMPLES)
        cop.path = _offset_polyline(filleted, cop.side)
        if cop.seg_i >= max(0, len(cop.path) - 1):
            cop.seg_i = max(0, len(cop.path) - 2)
            cop.dist = 0.0

    def _pick_goal(self, start_id: str) -> str | None:
        start = self._graph.nodes[start_id]
        for _ in range(28):
            goal_id = self._rng.choice(self._node_ids)
            if goal_id == start_id:
                continue
            g = self._graph.nodes[goal_id]
            if math.hypot(g.x - start.x, g.y - start.y) < _MIN_GOAL_DIST:
                continue
            return goal_id
        others = [n for n in self._node_ids if n != start_id]
        return self._rng.choice(others) if others else None

    def _snap_to_path(self, cop: FootCop) -> None:
        if len(cop.path) < 2:
            return
        x, y, heading, _ = self._path_pose(cop)
        cop.heading = heading
        cop.node.setPos(x, y, self._surface_z)
        cop.node.setH(heading)

    def _advance(self, cop: FootCop, travel: float) -> None:
        if len(cop.path) < 2 or travel <= 0.0:
            return
        left = travel
        while left > 0.0 and cop.seg_i < len(cop.path) - 1:
            a = cop.path[cop.seg_i]
            b = cop.path[cop.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            remain = seg_len - cop.dist
            if remain <= 1e-6:
                cop.seg_i += 1
                cop.dist = 0.0
                continue
            if left < remain:
                cop.dist += left
                left = 0.0
            else:
                left -= remain
                cop.seg_i += 1
                cop.dist = 0.0
        if cop.seg_i >= len(cop.path) - 1:
            cop.needs_replan = True

    def _remaining_path(self, cop: FootCop) -> float:
        if len(cop.path) < 2:
            return 0.0
        remaining = 0.0
        if cop.seg_i < len(cop.path) - 1:
            a = cop.path[cop.seg_i]
            b = cop.path[cop.seg_i + 1]
            remaining += max(0.0, math.hypot(b.x - a.x, b.y - a.y) - cop.dist)
        for i in range(cop.seg_i + 1, len(cop.path) - 1):
            p0 = cop.path[i]
            p1 = cop.path[i + 1]
            remaining += math.hypot(p1.x - p0.x, p1.y - p0.y)
        return remaining

    def _arc_length_progress(self, cop: FootCop) -> float:
        if len(cop.path) < 2:
            return 0.0
        s = cop.dist
        for i in range(cop.seg_i):
            a = cop.path[i]
            b = cop.path[i + 1]
            s += math.hypot(b.x - a.x, b.y - a.y)
        return s

    def _set_arc_progress(self, cop: FootCop, s: float) -> None:
        if len(cop.path) < 2:
            cop.seg_i = 0
            cop.dist = 0.0
            return
        left = max(0.0, s)
        for i in range(len(cop.path) - 1):
            a = cop.path[i]
            b = cop.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if left <= seg_len:
                cop.seg_i = i
                cop.dist = left
                return
            left -= seg_len
        cop.seg_i = len(cop.path) - 2
        cop.dist = 0.0

    def _project_progress(self, cop: FootCop, x: float, y: float) -> None:
        if len(cop.path) < 2:
            return
        best_i = 0
        best_d2 = float("inf")
        best_t = 0.0
        for i in range(len(cop.path) - 1):
            a = cop.path[i]
            b = cop.path[i + 1]
            abx = b.x - a.x
            aby = b.y - a.y
            len2 = abx * abx + aby * aby
            if len2 < 1e-8:
                t = 0.0
                px, py = a.x, a.y
            else:
                t = max(0.0, min(1.0, ((x - a.x) * abx + (y - a.y) * aby) / len2))
                px = a.x + abx * t
                py = a.y + aby * t
            d2 = (x - px) * (x - px) + (y - py) * (y - py)
            if d2 < best_d2:
                best_d2 = d2
                best_i = i
                best_t = t
        cop.seg_i = best_i
        a = cop.path[best_i]
        b = cop.path[best_i + 1]
        cop.dist = best_t * math.hypot(b.x - a.x, b.y - a.y)

    def _path_pose(self, cop: FootCop) -> tuple[float, float, float, bool]:
        if len(cop.path) < 2:
            return cop.node.getX(), cop.node.getY(), cop.node.getH(), False
        i = min(cop.seg_i, len(cop.path) - 2)
        a = cop.path[i]
        b = cop.path[i + 1]
        seg_len = math.hypot(b.x - a.x, b.y - a.y)
        if seg_len < 1e-6:
            return a.x, a.y, cop.node.getH(), False
        t = max(0.0, min(1.0, cop.dist / seg_len))
        x = a.x + (b.x - a.x) * t
        y = a.y + (b.y - a.y) * t
        heading = math.degrees(math.atan2(-(b.x - a.x), b.y - a.y))
        return x, y, heading, True
