"""On-foot Free Roam cops: sidewalk patrol, chase, arrest, and return fire."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import NodePath, Vec3

from city.collision import CollisionWorld
from city.gps import RoadGraph, find_path_astar
from city.gun import make_pistol
from city.mesh import box_instance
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
_DOWN_SECONDS = 8.0
_DOWN_FRICTION = 4.5
_SHOT_FLING = 6.5
_SHOT_SHAKE = 0.4
_VEHICLE_SHAKE = 0.5
_FIRE_RANGE = 15.5
_FIRE_DAMAGE = 9.0
_FIRE_COOLDOWN = 1.18
_FIRE_SPREAD_DEG = 3.0
_BULLET_SPEED = 34.0
_BULLET_LIFE = 0.55
_BULLET_HIT_PAD = 0.16
_MUZZLE_FORWARD = 0.55
_BULLET_Z = 0.95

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
class _CopBullet:
    node: NodePath
    x: float
    y: float
    vx: float
    vy: float
    life: float
    age: float = 0.0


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
    downed: bool = False
    down_t: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    spin: float = 0.0
    fire_cd: float = 0.0
    pistol: NodePath | None = None
    armed: bool = False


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
        self._bullet_root = parent.attachNewNode("foot-cop-bullets")
        self._graph = _grid_only_graph(graph)
        self._node_ids = list(self._graph.nodes.keys())
        self._count = max(0, count)
        self._max_count = max(self._count, max_count)
        self._chase_speed = _CHASE_SPEED
        self._wanted_level = 0
        self.cops: list[FootCop] = []
        self.bullets: list[_CopBullet] = []
        self.fired = False
        self._parked: list[ParkedCar] = []
        self._root.hide()
        self._bullet_root.hide()

    def set_parked_cars(self, cars: list[ParkedCar]) -> None:
        self._parked = cars

    def show(self) -> None:
        self._root.show()
        self._bullet_root.show()

    def hide(self) -> None:
        self._root.hide()
        self._bullet_root.hide()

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
        self.clear_bullets()

    def clear_bullets(self) -> None:
        for bullet in self.bullets:
            if bullet.node is not None and not bullet.node.isEmpty():
                bullet.node.removeNode()
        self.bullets.clear()

    def cop_positions(self) -> list[tuple[float, float]]:
        """Upright cops only — downed officers cannot see or arrest."""
        return [
            (c.node.getX(), c.node.getY())
            for c in self.cops
            if not c.downed
        ]

    def pursuing_nodes(self) -> list[NodePath]:
        return [cop.node for cop in self.cops if cop.chasing and not cop.downed]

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
            idle = [c for c in self.cops if not c.chasing and not c.downed]
            pool = idle if idle else [c for c in self.cops if not c.downed]
            if not pool:
                pool = list(self.cops)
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
        in_vehicle: bool = False,
        airborne: bool = False,
        player_radius: float = _COLLIDE_RADIUS,
    ) -> float:
        """Advance cops. Returns damage dealt to the player this tick."""
        if dt <= 0.0:
            return 0.0
        self.fired = False
        self._wanted_level = max(0, int(wanted_level))
        target = self._count
        if wanted:
            target = max(self._count, chase_count)
        self.ensure_count(target, player_x, player_y)
        damage = 0.0
        if self.cops:
            self._chase_speed = _CHASE_SPEED + 0.28 * max(0, wanted_level)
            self._recycle_distant(player_x, player_y)
            responders = self._responders(
                chase_count if wanted else 0, chase_x, chase_y
            )
            replans = 0
            for cop in self.cops:
                if cop.downed:
                    self._tick_downed(cop, dt)
                    continue
                cop.fire_cd = max(0.0, cop.fire_cd - dt)
                if cop in responders:
                    self._tick_chase(
                        cop,
                        dt,
                        chase_x,
                        chase_y,
                        player_x=player_x,
                        player_y=player_y,
                        airborne=airborne,
                    )
                    continue
                self._set_armed(cop, False)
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
        if not wanted:
            self.clear_bullets()
        else:
            damage = self._update_bullets(
                dt,
                player_x,
                player_y,
                player_radius=player_radius,
                airborne=airborne,
            )
        _ = in_vehicle
        return damage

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
            if cop.downed:
                continue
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

    def hit_by_shot(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        heading_deg: float,
    ) -> float:
        """Knock down upright cops hit by a player bullet. Returns shake."""
        return self._hit_combat(
            x,
            y,
            radius,
            heading_deg=heading_deg,
            fling=_SHOT_FLING,
            shake=_SHOT_SHAKE,
        )

    def hit_by_melee(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        heading_deg: float,
    ) -> float:
        """Knock down upright cops hit by a punch. Returns shake."""
        return self._hit_combat(
            x,
            y,
            radius,
            heading_deg=heading_deg,
            fling=_SHOT_FLING * 0.75,
            shake=_SHOT_SHAKE * 0.85,
        )

    def hit_by_vehicle(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        speed: float,
        heading_deg: float,
    ) -> float:
        """Knock down cops overlapping a moving vehicle. Returns shake."""
        shake = 0.0
        hx, hy = _heading_xy(heading_deg)
        impact = max(abs(speed), 2.0)
        for cop in self.cops:
            if cop.downed and cop.down_t > 0.35:
                continue
            cx = cop.node.getX()
            cy = cop.node.getY()
            dx = cx - x
            dy = cy - y
            d2 = dx * dx + dy * dy
            min_dist = radius + _COLLIDE_RADIUS
            if d2 >= min_dist * min_dist:
                continue
            self._knock_down(cop, hx, hy, impact, dx, dy, fling_override=None)
            shake = max(shake, _VEHICLE_SHAKE * min(1.0, impact / 8.0))
        return shake

    def _hit_combat(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        heading_deg: float,
        fling: float,
        shake: float,
    ) -> float:
        amount = 0.0
        hx, hy = _heading_xy(heading_deg)
        for cop in self.cops:
            if cop.downed:
                continue
            cx = cop.node.getX()
            cy = cop.node.getY()
            dx = cx - x
            dy = cy - y
            d2 = dx * dx + dy * dy
            min_dist = radius + _COLLIDE_RADIUS
            if d2 >= min_dist * min_dist:
                continue
            self._knock_down(cop, hx, hy, fling, dx, dy, fling_override=fling)
            amount = max(amount, shake)
        return amount

    def _knock_down(
        self,
        cop: FootCop,
        hx: float,
        hy: float,
        impact: float,
        dx: float,
        dy: float,
        *,
        fling_override: float | None,
    ) -> None:
        if fling_override is not None:
            fling = fling_override
        else:
            fling = min(14.0, max(3.5, impact * 0.55))
        rx, ry = dx, dy
        rlen = math.hypot(rx, ry)
        if rlen > 1e-4:
            rx /= rlen
            ry /= rlen
        else:
            rx, ry = -hy, hx
        fx = hx * 0.75 + rx * 0.45
        fy = hy * 0.75 + ry * 0.45
        flen = math.hypot(fx, fy) or 1.0
        fx /= flen
        fy /= flen
        cop.downed = True
        cop.down_t = 0.0
        cop.chasing = False
        cop.pause_t = 0.0
        cop.path = []
        cop.path_nodes = []
        cop.needs_replan = False
        cop.vx = fx * fling
        cop.vy = fy * fling
        cop.spin = self._rng.uniform(-420.0, 420.0)
        self._set_armed(cop, False)
        cop.node.setP(90.0)
        cop.node.setR(self._rng.uniform(-25.0, 25.0))
        cop.node.setZ(self._surface_z + 0.12)
        joints = cop.node.getPythonTag("anim_joints")
        if joints:
            for key in ("left_leg", "right_leg", "left_arm", "right_arm"):
                joints[key].setP(self._rng.uniform(-20.0, 35.0))
            if "torso" in joints:
                joints["torso"].setP(0.0)

    def _tick_downed(self, cop: FootCop, dt: float) -> None:
        cop.down_t += dt
        cop.node.setX(cop.node.getX() + cop.vx * dt)
        cop.node.setY(cop.node.getY() + cop.vy * dt)
        cop.node.setH(cop.node.getH() + cop.spin * dt)
        damp = max(0.0, 1.0 - _DOWN_FRICTION * dt)
        cop.vx *= damp
        cop.vy *= damp
        cop.spin *= damp
        cop.node.setZ(self._surface_z + 0.12)
        if cop.down_t < _DOWN_SECONDS:
            return
        self._stand_up(cop)

    def _stand_up(self, cop: FootCop) -> None:
        cop.downed = False
        cop.vx = 0.0
        cop.vy = 0.0
        cop.spin = 0.0
        cop.down_t = 0.0
        cop.node.setP(0.0)
        cop.node.setR(0.0)
        cop.node.setZ(self._surface_z)
        joints = cop.node.getPythonTag("anim_joints")
        if joints:
            for key in ("left_leg", "right_leg", "left_arm", "right_arm"):
                joints[key].setP(0.0)
            if "torso" in joints:
                joints["torso"].setP(0.0)
        cop.path_nodes = []
        cop.path = []
        cop.needs_replan = True
        cop.chasing = False
        cop.fire_cd = self._rng.uniform(0.2, 0.7)

    def _set_armed(self, cop: FootCop, armed: bool) -> None:
        cop.armed = armed
        if cop.pistol is None or cop.pistol.isEmpty():
            return
        if armed:
            cop.pistol.show()
        else:
            cop.pistol.hide()

    def _pose_armed(self, cop: FootCop) -> None:
        joints = cop.node.getPythonTag("anim_joints")
        if not joints:
            return
        joints["right_arm"].setP(95.0)
        joints["right_arm"].setR(-8.0)
        joints["left_arm"].setP(48.0)
        joints["left_arm"].setR(0.0)

    def _try_fire(self, cop: FootCop, player_x: float, player_y: float) -> None:
        if cop.fire_cd > 0.0 or cop.downed:
            return
        x = cop.node.getX()
        y = cop.node.getY()
        dx = player_x - x
        dy = player_y - y
        dist = math.hypot(dx, dy)
        if dist > _FIRE_RANGE or dist < 0.4:
            return
        desired = math.degrees(math.atan2(-dx, dy))
        if abs(_angle_delta(cop.heading, desired)) > 28.0:
            return
        spread = self._rng.uniform(-_FIRE_SPREAD_DEG, _FIRE_SPREAD_DEG)
        shot_h = cop.heading + spread
        fx, fy = _heading_xy(shot_h)
        bx = x + fx * _MUZZLE_FORWARD
        by = y + fy * _MUZZLE_FORWARD
        node = box_instance(self._bullet_root, 0.05, 0.12, 0.05)
        node.setColor(0.95, 0.82, 0.22, 1)
        node.setPos(bx, by, self._surface_z + _BULLET_Z)
        node.setH(shot_h)
        self.bullets.append(
            _CopBullet(
                node=node,
                x=bx,
                y=by,
                vx=fx * _BULLET_SPEED,
                vy=fy * _BULLET_SPEED,
                life=_BULLET_LIFE,
            )
        )
        cooldown = max(0.52, _FIRE_COOLDOWN - 0.11 * max(0, self._wanted_level - 1))
        cop.fire_cd = cooldown * self._rng.uniform(0.88, 1.12)
        self.fired = True

    def _update_bullets(
        self,
        dt: float,
        player_x: float,
        player_y: float,
        *,
        player_radius: float,
        airborne: bool,
    ) -> float:
        damage = 0.0
        hit_r = player_radius + _BULLET_HIT_PAD
        alive: list[_CopBullet] = []
        for bullet in self.bullets:
            bullet.age += dt
            bullet.x += bullet.vx * dt
            bullet.y += bullet.vy * dt
            if bullet.node is not None and not bullet.node.isEmpty():
                bullet.node.setPos(bullet.x, bullet.y, self._surface_z + _BULLET_Z)
            hit = False
            if not airborne:
                if math.hypot(bullet.x - player_x, bullet.y - player_y) <= hit_r:
                    hit = True
                    damage += _FIRE_DAMAGE
            if hit or bullet.age >= bullet.life:
                if bullet.node is not None and not bullet.node.isEmpty():
                    bullet.node.removeNode()
                continue
            alive.append(bullet)
        self.bullets = alive
        return damage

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
        joints = mesh.getPythonTag("anim_joints")
        pistol = None
        if joints and "right_arm" in joints:
            pistol = make_pistol(joints["right_arm"])
            pistol.setPos(0.02, 0.0, -0.42)
            pistol.setH(0.0)
            pistol.setP(-90.0)
            pistol.setR(0.0)
        cop = FootCop(
            node=mesh,
            speed=_PATROL_SPEED * self._rng.uniform(0.92, 1.08),
            side=self._rng.choice((-self._sidewalk, self._sidewalk)),
            needs_replan=True,
            pause_t=self._rng.uniform(0.0, 1.2),
            fire_cd=self._rng.uniform(0.15, 0.8),
            pistol=pistol,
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
        upright = [c for c in self.cops if not c.downed]
        ranked = sorted(
            upright,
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
            if cop.chasing or cop.downed:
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

    def _tick_chase(
        self,
        cop: FootCop,
        dt: float,
        chase_x: float,
        chase_y: float,
        *,
        player_x: float,
        player_y: float,
        airborne: bool,
    ) -> None:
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
        self._set_armed(cop, True)
        self._pose_armed(cop)
        if not airborne:
            self._try_fire(cop, player_x, player_y)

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
