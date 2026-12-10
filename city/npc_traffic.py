"""Kinematic NPC cars that cruise the GPS road graph."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath, Vec3

from city.car import make_npc_car, npc_headlight_material
from city.gps import RoadGraph, find_path_astar
from city.traffic_lights import TrafficLightSystem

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
_REPLANS_PER_FRAME = 5
_LANE_OFFSET = 0.38
# Right-hand traffic: offset to the right of travel (left-of-travel basis → negative).
_DRIVE_LANE = -_LANE_OFFSET

# Drive feel — accel / cornering / look-ahead.
_ACCEL = 7.5
_BRAKE = 16.0
_COAST_BRAKE = 4.0
_MAX_TURN_RATE = 95.0
_LOOK_AHEAD = 5.5
_CORNER_LOOK = 14.0
_CORNER_SPEED_MIN = 4.2
_CORNER_DOT_FULL = 0.98
_CORNER_DOT_SHARP = 0.15

# Car-following (time headway + closing penalty).
_FOLLOW_MIN_GAP = 2.0
_FOLLOW_TIME_GAP = 0.45
_FOLLOW_RANGE = 12.0
_FOLLOW_LATERAL = 0.85  # tighter than opposite-lane spacing (~0.76)
_PLAYER_FOLLOW_LATERAL = 1.35
_FOLLOW_HEADING_TOL = 50.0  # ignore oncoming / cross traffic as "leaders"
_JUNCTION_CLEAR_SPEED = 9.0  # don't crawl through the box
_CONFLICT_HOLD_DIST = 7.5  # wait before entering if cross-traffic is inside
_GREEN_LAUNCH_ACCEL = 14.0
# Road-type cruise bases (scaled by each car's personality).
_CRUISE_LOCAL = 10.0
_CRUISE_ARTERIAL = 13.0
_CRUISE_HIGHWAY = 16.0

# Chain a new leg before the current route runs dry.
_EXTEND_REMAINING = 24.0
_INDICATOR_LOOK = 12.0
_INDICATOR_DOT = 0.72
_BRAKE_LIGHT_EMIT = (0.95, 0.08, 0.04)
_TAIL_IDLE_EMIT = (0.18, 0.02, 0.01)
_INDICATOR_ON = (0.95, 0.55, 0.05)
_INDICATOR_OFF = (0.04, 0.02, 0.0)

_HEADING_BLEND_HZ = 10.0
_FWD_SMOOTH_HZ = 8.0


@dataclass
class NpcCar:
    node: NodePath
    personality: float
    cruise_speed: float
    lane: float
    speed: float = 0.0
    heading: float = 0.0
    fwd_x: float = 0.0
    fwd_y: float = 1.0
    path: list[Vec3] = field(default_factory=list)
    path_nodes: list[str] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    needs_replan: bool = False
    braking: bool = False
    signal_side: int = 0  # -1 left, 0 none, +1 right
    blink_t: float = 0.0
    taillight_mat: Material | None = None
    indicator_left_mat: Material | None = None
    indicator_right_mat: Material | None = None


class NpcTraffic:
    """Fleet of cars that follow A* routes with smooth steering and braking."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        count: int = 14,
        surface_z: float = 0.0,
        seed: int = 7,
        traffic_lights: TrafficLightSystem | None = None,
        arterial_index: int = 7,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._lights = traffic_lights
        self._arterial_index = arterial_index
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("npc-traffic")
        self._node_ids = list(graph.nodes.keys())
        self.cars: list[NpcCar] = []
        self.headlight_material = npc_headlight_material()
        self._player_x = 0.0
        self._player_y = 0.0
        self._player_speed = 0.0
        self._have_player = False

        n = max(0, min(count, len(self._node_ids)))
        for i in range(n):
            colour = _NPC_COLOURS[i % len(_NPC_COLOURS)]
            mesh = make_npc_car(self._root, colour=colour)
            personality = self._rng.uniform(0.88, 1.12)
            cruise = _CRUISE_LOCAL * personality
            car = NpcCar(
                node=mesh,
                personality=personality,
                cruise_speed=cruise,
                speed=cruise * self._rng.uniform(0.5, 0.8),
                lane=_DRIVE_LANE,
                needs_replan=True,
                taillight_mat=mesh.getPythonTag("taillight_material"),
                indicator_left_mat=mesh.getPythonTag("indicator_left_mat"),
                indicator_right_mat=mesh.getPythonTag("indicator_right_mat"),
            )
            self.cars.append(car)
            self._assign_route(car)
            self._place(car, snap_heading=True)
            self._refresh_cruise(car)
            self._apply_lights(car, braking=False, signal_side=0, dt=0.0)

    def update(
        self,
        dt: float,
        *,
        player_x: float | None = None,
        player_y: float | None = None,
        player_speed: float = 0.0,
    ) -> None:
        if dt <= 0.0 or not self.cars:
            return
        self._have_player = player_x is not None and player_y is not None
        if self._have_player:
            self._player_x = float(player_x)
            self._player_y = float(player_y)
            self._player_speed = float(player_speed)

        # Snapshot poses once so following-distance checks stay stable this frame.
        poses = [
            (c.node.getX(), c.node.getY(), c.heading, c.speed) for c in self.cars
        ]

        # Prefer replanning stopped / ending cars first so the fleet keeps moving.
        order = sorted(
            range(len(self.cars)),
            key=lambda i: (
                0
                if self.cars[i].needs_replan or len(self.cars[i].path) < 2
                else 1,
                self._remaining_path(self.cars[i]),
            ),
        )

        replans = 0
        for idx in order:
            car = self.cars[idx]
            if car.needs_replan or len(car.path) < 2:
                if replans < _REPLANS_PER_FRAME:
                    self._assign_route(car)
                    replans += 1
                    if not car.needs_replan and len(car.path) >= 2:
                        self._refresh_cruise(car)
                        self._place(car, snap_heading=False, dt=dt)
                else:
                    car.speed = max(0.0, car.speed - _BRAKE * dt)
                    car.braking = True
                    self._apply_lights(car, braking=True, signal_side=0, dt=dt)
                continue

            # Chain another leg before the path runs out (avoids end-of-route stalls).
            remaining = self._remaining_path(car)
            if remaining < _EXTEND_REMAINING and replans < _REPLANS_PER_FRAME:
                if self._extend_route(car):
                    replans += 1

            self._drive(car, dt, poses, idx)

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

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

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
        if len(points) >= 2:
            px, py = car.node.getX(), car.node.getY()
            a, b = points[0], points[1]
            abx, aby = b.x - a.x, b.y - a.y
            ab_len2 = abx * abx + aby * aby
            if ab_len2 > 1e-6:
                ab_len = math.sqrt(ab_len2)
                t = ((px - a.x) * abx + (py - a.y) * aby) / ab_len2
                car.dist = max(0.0, min(ab_len * 0.95, t * ab_len))
        car.lane = _DRIVE_LANE
        car.needs_replan = False

    def _extend_route(self, car: NpcCar) -> bool:
        """Append another A* leg so the car never sits waiting at a dead end."""
        if not car.path_nodes:
            return False
        start_id = car.path_nodes[-1]
        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            return False
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            return False
        # First node duplicates the current end.
        for nid in node_path[1:]:
            car.path_nodes.append(nid)
            car.path.append(Vec3(self._graph.nodes[nid]))
        return True

    def _pick_goal(self, start_id: str) -> str | None:
        start = self._graph.nodes[start_id]
        for _ in range(24):
            goal_id = self._rng.choice(self._node_ids)
            if goal_id == start_id:
                continue
            g = self._graph.nodes[goal_id]
            if math.hypot(g.x - start.x, g.y - start.y) >= _MIN_GOAL_DIST:
                return goal_id
        others = [n for n in self._node_ids if n != start_id]
        return self._rng.choice(others) if others else None

    # ------------------------------------------------------------------
    # Drive
    # ------------------------------------------------------------------

    def _drive(
        self,
        car: NpcCar,
        dt: float,
        poses: list[tuple[float, float, float, float]],
        index: int,
    ) -> None:
        self._refresh_cruise(car)
        in_box = self._junction_containing(car.node.getX(), car.node.getY())
        corner_cap = self._corner_speed_cap(car)
        # Once inside a signalized box, keep moving — crawling mid-cross causes piles.
        if in_box is not None:
            corner_cap = max(corner_cap, _JUNCTION_CLEAR_SPEED)

        follow_cap = self._follow_speed_cap(car, poses, index)
        signal_cap = self._signal_speed_cap(car)
        end_cap = self._path_end_speed_cap(car)
        target = min(car.cruise_speed, corner_cap, follow_cap, end_cap)
        if signal_cap is not None:
            target = min(target, signal_cap)

        # Hold at the stop line while conflicting traffic clears the box.
        if in_box is None and self._conflict_hold(car, poses, index):
            target = 0.0

        prev_speed = car.speed
        if car.speed < target:
            # Punchier launch when a queue gets a green / gap opens.
            accel = _ACCEL
            if target >= car.cruise_speed * 0.55 and car.speed < 3.0:
                accel = _GREEN_LAUNCH_ACCEL
            car.speed = min(target, car.speed + accel * dt)
            car.braking = False
        elif car.speed > target:
            brake = _BRAKE if target < car.speed - 0.8 else _COAST_BRAKE
            car.speed = max(target, car.speed - brake * dt)
            car.braking = car.speed < prev_speed - 0.05 or target < prev_speed - 1.0
        else:
            car.braking = False

        signal_side = self._upcoming_turn_side(car)
        car.signal_side = signal_side
        car.blink_t += dt

        self._advance(car, car.speed * dt)
        if car.needs_replan:
            self._apply_lights(car, braking=True, signal_side=0, dt=dt)
            return
        self._place(car, snap_heading=False, dt=dt)
        self._apply_lights(car, braking=car.braking, signal_side=signal_side, dt=dt)

    def _refresh_cruise(self, car: NpcCar) -> None:
        kind = self._road_kind(car)
        base = _CRUISE_LOCAL
        if kind == "arterial":
            base = _CRUISE_ARTERIAL
        elif kind == "highway":
            base = _CRUISE_HIGHWAY
        car.cruise_speed = base * car.personality

    def _road_kind(self, car: NpcCar) -> str:
        if not car.path_nodes:
            return "local"
        i = min(max(car.seg_i, 0), len(car.path_nodes) - 1)
        nid = car.path_nodes[i]
        if nid.startswith("hwy"):
            return "highway"
        parsed = _parse_grid_indices(nid)
        if parsed is not None:
            iy, ix = parsed
            if iy == self._arterial_index or ix == self._arterial_index:
                return "arterial"
        return "local"

    def _signal_speed_cap(self, car: NpcCar) -> float | None:
        if self._lights is None:
            return None
        return self._lights.signal_speed_cap(
            car.node.getX(),
            car.node.getY(),
            car.heading,
            car.speed,
        )

    def _junction_containing(self, x: float, y: float):
        if self._lights is None:
            return None
        return self._lights.junction_containing(x, y)

    def _conflict_hold(
        self,
        car: NpcCar,
        poses: list[tuple[float, float, float, float]],
        index: int,
    ) -> bool:
        """Wait before entering if cross-traffic is still inside the junction."""
        if self._lights is None:
            return False
        approach = self._lights.approaching_junction(
            car.node.getX(),
            car.node.getY(),
            car.heading,
            max_dist=_CONFLICT_HOLD_DIST,
        )
        if approach is None:
            return False
        junction, dist_to_line = approach
        # Already committed past the line — clear even if others linger.
        if dist_to_line < 0.4:
            return False
        # On a hard red we already stop via signal_cap; conflict hold is for green.
        axis = _heading_axis(car.heading)
        if self._lights.is_red_for_axis(axis):
            return False

        for j, (ox, oy, oh, _ospeed) in enumerate(poses):
            if j == index:
                continue
            if self._lights.junction_containing(ox, oy, pad=0.5) is not junction:
                continue
            other_axis = _heading_axis(oh)
            if other_axis != axis:
                return True
        return False

    def _corner_speed_cap(self, car: NpcCar) -> float:
        """Slow before bends by scanning look-ahead curvature along the route."""
        worst_dot = 1.0
        traveled = 0.0
        i = car.seg_i
        dist = car.dist
        prev_dx: float | None = None
        prev_dy: float | None = None

        while i < len(car.path) - 1 and traveled < _CORNER_LOOK:
            a = car.path[i]
            b = car.path[i + 1]
            dx = b.x - a.x
            dy = b.y - a.y
            seg_len = math.hypot(dx, dy)
            if seg_len < 1e-4:
                i += 1
                dist = 0.0
                continue
            if prev_dx is not None:
                inv = 1.0 / (seg_len * math.hypot(prev_dx, prev_dy) + 1e-9)
                corner_dist = max(0.0, traveled)
                weight = 1.0 - 0.45 * (corner_dist / _CORNER_LOOK)
                dot = (prev_dx * dx + prev_dy * dy) * inv
                worst_dot = min(worst_dot, 1.0 - (1.0 - dot) * weight)
            prev_dx, prev_dy = dx, dy
            left = seg_len - dist
            traveled += left
            i += 1
            dist = 0.0

        if worst_dot >= _CORNER_DOT_FULL:
            return car.cruise_speed
        if worst_dot <= _CORNER_DOT_SHARP:
            return _CORNER_SPEED_MIN
        t = (worst_dot - _CORNER_DOT_SHARP) / (
            _CORNER_DOT_FULL - _CORNER_DOT_SHARP
        )
        return _CORNER_SPEED_MIN + (car.cruise_speed - _CORNER_SPEED_MIN) * t

    def _path_end_speed_cap(self, car: NpcCar) -> float:
        """Mild ease only when a route truly cannot be extended yet."""
        remaining = self._remaining_path(car)
        if remaining > 8.0:
            return car.cruise_speed
        if remaining < 1.0:
            return _CORNER_SPEED_MIN * 0.5
        return max(_CORNER_SPEED_MIN, car.cruise_speed * (remaining / 8.0))

    def _remaining_path(self, car: NpcCar) -> float:
        if len(car.path) < 2 or car.seg_i >= len(car.path) - 1:
            return 0.0
        remaining = 0.0
        a = car.path[car.seg_i]
        b = car.path[car.seg_i + 1]
        remaining += max(0.0, math.hypot(b.x - a.x, b.y - a.y) - car.dist)
        for i in range(car.seg_i + 1, len(car.path) - 1):
            p0 = car.path[i]
            p1 = car.path[i + 1]
            remaining += math.hypot(p1.x - p0.x, p1.y - p0.y)
        return remaining

    def _follow_speed_cap(
        self,
        car: NpcCar,
        poses: list[tuple[float, float, float, float]],
        index: int,
    ) -> float:
        """IDM-ish gap control vs same-direction traffic ahead (and the taxi)."""
        hx = -math.sin(math.radians(car.heading))
        hy = math.cos(math.radians(car.heading))
        cx = car.node.getX()
        cy = car.node.getY()
        best = car.cruise_speed
        # While clearing a box, don't freeze behind someone who already exited
        # sideways — only hard-stop for a near rear-end in our lane.
        clearing = self._junction_containing(cx, cy) is not None

        def consider(
            ox: float,
            oy: float,
            o_speed: float,
            o_heading: float | None,
            lateral_lim: float,
        ) -> None:
            nonlocal best
            dx = ox - cx
            dy = oy - cy
            ahead = dx * hx + dy * hy
            if ahead < 0.35 or ahead > _FOLLOW_RANGE:
                return
            lateral = abs(-dy * hx + dx * hy)
            if lateral > lateral_lim:
                return
            # Critical: oncoming / cross traffic used to register as "ahead"
            # near intersections (lane spacing < old lateral limit) and freeze queues.
            if o_heading is not None:
                if abs(_angle_delta(car.heading, o_heading)) > _FOLLOW_HEADING_TOL:
                    return
            elif clearing and ahead > _FOLLOW_MIN_GAP * 1.25:
                return

            desired_gap = _FOLLOW_MIN_GAP + max(0.0, car.speed) * _FOLLOW_TIME_GAP
            closing = car.speed - max(0.0, o_speed)
            if closing > 0.5:
                desired_gap += closing * 0.55
            if ahead <= _FOLLOW_MIN_GAP * 0.75:
                best = 0.0
                return
            if ahead >= desired_gap:
                return

            # Tight gap: track leader with a floor so green waves actually move.
            t = (ahead - _FOLLOW_MIN_GAP * 0.75) / max(
                1e-3, desired_gap - _FOLLOW_MIN_GAP * 0.75
            )
            t = max(0.0, min(1.0, t))
            leader = max(0.0, o_speed)
            capped = leader + (car.cruise_speed - leader) * (0.2 + 0.65 * t)
            if closing > 0.0:
                capped = min(capped, max(0.0, leader + 1.0))
            # Queue release: if the car ahead has started rolling, follow suit.
            if leader >= 1.25:
                capped = max(capped, min(car.cruise_speed, leader * 0.9 + 1.0))
            best = min(best, max(0.0, capped))

        for j, (ox, oy, oh, ospeed) in enumerate(poses):
            if j == index:
                continue
            consider(ox, oy, ospeed, oh, _FOLLOW_LATERAL)

        if self._have_player:
            # Player heading unknown here — require them to sit in our lane cone.
            consider(
                self._player_x,
                self._player_y,
                abs(self._player_speed),
                None,
                _PLAYER_FOLLOW_LATERAL,
            )
        return best

    def _upcoming_turn_side(self, car: NpcCar) -> int:
        """-1 / +1 when a corner is coming up within indicator range."""
        traveled = 0.0
        i = car.seg_i
        dist = car.dist
        prev_dx: float | None = None
        prev_dy: float | None = None
        while i < len(car.path) - 1 and traveled < _INDICATOR_LOOK:
            a = car.path[i]
            b = car.path[i + 1]
            dx = b.x - a.x
            dy = b.y - a.y
            seg_len = math.hypot(dx, dy)
            if seg_len < 1e-4:
                i += 1
                dist = 0.0
                continue
            if prev_dx is not None:
                inv = 1.0 / (seg_len * math.hypot(prev_dx, prev_dy) + 1e-9)
                dot = (prev_dx * dx + prev_dy * dy) * inv
                if dot < _INDICATOR_DOT:
                    # Cross product sign: + = left turn in XY with Y-forward feel.
                    cross = prev_dx * dy - prev_dy * dx
                    return -1 if cross > 0.0 else 1
            prev_dx, prev_dy = dx, dy
            left = seg_len - dist
            traveled += left
            i += 1
            dist = 0.0
        return 0

    # ------------------------------------------------------------------
    # Motion / placement
    # ------------------------------------------------------------------

    def _advance(self, car: NpcCar, travel: float) -> None:
        remaining = travel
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
            end = car.path[-1]
            nx = -car.fwd_y * car.lane
            ny = car.fwd_x * car.lane
            car.node.setPos(end.x + nx, end.y + ny, self._surface_z)
            car.speed = max(0.0, car.speed * 0.35)

    def _sample_path_point(self, car: NpcCar, ahead: float) -> Vec3 | None:
        """Point ``ahead`` metres further along the route from the car's progress."""
        if len(car.path) < 2:
            return None
        i = car.seg_i
        dist = car.dist + ahead
        while i < len(car.path) - 1:
            a = car.path[i]
            b = car.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                i += 1
                continue
            if dist <= seg_len:
                t = dist / seg_len
                return Vec3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z)
            dist -= seg_len
            i += 1
        return Vec3(car.path[-1])

    def _centerline_pose(self, car: NpcCar) -> tuple[float, float, float, float]:
        """Return ``(x, y, seg_dx, seg_dy)`` on the current segment centerline."""
        if len(car.path) < 2:
            return car.node.getX(), car.node.getY(), car.fwd_x, car.fwd_y
        i = min(car.seg_i, len(car.path) - 2)
        a = car.path[i]
        b = car.path[i + 1]
        dx = b.x - a.x
        dy = b.y - a.y
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            return a.x, a.y, car.fwd_x, car.fwd_y
        t = max(0.0, min(1.0, car.dist / seg_len))
        return a.x + dx * t, a.y + dy * t, dx / seg_len, dy / seg_len

    def _place(
        self,
        car: NpcCar,
        *,
        snap_heading: bool,
        dt: float = 1.0 / 30.0,
    ) -> None:
        if len(car.path) < 2:
            return
        cx, cy, seg_fx, seg_fy = self._centerline_pose(car)

        look = self._sample_path_point(car, _LOOK_AHEAD)
        if look is not None:
            ldx = look.x - cx
            ldy = look.y - cy
            if ldx * ldx + ldy * ldy > 1e-6:
                desired = math.degrees(math.atan2(-ldx, ldy))
            else:
                desired = math.degrees(math.atan2(-seg_fx, seg_fy))
        else:
            desired = math.degrees(math.atan2(-seg_fx, seg_fy))

        if snap_heading:
            car.heading = desired
            car.fwd_x, car.fwd_y = seg_fx, seg_fy
        else:
            car.heading = _turn_toward(car.heading, desired, _MAX_TURN_RATE * dt)
            blend = 1.0 - math.exp(-_HEADING_BLEND_HZ * dt)
            car.heading = _lerp_angle(car.heading, desired, blend * 0.35)

            fwd_blend = 1.0 - math.exp(-_FWD_SMOOTH_HZ * dt)
            car.fwd_x += (seg_fx - car.fwd_x) * fwd_blend
            car.fwd_y += (seg_fy - car.fwd_y) * fwd_blend
            fl = math.hypot(car.fwd_x, car.fwd_y)
            if fl > 1e-6:
                car.fwd_x /= fl
                car.fwd_y /= fl
            else:
                car.fwd_x, car.fwd_y = seg_fx, seg_fy

        px = cx + (-car.fwd_y) * car.lane
        py = cy + (car.fwd_x) * car.lane
        car.node.setPos(px, py, self._surface_z)
        car.node.setH(car.heading)

    def _apply_lights(
        self,
        car: NpcCar,
        *,
        braking: bool,
        signal_side: int,
        dt: float,
    ) -> None:
        if car.taillight_mat is not None:
            emit = _BRAKE_LIGHT_EMIT if braking else _TAIL_IDLE_EMIT
            car.taillight_mat.setEmission((*emit, 1))

        blink_on = (int(car.blink_t * 2.4) % 2) == 0
        left_on = signal_side < 0 and blink_on
        right_on = signal_side > 0 and blink_on
        if car.indicator_left_mat is not None:
            emit = _INDICATOR_ON if left_on else _INDICATOR_OFF
            car.indicator_left_mat.setEmission((*emit, 1))
        if car.indicator_right_mat is not None:
            emit = _INDICATOR_ON if right_on else _INDICATOR_OFF
            car.indicator_right_mat.setEmission((*emit, 1))


def _parse_grid_indices(node_id: str) -> tuple[int, int] | None:
    if not node_id.startswith("r") or "c" not in node_id:
        return None
    try:
        mid = node_id.index("c")
        return int(node_id[1:mid]), int(node_id[mid + 1 :])
    except ValueError:
        return None


def _heading_axis(heading_deg: float) -> str:
    heading = math.radians(heading_deg)
    fx = -math.sin(heading)
    fy = math.cos(heading)
    return "ns" if abs(fy) >= abs(fx) else "ew"


def _angle_delta(from_deg: float, to_deg: float) -> float:
    return (to_deg - from_deg + 180.0) % 360.0 - 180.0


def _turn_toward(current: float, desired: float, max_step: float) -> float:
    delta = _angle_delta(current, desired)
    if abs(delta) <= max_step:
        return current + delta
    return current + math.copysign(max_step, delta)


def _lerp_angle(a: float, b: float, t: float) -> float:
    return a + _angle_delta(a, b) * max(0.0, min(1.0, t))
