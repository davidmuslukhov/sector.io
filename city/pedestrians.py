"""Ambient pedestrians that stroll sidewalks along the city grid."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath, Vec3

from city.gps import RoadGraph, find_path_astar
from city.mesh import box_instance, cylinder_instance
from city.npc_traffic import _fillet_path, _offset_polyline

_SHIRT_COLORS: tuple[tuple[float, float, float], ...] = (
    (0.85, 0.25, 0.22),
    (0.2, 0.45, 0.75),
    (0.2, 0.62, 0.38),
    (0.9, 0.55, 0.15),
    (0.55, 0.3, 0.65),
    (0.15, 0.15, 0.18),
    (0.95, 0.9, 0.85),
    (0.35, 0.55, 0.7),
)
_PANTS_COLORS: tuple[tuple[float, float, float], ...] = (
    (0.18, 0.22, 0.35),
    (0.25, 0.25, 0.28),
    (0.35, 0.28, 0.2),
    (0.12, 0.14, 0.18),
)
_SKIN_TONES: tuple[tuple[float, float, float], ...] = (
    (0.92, 0.74, 0.58),
    (0.82, 0.62, 0.48),
    (0.55, 0.38, 0.28),
)

# Outside the local asphalt edge (half of 2.4 + a little curb).
_SIDEWALK_OFFSET = 1.72
_FILLET_RADIUS = 1.4
_FILLET_SAMPLES = 6
_WALK_SPEED = 1.85
_MIN_GOAL_DIST = 28.0
_REPLANS_PER_FRAME = 8
_EXTEND_REMAINING = 10.0
_WALK_SWING = 26.0
_WALK_ARM_SCALE = 0.85
_WALK_CADENCE = 9.2
_COLLIDE_RADIUS = 0.22
_IDLE_BOB = 0.015
_DOWN_SECONDS = 2.6
_SHOT_DOWN_SECONDS = 10.0
_RELOCATE_MIN_DIST = 40.0
_DOWN_FRICTION = 4.5
_FLING_SPEED_SCALE = 0.55
_FLING_MIN = 3.5
_FLING_MAX = 14.0
_HIT_SHAKE = 0.55
_SHOT_FLING = 6.5
_SHOT_SHAKE = 0.4


def _mat(
    rgb: tuple[float, float, float],
    *,
    ambient_scale: float = 0.4,
    specular: tuple[float, float, float] = (0.12, 0.12, 0.12),
    shininess: float = 12.0,
) -> Material:
    material = Material()
    r, g, b = rgb
    material.setAmbient((r * ambient_scale, g * ambient_scale, b * ambient_scale, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((*specular, 1))
    material.setShininess(shininess)
    return material


def make_walker(
    parent: NodePath,
    *,
    shirt: tuple[float, float, float],
    pants: tuple[float, float, float],
    skin: tuple[float, float, float],
) -> NodePath:
    """Low-poly pedestrian with hip/shoulder joints for a walk cycle.

    Sized to match the Free Roam player (~1.29 tall). Feet sit on Z=0;
    local +Y faces forward.
    """
    root = parent.attachNewNode("walker")
    shirt_m = _mat(shirt)
    pants_m = _mat(pants, ambient_scale=0.35, shininess=8.0)
    skin_m = _mat(skin, ambient_scale=0.45, specular=(0.08, 0.08, 0.08), shininess=10.0)
    shoe_m = _mat((0.12, 0.1, 0.09), ambient_scale=0.5, shininess=6.0)
    hair_m = _mat((0.15, 0.1, 0.08), ambient_scale=0.4, shininess=8.0)

    # Match city/player.py standing proportions so crowds sit next to the hero.
    hip_z = 0.55
    shoulder_z = 0.92
    joints: dict[str, NodePath] = {}

    for side, x in (("left", -0.09), ("right", 0.09)):
        joint = root.attachNewNode(f"{side}-leg-joint")
        joint.setPos(x, 0.0, hip_z)
        leg = box_instance(joint, 0.12, 0.14, 0.55)
        leg.setPos(0.0, 0.0, -0.275)
        leg.setMaterial(pants_m, 1)
        shoe = box_instance(joint, 0.14, 0.22, 0.08)
        shoe.setPos(0.0, 0.04, -0.51)
        shoe.setMaterial(shoe_m, 1)
        joints[f"{side}_leg"] = joint

    pelvis = box_instance(root, 0.32, 0.18, 0.16)
    pelvis.setPos(0.0, 0.0, 0.48)
    pelvis.setMaterial(pants_m, 1)

    torso = box_instance(root, 0.34, 0.2, 0.42)
    torso.setPos(0.0, 0.0, 0.78)
    torso.setMaterial(shirt_m, 1)
    joints["torso"] = torso

    for side, x in (("left", -0.22), ("right", 0.22)):
        joint = root.attachNewNode(f"{side}-arm-joint")
        joint.setPos(x, 0.0, shoulder_z)
        arm = box_instance(joint, 0.1, 0.12, 0.4)
        arm.setPos(0.0, 0.0, -0.2)
        arm.setMaterial(shirt_m, 1)
        hand = box_instance(joint, 0.09, 0.09, 0.09)
        hand.setPos(0.0, 0.0, -0.44)
        hand.setMaterial(skin_m, 1)
        joints[f"{side}_arm"] = joint

    head = cylinder_instance(root, 0.12, 0.22, segments=10)
    head.setPos(0.0, 0.0, 1.12)
    head.setR(90.0)
    head.setMaterial(skin_m, 1)

    hair = box_instance(root, 0.22, 0.22, 0.08)
    hair.setPos(0.0, 0.0, 1.24)
    hair.setMaterial(hair_m, 1)

    root.setPythonTag("anim_joints", joints)
    root.setPythonTag("anim_phase", random.random() * math.tau)
    return root


def update_walker_anim(
    root: NodePath,
    dt: float,
    *,
    moving: bool,
    surface_z: float,
    speed_scale: float = 1.0,
) -> None:
    """Advance a simple opposing-limb walk cycle."""
    joints = root.getPythonTag("anim_joints")
    if not joints:
        return

    phase = float(root.getPythonTag("anim_phase") or 0.0)
    left_leg = joints["left_leg"]
    right_leg = joints["right_leg"]
    left_arm = joints["left_arm"]
    right_arm = joints["right_arm"]
    torso = joints.get("torso")

    if moving:
        cadence = _WALK_CADENCE * max(0.55, speed_scale)
        phase += dt * cadence * math.tau
        swing = _WALK_SWING
        leg_p = math.sin(phase) * swing
        arm_p = -leg_p * _WALK_ARM_SCALE
        left_leg.setP(leg_p)
        right_leg.setP(-leg_p)
        left_arm.setP(arm_p)
        right_arm.setP(-arm_p)
        if torso is not None:
            torso.setP(-2.0 + math.sin(phase * 2.0) * 1.2)
        bob = abs(math.sin(phase)) * 0.03
        root.setZ(surface_z + bob)
    else:
        ease = min(1.0, dt * 10.0)
        for joint in (left_leg, right_leg, left_arm, right_arm):
            joint.setP(joint.getP() * (1.0 - ease))
        if torso is not None:
            torso.setP(torso.getP() * (1.0 - ease))
        phase += dt * 2.0
        root.setZ(surface_z + math.sin(phase) * _IDLE_BOB)

    root.setPythonTag("anim_phase", phase)


def _is_grid_node(node_id: str) -> bool:
    if not node_id.startswith("r") or "c" not in node_id:
        return False
    try:
        mid = node_id.index("c")
        int(node_id[1:mid])
        int(node_id[mid + 1 :])
    except ValueError:
        return False
    return True


def _grid_only_graph(source: RoadGraph) -> RoadGraph:
    """Copy of the street grid with highway nodes stripped out."""
    grid = RoadGraph()
    for nid, pos in source.nodes.items():
        if _is_grid_node(nid):
            grid.add_node(nid, pos)
    seen: set[tuple[str, str]] = set()
    for nid in list(grid.nodes):
        for nb, cost in source.neighbors(nid):
            if nb not in grid.nodes:
                continue
            key = (nid, nb) if nid < nb else (nb, nid)
            if key in seen:
                continue
            seen.add(key)
            grid.add_edge(nid, nb, cost=cost)
    grid.finalize()
    return grid


@dataclass
class NpcPedestrian:
    node: NodePath
    personality: float
    speed: float
    side: float
    path: list[Vec3] = field(default_factory=list)
    path_nodes: list[str] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    needs_replan: bool = False
    pause_t: float = 0.0
    downed: bool = False
    vx: float = 0.0
    vy: float = 0.0
    spin: float = 0.0
    down_t: float = 0.0
    down_duration: float = _DOWN_SECONDS
    relocate_on_respawn: bool = False


class NpcPedestrians:
    """Crowd of walkers following sidewalk-offset A* routes on the grid."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        count: int = 28,
        surface_z: float = 0.0,
        seed: int = 19,
        sidewalk_offset: float = _SIDEWALK_OFFSET,
    ) -> None:
        self._surface_z = surface_z
        self._sidewalk = sidewalk_offset
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("npc-pedestrians")
        self._graph = _grid_only_graph(graph)
        self._node_ids = list(self._graph.nodes.keys())
        self.walkers: list[NpcPedestrian] = []

        n = max(0, min(count, max(0, len(self._node_ids) // 2)))
        for _ in range(n):
            mesh = make_walker(
                self._root,
                shirt=self._rng.choice(_SHIRT_COLORS),
                pants=self._rng.choice(_PANTS_COLORS),
                skin=self._rng.choice(_SKIN_TONES),
            )
            personality = self._rng.uniform(0.82, 1.18)
            ped = NpcPedestrian(
                node=mesh,
                personality=personality,
                speed=_WALK_SPEED * personality,
                side=self._rng.choice((-self._sidewalk, self._sidewalk)),
                needs_replan=True,
                pause_t=self._rng.uniform(0.0, 1.5),
            )
            self.walkers.append(ped)
            self._assign_route(ped)
            self._snap_to_path(ped)

    def update(self, dt: float) -> None:
        if dt <= 0.0 or not self.walkers:
            return

        order = sorted(
            range(len(self.walkers)),
            key=lambda i: (
                0
                if self.walkers[i].needs_replan or len(self.walkers[i].path) < 2
                else 1,
                self._remaining_path(self.walkers[i]),
            ),
        )
        replans = 0
        for idx in order:
            ped = self.walkers[idx]
            if ped.downed:
                self._update_downed(ped, dt)
                continue

            if ped.pause_t > 0.0:
                ped.pause_t = max(0.0, ped.pause_t - dt)
                update_walker_anim(
                    ped.node,
                    dt,
                    moving=False,
                    surface_z=self._surface_z,
                    speed_scale=ped.personality,
                )
                continue

            if ped.needs_replan or len(ped.path) < 2:
                if replans < _REPLANS_PER_FRAME:
                    self._assign_route(ped)
                    replans += 1
                update_walker_anim(
                    ped.node,
                    dt,
                    moving=False,
                    surface_z=self._surface_z,
                    speed_scale=ped.personality,
                )
                continue

            remaining = self._remaining_path(ped)
            if remaining < _EXTEND_REMAINING and replans < _REPLANS_PER_FRAME:
                if self._extend_route(ped):
                    replans += 1

            self._step(ped, dt)

    def soft_push_player(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        ped_radius: float | None = None,
    ) -> tuple[float, float]:
        """Nudge the on-foot player out of overlapping upright walkers."""
        other_r = _COLLIDE_RADIUS if ped_radius is None else ped_radius
        for ped in self.walkers:
            if ped.downed:
                continue
            cx = ped.node.getX()
            cy = ped.node.getY()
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

    def hit_by_vehicle(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        speed: float,
        heading_deg: float,
    ) -> float:
        """Knock down overlapping walkers; vehicle keeps moving. Returns shake."""
        shake = 0.0
        hx = -math.sin(math.radians(heading_deg))
        hy = math.cos(math.radians(heading_deg))
        impact = max(abs(speed), _FLING_MIN * 0.35)
        for ped in self.walkers:
            cx = ped.node.getX()
            cy = ped.node.getY()
            dx = cx - x
            dy = cy - y
            d2 = dx * dx + dy * dy
            min_dist = radius + _COLLIDE_RADIUS
            if d2 >= min_dist * min_dist:
                continue
            # Already sliding: only re-kick if the car is still pushing through.
            if ped.downed and ped.down_t > 0.35:
                continue
            self._knock_down(
                ped,
                hx,
                hy,
                impact,
                dx,
                dy,
                down_duration=_DOWN_SECONDS,
                relocate=False,
            )
            shake = max(shake, _HIT_SHAKE * min(1.0, impact / 8.0))
        return shake

    def hit_by_shot(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        heading_deg: float,
    ) -> float:
        """Knock down walkers hit by a bullet; 10s down then relocate. Returns shake."""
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
        """Knock down walkers hit by a punch; same 10s relocate as a gunshot."""
        return self._hit_combat(
            x,
            y,
            radius,
            heading_deg=heading_deg,
            fling=_SHOT_FLING * 0.75,
            shake=_SHOT_SHAKE * 0.85,
        )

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
        """Shared gunshot / punch knockdown against upright walkers."""
        amount = 0.0
        hx = -math.sin(math.radians(heading_deg))
        hy = math.cos(math.radians(heading_deg))
        for ped in self.walkers:
            if ped.downed:
                continue
            cx = ped.node.getX()
            cy = ped.node.getY()
            dx = cx - x
            dy = cy - y
            d2 = dx * dx + dy * dy
            min_dist = radius + _COLLIDE_RADIUS
            if d2 >= min_dist * min_dist:
                continue
            self._knock_down(
                ped,
                hx,
                hy,
                fling,
                dx,
                dy,
                down_duration=_SHOT_DOWN_SECONDS,
                relocate=True,
                fling_override=fling,
            )
            amount = max(amount, shake)
        return amount

    def _knock_down(
        self,
        ped: NpcPedestrian,
        hx: float,
        hy: float,
        impact: float,
        dx: float,
        dy: float,
        *,
        down_duration: float = _DOWN_SECONDS,
        relocate: bool = False,
        fling_override: float | None = None,
    ) -> None:
        """Fling a walker off the car path and tip them onto the ground."""
        if fling_override is not None:
            fling = fling_override
        else:
            fling = min(_FLING_MAX, max(_FLING_MIN, impact * _FLING_SPEED_SCALE))
        # Prefer car forward; blend in radial shove so they clear the chassis.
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
        ped.downed = True
        ped.down_t = 0.0
        ped.down_duration = down_duration
        ped.relocate_on_respawn = relocate
        ped.pause_t = 0.0
        ped.path = []
        ped.path_nodes = []
        ped.needs_replan = False
        ped.vx = fx * fling
        ped.vy = fy * fling
        ped.spin = self._rng.uniform(-420.0, 420.0)
        # Flat on the ground, slightly buried so shoes don't float.
        ped.node.setP(90.0)
        ped.node.setR(self._rng.uniform(-25.0, 25.0))
        ped.node.setZ(self._surface_z + 0.12)
        joints = ped.node.getPythonTag("anim_joints")
        if joints:
            for key in ("left_leg", "right_leg", "left_arm", "right_arm"):
                joints[key].setP(self._rng.uniform(-20.0, 35.0))
            if "torso" in joints:
                joints["torso"].setP(0.0)

    def _update_downed(self, ped: NpcPedestrian, dt: float) -> None:
        ped.down_t += dt
        ped.node.setX(ped.node.getX() + ped.vx * dt)
        ped.node.setY(ped.node.getY() + ped.vy * dt)
        ped.node.setH(ped.node.getH() + ped.spin * dt)
        # Slide friction.
        damp = max(0.0, 1.0 - _DOWN_FRICTION * dt)
        ped.vx *= damp
        ped.vy *= damp
        ped.spin *= damp
        ped.node.setZ(self._surface_z + 0.12)
        if ped.down_t < ped.down_duration:
            return
        self._respawn_walker(ped, relocate=ped.relocate_on_respawn)

    def _respawn_walker(self, ped: NpcPedestrian, *, relocate: bool = False) -> None:
        """Stand them back up on a fresh sidewalk route after a knockdown."""
        ped.downed = False
        ped.vx = 0.0
        ped.vy = 0.0
        ped.spin = 0.0
        ped.down_t = 0.0
        ped.down_duration = _DOWN_SECONDS
        ped.relocate_on_respawn = False
        ped.node.setP(0.0)
        ped.node.setR(0.0)
        ped.node.setZ(self._surface_z)
        joints = ped.node.getPythonTag("anim_joints")
        if joints:
            for key in ("left_leg", "right_leg", "left_arm", "right_arm"):
                joints[key].setP(0.0)
            if "torso" in joints:
                joints["torso"].setP(0.0)
        ped.path_nodes = []
        ped.path = []
        ped.needs_replan = True
        if relocate and self._node_ids:
            self._relocate_walker(ped)
        else:
            self._assign_route(ped)
            self._snap_to_path(ped)

    def _relocate_walker(self, ped: NpcPedestrian) -> None:
        """Teleport to a sidewalk node far from the knockdown site, then route."""
        ox = ped.node.getX()
        oy = ped.node.getY()
        far: list[str] = []
        for nid in self._node_ids:
            node = self._graph.nodes[nid]
            if math.hypot(node.x - ox, node.y - oy) >= _RELOCATE_MIN_DIST:
                far.append(nid)
        pool = far if far else self._node_ids
        start_id = self._rng.choice(pool)
        start = self._graph.nodes[start_id]
        # Move first so _assign_route's progress projection lands near the new node.
        ped.node.setPos(start.x, start.y, self._surface_z)
        ped.path_nodes = [start_id]
        ped.path = []
        ped.seg_i = 0
        ped.dist = 0.0
        self._assign_route(ped)
        ped.seg_i = 0
        ped.dist = 0.0
        self._snap_to_path(ped)

    def _assign_route(self, ped: NpcPedestrian) -> None:
        if not self._node_ids:
            ped.needs_replan = True
            return
        if ped.path_nodes:
            start_id = ped.path_nodes[-1]
            if start_id not in self._graph.nodes:
                start_id = self._rng.choice(self._node_ids)
        else:
            start_id = self._rng.choice(self._node_ids)

        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            ped.needs_replan = True
            return
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            ped.needs_replan = True
            return
        ped.path_nodes = node_path
        ped.side = self._rng.choice((-self._sidewalk, self._sidewalk))
        self._rebuild_path(ped)
        self._project_progress(ped, ped.node.getX(), ped.node.getY())
        ped.needs_replan = False
        # Occasional curb linger so the crowd doesn't feel mechanical.
        if self._rng.random() < 0.12:
            ped.pause_t = self._rng.uniform(0.4, 1.8)

    def _extend_route(self, ped: NpcPedestrian) -> bool:
        if not ped.path_nodes:
            return False
        start_id = ped.path_nodes[-1]
        if start_id not in self._graph.nodes:
            return False
        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            return False
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            return False
        s = self._arc_length_progress(ped)
        for nid in node_path[1:]:
            ped.path_nodes.append(nid)
        self._rebuild_path(ped)
        self._set_arc_progress(ped, s)
        return True

    def _rebuild_path(self, ped: NpcPedestrian) -> None:
        if len(ped.path_nodes) < 2:
            ped.path = []
            ped.seg_i = 0
            ped.dist = 0.0
            return
        centerline = [Vec3(self._graph.nodes[nid]) for nid in ped.path_nodes]
        filleted = _fillet_path(centerline, _FILLET_RADIUS, _FILLET_SAMPLES)
        ped.path = _offset_polyline(filleted, ped.side)
        if ped.seg_i >= max(0, len(ped.path) - 1):
            ped.seg_i = max(0, len(ped.path) - 2)
            ped.dist = 0.0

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
        return self._rng.choice(self._node_ids)

    def _snap_to_path(self, ped: NpcPedestrian) -> None:
        if len(ped.path) < 2:
            return
        x, y, heading, _ = self._path_pose(ped)
        ped.node.setPos(x, y, self._surface_z)
        ped.node.setH(heading)

    def _step(self, ped: NpcPedestrian, dt: float) -> None:
        travel = ped.speed * dt
        self._advance(ped, travel)
        if len(ped.path) < 2:
            ped.needs_replan = True
            update_walker_anim(
                ped.node,
                dt,
                moving=False,
                surface_z=self._surface_z,
                speed_scale=ped.personality,
            )
            return
        x, y, heading, moving = self._path_pose(ped)
        ped.node.setPos(x, y, self._surface_z)
        ped.node.setH(heading)
        update_walker_anim(
            ped.node,
            dt,
            moving=moving,
            surface_z=self._surface_z,
            speed_scale=ped.personality,
        )

    def _advance(self, ped: NpcPedestrian, travel: float) -> None:
        if len(ped.path) < 2 or travel <= 0.0:
            return
        left = travel
        while left > 0.0 and ped.seg_i < len(ped.path) - 1:
            a = ped.path[ped.seg_i]
            b = ped.path[ped.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            remain = seg_len - ped.dist
            if remain <= 1e-6:
                ped.seg_i += 1
                ped.dist = 0.0
                continue
            if left < remain:
                ped.dist += left
                left = 0.0
            else:
                left -= remain
                ped.seg_i += 1
                ped.dist = 0.0
        if ped.seg_i >= len(ped.path) - 1:
            ped.needs_replan = True

    def _remaining_path(self, ped: NpcPedestrian) -> float:
        if len(ped.path) < 2:
            return 0.0
        remaining = 0.0
        if ped.seg_i < len(ped.path) - 1:
            a = ped.path[ped.seg_i]
            b = ped.path[ped.seg_i + 1]
            remaining += max(0.0, math.hypot(b.x - a.x, b.y - a.y) - ped.dist)
        for i in range(ped.seg_i + 1, len(ped.path) - 1):
            p0 = ped.path[i]
            p1 = ped.path[i + 1]
            remaining += math.hypot(p1.x - p0.x, p1.y - p0.y)
        return remaining

    def _arc_length_progress(self, ped: NpcPedestrian) -> float:
        if len(ped.path) < 2:
            return 0.0
        s = ped.dist
        for i in range(ped.seg_i):
            a = ped.path[i]
            b = ped.path[i + 1]
            s += math.hypot(b.x - a.x, b.y - a.y)
        return s

    def _set_arc_progress(self, ped: NpcPedestrian, s: float) -> None:
        if len(ped.path) < 2:
            ped.seg_i = 0
            ped.dist = 0.0
            return
        left = max(0.0, s)
        for i in range(len(ped.path) - 1):
            a = ped.path[i]
            b = ped.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if left <= seg_len:
                ped.seg_i = i
                ped.dist = left
                return
            left -= seg_len
        ped.seg_i = len(ped.path) - 2
        ped.dist = 0.0

    def _project_progress(self, ped: NpcPedestrian, x: float, y: float) -> None:
        if len(ped.path) < 2:
            return
        best_i = 0
        best_d2 = float("inf")
        best_t = 0.0
        for i in range(len(ped.path) - 1):
            a = ped.path[i]
            b = ped.path[i + 1]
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
        ped.seg_i = best_i
        a = ped.path[best_i]
        b = ped.path[best_i + 1]
        ped.dist = best_t * math.hypot(b.x - a.x, b.y - a.y)

    def _path_pose(self, ped: NpcPedestrian) -> tuple[float, float, float, bool]:
        if len(ped.path) < 2:
            return ped.node.getX(), ped.node.getY(), ped.node.getH(), False
        i = min(ped.seg_i, len(ped.path) - 2)
        a = ped.path[i]
        b = ped.path[i + 1]
        seg_len = math.hypot(b.x - a.x, b.y - a.y)
        if seg_len < 1e-6:
            return a.x, a.y, ped.node.getH(), False
        t = max(0.0, min(1.0, ped.dist / seg_len))
        x = a.x + (b.x - a.x) * t
        y = a.y + (b.y - a.y) * t
        heading = math.degrees(math.atan2(-(b.x - a.x), b.y - a.y))
        return x, y, heading, True
