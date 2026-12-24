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

from city.car import CAR_MESH_SCALE, make_police_cruiser
from city.crime import response_for_stars
from city.collision import CollisionWorld
from city.gps import RoadGraph, city_cruise_node_ids, find_path_astar
from city.mesh import ring_sector_instance
from city.npc_traffic import _fillet_path, _offset_polyline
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
_LANE_OFFSET = 0.28
_NPC_COLLIDE_RADIUS = 0.42 * CAR_MESH_SCALE
_MIN_GOAL_DIST = 50.0
_REPLANS_PER_FRAME = 2
_PURSUIT_REPLAN_INTERVAL = 0.85
_STROBE_HZ = 7.0
_ESCAPE_BONUS = 15.0
_LOCAL_SPEED_LIMIT = 16.0
_ARTERIAL_SPEED_LIMIT = 18.0
_SPEEDING_FLOOR = 22.0
# Chase routing: stay on the graph and prefer intercepts ahead of the taxi.
_PURSUIT_LOOKAHEAD_MIN = 18.0
_PURSUIT_LOOKAHEAD_TIME = 1.4
_PURSUIT_GOAL_STICK_SLACK = 28.0
_PURSUIT_GOAL_STICK_RANGE = 60.0
_PURSUIT_KEEP_PATH_REMAINING = 12.0

# Drive feel — chase is aggressive but still steers like a car.
_ACCEL = 14.0
_PURSUIT_ACCEL = 22.0
_BRAKE = 16.0
_COAST_BRAKE = 4.0
_SPEED_FILTER_HZ = 2.8
_YAW_FILTER_HZ = 7.0
_MAX_STEER_RATE = 110.0
_LOOK_AHEAD_TIME = 0.65
_LOOK_AHEAD_MIN = 3.2
_LOOK_AHEAD_MAX = 9.5
_CORNER_LOOK = 16.0
_CORNER_SPEED_MIN = 4.0
_PURSUIT_CORNER_FLOOR = 9.0  # don't crawl while chasing
_CORNER_DOT_FULL = 0.985
_CORNER_DOT_SHARP = 0.12
# Match NPC traffic: tight junction arcs avoid corner buildings.
_FILLET_RADIUS = 1.55
_FILLET_SAMPLES = 8
_LATERAL_REJOIN = 1.6
_LATERAL_PULL = 0.26
_LATERAL_SOFT = 0.11
_PATH_TANGENT_BLEND = 0.40

_STATE_PATROL = "PATROL"
_STATE_PURSUIT = "PURSUIT"
_STATE_COOLDOWN = "COOLDOWN"

# Free Roam crime fleet: small ambient patrol, then star-scaled response.
_CRIME_AMBIENT = 2
_CRIME_SPAWN_INTERVAL = 10.0
_CRIME_FIRST_SPAWN = 2.0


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
    speed_cmd: float = _PATROL_SPEED
    heading: float = 0.0
    yaw_rate: float = 0.0
    fwd_x: float = 0.0
    fwd_y: float = 1.0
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
    pursuit_goal: str = ""
    box_role: int = 0
    ram_cd: float = 0.0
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


