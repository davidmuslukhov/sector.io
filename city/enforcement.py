"""Traffic enforcement patrols: spawn, detect violations, pursue, ticket."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import (
    LineSegs,
    Material,
    NodePath,
    TransparencyAttrib,
    Vec3,
)

from city.car import make_police_cruiser
from city.gps import RoadGraph, find_path_astar
from city.mesh import ring_sector_instance
from city.traffic_lights import TrafficLightSystem

# --- Tunables matching the enforcement design brief ---
_DETECT_RADIUS = 18.0
_TICKET_RANGE = 8.5
_TICKET_FILL = 3.0
_ESCAPE_GAP = 75.0
_ESCAPE_HOLD = 4.0
_COOLDOWN_TIME = 10.0
_PATROL_SPEED = 11.0
_PURSUIT_SPEED = 31.0
_MIN_SPAWN_DIST = 90.0
_DESPAWN_DIST = 320.0
_LANE_OFFSET = 0.38
_MIN_GOAL_DIST = 50.0
_REPLANS_PER_FRAME = 2
_PURSUIT_REPLAN_INTERVAL = 0.55
_STROBE_HZ = 7.0
_ESCAPE_BONUS = 15.0
_LOCAL_SPEED_LIMIT = 16.0
_ARTERIAL_SPEED_LIMIT = 18.0
_SPEEDING_FLOOR = 22.0

_STATE_PATROL = "PATROL"
_STATE_PURSUIT = "PURSUIT"
_STATE_COOLDOWN = "COOLDOWN"


@dataclass(frozen=True)
class PlayerDriveState:
    """Snapshot of the taxi for one enforcement tick."""

    x: float
    y: float
    speed: float
    heading: float
    hit_solid: bool = False
    on_arterial: bool = False


@dataclass(frozen=True)
class EnforcementEvent:
    """Cash / HUD side-effects produced by ``EnforcementManager.update``."""

    kind: str  # warning | ticket | escape | flash
    message: str
    cash_delta: float = 0.0
    shake: float = 0.0


@dataclass
class PatrolCruiser:
    node: NodePath
    state: str = _STATE_PATROL
    speed: float = _PATROL_SPEED
    lane: float = _LANE_OFFSET
    path: list[Vec3] = field(default_factory=list)
    path_nodes: list[str] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    needs_replan: bool = True
    ticket_progress: float = 0.0
    escape_timer: float = 0.0
    cooldown_timer: float = 0.0
    station_timer: float = 0.0
    replan_cooldown: float = 0.0
    strobe_t: float = 0.0
    violation: str = ""
    detection_ring: NodePath | None = None
    lightbar_red: Material | None = None
    lightbar_blue: Material | None = None
    glow_red: Material | None = None
    glow_blue: Material | None = None
    glow_red_node: NodePath | None = None
    glow_blue_node: NodePath | None = None


def _spawn_budget(total_earnings: float) -> tuple[int, float]:
    """Return ``(max_active, spawn_interval_s)`` for the current cash tier."""
    cash = max(0.0, total_earnings)
    if cash < 50.0:
        return 1, 25.0
    if cash < 150.0:
        return 2, 18.0
    if cash < 300.0:
        return 3, 12.0
    # $300+: 4 cruisers, then 5 once the player is swimming in fares.
    if cash < 450.0:
        return 4, 8.0
    return 5, 8.0


def _fine_amount(total_earnings: float) -> int:
    return min(75, max(20, int(total_earnings * 0.12)))


def _is_speeding(speed: float, on_arterial: bool) -> bool:
    limit = _ARTERIAL_SPEED_LIMIT if on_arterial else _LOCAL_SPEED_LIMIT
    abs_speed = abs(speed)
    return abs_speed > _SPEEDING_FLOOR or abs_speed > limit * 1.35


def _parse_grid_indices(node_id: str) -> tuple[int, int] | None:
    if not node_id.startswith("r") or "c" not in node_id:
        return None
    try:
        mid = node_id.index("c")
        return int(node_id[1:mid]), int(node_id[mid + 1 :])
    except ValueError:
        return None


def _is_arterial_node(node_id: str, arterial_index: int = 7) -> bool:
    if "art" in node_id or node_id.startswith("hwy"):
        return True
    indices = _parse_grid_indices(node_id)
    if indices is None:
        return False
    iy, ix = indices
    return iy == arterial_index or ix == arterial_index


def _set_emission(mat: Material | None, rgb: tuple[float, float, float]) -> None:
    if mat is not None:
        mat.setEmission((*rgb, 1))


def _make_detection_ring(parent: NodePath, radius: float, surface_z: float) -> NodePath:
    """Semi-transparent asphalt ring marking the patrol detection zone."""
    holder = parent.attachNewNode("detection-ring")
    # Prefer a thin annular mesh; fall back to a LineSegs circle.
    try:
        ring = ring_sector_instance(
            holder,
            inner_r=radius * 0.92,
            outer_r=radius,
            angle0=0.0,
            angle1=math.tau,
            thickness=0.04,
            segments=28,
        )
        ring.setPos(0.0, 0.0, 0.02)
        ring.setColor(0.95, 0.75, 0.15, 0.28)
        ring.setTransparency(TransparencyAttrib.MAlpha)
        ring.setLightOff(1)
        ring.setBin("fixed", 35)
        ring.setDepthWrite(False)
    except Exception:
        segs = LineSegs("detect-circle")
        segs.setThickness(2.0)
        segs.setColor(0.95, 0.75, 0.15, 0.35)
        steps = 36
        for i in range(steps + 1):
            a = (math.tau * i) / steps
            x = radius * math.cos(a)
            y = radius * math.sin(a)
            if i == 0:
                segs.moveTo(x, y, 0.03)
            else:
                segs.drawTo(x, y, 0.03)
        np = holder.attachNewNode(segs.create())
        np.setTransparency(TransparencyAttrib.MAlpha)
        np.setLightOff(1)
        np.setBin("fixed", 35)
        np.setDepthWrite(False)
    holder.setZ(surface_z)
    return holder


class EnforcementManager:
    """Money-scaled fleet of traffic-enforcement cruisers."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        surface_z: float = 0.0,
        traffic_lights: TrafficLightSystem | None = None,
        arterial_index: int = 7,
        seed: int = 41,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._lights = traffic_lights
        self._arterial_index = arterial_index
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("enforcement")
        self._node_ids = list(graph.nodes.keys())
        self._arterial_ids = [
            nid for nid in self._node_ids if _is_arterial_node(nid, arterial_index)
        ]
        self._local_ids = [
            nid for nid in self._node_ids if nid not in self._arterial_ids
        ]
        self.cruisers: list[PatrolCruiser] = []
        self._spawn_timer = 2.0  # first unit appears quickly
        self._active_pursuit: PatrolCruiser | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def update(
        self,
        dt: float,
        player_state: PlayerDriveState,
        total_earnings: float,
    ) -> list[EnforcementEvent]:
        if dt <= 0.0:
            return []
        events: list[EnforcementEvent] = []
        max_active, interval = _spawn_budget(total_earnings)

        # Despawn units that fell far behind the camera / player.
        self._recycle_distant(player_state)

        # Grow toward the money-based cap.
        if len(self.cruisers) < max_active:
            self._spawn_timer -= dt
            if self._spawn_timer <= 0.0:
                if self._try_spawn(player_state):
                    self._spawn_timer = interval
                else:
                    self._spawn_timer = min(4.0, interval * 0.35)
        else:
            self._spawn_timer = min(self._spawn_timer, interval)

        # Trim extras if the player lost cash somehow (unlikely, but keep cap honest).
        while len(self.cruisers) > max_active:
            self._destroy_cruiser(self.cruisers[-1])

        replan_budget = [0]  # mutable so per-cruiser ticks share one cap
        self._active_pursuit = None
        for cruiser in list(self.cruisers):
            if cruiser.state == _STATE_PURSUIT:
                self._active_pursuit = cruiser
            events.extend(
                self._update_cruiser(
                    cruiser, dt, player_state, total_earnings, replan_budget
                )
            )

        return events

    def reset(self) -> None:
        """Clear the fleet (call on a fresh drive session)."""
        for cruiser in list(self.cruisers):
            self._destroy_cruiser(cruiser)
        self.cruisers.clear()
        self._spawn_timer = 2.0
        self._active_pursuit = None

    @property
    def active_count(self) -> int:
        return len(self.cruisers)

    @property
    def patrol_level(self) -> int:
        """1–5 heat stars from the current fleet size."""
        return max(0, min(5, len(self.cruisers)))

    @property
    def pursuit_progress(self) -> float | None:
        """0–1 ticket fill while any cruiser is chasing, else ``None``."""
        best: float | None = None
        for cruiser in self.cruisers:
            if cruiser.state != _STATE_PURSUIT:
                continue
            progress = max(0.0, min(1.0, cruiser.ticket_progress / _TICKET_FILL))
            if best is None or progress > best:
                best = progress
        return best

    def patrol_level_text(self, total_earnings: float | None = None) -> str:
        max_active, _ = _spawn_budget(
            total_earnings if total_earnings is not None else 0.0
        )
        # Show filled stars for live units, empty for remaining tier slots (cap 4 display).
        shown = 4
        filled = min(shown, self.patrol_level)
        # When tier allows 5, still render 4 slots but fill them all at 4+.
        if max_active >= 5 and self.patrol_level >= 4:
            filled = shown
        elif max_active >= 4:
            filled = min(shown, self.patrol_level)
        stars = "★" * filled + "☆" * (shown - filled)
        return f"PATROL LEVEL: {stars}"

    # ------------------------------------------------------------------
    # Spawn / recycle
    # ------------------------------------------------------------------

    def _try_spawn(self, player: PlayerDriveState) -> bool:
        start_id = self._pick_spawn_node(player)
        if start_id is None:
            return False
        mesh = make_police_cruiser(self._root)
        lane = _LANE_OFFSET if self._rng.random() < 0.5 else -_LANE_OFFSET
        cruiser = PatrolCruiser(
            node=mesh,
            lane=lane,
            speed=_PATROL_SPEED,
            needs_replan=True,
            lightbar_red=mesh.getPythonTag("lightbar_red_mat"),
            lightbar_blue=mesh.getPythonTag("lightbar_blue_mat"),
            glow_red=mesh.getPythonTag("glow_red_mat"),
            glow_blue=mesh.getPythonTag("glow_blue_mat"),
            glow_red_node=mesh.getPythonTag("glow_red_node"),
            glow_blue_node=mesh.getPythonTag("glow_blue_node"),
        )
        # Detection ring lives in world space under the enforcement root so it
        # stays flat on the asphalt while the cruiser rotates.
        cruiser.detection_ring = _make_detection_ring(
            self._root, _DETECT_RADIUS, self._surface_z
        )
        # ~35% of units start stationed at a major cross.
        if self._rng.random() < 0.35 and self._arterial_ids:
            cruiser.station_timer = self._rng.uniform(8.0, 16.0)
            pos = self._graph.nodes[start_id]
            cruiser.node.setPos(pos.x + cruiser.lane, pos.y, self._surface_z)
            cruiser.path = [Vec3(pos), Vec3(pos)]
            cruiser.path_nodes = [start_id, start_id]
            cruiser.needs_replan = False
        else:
            cruiser.path_nodes = [start_id]
            self._assign_route(cruiser)
            self._place(cruiser)
        self._apply_lightbar(cruiser, mode="patrol")
        self.cruisers.append(cruiser)
        return True

    def _pick_spawn_node(self, player: PlayerDriveState) -> str | None:
        prefer_arterial = self._rng.random() < 0.65
        pools = []
        if prefer_arterial and self._arterial_ids:
            pools.append(self._arterial_ids)
        if self._local_ids:
            pools.append(self._local_ids)
        if self._arterial_ids:
            pools.append(self._arterial_ids)
        if not pools:
            pools = [self._node_ids]
        for _ in range(40):
            pool = pools[self._rng.randrange(len(pools))]
            if not pool:
                continue
            nid = self._rng.choice(pool)
            pos = self._graph.nodes[nid]
            if math.hypot(pos.x - player.x, pos.y - player.y) >= _MIN_SPAWN_DIST:
                return nid
        # Fallback: farthest node from the player.
        best_id = None
        best_d = -1.0
        for nid in self._node_ids:
            pos = self._graph.nodes[nid]
            d = math.hypot(pos.x - player.x, pos.y - player.y)
            if d > best_d:
                best_d = d
                best_id = nid
        if best_id is not None and best_d >= _MIN_SPAWN_DIST:
            return best_id
        return None

    def _recycle_distant(self, player: PlayerDriveState) -> None:
        for cruiser in list(self.cruisers):
            if cruiser.state == _STATE_PURSUIT:
                continue
            cx = cruiser.node.getX()
            cy = cruiser.node.getY()
            if math.hypot(cx - player.x, cy - player.y) > _DESPAWN_DIST:
                self._destroy_cruiser(cruiser)

    def _destroy_cruiser(self, cruiser: PatrolCruiser) -> None:
        if cruiser in self.cruisers:
            self.cruisers.remove(cruiser)
        if self._active_pursuit is cruiser:
            self._active_pursuit = None
        if cruiser.detection_ring is not None:
            cruiser.detection_ring.removeNode()
            cruiser.detection_ring = None
        cruiser.node.removeNode()

    # ------------------------------------------------------------------
    # Per-cruiser AI
    # ------------------------------------------------------------------

    def _update_cruiser(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        player: PlayerDriveState,
        total_earnings: float,
        replan_budget: list[int],
    ) -> list[EnforcementEvent]:
        events: list[EnforcementEvent] = []
        if cruiser.state == _STATE_COOLDOWN:
            events.extend(self._tick_cooldown(cruiser, dt, replan_budget))
            self._sync_ring(cruiser)
            return events
        if cruiser.state == _STATE_PURSUIT:
            events.extend(
                self._tick_pursuit(cruiser, dt, player, total_earnings, replan_budget)
            )
            self._sync_ring(cruiser)
            return events
        # PATROL
        events.extend(self._tick_patrol(cruiser, dt, player, replan_budget))
        self._sync_ring(cruiser)
        return events

    def _try_replan(self, cruiser: PatrolCruiser, replan_budget: list[int]) -> None:
        if replan_budget[0] >= _REPLANS_PER_FRAME:
            return
        self._assign_route(cruiser)
        replan_budget[0] += 1

    def _tick_patrol(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        player: PlayerDriveState,
        replan_budget: list[int],
    ) -> list[EnforcementEvent]:
        events: list[EnforcementEvent] = []
        cruiser.speed = _PATROL_SPEED
        self._apply_lightbar(cruiser, mode="patrol")

        if cruiser.station_timer > 0.0:
            cruiser.station_timer -= dt
            if cruiser.station_timer <= 0.0:
                cruiser.needs_replan = True
        elif cruiser.needs_replan or len(cruiser.path) < 2:
            self._try_replan(cruiser, replan_budget)
        else:
            self._advance(cruiser, dt)

        # Violation check inside detection radius.
        dist = math.hypot(
            cruiser.node.getX() - player.x, cruiser.node.getY() - player.y
        )
        if dist <= _DETECT_RADIUS:
            violation = self._detect_violation(player, near_cruiser=True)
            if violation:
                cruiser.state = _STATE_PURSUIT
                cruiser.violation = violation
                cruiser.ticket_progress = 0.0
                cruiser.escape_timer = 0.0
                cruiser.speed = _PURSUIT_SPEED
                cruiser.station_timer = 0.0
                cruiser.needs_replan = True
                self._apply_lightbar(cruiser, mode="pursuit")
                label = (
                    "SPEED TRAP TRIGGERED!"
                    if violation == "speeding"
                    else "RED LIGHT VIOLATION!"
                    if violation == "red_light"
                    else "RECKLESS DRIVING!"
                )
                events.append(
                    EnforcementEvent(kind="warning", message=label, shake=0.12)
                )
        return events

    def _tick_pursuit(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        player: PlayerDriveState,
        total_earnings: float,
        replan_budget: list[int],
    ) -> list[EnforcementEvent]:
        events: list[EnforcementEvent] = []
        cruiser.speed = _PURSUIT_SPEED
        cruiser.strobe_t += dt
        self._apply_lightbar(cruiser, mode="pursuit", t=cruiser.strobe_t)

        # Chase: keep a road path aimed at the player's nearest intersection.
        # Pursuit gets a slightly higher replan allowance so chase feels sticky.
        cruiser.replan_cooldown -= dt
        if (
            cruiser.needs_replan
            or len(cruiser.path) < 2
            or cruiser.replan_cooldown <= 0.0
        ):
            if replan_budget[0] < _REPLANS_PER_FRAME + 2:
                self._assign_pursuit_route(cruiser, player)
                cruiser.replan_cooldown = _PURSUIT_REPLAN_INTERVAL
                replan_budget[0] += 1
        self._advance(cruiser, dt)

        dist = math.hypot(
            cruiser.node.getX() - player.x, cruiser.node.getY() - player.y
        )

        # Ticket meter.
        if dist <= _TICKET_RANGE:
            cruiser.ticket_progress = min(
                _TICKET_FILL, cruiser.ticket_progress + dt
            )
            cruiser.escape_timer = 0.0
        else:
            cruiser.ticket_progress = max(
                0.0, cruiser.ticket_progress - 0.5 * dt
            )
            if dist > _ESCAPE_GAP:
                cruiser.escape_timer += dt
            else:
                cruiser.escape_timer = 0.0

        if cruiser.ticket_progress >= _TICKET_FILL:
            fine = _fine_amount(total_earnings)
            label = (
                f"SPEEDING TICKET -${fine}"
                if cruiser.violation == "speeding"
                else f"RED LIGHT TICKET -${fine}"
                if cruiser.violation == "red_light"
                else f"TRAFFIC TICKET -${fine}"
            )
            events.append(
                EnforcementEvent(
                    kind="ticket",
                    message=label,
                    cash_delta=-float(fine),
                    shake=0.35,
                )
            )
            self._enter_cooldown(cruiser)
            return events

        if cruiser.escape_timer >= _ESCAPE_HOLD:
            events.append(
                EnforcementEvent(
                    kind="escape",
                    message=f"CLEAN ESCAPE +${_ESCAPE_BONUS:.0f}",
                    cash_delta=_ESCAPE_BONUS,
                    shake=0.08,
                )
            )
            self._enter_cooldown(cruiser)
        return events

    def _tick_cooldown(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        replan_budget: list[int],
    ) -> list[EnforcementEvent]:
        cruiser.cooldown_timer -= dt
        cruiser.speed = _PATROL_SPEED
        self._apply_lightbar(cruiser, mode="cooldown")
        if cruiser.needs_replan or len(cruiser.path) < 2:
            self._try_replan(cruiser, replan_budget)
        else:
            self._advance(cruiser, dt)
        if cruiser.cooldown_timer <= 0.0:
            cruiser.state = _STATE_PATROL
            cruiser.violation = ""
            cruiser.ticket_progress = 0.0
            cruiser.escape_timer = 0.0
            self._apply_lightbar(cruiser, mode="patrol")
        return []

    def _enter_cooldown(self, cruiser: PatrolCruiser) -> None:
        cruiser.state = _STATE_COOLDOWN
        cruiser.cooldown_timer = _COOLDOWN_TIME
        cruiser.ticket_progress = 0.0
        cruiser.escape_timer = 0.0
        cruiser.speed = _PATROL_SPEED
        cruiser.needs_replan = True
        self._apply_lightbar(cruiser, mode="cooldown")

    def _detect_violation(
        self, player: PlayerDriveState, *, near_cruiser: bool
    ) -> str:
        if not near_cruiser:
            return ""
        if _is_speeding(player.speed, player.on_arterial):
            return "speeding"
        if self._lights is not None and self._lights.red_light_violation(
            player.x, player.y, player.heading, player.speed
        ):
            return "red_light"
        if player.hit_solid:
            return "reckless"
        return ""

    # ------------------------------------------------------------------
    # Routing / placement (mirrors NpcTraffic)
    # ------------------------------------------------------------------

    def _assign_route(self, cruiser: PatrolCruiser) -> None:
        if not self._node_ids:
            cruiser.needs_replan = True
            return
        if cruiser.path_nodes:
            start_id = cruiser.path_nodes[-1]
        else:
            start_id = self._graph.nearest_node(cruiser.node.getPos())
        goal_id = self._pick_goal(start_id)
        if goal_id is None:
            cruiser.needs_replan = True
            return
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            cruiser.needs_replan = True
            return
        cruiser.path = [Vec3(self._graph.nodes[nid]) for nid in node_path]
        cruiser.path_nodes = node_path
        cruiser.seg_i = 0
        cruiser.dist = 0.0
        cruiser.needs_replan = False

    def _assign_pursuit_route(
        self, cruiser: PatrolCruiser, player: PlayerDriveState
    ) -> None:
        start_id = self._graph.nearest_node(cruiser.node.getPos())
        goal_id = self._graph.nearest_node(Vec3(player.x, player.y, self._surface_z))
        if start_id == goal_id:
            # Player is on the same node — fan out toward a neighbor then re-home.
            neighbors = list(self._graph.neighbors(start_id))
            if neighbors:
                goal_id = neighbors[self._rng.randrange(len(neighbors))][0]
            else:
                cruiser.needs_replan = True
                return
        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            cruiser.needs_replan = True
            return
        cruiser.path = [Vec3(self._graph.nodes[nid]) for nid in node_path]
        cruiser.path_nodes = node_path
        cruiser.seg_i = 0
        cruiser.dist = 0.0
        cruiser.needs_replan = False

    def _pick_goal(self, start_id: str) -> str | None:
        start = self._graph.nodes[start_id]
        pool = self._arterial_ids or self._node_ids
        for _ in range(24):
            goal_id = self._rng.choice(pool)
            if goal_id == start_id:
                continue
            g = self._graph.nodes[goal_id]
            if math.hypot(g.x - start.x, g.y - start.y) >= _MIN_GOAL_DIST:
                return goal_id
        others = [n for n in self._node_ids if n != start_id]
        return self._rng.choice(others) if others else None

    def _advance(self, cruiser: PatrolCruiser, dt: float) -> None:
        remaining = cruiser.speed * dt
        while remaining > 0.0 and cruiser.seg_i < len(cruiser.path) - 1:
            a = cruiser.path[cruiser.seg_i]
            b = cruiser.path[cruiser.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                cruiser.seg_i += 1
                cruiser.dist = 0.0
                continue
            left = seg_len - cruiser.dist
            if remaining < left:
                cruiser.dist += remaining
                remaining = 0.0
            else:
                remaining -= left
                cruiser.seg_i += 1
                cruiser.dist = 0.0
        if cruiser.seg_i >= len(cruiser.path) - 1:
            cruiser.needs_replan = True
            end = cruiser.path[-1]
            cruiser.node.setPos(end.x + cruiser.lane, end.y, self._surface_z)
            return
        self._place(cruiser)

    def _place(self, cruiser: PatrolCruiser) -> None:
        if len(cruiser.path) < 2:
            return
        i = min(cruiser.seg_i, len(cruiser.path) - 2)
        a = cruiser.path[i]
        b = cruiser.path[i + 1]
        dx = b.x - a.x
        dy = b.y - a.y
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            px, py = a.x, a.y
            heading = cruiser.node.getH()
        else:
            t = max(0.0, min(1.0, cruiser.dist / seg_len))
            px = a.x + dx * t
            py = a.y + dy * t
            nx = -dy / seg_len
            ny = dx / seg_len
            px += nx * cruiser.lane
            py += ny * cruiser.lane
            heading = math.degrees(math.atan2(-dx, dy))
        cruiser.node.setPos(px, py, self._surface_z)
        cruiser.node.setH(heading)

    def _sync_ring(self, cruiser: PatrolCruiser) -> None:
        ring = cruiser.detection_ring
        if ring is None:
            return
        ring.setPos(cruiser.node.getX(), cruiser.node.getY(), self._surface_z)
        if cruiser.state == _STATE_PATROL:
            ring.show()
        else:
            ring.hide()

    def _apply_lightbar(
        self, cruiser: PatrolCruiser, *, mode: str, t: float = 0.0
    ) -> None:
        if mode == "pursuit":
            # High-frequency alternating red / blue strobes + ground pools.
            phase = math.sin(t * _STROBE_HZ * math.tau) > 0.0
            if phase:
                _set_emission(cruiser.lightbar_red, (1.0, 0.08, 0.05))
                _set_emission(cruiser.lightbar_blue, (0.02, 0.04, 0.12))
                _set_emission(cruiser.glow_red, (0.85, 0.05, 0.04))
                _set_emission(cruiser.glow_blue, (0.02, 0.03, 0.08))
                if cruiser.glow_red_node is not None:
                    cruiser.glow_red_node.setColorScale(1, 1, 1, 0.85)
                if cruiser.glow_blue_node is not None:
                    cruiser.glow_blue_node.setColorScale(1, 1, 1, 0.2)
            else:
                _set_emission(cruiser.lightbar_red, (0.08, 0.01, 0.01))
                _set_emission(cruiser.lightbar_blue, (0.1, 0.25, 1.0))
                _set_emission(cruiser.glow_red, (0.05, 0.01, 0.01))
                _set_emission(cruiser.glow_blue, (0.05, 0.12, 0.9))
                if cruiser.glow_red_node is not None:
                    cruiser.glow_red_node.setColorScale(1, 1, 1, 0.2)
                if cruiser.glow_blue_node is not None:
                    cruiser.glow_blue_node.setColorScale(1, 1, 1, 0.85)
            return

        # Patrol / cooldown: low amber idle on the bar, glow nearly off.
        amber = (0.35, 0.22, 0.04) if mode == "patrol" else (0.08, 0.06, 0.03)
        _set_emission(cruiser.lightbar_red, amber)
        _set_emission(cruiser.lightbar_blue, (amber[0] * 0.4, amber[1] * 0.5, 0.15))
        _set_emission(cruiser.glow_red, (0.05, 0.02, 0.01))
        _set_emission(cruiser.glow_blue, (0.02, 0.03, 0.06))
        if cruiser.glow_red_node is not None:
            cruiser.glow_red_node.setColorScale(1, 1, 1, 0.12)
        if cruiser.glow_blue_node is not None:
            cruiser.glow_blue_node.setColorScale(1, 1, 1, 0.12)


__all__ = [
    "EnforcementEvent",
    "EnforcementManager",
    "PlayerDriveState",
]
