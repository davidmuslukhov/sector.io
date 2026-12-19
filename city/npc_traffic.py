"""Kinematic NPC cars that cruise the GPS road graph."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath, Vec3

from city.car import CAR_MESH_SCALE, make_npc_car, npc_headlight_material
from city.collision import CollisionWorld
from city.gps import RoadGraph, city_cruise_node_ids, find_path_astar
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
# Stay near centerline: large lane offsets + wide fillets rake corner buildings
# once sedans are ~human-scaled (see CAR_MESH_SCALE).
_LANE_OFFSET = 0.28
# Right-hand traffic: offset to the right of travel (left-of-travel basis → negative).
_DRIVE_LANE = -_LANE_OFFSET
_NPC_COLLIDE_RADIUS = 0.42 * CAR_MESH_SCALE

# Drive feel — accel / cornering / look-ahead.
_ACCEL = 6.0
_BRAKE = 9.5
_COAST_BRAKE = 2.4
_GREEN_LAUNCH_ACCEL = 7.5
_SPEED_FILTER_HZ = 2.2
_YAW_FILTER_HZ = 6.0  # softens chase-point heading hops
_MAX_STEER_RATE = 95.0  # deg/s
_LOOK_AHEAD_TIME = 0.72
_LOOK_AHEAD_MIN = 3.2
_LOOK_AHEAD_MAX = 9.0
_CORNER_LOOK = 14.0
_CORNER_SPEED_MIN = 3.4
_CORNER_DOT_FULL = 0.985
_CORNER_DOT_SHARP = 0.12
# Tight junction arcs stay in the intersection box; wide fillets (~5m) pass
# through downtown podiums on right turns.
_FILLET_RADIUS = 1.55
_FILLET_SAMPLES = 8
_LATERAL_REJOIN = 1.6
_LATERAL_PULL = 0.25  # soft path rejoin (avoid sliding onto rails)
_LATERAL_SOFT = 0.10  # continuous mild correction while on path
_PATH_TANGENT_BLEND = 0.42  # mix path tangent into pursuit heading

# Car-following (time headway + closing penalty).
_FOLLOW_MIN_GAP = 2.0
_FOLLOW_TIME_GAP = 0.45
_FOLLOW_RANGE = 12.0
_FOLLOW_LATERAL = 0.85  # tighter than opposite-lane spacing (~0.76)
_PLAYER_FOLLOW_LATERAL = 1.35
_PLANE_FOLLOW_LATERAL = 3.2  # wingbox is wide; keep clear on taxiways / roads
_FOLLOW_HEADING_TOL = 50.0  # ignore oncoming / cross traffic as "leaders"
# (x, y, speed, heading_or_None, radius)
Hazard = tuple[float, float, float, float | None, float]
_JUNCTION_CLEAR_SPEED = 9.0  # don't crawl through the box
_CONFLICT_HOLD_DIST = 7.5  # wait before entering if cross-traffic is inside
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


@dataclass
class NpcCar:
    node: NodePath
    personality: float
    cruise_speed: float
    lane: float
    speed: float = 0.0
    speed_cmd: float = 0.0
    heading: float = 0.0
    yaw_rate: float = 0.0  # deg/s, filtered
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
        colliders: CollisionWorld | None = None,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._lights = traffic_lights
        self._colliders = colliders
        self._arterial_index = arterial_index
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("npc-traffic")
        self._node_ids = city_cruise_node_ids(graph)
        self.cars: list[NpcCar] = []
        self.headlight_material = npc_headlight_material()
        self._player_x = 0.0
        self._player_y = 0.0
        self._player_speed = 0.0
        self._player_heading: float | None = None
        self._player_radius = 0.0
        self._have_player = False
        self._hazards: list[Hazard] = []

        n = max(0, min(count, len(self._node_ids)))
        for i in range(n):
            colour = _NPC_COLOURS[i % len(_NPC_COLOURS)]
            mesh = make_npc_car(self._root, colour=colour)
            personality = self._rng.uniform(0.88, 1.12)
            cruise = _CRUISE_LOCAL * personality
            speed0 = cruise * self._rng.uniform(0.5, 0.8)
            car = NpcCar(
                node=mesh,
                personality=personality,
                cruise_speed=cruise,
                speed=speed0,
                speed_cmd=speed0,
                lane=_DRIVE_LANE,
                needs_replan=True,
                taillight_mat=mesh.getPythonTag("taillight_material"),
                indicator_left_mat=mesh.getPythonTag("indicator_left_mat"),
                indicator_right_mat=mesh.getPythonTag("indicator_right_mat"),
            )
            self.cars.append(car)
            self._assign_route(car)
            self._snap_to_path(car)
            self._refresh_cruise(car)
            self._apply_lights(car, braking=False, signal_side=0, dt=0.0)

    def update(
        self,
        dt: float,
        *,
        player_x: float | None = None,
        player_y: float | None = None,
        player_speed: float = 0.0,
        player_heading: float | None = None,
        player_radius: float = 0.0,
        hazards: list[Hazard] | None = None,
    ) -> None:
        if dt <= 0.0 or not self.cars:
            return
        self._have_player = player_x is not None and player_y is not None
        if self._have_player:
            self._player_x = float(player_x)
            self._player_y = float(player_y)
            self._player_speed = float(player_speed)
            self._player_heading = player_heading
            self._player_radius = max(0.0, float(player_radius))
        else:
            self._player_heading = None
            self._player_radius = 0.0
        self._hazards = list(hazards) if hazards else []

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
                        self._snap_to_path(car)
                else:
                    car.speed = max(0.0, car.speed - _BRAKE * dt)
                    car.speed_cmd = car.speed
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
        *,
        npc_radius: float | None = None,
    ) -> tuple[float, float]:
        """Nudge the player out of overlapping NPC circles (NPCs stay on path)."""
        other_r = radius if npc_radius is None else npc_radius
        for car in self.cars:
            cx = car.node.getX()
            cy = car.node.getY()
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
        car.path_nodes = node_path
        car.lane = _DRIVE_LANE
        self._rebuild_drive_path(car)
        self._project_progress(car, car.node.getX(), car.node.getY())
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
        s = self._arc_length_progress(car)
        for nid in node_path[1:]:
            car.path_nodes.append(nid)
        self._rebuild_drive_path(car)
        self._set_arc_progress(car, s)
        return True

    def _rebuild_drive_path(self, car: NpcCar) -> None:
        """Centerline from graph nodes → fillet corners → bake lane offset."""
        if len(car.path_nodes) < 2:
            car.path = []
            car.seg_i = 0
            car.dist = 0.0
            return
        centerline = [Vec3(self._graph.nodes[nid]) for nid in car.path_nodes]
        filleted = _fillet_path(centerline, _FILLET_RADIUS, _FILLET_SAMPLES)
        car.path = _offset_polyline(filleted, car.lane)
        if car.seg_i >= max(0, len(car.path) - 1):
            car.seg_i = max(0, len(car.path) - 2)
            car.dist = 0.0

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

        # Soft desired-speed filter so lights / follow don't slam the throttle.
        blend = 1.0 - math.exp(-_SPEED_FILTER_HZ * dt)
        car.speed_cmd += (target - car.speed_cmd) * blend
        cmd = car.speed_cmd

        prev_speed = car.speed
        if car.speed < cmd:
            accel = _ACCEL
            # Soft launch ramp: peak thrust mid-pullaway, ease near cruise.
            if car.speed < 4.0 and cmd >= car.cruise_speed * 0.45:
                launch_t = car.speed / 4.0
                accel = _ACCEL + (_GREEN_LAUNCH_ACCEL - _ACCEL) * (1.0 - launch_t)
            # Bleed accel as we approach the commanded speed.
            gap_up = cmd - car.speed
            if gap_up < 2.0:
                accel *= max(0.35, gap_up / 2.0)
            car.speed = min(cmd, car.speed + accel * dt)
            car.braking = False
        elif car.speed > cmd:
            gap = car.speed - cmd
            if gap < 2.0:
                brake = _COAST_BRAKE + (_BRAKE - _COAST_BRAKE) * (gap / 2.0)
            else:
                brake = _BRAKE
            car.speed = max(cmd, car.speed - brake * dt)
            car.braking = car.speed < prev_speed - 0.08 or cmd < prev_speed - 1.2
        else:
            car.braking = False

        signal_side = self._upcoming_turn_side(car)
        car.signal_side = signal_side
        car.blink_t += dt

        self._integrate_bicycle(car, dt)
        if car.needs_replan:
            self._apply_lights(car, braking=True, signal_side=0, dt=dt)
            return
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
        px = car.node.getX()
        py = car.node.getY()
        best_nid = car.path_nodes[0]
        best_d = 1e30
        for nid in car.path_nodes:
            n = self._graph.nodes[nid]
            d = (n.x - px) * (n.x - px) + (n.y - py) * (n.y - py)
            if d < best_d:
                best_d = d
                best_nid = nid
        if best_nid.startswith("hwy"):
            return "highway"
        parsed = _parse_grid_indices(best_nid)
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
        """Slow before bends using chord direction change along the filleted path."""
        d0 = self._path_dir_at(car, 0.0)
        if d0 is None:
            return car.cruise_speed
        worst_dot = 1.0
        # Sample denser and farther so braking starts early on wide fillets.
        for ahead in (3.0, 5.5, 8.0, 11.0, _CORNER_LOOK):
            d1 = self._path_dir_at(car, ahead)
            if d1 is None:
                break
            dot = max(-1.0, min(1.0, d0[0] * d1[0] + d0[1] * d1[1]))
            # Near corners weigh more; far ones still pull cruise down gently.
            weight = 1.0 - 0.28 * (ahead / _CORNER_LOOK)
            worst_dot = min(worst_dot, 1.0 - (1.0 - dot) * weight)

        if worst_dot >= _CORNER_DOT_FULL:
            return car.cruise_speed
        if worst_dot <= _CORNER_DOT_SHARP:
            return _CORNER_SPEED_MIN
        t = (worst_dot - _CORNER_DOT_SHARP) / (
            _CORNER_DOT_FULL - _CORNER_DOT_SHARP
        )
        # Ease-in so approach feels like coasting into the bend, not a cliff.
        t = t * t * (3.0 - 2.0 * t)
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
            *,
            body_radius: float = 0.0,
            follow_range: float = _FOLLOW_RANGE,
        ) -> None:
            nonlocal best
            dx = ox - cx
            dy = oy - cy
            # Measure to the near side of a fat body (plane wingbox / long sedan).
            ahead = dx * hx + dy * hy - body_radius
            if ahead < 0.35 or ahead > follow_range:
                return
            lateral = abs(-dy * hx + dx * hy)
            if lateral > lateral_lim + body_radius * 0.35:
                return
            # Critical: oncoming / cross traffic used to register as "ahead"
            # near intersections (lane spacing < old lateral limit) and freeze queues.
            if o_heading is not None:
                if abs(_angle_delta(car.heading, o_heading)) > _FOLLOW_HEADING_TOL:
                    return
            elif clearing and ahead > _FOLLOW_MIN_GAP * 1.25:
                return

            desired_gap = (
                _FOLLOW_MIN_GAP
                + body_radius
                + max(0.0, car.speed) * _FOLLOW_TIME_GAP
            )
            closing = car.speed - max(0.0, o_speed)
            if closing > 0.5:
                desired_gap += closing * 0.55
            stop_gap = (_FOLLOW_MIN_GAP + body_radius) * 0.75
            if ahead <= stop_gap:
                best = 0.0
                return
            if ahead >= desired_gap:
                return

            # Tight gap: track leader with a floor so green waves actually move.
            t = (ahead - stop_gap) / max(1e-3, desired_gap - stop_gap)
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
            lateral = (
                _PLANE_FOLLOW_LATERAL
                if self._player_radius >= 1.6
                else _PLAYER_FOLLOW_LATERAL
            )
            follow_range = (
                _FOLLOW_RANGE + self._player_radius * 2.0
                if self._player_radius >= 1.6
                else _FOLLOW_RANGE
            )
            consider(
                self._player_x,
                self._player_y,
                abs(self._player_speed),
                self._player_heading,
                lateral,
                body_radius=self._player_radius,
                follow_range=follow_range,
            )

        for hx_, hy_, hspeed, hheading, hradius in self._hazards:
            lateral = (
                _PLANE_FOLLOW_LATERAL if hradius >= 1.6 else _PLAYER_FOLLOW_LATERAL
            )
            consider(
                hx_,
                hy_,
                abs(hspeed),
                hheading,
                lateral,
                body_radius=hradius,
                follow_range=_FOLLOW_RANGE + hradius * 2.0,
            )
        return best

    def _upcoming_turn_side(self, car: NpcCar) -> int:
        """-1 / +1 when path heading changes within indicator range."""
        d0 = self._path_dir_at(car, 0.0)
        d1 = self._path_dir_at(car, _INDICATOR_LOOK)
        if d0 is None or d1 is None:
            return 0
        dot = d0[0] * d1[0] + d0[1] * d1[1]
        if dot >= _INDICATOR_DOT:
            return 0
        cross = d0[0] * d1[1] - d0[1] * d1[0]
        return -1 if cross > 0.0 else 1

    # ------------------------------------------------------------------
    # Motion / placement
    # ------------------------------------------------------------------

    def _snap_to_path(self, car: NpcCar) -> None:
        """Teleport onto the drive path (spawn / fresh route)."""
        if len(car.path) < 2:
            return
        cx, cy, fx, fy = self._path_pose(car)
        car.fwd_x, car.fwd_y = fx, fy
        car.heading = math.degrees(math.atan2(-fx, fy))
        car.yaw_rate = 0.0
        car.node.setPos(cx, cy, self._surface_z)
        car.node.setH(car.heading)

    def _integrate_bicycle(self, car: NpcCar, dt: float) -> None:
        """Pure-pursuit steering + bicycle integration along the offset path."""
        if len(car.path) < 2:
            return

        # Shorter look-ahead in bends so pursuit doesn't chord-cut into buildings.
        turn_cut = max(0.55, 1.0 - min(0.5, abs(car.yaw_rate) / _MAX_STEER_RATE))
        look_ahead = max(
            _LOOK_AHEAD_MIN * 0.75,
            min(
                _LOOK_AHEAD_MAX,
                max(car.speed, 1.0) * _LOOK_AHEAD_TIME,
            )
            * turn_cut,
        )
        look = self._sample_path_point(car, look_ahead)
        if look is None:
            return

        px = car.node.getX()
        py = car.node.getY()
        dx = look.x - px
        dy = look.y - py
        ld2 = dx * dx + dy * dy
        if ld2 > 1e-8:
            chase = math.degrees(math.atan2(-dx, dy))
            # Blend path tangent so segment hops don't yank the nose.
            _px, _py, tfx, tfy = self._path_pose(car)
            tangent = math.degrees(math.atan2(-tfx, tfy))
            desired = _lerp_angle(chase, tangent, _PATH_TANGENT_BLEND)
            alpha = math.radians(_angle_delta(car.heading, desired))
            # Cap alpha so a short look-ahead never commands a spin.
            alpha = max(-math.radians(55.0), min(math.radians(55.0), alpha))
            curvature = 2.0 * math.sin(alpha) / math.sqrt(ld2)
        else:
            curvature = 0.0

        target_yaw = math.degrees(car.speed * curvature)
        target_yaw = max(-_MAX_STEER_RATE, min(_MAX_STEER_RATE, target_yaw))
        # Slow cars need enough yaw authority to finish a corner without stalling.
        if car.speed < 2.5 and abs(target_yaw) < 8.0 and abs(curvature) > 0.02:
            target_yaw = math.copysign(max(abs(target_yaw), 18.0), target_yaw)

        yaw_blend = 1.0 - math.exp(-_YAW_FILTER_HZ * dt)
        car.yaw_rate += (target_yaw - car.yaw_rate) * yaw_blend
        car.heading = (car.heading + car.yaw_rate * dt) % 360.0

        hx = -math.sin(math.radians(car.heading))
        hy = math.cos(math.radians(car.heading))
        car.fwd_x, car.fwd_y = hx, hy

        travel = car.speed * dt
        nx = px + hx * travel
        ny = py + hy * travel

        path_x, path_y, _sfx, _sfy = self._path_pose(car)
        ex = path_x - nx
        ey = path_y - ny
        err = math.hypot(ex, ey)
        # Progressive lane rejoin: gentle when close, firmer when drifted.
        if err > 0.06:
            soft = 1.0 - math.exp(-2.4 * dt)
            t = min(1.0, err / _LATERAL_REJOIN)
            strength = _LATERAL_SOFT + (_LATERAL_PULL - _LATERAL_SOFT) * (t * t)
            nx += ex * soft * strength
            ny += ey * soft * strength

        # Keep bodies out of static scenery (path is nominal; pursuit can drift).
        hit_solid = False
        if self._colliders is not None:
            nx, ny, hit_solid = self._colliders.resolve_circle(
                nx, ny, _NPC_COLLIDE_RADIUS
            )
            if hit_solid:
                car.speed = min(
                    car.speed, max(_CORNER_SPEED_MIN, car.speed * 0.82)
                )
                car.speed_cmd = min(car.speed_cmd, car.speed)
                self._project_progress(car, nx, ny)
            elif err > _LATERAL_REJOIN:
                self._project_progress(car, nx, ny)
            else:
                self._advance(car, travel)
        elif err > _LATERAL_REJOIN:
            self._project_progress(car, nx, ny)
        else:
            self._advance(car, travel)

        car.node.setPos(nx, ny, self._surface_z)
        car.node.setH(car.heading)

        if car.seg_i >= len(car.path) - 1:
            car.needs_replan = True
            end = car.path[-1]
            car.node.setPos(end.x, end.y, self._surface_z)
            car.speed = max(0.0, car.speed * 0.35)
            car.speed_cmd = car.speed
            car.yaw_rate = 0.0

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

    def _arc_length_progress(self, car: NpcCar) -> float:
        if len(car.path) < 2:
            return 0.0
        s = 0.0
        for i in range(min(car.seg_i, len(car.path) - 1)):
            a = car.path[i]
            b = car.path[i + 1]
            s += math.hypot(b.x - a.x, b.y - a.y)
        return s + car.dist

    def _set_arc_progress(self, car: NpcCar, s: float) -> None:
        if len(car.path) < 2:
            car.seg_i = 0
            car.dist = 0.0
            return
        remaining = max(0.0, s)
        car.seg_i = 0
        car.dist = 0.0
        while car.seg_i < len(car.path) - 1:
            a = car.path[car.seg_i]
            b = car.path[car.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                car.seg_i += 1
                continue
            if remaining <= seg_len:
                car.dist = remaining
                return
            remaining -= seg_len
            car.seg_i += 1
        car.seg_i = len(car.path) - 2
        last_a = car.path[car.seg_i]
        last_b = car.path[car.seg_i + 1]
        car.dist = math.hypot(last_b.x - last_a.x, last_b.y - last_a.y)

    def _project_progress(self, car: NpcCar, x: float, y: float) -> None:
        """Snap path cursor to the nearest point on the drive polyline near the car."""
        if len(car.path) < 2:
            return
        best_i = 0
        best_dist = 0.0
        best_d2 = 1e30
        # Search a window around the current segment first, then fall back to full path.
        start = max(0, car.seg_i - 4)
        end = min(len(car.path) - 1, car.seg_i + 12)
        ranges = ((start, end), (0, len(car.path) - 1))
        for lo, hi in ranges:
            for i in range(lo, hi):
                a = car.path[i]
                b = car.path[i + 1]
                abx = b.x - a.x
                aby = b.y - a.y
                ab_len2 = abx * abx + aby * aby
                if ab_len2 < 1e-8:
                    continue
                t = ((x - a.x) * abx + (y - a.y) * aby) / ab_len2
                t = max(0.0, min(1.0, t))
                px = a.x + abx * t
                py = a.y + aby * t
                d2 = (px - x) * (px - x) + (py - y) * (py - y)
                if d2 < best_d2:
                    best_d2 = d2
                    best_i = i
                    best_dist = t * math.sqrt(ab_len2)
            if best_d2 < _LATERAL_REJOIN * _LATERAL_REJOIN * 4.0:
                break
        car.seg_i = best_i
        car.dist = best_dist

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

    def _path_pose(self, car: NpcCar) -> tuple[float, float, float, float]:
        """Return ``(x, y, fx, fy)`` on the current drive-path segment."""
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

    def _path_dir_at(self, car: NpcCar, ahead: float) -> tuple[float, float] | None:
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
                return (b.x - a.x) / seg_len, (b.y - a.y) / seg_len
            dist -= seg_len
            i += 1
        a = car.path[-2]
        b = car.path[-1]
        seg_len = math.hypot(b.x - a.x, b.y - a.y)
        if seg_len < 1e-4:
            return car.fwd_x, car.fwd_y
        return (b.x - a.x) / seg_len, (b.y - a.y) / seg_len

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


def _fillet_path(
    points: list[Vec3],
    radius: float,
    samples: int,
) -> list[Vec3]:
    """Replace sharp polyline corners with circular arcs."""
    if len(points) < 3:
        return [Vec3(p) for p in points]

    out: list[Vec3] = [Vec3(points[0])]
    for i in range(1, len(points) - 1):
        a = points[i - 1]
        b = points[i]
        c = points[i + 1]
        d_in = (b.x - a.x, b.y - a.y)
        d_out = (c.x - b.x, c.y - b.y)
        len_in = math.hypot(d_in[0], d_in[1])
        len_out = math.hypot(d_out[0], d_out[1])
        if len_in < 1e-4 or len_out < 1e-4:
            out.append(Vec3(b))
            continue
        u_in = (d_in[0] / len_in, d_in[1] / len_in)
        u_out = (d_out[0] / len_out, d_out[1] / len_out)
        dot = max(-1.0, min(1.0, u_in[0] * u_out[0] + u_in[1] * u_out[1]))
        if dot > 0.998:
            out.append(Vec3(b))
            continue
        ang = math.acos(dot)
        half = ang * 0.5
        if half < 1e-3:
            out.append(Vec3(b))
            continue
        tan_half = math.tan(half)
        if abs(tan_half) < 1e-6:
            out.append(Vec3(b))
            continue
        dist = radius / tan_half
        max_dist = min(len_in, len_out) * 0.45
        if dist > max_dist:
            dist = max_dist
            r = dist * tan_half
        else:
            r = radius
        if r < 0.05:
            out.append(Vec3(b))
            continue

        t1 = (b.x - u_in[0] * dist, b.y - u_in[1] * dist)
        t2 = (b.x + u_out[0] * dist, b.y + u_out[1] * dist)
        cross = u_in[0] * u_out[1] - u_in[1] * u_out[0]
        if cross >= 0.0:
            n_in = (-u_in[1], u_in[0])
        else:
            n_in = (u_in[1], -u_in[0])
        cx = t1[0] + n_in[0] * r
        cy = t1[1] + n_in[1] * r

        a1 = math.atan2(t1[1] - cy, t1[0] - cx)
        a2 = math.atan2(t2[1] - cy, t2[0] - cx)
        if cross >= 0.0:
            while a2 < a1:
                a2 += math.tau
        else:
            while a2 > a1:
                a2 -= math.tau

        if math.hypot(out[-1].x - t1[0], out[-1].y - t1[1]) > 1e-3:
            out.append(Vec3(t1[0], t1[1], b.z))
        for s in range(1, samples):
            t = s / float(samples)
            ang_i = a1 + (a2 - a1) * t
            out.append(
                Vec3(cx + r * math.cos(ang_i), cy + r * math.sin(ang_i), b.z)
            )
        out.append(Vec3(t2[0], t2[1], b.z))

    out.append(Vec3(points[-1]))
    return out


def _offset_polyline(points: list[Vec3], lane: float) -> list[Vec3]:
    """Bake a constant lane offset using averaged path normals."""
    n = len(points)
    if n < 2 or abs(lane) < 1e-9:
        return [Vec3(p) for p in points]

    out: list[Vec3] = []
    for i in range(n):
        if i == 0:
            dx = points[1].x - points[0].x
            dy = points[1].y - points[0].y
        elif i == n - 1:
            dx = points[i].x - points[i - 1].x
            dy = points[i].y - points[i - 1].y
        else:
            dx1 = points[i].x - points[i - 1].x
            dy1 = points[i].y - points[i - 1].y
            dx2 = points[i + 1].x - points[i].x
            dy2 = points[i + 1].y - points[i].y
            l1 = math.hypot(dx1, dy1) or 1.0
            l2 = math.hypot(dx2, dy2) or 1.0
            dx = dx1 / l1 + dx2 / l2
            dy = dy1 / l1 + dy2 / l2
        length = math.hypot(dx, dy)
        if length < 1e-8:
            nx, ny = 0.0, 0.0
        else:
            # Left normal of travel; negative lane → right-hand traffic.
            nx = -dy / length
            ny = dx / length
        out.append(
            Vec3(points[i].x + nx * lane, points[i].y + ny * lane, points[i].z)
        )
    return out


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


def _lerp_angle(a_deg: float, b_deg: float, t: float) -> float:
    """Interpolate shortest arc from ``a`` toward ``b`` by fraction ``t``."""
    return (a_deg + _angle_delta(a_deg, b_deg) * t) % 360.0