def _heading_xy(heading_deg: float) -> tuple[float, float]:
    """Unit forward vector for a Panda3D heading (Z-up, +Y forward)."""
    radians = math.radians(heading_deg)
    return -math.sin(radians), math.cos(radians)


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
        colliders: CollisionWorld | None = None,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._lights = traffic_lights
        self._colliders = colliders
        self._arterial_index = arterial_index
        self._rng = random.Random(seed)
        self._root = parent.attachNewNode("enforcement")
        self._node_ids = city_cruise_node_ids(graph)
        self._arterial_ids = [
            nid for nid in self._node_ids if _is_arterial_node(nid, arterial_index)
        ]
        self._local_ids = [
            nid for nid in self._node_ids if nid not in self._arterial_ids
        ]
        self.cruisers: list[PatrolCruiser] = []
        self._spawn_timer = 2.0  # first unit appears quickly
        self._active_pursuit: PatrolCruiser | None = None
        self._crime_mode = False
        self._crime_wanted = False
        self._chase_x = 0.0
        self._chase_y = 0.0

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

    def start_crime_patrol(self) -> None:
        """Switch the fleet to Free Roam crime patrols (no traffic tickets)."""
        self.reset()
        self._crime_mode = True
        self._spawn_timer = _CRIME_FIRST_SPAWN

    def update_crime(
        self,
        dt: float,
        player_state: PlayerDriveState,
        *,
        wanted: bool,
        chase_x: float,
        chase_y: float,
        wanted_level: int = 0,
    ) -> list[EnforcementEvent]:
        """Patrol in Free Roam; chase last-known / player pose while wanted."""
        if dt <= 0.0:
            return []
        self._crime_mode = True
        self._crime_wanted = wanted
        self._chase_x = chase_x
        self._chase_y = chase_y
        events: list[EnforcementEvent] = []
        chase_n, _foot_n, star_interval = response_for_stars(
            wanted_level if wanted else 0
        )
        if wanted:
            max_active = max(_CRIME_AMBIENT, chase_n)
            interval = star_interval
        else:
            max_active = _CRIME_AMBIENT
            interval = _CRIME_SPAWN_INTERVAL

        self._recycle_distant(player_state)

        if len(self.cruisers) < max_active:
            if wanted:
                self._spawn_timer = min(self._spawn_timer, 0.55)
            self._spawn_timer -= dt
            if self._spawn_timer <= 0.0:
                if self._try_spawn(player_state):
                    self._spawn_timer = interval
                else:
                    self._spawn_timer = min(4.0, interval * 0.35)
        else:
            self._spawn_timer = min(self._spawn_timer, interval)

        self._trim_crime_fleet(max_active)

        replan_budget = [0]
        self._active_pursuit = None
        chase_target = PlayerDriveState(
            x=chase_x,
            y=chase_y,
            speed=player_state.speed,
            heading=player_state.heading,
            hit_solid=player_state.hit_solid,
            on_arterial=player_state.on_arterial,
        )
        responders = self._crime_responders(chase_n if wanted else 0, chase_x, chase_y)
        for i, cruiser in enumerate(responders):
            cruiser.box_role = i
        for cruiser in list(self.cruisers):
            cruiser.ram_cd = max(0.0, cruiser.ram_cd - dt)
            should_chase = wanted and cruiser in responders
            if not should_chase:
                cruiser.box_role = 0
            if should_chase and cruiser.state != _STATE_PURSUIT:
                self._begin_crime_pursuit(cruiser)
            elif not should_chase and cruiser.state == _STATE_PURSUIT:
                self._enter_cooldown(cruiser)
            if cruiser.state == _STATE_PURSUIT:
                self._active_pursuit = cruiser
            events.extend(
                self._update_cruiser_crime(
                    cruiser, dt, chase_target, replan_budget
                )
            )
        return events

    def collide_player(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        speed: float,
        heading_deg: float,
    ) -> tuple[float, float, float, bool]:
        """Push the player out of cruisers. Returns ``(x, y, damage, hit)``."""
        damage = 0.0
        hit = False
        hx, hy = _heading_xy(heading_deg)
        for cruiser in self.cruisers:
            cx = cruiser.node.getX()
            cy = cruiser.node.getY()
            dx = x - cx
            dy = y - cy
            d2 = dx * dx + dy * dy
            min_dist = radius + _NPC_COLLIDE_RADIUS
            if d2 >= min_dist * min_dist or d2 < 1e-8:
                continue
            d = math.sqrt(d2)
            overlap = min_dist - d
            nx = dx / d
            ny = dy / d
            x += nx * overlap
            y += ny * overlap
            hit = True
            closing = abs(speed) + abs(cruiser.speed)
            approaching = (hx * speed) * (-nx) + (hy * speed) * (-ny)
            if cruiser.ram_cd <= 0.0 and (closing > 7.0 or approaching > 4.0):
                ram = cruiser.state == _STATE_PURSUIT
                scale = 1.15 if ram else 0.55
                damage += min(32.0, max(0.0, (closing - 5.0) * scale))
                cruiser.ram_cd = 0.8
                if ram:
                    cruiser.speed = max(4.0, cruiser.speed * 0.72)
        return x, y, damage, hit

    def _crime_responders(
        self, chase_n: int, chase_x: float, chase_y: float
    ) -> list[PatrolCruiser]:
        if chase_n <= 0 or not self.cruisers:
            return []
        ranked = sorted(
            self.cruisers,
            key=lambda c: math.hypot(
                c.node.getX() - chase_x, c.node.getY() - chase_y
            ),
        )
        return ranked[:chase_n]

    def _trim_crime_fleet(self, max_active: int) -> None:
        """Drop extras, preferring idle patrols over active pursuers."""
        while len(self.cruisers) > max_active:
            idle = [c for c in self.cruisers if c.state != _STATE_PURSUIT]
            victim = idle[-1] if idle else self.cruisers[-1]
            self._destroy_cruiser(victim)

    def cop_positions(self) -> list[tuple[float, float]]:
        return [(c.node.getX(), c.node.getY()) for c in self.cruisers]

    def pursuing_nodes(self) -> list[NodePath]:
        """Cruisers currently chasing a wanted Free Roam player."""
        return [
            cruiser.node
            for cruiser in self.cruisers
            if cruiser.state == _STATE_PURSUIT
        ]

    def reset(self) -> None:
        """Clear the fleet (call on a fresh drive session)."""
        for cruiser in list(self.cruisers):
            self._destroy_cruiser(cruiser)
        self.cruisers.clear()
        self._spawn_timer = 2.0
        self._active_pursuit = None
        self._crime_mode = False
        self._crime_wanted = False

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
        if self._crime_mode:
            shown = 2
            filled = min(shown, self.patrol_level)
            stars = "★" * filled + "☆" * (shown - filled)
            return f"PATROL: {stars}"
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
            speed_cmd=_PATROL_SPEED,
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
            self._snap_to_path(cruiser)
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

    def _begin_crime_pursuit(self, cruiser: PatrolCruiser) -> None:
        cruiser.state = _STATE_PURSUIT
        cruiser.violation = "crime"
        cruiser.ticket_progress = 0.0
        cruiser.escape_timer = 0.0
        cruiser.station_timer = 0.0
        cruiser.needs_replan = True
        self._apply_lightbar(cruiser, mode="pursuit")

    def _update_cruiser_crime(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        chase_target: PlayerDriveState,
        replan_budget: list[int],
    ) -> list[EnforcementEvent]:
        if cruiser.state == _STATE_COOLDOWN:
            self._tick_cooldown(cruiser, dt, replan_budget)
            self._sync_ring(cruiser)
            return []
        if cruiser.state == _STATE_PURSUIT:
            self._tick_crime_pursuit(cruiser, dt, chase_target, replan_budget)
            self._sync_ring(cruiser)
            return []
        self._tick_crime_patrol(cruiser, dt, replan_budget)
        self._sync_ring(cruiser)
        return []

    def _tick_crime_patrol(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        replan_budget: list[int],
    ) -> None:
        """Free Roam patrol: drive the graph, ignore traffic violations."""
        self._apply_lightbar(cruiser, mode="patrol")
        if cruiser.station_timer > 0.0:
            cruiser.station_timer -= dt
            cruiser.speed = max(0.0, cruiser.speed - _BRAKE * dt)
            cruiser.speed_cmd = cruiser.speed
            cruiser.yaw_rate = 0.0
            if cruiser.station_timer <= 0.0:
                cruiser.needs_replan = True
        elif cruiser.needs_replan or len(cruiser.path) < 2:
            self._try_replan(cruiser, replan_budget)
            if not cruiser.needs_replan and len(cruiser.path) >= 2:
                self._snap_to_path(cruiser)
        else:
            self._drive(cruiser, dt)

    def _tick_crime_pursuit(
        self,
        cruiser: PatrolCruiser,
        dt: float,
        chase_target: PlayerDriveState,
        replan_budget: list[int],
    ) -> None:
        """Chase the Free Roam suspect. Arrest is owned by CrimeWatch."""
        cruiser.strobe_t += dt
        self._apply_lightbar(cruiser, mode="pursuit", t=cruiser.strobe_t)
        dist = math.hypot(
            cruiser.node.getX() - chase_target.x,
            cruiser.node.getY() - chase_target.y,
        )
        # Close-range lunge so pursuit cars ram or cut the suspect off.
        if dist < 13.5:
            self._ram_toward(cruiser, chase_target, dt)
            return
        cruiser.replan_cooldown -= dt
        if (
            cruiser.needs_replan
            or len(cruiser.path) < 2
            or cruiser.replan_cooldown <= 0.0
        ):
            if replan_budget[0] < _REPLANS_PER_FRAME + 2:
                self._assign_pursuit_route(cruiser, chase_target)
                cruiser.replan_cooldown = _PURSUIT_REPLAN_INTERVAL
                replan_budget[0] += 1
        if len(cruiser.path) >= 2:
            self._drive(cruiser, dt)

    def _ram_toward(
        self,
        cruiser: PatrolCruiser,
        player: PlayerDriveState,
        dt: float,
    ) -> None:
        """Leave the lane briefly and steer into the suspect."""
        px = cruiser.node.getX()
        py = cruiser.node.getY()
        aim_x = player.x
        aim_y = player.y
        if cruiser.box_role > 0 and abs(player.speed) > 3.5:
            hx, hy = _heading_xy(player.heading)
            left_x, left_y = -hy, hx
            ahead = 7.5 if cruiser.box_role == 1 else 4.0
            side = 0.0
            if cruiser.box_role == 2:
                side = 3.4
            elif cruiser.box_role >= 3:
                side = -3.4
            aim_x = player.x + hx * ahead + left_x * side
            aim_y = player.y + hy * ahead + left_y * side
        dx = aim_x - px
        dy = aim_y - py
        dist = math.hypot(dx, dy)
        desired = (
            math.degrees(math.atan2(-dx, dy)) if dist > 1e-4 else cruiser.heading
        )
        delta = _angle_delta(cruiser.heading, desired)
        max_step = _MAX_STEER_RATE * 1.15 * dt
        if abs(delta) <= max_step:
            cruiser.heading = desired
        else:
            cruiser.heading = (cruiser.heading + math.copysign(max_step, delta)) % 360.0
        hx, hy = _heading_xy(cruiser.heading)
        cruiser.fwd_x, cruiser.fwd_y = hx, hy
        target_speed = _PURSUIT_SPEED if dist > 2.4 else max(6.0, abs(player.speed) * 0.85)
        if cruiser.speed < target_speed:
            cruiser.speed = min(target_speed, cruiser.speed + _PURSUIT_ACCEL * 1.2 * dt)
        else:
            cruiser.speed = max(target_speed, cruiser.speed - _BRAKE * dt)
        cruiser.speed_cmd = cruiser.speed
        nx = px + hx * cruiser.speed * dt
        ny = py + hy * cruiser.speed * dt
        if self._colliders is not None:
            nx, ny, hit_solid = self._colliders.resolve_circle(
                nx, ny, _NPC_COLLIDE_RADIUS
            )
            if hit_solid:
                cruiser.speed = min(cruiser.speed, max(_CORNER_SPEED_MIN, cruiser.speed * 0.7))
                cruiser.needs_replan = True
        cruiser.node.setPos(nx, ny, self._surface_z)
        cruiser.node.setH(cruiser.heading)
        cruiser.yaw_rate = 0.0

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
        self._apply_lightbar(cruiser, mode="patrol")

        if cruiser.station_timer > 0.0:
            cruiser.station_timer -= dt
            cruiser.speed = max(0.0, cruiser.speed - _BRAKE * dt)
            cruiser.speed_cmd = cruiser.speed
            cruiser.yaw_rate = 0.0
            if cruiser.station_timer <= 0.0:
                cruiser.needs_replan = True
        elif cruiser.needs_replan or len(cruiser.path) < 2:
            self._try_replan(cruiser, replan_budget)
            if not cruiser.needs_replan and len(cruiser.path) >= 2:
                self._snap_to_path(cruiser)
        else:
            self._drive(cruiser, dt)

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
        if len(cruiser.path) >= 2:
            self._drive(cruiser, dt)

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
        self._apply_lightbar(cruiser, mode="cooldown")
        if cruiser.needs_replan or len(cruiser.path) < 2:
            self._try_replan(cruiser, replan_budget)
            if not cruiser.needs_replan and len(cruiser.path) >= 2:
                self._snap_to_path(cruiser)
        else:
            self._drive(cruiser, dt)
        if cruiser.cooldown_timer <= 0.0:
            cruiser.state = _STATE_PATROL
            cruiser.violation = ""
            cruiser.pursuit_goal = ""
            cruiser.ticket_progress = 0.0
            cruiser.escape_timer = 0.0
            self._apply_lightbar(cruiser, mode="patrol")
        return []

    def _enter_cooldown(self, cruiser: PatrolCruiser) -> None:
        cruiser.state = _STATE_COOLDOWN
        cruiser.cooldown_timer = _COOLDOWN_TIME
        cruiser.ticket_progress = 0.0
        cruiser.escape_timer = 0.0
        cruiser.pursuit_goal = ""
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
    # Routing / placement (filleted path + pure-pursuit, mirrors NpcTraffic)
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
        cruiser.path_nodes = node_path
        self._rebuild_drive_path(cruiser)
        self._project_progress(cruiser, cruiser.node.getX(), cruiser.node.getY())
        cruiser.needs_replan = False

    def _assign_pursuit_route(
        self, cruiser: PatrolCruiser, player: PlayerDriveState
    ) -> None:
        """Route along the street graph toward an intercept ahead of the taxi.

        Avoids the old nearest-node thrash (and random neighbor fan-out) that
        made pursuits look like off-road wandering.
        """
        if cruiser.box_role > 0 and abs(player.speed) > 3.0:
            hx, hy = _heading_xy(player.heading)
            left_x, left_y = -hy, hx
            ahead = 18.0 if cruiser.box_role == 1 else 11.0
            side = 0.0
            if cruiser.box_role == 2:
                side = 6.0
            elif cruiser.box_role >= 3:
                side = -6.0
            predicted = Vec3(
                player.x + hx * ahead + left_x * side,
                player.y + hy * ahead + left_y * side,
                self._surface_z,
            )
            goal_id = self._graph.nearest_node(predicted)
        else:
            goal_id = self._pursuit_goal_node(player, cruiser.pursuit_goal)

        # Keep the current road path when it still leads through the chase goal.
        if (
            not cruiser.needs_replan
            and len(cruiser.path) >= 2
            and len(cruiser.path_nodes) >= 2
            and self._remaining_path(cruiser) > _PURSUIT_KEEP_PATH_REMAINING
            and goal_id in cruiser.path_nodes
        ):
            cruiser.pursuit_goal = goal_id
            return

        start_id = self._pursuit_start_node(cruiser)
        if start_id == goal_id:
            alt = self._best_pursuit_neighbor(start_id, player)
            if alt is None:
                cruiser.needs_replan = True
                return
            goal_id = alt

        node_path = find_path_astar(self._graph, start_id, goal_id)
        if len(node_path) < 2:
            cruiser.needs_replan = True
            return
        # Keep world pose; only retarget the path under the wheels.
        px, py = cruiser.node.getX(), cruiser.node.getY()
        cruiser.path_nodes = node_path
        cruiser.pursuit_goal = goal_id
        self._rebuild_drive_path(cruiser)
        self._project_progress(cruiser, px, py)
        cruiser.needs_replan = False

    def _pursuit_start_node(self, cruiser: PatrolCruiser) -> str:
        """Intersection to begin A* from — prefer one already ahead on-route."""
        pos = cruiser.node.getPos()
        nearest = self._graph.nearest_node(pos)
        if len(cruiser.path_nodes) < 2:
            return nearest
        hx, hy = cruiser.fwd_x, cruiser.fwd_y
        best_id: str | None = None
        best_ahead = 3.0
        for nid in cruiser.path_nodes:
            node = self._graph.nodes[nid]
            dx = node.x - pos.x
            dy = node.y - pos.y
            if math.hypot(dx, dy) < 3.0:
                continue
            ahead = dx * hx + dy * hy
            if ahead > best_ahead:
                best_ahead = ahead
                best_id = nid
        return best_id if best_id is not None else nearest

    def _pursuit_goal_node(
        self, player: PlayerDriveState, current_goal: str = ""
    ) -> str:
        """Pick a road-graph intercept: prefer the street the taxi is on/heading to."""
        immediate = self._graph.nearest_node(
            Vec3(player.x, player.y, self._surface_z)
        )
        ahead = self._ahead_road_node(player) or immediate

        hx, hy = _heading_xy(player.heading)
        look = max(_PURSUIT_LOOKAHEAD_MIN, abs(player.speed) * _PURSUIT_LOOKAHEAD_TIME)
        predicted = self._graph.closest_point_on_roads(
            Vec3(player.x + hx * look, player.y + hy * look, self._surface_z)
        )
        intercept = self._graph.nearest_node(predicted)

        if abs(player.speed) > 3.0:
            goal = ahead if ahead != immediate else intercept
        else:
            goal = immediate

        # Hysteresis so the chase does not flip-flop every replan tick.
        if current_goal and current_goal in self._graph.nodes:
            cur = self._graph.nodes[current_goal]
            new = self._graph.nodes[goal]
            d_cur = math.hypot(cur.x - player.x, cur.y - player.y)
            d_new = math.hypot(new.x - player.x, new.y - player.y)
            if (
                d_cur <= _PURSUIT_GOAL_STICK_RANGE
                and d_cur <= d_new + _PURSUIT_GOAL_STICK_SLACK
            ):
                return current_goal
        return goal

    def _ahead_road_node(self, player: PlayerDriveState) -> str | None:
        """Endpoint of the player's current road segment they are driving toward."""
        edge = self._nearest_undirected_edge(player.x, player.y)
        if edge is None:
            return None
        a_id, b_id = edge
        a = self._graph.nodes[a_id]
        b = self._graph.nodes[b_id]
        hx, hy = _heading_xy(player.heading)
        score_a = (a.x - player.x) * hx + (a.y - player.y) * hy
        score_b = (b.x - player.x) * hx + (b.y - player.y) * hy
        if score_a >= score_b and score_a > -2.0:
            return a_id
        if score_b > -2.0:
            return b_id
        return None

    def _nearest_undirected_edge(
        self, x: float, y: float
    ) -> tuple[str, str] | None:
        best: tuple[str, str] | None = None
        best_d2 = float("inf")
        seen: set[tuple[str, str]] = set()
        for a_id, neighbors in self._graph.edges.items():
            pa = self._graph.nodes[a_id]
            for b_id, _cost in neighbors:
                key = (a_id, b_id) if a_id < b_id else (b_id, a_id)
                if key in seen:
                    continue
                seen.add(key)
                pb = self._graph.nodes[b_id]
                abx = pb.x - pa.x
                aby = pb.y - pa.y
                ab_len2 = abx * abx + aby * aby
                if ab_len2 < 1e-8:
                    continue
                t = ((x - pa.x) * abx + (y - pa.y) * aby) / ab_len2
                t = max(0.0, min(1.0, t))
                dx = pa.x + abx * t - x
                dy = pa.y + aby * t - y
                d2 = dx * dx + dy * dy
                if d2 < best_d2:
                    best_d2 = d2
                    best = (a_id, b_id)
        return best

    def _best_pursuit_neighbor(
        self, start_id: str, player: PlayerDriveState
    ) -> str | None:
        """When already on the goal node, extend along the road toward the taxi."""
        neighbors = list(self._graph.neighbors(start_id))
        if not neighbors:
            return None
        start = self._graph.nodes[start_id]
        hx, hy = _heading_xy(player.heading)
        to_player_x = player.x - start.x
        to_player_y = player.y - start.y
        to_len = math.hypot(to_player_x, to_player_y)
        if to_len > 1e-4:
            to_player_x /= to_len
            to_player_y /= to_len
        else:
            to_player_x, to_player_y = hx, hy

        best_id: str | None = None
        best_score = -1e9
        for nid, _cost in neighbors:
            node = self._graph.nodes[nid]
            dx = node.x - start.x
            dy = node.y - start.y
            dist = math.hypot(dx, dy)
            if dist < 1e-4:
                continue
            dx /= dist
            dy /= dist
            # Bias toward the taxi, with a bit of the taxi's heading for intercepts.
            score = dx * to_player_x + dy * to_player_y
            score += 0.35 * (dx * hx + dy * hy)
            if score > best_score:
                best_score = score
                best_id = nid
        return best_id

    def _rebuild_drive_path(self, cruiser: PatrolCruiser) -> None:
        if len(cruiser.path_nodes) < 2:
            cruiser.path = []
            cruiser.seg_i = 0
            cruiser.dist = 0.0
            return
        centerline = [Vec3(self._graph.nodes[nid]) for nid in cruiser.path_nodes]
        filleted = _fillet_path(centerline, _FILLET_RADIUS, _FILLET_SAMPLES)
        cruiser.path = _offset_polyline(filleted, cruiser.lane)
        if cruiser.seg_i >= max(0, len(cruiser.path) - 1):
            cruiser.seg_i = max(0, len(cruiser.path) - 2)
            cruiser.dist = 0.0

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

    def _drive(self, cruiser: PatrolCruiser, dt: float) -> None:
        cruise = (
            _PURSUIT_SPEED
            if cruiser.state == _STATE_PURSUIT
            else _PATROL_SPEED
        )
        corner_cap = self._corner_speed_cap(cruiser)
        if cruiser.state == _STATE_PURSUIT:
            corner_cap = max(corner_cap, _PURSUIT_CORNER_FLOOR)
        end_cap = self._path_end_speed_cap(cruiser)
        target = min(cruise, corner_cap, end_cap)

        blend = 1.0 - math.exp(-_SPEED_FILTER_HZ * dt)
        cruiser.speed_cmd += (target - cruiser.speed_cmd) * blend
        cmd = cruiser.speed_cmd

        if cruiser.speed < cmd:
            accel = (
                _PURSUIT_ACCEL
                if cruiser.state == _STATE_PURSUIT
                else _ACCEL
            )
            gap_up = cmd - cruiser.speed
            if gap_up < 3.0:
                accel *= max(0.3, gap_up / 3.0)
            cruiser.speed = min(cmd, cruiser.speed + accel * dt)
        elif cruiser.speed > cmd:
            gap = cruiser.speed - cmd
            brake = (
                _COAST_BRAKE + (_BRAKE - _COAST_BRAKE) * min(1.0, gap / 2.5)
                if gap < 2.5
                else _BRAKE
            )
            cruiser.speed = max(cmd, cruiser.speed - brake * dt)

        self._integrate_bicycle(cruiser, dt)

    def _corner_speed_cap(self, cruiser: PatrolCruiser) -> float:
        d0 = self._path_dir_at(cruiser, 0.0)
        if d0 is None:
            return (
                _PURSUIT_SPEED
                if cruiser.state == _STATE_PURSUIT
                else _PATROL_SPEED
            )
        cruise = (
            _PURSUIT_SPEED
            if cruiser.state == _STATE_PURSUIT
            else _PATROL_SPEED
        )
        worst_dot = 1.0
        for ahead in (3.5, 6.0, 9.0, 12.0, _CORNER_LOOK):
            d1 = self._path_dir_at(cruiser, ahead)
            if d1 is None:
                break
            dot = max(-1.0, min(1.0, d0[0] * d1[0] + d0[1] * d1[1]))
            weight = 1.0 - 0.28 * (ahead / _CORNER_LOOK)
            worst_dot = min(worst_dot, 1.0 - (1.0 - dot) * weight)
        if worst_dot >= _CORNER_DOT_FULL:
            return cruise
        floor = (
            _PURSUIT_CORNER_FLOOR
            if cruiser.state == _STATE_PURSUIT
            else _CORNER_SPEED_MIN
        )
        if worst_dot <= _CORNER_DOT_SHARP:
            return floor
        t = (worst_dot - _CORNER_DOT_SHARP) / (
            _CORNER_DOT_FULL - _CORNER_DOT_SHARP
        )
        t = t * t * (3.0 - 2.0 * t)
        return floor + (cruise - floor) * t

    def _path_end_speed_cap(self, cruiser: PatrolCruiser) -> float:
        remaining = self._remaining_path(cruiser)
        cruise = (
            _PURSUIT_SPEED
            if cruiser.state == _STATE_PURSUIT
            else _PATROL_SPEED
        )
        if remaining > 10.0:
            return cruise
        if remaining < 1.0:
            return _CORNER_SPEED_MIN * 0.5
        return max(_CORNER_SPEED_MIN, cruise * (remaining / 10.0))

    def _remaining_path(self, cruiser: PatrolCruiser) -> float:
        if len(cruiser.path) < 2 or cruiser.seg_i >= len(cruiser.path) - 1:
            return 0.0
        a = cruiser.path[cruiser.seg_i]
        b = cruiser.path[cruiser.seg_i + 1]
        remaining = max(0.0, math.hypot(b.x - a.x, b.y - a.y) - cruiser.dist)
        for i in range(cruiser.seg_i + 1, len(cruiser.path) - 1):
            p0 = cruiser.path[i]
            p1 = cruiser.path[i + 1]
            remaining += math.hypot(p1.x - p0.x, p1.y - p0.y)
        return remaining

    def _snap_to_path(self, cruiser: PatrolCruiser) -> None:
        if len(cruiser.path) < 2:
            return
        cx, cy, fx, fy = self._path_pose(cruiser)
        cruiser.fwd_x, cruiser.fwd_y = fx, fy
        cruiser.heading = math.degrees(math.atan2(-fx, fy))
        cruiser.yaw_rate = 0.0
        cruiser.node.setPos(cx, cy, self._surface_z)
        cruiser.node.setH(cruiser.heading)

    def _integrate_bicycle(self, cruiser: PatrolCruiser, dt: float) -> None:
        if len(cruiser.path) < 2:
            return

        turn_cut = max(0.55, 1.0 - min(0.5, abs(cruiser.yaw_rate) / _MAX_STEER_RATE))
        look_ahead = max(
            _LOOK_AHEAD_MIN * 0.75,
            min(
                _LOOK_AHEAD_MAX,
                max(cruiser.speed, 1.0) * _LOOK_AHEAD_TIME,
            )
            * turn_cut,
        )
        look = self._sample_path_point(cruiser, look_ahead)
        if look is None:
            return

        px = cruiser.node.getX()
        py = cruiser.node.getY()
        dx = look.x - px
        dy = look.y - py
        ld2 = dx * dx + dy * dy
        if ld2 > 1e-8:
            chase = math.degrees(math.atan2(-dx, dy))
            _tx, _ty, tfx, tfy = self._path_pose(cruiser)
            tangent = math.degrees(math.atan2(-tfx, tfy))
            desired = _lerp_angle(chase, tangent, _PATH_TANGENT_BLEND)
            alpha = math.radians(_angle_delta(cruiser.heading, desired))
            alpha = max(-math.radians(55.0), min(math.radians(55.0), alpha))
            curvature = 2.0 * math.sin(alpha) / math.sqrt(ld2)
        else:
            curvature = 0.0

        target_yaw = math.degrees(cruiser.speed * curvature)
        target_yaw = max(-_MAX_STEER_RATE, min(_MAX_STEER_RATE, target_yaw))
        if cruiser.speed < 2.5 and abs(target_yaw) < 8.0 and abs(curvature) > 0.02:
            target_yaw = math.copysign(max(abs(target_yaw), 20.0), target_yaw)

        yaw_blend = 1.0 - math.exp(-_YAW_FILTER_HZ * dt)
        cruiser.yaw_rate += (target_yaw - cruiser.yaw_rate) * yaw_blend
        cruiser.heading = (cruiser.heading + cruiser.yaw_rate * dt) % 360.0

        hx = -math.sin(math.radians(cruiser.heading))
        hy = math.cos(math.radians(cruiser.heading))
        cruiser.fwd_x, cruiser.fwd_y = hx, hy

        travel = cruiser.speed * dt
        nx = px + hx * travel
        ny = py + hy * travel

        path_x, path_y, _sfx, _sfy = self._path_pose(cruiser)
        ex = path_x - nx
        ey = path_y - ny
        err = math.hypot(ex, ey)
        if err > 0.06:
            soft = 1.0 - math.exp(-2.4 * dt)
            t = min(1.0, err / _LATERAL_REJOIN)
            strength = _LATERAL_SOFT + (_LATERAL_PULL - _LATERAL_SOFT) * (t * t)
            nx += ex * soft * strength
            ny += ey * soft * strength

        if self._colliders is not None:
            nx, ny, hit_solid = self._colliders.resolve_circle(
                nx, ny, _NPC_COLLIDE_RADIUS
            )
            if hit_solid:
                cruiser.speed = min(
                    cruiser.speed, max(_CORNER_SPEED_MIN, cruiser.speed * 0.82)
                )
                cruiser.speed_cmd = min(cruiser.speed_cmd, cruiser.speed)
                self._project_progress(cruiser, nx, ny)
            elif err > _LATERAL_REJOIN:
                self._project_progress(cruiser, nx, ny)
            else:
                self._advance_path(cruiser, travel)
        elif err > _LATERAL_REJOIN:
            self._project_progress(cruiser, nx, ny)
        else:
            self._advance_path(cruiser, travel)

        cruiser.node.setPos(nx, ny, self._surface_z)
        cruiser.node.setH(cruiser.heading)

        if cruiser.seg_i >= len(cruiser.path) - 1:
            cruiser.needs_replan = True
            end = cruiser.path[-1]
            cruiser.node.setPos(end.x, end.y, self._surface_z)
            cruiser.speed = max(0.0, cruiser.speed * 0.4)
            cruiser.speed_cmd = cruiser.speed
            cruiser.yaw_rate = 0.0

    def _advance_path(self, cruiser: PatrolCruiser, travel: float) -> None:
        remaining = travel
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

    def _project_progress(self, cruiser: PatrolCruiser, x: float, y: float) -> None:
        if len(cruiser.path) < 2:
            return
        best_i = 0
        best_dist = 0.0
        best_d2 = 1e30
        start = max(0, cruiser.seg_i - 4)
        end = min(len(cruiser.path) - 1, cruiser.seg_i + 14)
        for lo, hi in ((start, end), (0, len(cruiser.path) - 1)):
            for i in range(lo, hi):
                a = cruiser.path[i]
                b = cruiser.path[i + 1]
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
        cruiser.seg_i = best_i
        cruiser.dist = best_dist

    def _sample_path_point(self, cruiser: PatrolCruiser, ahead: float) -> Vec3 | None:
        if len(cruiser.path) < 2:
            return None
        i = cruiser.seg_i
        dist = cruiser.dist + ahead
        while i < len(cruiser.path) - 1:
            a = cruiser.path[i]
            b = cruiser.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                i += 1
                continue
            if dist <= seg_len:
                t = dist / seg_len
                return Vec3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z)
            dist -= seg_len
            i += 1
        return Vec3(cruiser.path[-1])

    def _path_pose(
        self, cruiser: PatrolCruiser
    ) -> tuple[float, float, float, float]:
        if len(cruiser.path) < 2:
            return (
                cruiser.node.getX(),
                cruiser.node.getY(),
                cruiser.fwd_x,
                cruiser.fwd_y,
            )
        i = min(cruiser.seg_i, len(cruiser.path) - 2)
        a = cruiser.path[i]
        b = cruiser.path[i + 1]
        dx = b.x - a.x
        dy = b.y - a.y
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            return a.x, a.y, cruiser.fwd_x, cruiser.fwd_y
        t = max(0.0, min(1.0, cruiser.dist / seg_len))
        return a.x + dx * t, a.y + dy * t, dx / seg_len, dy / seg_len

    def _path_dir_at(
        self, cruiser: PatrolCruiser, ahead: float
    ) -> tuple[float, float] | None:
        if len(cruiser.path) < 2:
            return None
        i = cruiser.seg_i
        dist = cruiser.dist + ahead
        while i < len(cruiser.path) - 1:
            a = cruiser.path[i]
            b = cruiser.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                i += 1
                continue
            if dist <= seg_len:
                return (b.x - a.x) / seg_len, (b.y - a.y) / seg_len
            dist -= seg_len
            i += 1
        a = cruiser.path[-2]
        b = cruiser.path[-1]
        seg_len = math.hypot(b.x - a.x, b.y - a.y)
        if seg_len < 1e-4:
            return cruiser.fwd_x, cruiser.fwd_y
        return (b.x - a.x) / seg_len, (b.y - a.y) / seg_len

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


def _angle_delta(from_deg: float, to_deg: float) -> float:
    return (to_deg - from_deg + 180.0) % 360.0 - 180.0


def _lerp_angle(a_deg: float, b_deg: float, t: float) -> float:
    return (a_deg + _angle_delta(a_deg, b_deg) * t) % 360.0


__all__ = [
    "EnforcementEvent",
    "EnforcementManager",
    "PlayerDriveState",
]
