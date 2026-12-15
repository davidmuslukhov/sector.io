"""Highway-ring racing mode: NPC pack, lap tracking, and race-only barriers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from panda3d.core import Material, NodePath, Vec3

from city.car import CAR_MESH_SCALE, make_npc_car
from city.collision import CollisionWorld
from city.gps import RoadGraph
from city.mesh import box_instance
from city.npc_traffic import _fillet_path, _offset_polyline

_TOTAL_LAPS = 4
_RACER_COUNT = 5
_COUNTDOWN_BEAT = 1.0
_GO_HOLD = 0.85
# Lane convention matches npc_traffic: left-normal * lane; negative = right / inside.
_DRIVE_LANE = -0.55
_LINE_LANE = -0.95  # inside racing line through corners
_STRAIGHT_LANE = -0.35
_PASS_LANE = 0.55  # outside (left of travel) for overtakes
_FILLET_RADIUS = 2.8
_FILLET_SAMPLES = 10
_COLLIDE_RADIUS = 0.42 * CAR_MESH_SCALE
_GRID_SPACING = 4.6
_BASE_CRUISE = 22.5
_CRUISE_SPREAD = 2.8
_RUBBER_CATCHUP = 1.12
_RUBBER_EASE = 0.92
_RUBBER_GAP = 35.0
_RUBBER_SOFT = 18.0

# Tuned closer to the player taxi so packs don't feel glued or floaty.
_ACCEL = 26.0
_LAUNCH_ACCEL = 34.0
_BRAKE = 32.0
_COAST_BRAKE = 5.5
_SPEED_FILTER_HZ = 3.2
_YAW_FILTER_HZ = 8.0
_MAX_STEER_RATE = 125.0
_LOOK_AHEAD_TIME = 0.55
_LOOK_AHEAD_MIN = 3.0
_LOOK_AHEAD_MAX = 11.0
_CORNER_LOOK = 30.0
_CORNER_SPEED_MIN = 10.5
_CORNER_DOT_FULL = 0.992
_CORNER_DOT_SHARP = 0.35
_BRAKE_DECEL = 28.0  # used for look-ahead brake distance
_LATERAL_REJOIN = 2.0
_LATERAL_PULL = 0.38
_LATERAL_SOFT = 0.16
_PATH_TANGENT_BLEND = 0.35
_LANE_BLEND_HZ = 2.8
_FOLLOW_TIME_GAP = 0.38
_FOLLOW_MIN_GAP = 2.4
_FOLLOW_RANGE = 16.0
_OVERTAKE_RANGE = 11.0
_WRONG_WAY_SECONDS = 1.1
_BARRIER_THICK = 0.65
_ARTERIAL_SEAL = 3.6

_RACER_COLOURS: tuple[tuple[float, float, float], ...] = (
    (0.85, 0.15, 0.12),
    (0.12, 0.35, 0.85),
    (0.95, 0.95, 0.92),
    (0.1, 0.1, 0.12),
    (0.15, 0.7, 0.35),
)

_BEST_TIME_PATH = Path.home() / ".crazy_taxi_race_best_time"
_BEST_PLACE_PATH = Path.home() / ".crazy_taxi_race_best_place"


@dataclass
class RaceHudState:
    phase: str  # countdown | racing | finished
    countdown_label: str
    lap: int
    total_laps: int
    place: int
    field_size: int
    elapsed: float
    wrong_way: bool
    finished: bool
    finish_place: int
    finish_time: float
    prompt: str


@dataclass
class _Racer:
    node: NodePath
    personality: float
    base_cruise: float
    cruise_speed: float
    skill: float = 1.0  # corner exit / apex confidence
    aggression: float = 0.5  # following gap + overtake hunger
    patience: float = 0.5  # how long before attempting a pass
    launch_delay: float = 0.0
    lane: float = _DRIVE_LANE
    lane_target: float = _DRIVE_LANE
    pass_timer: float = 0.0
    blocked_t: float = 0.0
    speed: float = 0.0
    speed_cmd: float = 0.0
    heading: float = 0.0
    yaw_rate: float = 0.0
    fwd_x: float = 0.0
    fwd_y: float = 1.0
    path: list[Vec3] = field(default_factory=list)
    seg_i: int = 0
    dist: float = 0.0
    lap: int = 0
    progress_s: float = 0.0
    last_s: float = 0.0
    finished: bool = False
    finish_time: float | None = None
    braking: bool = False
    taillight_mat: Material | None = None


def load_best_time() -> float:
    try:
        return max(0.0, float(_BEST_TIME_PATH.read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return 0.0


def load_best_place() -> int:
    try:
        value = int(float(_BEST_PLACE_PATH.read_text(encoding="utf-8").strip()))
        return value if 1 <= value <= 6 else 0
    except (OSError, ValueError):
        return 0


def save_best_time(seconds: float) -> None:
    try:
        _BEST_TIME_PATH.write_text(f"{seconds:.3f}\n", encoding="utf-8")
    except OSError:
        pass


def save_best_place(place: int) -> None:
    try:
        _BEST_PLACE_PATH.write_text(f"{place}\n", encoding="utf-8")
    except OSError:
        pass


def format_race_time(seconds: float) -> str:
    if seconds <= 0.0:
        return "--:--.--"
    minutes = int(seconds // 60.0)
    rem = seconds - minutes * 60.0
    return f"{minutes:02d}:{rem:05.2f}"


def extract_highway_ring(graph: RoadGraph) -> list[str]:
    """Closed CCW list of ``hwy-*`` node ids around the outer ring."""
    start = "hwy-n-w"
    if start not in graph.nodes:
        return []
    ring: list[str] = [start]
    prev: str | None = None
    cur = start
    for _ in range(len(graph.nodes) + 4):
        candidates = [
            nid
            for nid, _cost in graph.neighbors(cur)
            if nid.startswith("hwy") and nid != prev
        ]
        if not candidates:
            break
        nxt: str | None = None
        for nid in candidates:
            if nid == start and len(ring) > 3:
                nxt = start
                break
            if nid not in ring:
                nxt = nid
                break
        if nxt is None:
            # Prefer unvisited; otherwise geometric CCW pick.
            cur_pos = graph.nodes[cur]
            best_ang = None
            for nid in candidates:
                if nid in ring and not (nid == start and len(ring) > 3):
                    continue
                p = graph.nodes[nid]
                ang = math.atan2(p.y - cur_pos.y, p.x - cur_pos.x)
                if best_ang is None or ang < best_ang:
                    best_ang = ang
                    nxt = nid
        if nxt is None:
            break
        if nxt == start:
            break
        ring.append(nxt)
        prev = cur
        cur = nxt
    return ring


def build_race_barriers(
    *,
    highway_half: float,
    highway_width: float,
    corner_r: float,
    corner_segs: int,
    arterial_x: float,
    arterial_y: float,
) -> CollisionWorld:
    """Invisible walls on the city-side curb, sealing arterial shortcuts."""
    world = CollisionWorld(cell_size=8.0)
    half = float(highway_half)
    width = float(highway_width)
    cr = min(float(corner_r), half * 0.45)
    s = half - cr
    inner = half - width * 0.5
    thick = _BARRIER_THICK
    # Wall sits just inside the inner curb (toward city center).
    wall_outer = inner - 0.05
    wall_inner = wall_outer - thick
    gap = _ARTERIAL_SEAL

    def add_straight(*, horizontal: bool, positive: bool) -> None:
        """Inner-curb wall along a straight; arterial mouths sealed separately."""
        lo = -s
        hi = s
        if horizontal:
            y0 = wall_inner if positive else -wall_outer
            y1 = wall_outer if positive else -wall_inner
            world.add_rect(lo, hi, y0, y1)
        else:
            x0 = wall_inner if positive else -wall_outer
            x1 = wall_outer if positive else -wall_inner
            world.add_rect(x0, x1, lo, hi)

    add_straight(horizontal=True, positive=True)
    add_straight(horizontal=True, positive=False)
    add_straight(horizontal=False, positive=True)
    add_straight(horizontal=False, positive=False)

    # Seal arterial mouths: short walls across junctions on the city side.
    seal = gap
    # North junction: wall south of highway along arterial approach.
    world.add_rect(
        arterial_x - seal,
        arterial_x + seal,
        wall_inner - 0.15,
        wall_outer + 0.05,
    )
    # South
    world.add_rect(
        arterial_x - seal,
        arterial_x + seal,
        -wall_outer - 0.05,
        -wall_inner + 0.15,
    )
    # East
    world.add_rect(
        wall_inner - 0.15,
        wall_outer + 0.05,
        arterial_y - seal,
        arterial_y + seal,
    )
    # West
    world.add_rect(
        -wall_outer - 0.05,
        -wall_inner + 0.15,
        arterial_y - seal,
        arterial_y + seal,
    )

    # Stepped boxes along inner corner arcs.
    segs = max(4, int(corner_segs))
    inner_r = cr - width * 0.5
    for cx, cy, a0, a1 in (
        (s, s, math.pi * 0.5, 0.0),  # NE
        (s, -s, 0.0, -math.pi * 0.5),  # SE
        (-s, -s, -math.pi * 0.5, -math.pi),  # SW
        (-s, s, math.pi, math.pi * 0.5),  # NW
    ):
        for i in range(segs):
            t0 = i / segs
            t1 = (i + 1) / segs
            ang = a0 + (a1 - a0) * (0.5 * (t0 + t1))
            # Place box slightly inside the inner curb radius.
            r = inner_r - thick * 0.55
            bx = cx + r * math.cos(ang)
            by = cy + r * math.sin(ang)
            world.add_box(bx, by, thick * 1.1, thick * 1.1)

    return world


def _angle_delta(from_deg: float, to_deg: float) -> float:
    return (to_deg - from_deg + 180.0) % 360.0 - 180.0


def _lerp_angle(a_deg: float, b_deg: float, t: float) -> float:
    return (a_deg + _angle_delta(a_deg, b_deg) * t) % 360.0


class RaceManager:
    """Owns race NPCs, countdown, lap/position logic, and the finish stripe."""

    def __init__(
        self,
        parent: NodePath,
        graph: RoadGraph,
        *,
        highway_half: float,
        highway_width: float,
        corner_r: float,
        corner_segs: int,
        arterial_x: float,
        arterial_y: float,
        surface_z: float,
        barriers: CollisionWorld,
    ) -> None:
        self._graph = graph
        self._surface_z = surface_z
        self._barriers = barriers
        self._highway_half = float(highway_half)
        self._arterial_x = float(arterial_x)
        self._root = parent.attachNewNode("racing")
        self._root.hide()

        self._ring_ids = extract_highway_ring(graph)
        if len(self._ring_ids) < 4:
            raise RuntimeError("Highway ring graph is missing; cannot start racing")

        # Closed centerline (duplicate first point at end for fillets), then lane.
        centerline = [Vec3(graph.nodes[nid]) for nid in self._ring_ids]
        centerline.append(Vec3(centerline[0]))
        filleted = _fillet_path(centerline, _FILLET_RADIUS, _FILLET_SAMPLES)
        # Drop the duplicated close point if fillet kept it adjacent.
        if len(filleted) > 2:
            if math.hypot(
                filleted[-1].x - filleted[0].x, filleted[-1].y - filleted[0].y
            ) < 0.05:
                filleted = filleted[:-1]
        self._path = _offset_polyline(filleted, _DRIVE_LANE)
        # Keep an explicit closing vertex so path cursors wrap cleanly.
        if len(self._path) >= 2:
            first = self._path[0]
            last = self._path[-1]
            if math.hypot(last.x - first.x, last.y - first.y) > 0.05:
                self._path.append(Vec3(first))
            else:
                self._path[-1] = Vec3(first)
        self._loop_length = 0.0
        for i in range(len(self._path) - 1):
            a = self._path[i]
            b = self._path[i + 1]
            self._loop_length += math.hypot(b.x - a.x, b.y - a.y)
        if self._loop_length < 10.0:
            raise RuntimeError("Race loop path is degenerate")

        # Finish line at north arterial projected onto the race path.
        self._finish_s = self._nearest_progress(self._arterial_x, self._highway_half)
        self._finish_stripe = self._build_finish_stripe(
            parent=self._root,
            highway_width=highway_width,
        )
        self._finish_stripe.hide()

        # Distinct driver profiles so the pack doesn't drive identically.
        profiles = (
            (0.96, 0.78, 0.85, 0.35, 0.08),  # skill, personality, aggression, patience, launch
            (1.05, 1.02, 0.55, 0.55, 0.16),
            (0.90, 0.94, 0.70, 0.40, 0.05),
            (1.10, 1.08, 0.45, 0.70, 0.22),
            (0.98, 1.00, 0.92, 0.25, 0.12),
        )
        self.racers: list[_Racer] = []
        for i in range(_RACER_COUNT):
            colour = _RACER_COLOURS[i % len(_RACER_COLOURS)]
            mesh = make_npc_car(self._root, colour=colour)
            mesh.hide()
            skill, personality, aggression, patience, launch = profiles[
                i % len(profiles)
            ]
            base = _BASE_CRUISE + (i - 2) * (_CRUISE_SPREAD / max(1, _RACER_COUNT - 1))
            start_lane = _DRIVE_LANE + (0.22 if i % 2 else -0.18)
            racer = _Racer(
                node=mesh,
                personality=personality,
                base_cruise=base,
                cruise_speed=base * personality,
                skill=skill,
                aggression=aggression,
                patience=patience,
                launch_delay=launch,
                lane=start_lane,
                lane_target=start_lane,
                path=list(self._path),
                taillight_mat=mesh.getPythonTag("taillight_material"),
            )
            self.racers.append(racer)

        self.phase = "idle"
        self.elapsed = 0.0
        self._countdown_t = 0.0
        self._go_t = 0.0
        self._player_lap = 0
        self._player_s = 0.0
        self._player_last_s = 0.0
        self._player_finished = False
        self._player_finish_time = 0.0
        self._player_finish_place = 0
        self._wrong_way_t = 0.0
        self._scores_written = False
        self.best_time = load_best_time()
        self.best_place = load_best_place()

    @property
    def active(self) -> bool:
        return self.phase in ("countdown", "racing", "finished")

    @property
    def input_allowed(self) -> bool:
        return self.phase in ("racing", "finished")

    @property
    def total_laps(self) -> int:
        return _TOTAL_LAPS

    def begin(self, player_car: NodePath) -> None:
        self._root.show()
        self._finish_stripe.show()
        self._place_grid(player_car)
        self.phase = "countdown"
        self.elapsed = 0.0
        self._countdown_t = _COUNTDOWN_BEAT * 3.0
        self._go_t = 0.0
        self._player_finished = False
        self._player_finish_time = 0.0
        self._player_finish_place = 0
        self._wrong_way_t = 0.0
        self._scores_written = False
        for i, racer in enumerate(self.racers):
            racer.node.show()
            racer.speed = 0.0
            racer.speed_cmd = 0.0
            racer.yaw_rate = 0.0
            racer.finished = False
            racer.finish_time = None
            racer.lap = 0
            racer.pass_timer = 0.0
            racer.blocked_t = 0.0
            racer.braking = False
            racer.launch_delay = (0.05 + 0.04 * i + 0.08 * (1.0 - racer.aggression))

    def restart(self, player_car: NodePath) -> None:
        self.begin(player_car)

    def end(self) -> None:
        self.phase = "idle"
        self._root.hide()
        self._finish_stripe.hide()
        for racer in self.racers:
            racer.node.hide()
            racer.speed = 0.0

    def soft_push_player(
        self, x: float, y: float, radius: float
    ) -> tuple[float, float]:
        other_r = _COLLIDE_RADIUS
        for racer in self.racers:
            if racer.node.isHidden():
                continue
            cx = racer.node.getX()
            cy = racer.node.getY()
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

    def update(
        self,
        dt: float,
        *,
        player_x: float,
        player_y: float,
        player_speed: float,
    ) -> RaceHudState:
        if self.phase == "countdown":
            self._countdown_t -= dt
            if self._countdown_t <= 0.0:
                self.phase = "racing"
                self.elapsed = 0.0
                self._go_t = _GO_HOLD
            self._hold_grid_speeds()
            self._sync_player_progress(player_x, player_y, advancing=False)
        elif self.phase == "racing":
            self.elapsed += dt
            if self._go_t > 0.0:
                self._go_t = max(0.0, self._go_t - dt)
            if self._wrong_way_t > 0.0:
                self._wrong_way_t = max(0.0, self._wrong_way_t - dt)
            self._sync_player_progress(player_x, player_y, advancing=True)
            self._drive_racers(dt, player_x, player_y, player_speed)
            if self._player_lap >= _TOTAL_LAPS and not self._player_finished:
                self._finish_player()
        elif self.phase == "finished":
            # Keep NPCs that haven't finished easing to a stop on-path.
            self._drive_racers(dt, player_x, player_y, player_speed, freeze_all=True)

        place = self._player_place()
        return RaceHudState(
            phase=self.phase,
            countdown_label=self._countdown_label(),
            lap=min(self._player_lap + 1, _TOTAL_LAPS),
            total_laps=_TOTAL_LAPS,
            place=place,
            field_size=1 + len(self.racers),
            elapsed=self.elapsed,
            wrong_way=self._wrong_way_t > 0.0,
            finished=self._player_finished,
            finish_place=self._player_finish_place,
            finish_time=self._player_finish_time,
            prompt="R restart · Backspace menu",
        )

    def maybe_update_high_scores(self) -> tuple[float, int]:
        """Write best time / place after a finish. Returns (best_time, best_place)."""
        if not self._player_finished or self._scores_written:
            return self.best_time, self.best_place
        self._scores_written = True
        time_s = self._player_finish_time
        place = self._player_finish_place
        if time_s > 0.0 and (self.best_time <= 0.0 or time_s < self.best_time):
            self.best_time = time_s
            save_best_time(time_s)
        if place >= 1 and (self.best_place <= 0 or place < self.best_place):
            self.best_place = place
            save_best_place(place)
        return self.best_time, self.best_place

    # ------------------------------------------------------------------
    # Setup helpers
    # ------------------------------------------------------------------

    def _build_finish_stripe(
        self, *, parent: NodePath, highway_width: float
    ) -> NodePath:
        stripe = parent.attachNewNode("finish-stripe")
        mat = Material()
        mat.setAmbient((0.75, 0.75, 0.78, 1))
        mat.setDiffuse((0.95, 0.95, 0.98, 1))
        mat.setSpecular((0.2, 0.2, 0.22, 1))
        mat.setShininess(12)
        # Alternating checkers across the highway width.
        checks = 6
        check_w = highway_width / checks
        px, py, fx, fy = self._pose_at_progress(self._finish_s)
        # Along-track thin, across-track = highway width.
        along = 1.15
        for i in range(checks):
            # Local across offset from centerline toward outer/inner.
            across = (i + 0.5) * check_w - highway_width * 0.5
            # Path tangent (fx,fy); left normal (-fy, fx).
            lx = -fy
            ly = fx
            cx = px + lx * across
            cy = py + ly * across
            tile = box_instance(stripe, check_w * 0.92, along, 0.04)
            if i % 2 == 0:
                tile.setColor(0.95, 0.95, 0.98, 1)
            else:
                tile.setColor(0.08, 0.08, 0.1, 1)
            tile.setPos(cx, cy, self._surface_z + 0.03)
            heading = math.degrees(math.atan2(-fx, fy))
            tile.setH(heading)
            tile.setMaterial(mat, 1)
        return stripe

    def _place_grid(self, player_car: NodePath) -> None:
        # Entire grid sits past the finish line so nobody scores a free lap on GO.
        slots = 1 + len(self.racers)
        rear_gap = 2.8
        for slot in range(slots):
            # Slot 0 (pole) furthest forward; higher slots stack behind.
            ahead = rear_gap + (slots - 1 - slot) * _GRID_SPACING
            s = (self._finish_s + ahead) % self._loop_length
            px, py, fx, fy = self._pose_at_progress(s)
            heading = math.degrees(math.atan2(-fx, fy))
            if slot == 0:
                player_car.setPos(px, py, self._surface_z)
                player_car.setH(heading)
                self._player_lap = 0
                self._player_s = s
                self._player_last_s = s
            else:
                racer = self.racers[slot - 1]
                racer.path = list(self._path)
                self._set_arc_progress(racer, s)
                # Stagger grid across the lane so the pack isn't a single file.
                left_nx, left_ny = -fy, fx
                lane_delta = racer.lane - _DRIVE_LANE
                sx = px + left_nx * lane_delta
                sy = py + left_ny * lane_delta
                racer.node.setPos(sx, sy, self._surface_z)
                racer.node.setH(heading)
                racer.heading = heading
                racer.fwd_x, racer.fwd_y = fx, fy
                racer.progress_s = s
                racer.last_s = s
                racer.lap = 0
                racer.lane_target = racer.lane
                racer.cruise_speed = racer.base_cruise * racer.personality

    # ------------------------------------------------------------------
    # Player progress / finish
    # ------------------------------------------------------------------

    def _sync_player_progress(
        self, x: float, y: float, *, advancing: bool
    ) -> None:
        s = self._nearest_progress(x, y)
        if advancing:
            crossed = self._crossed_finish(self._player_last_s, s)
            if crossed > 0:
                self._player_lap += crossed
                self._wrong_way_t = 0.0
            elif crossed < 0:
                self._wrong_way_t = _WRONG_WAY_SECONDS
            else:
                # Detect reverse travel without a full wrap.
                delta = s - self._player_last_s
                if delta > self._loop_length * 0.5:
                    delta -= self._loop_length
                elif delta < -self._loop_length * 0.5:
                    delta += self._loop_length
                if delta < -0.35:
                    self._wrong_way_t = _WRONG_WAY_SECONDS
        self._player_last_s = s
        self._player_s = s

    def _finish_player(self) -> None:
        self._player_finished = True
        self._player_finish_time = self.elapsed
        self._player_finish_place = self._player_place()
        self.phase = "finished"
        self.maybe_update_high_scores()

    def _player_place(self) -> int:
        player_key = self._entrant_key(
            lap=self._player_lap,
            s=self._player_s,
            finished=self._player_finished,
            finish_time=self._player_finish_time,
        )
        better = 0
        for racer in self.racers:
            key = self._entrant_key(
                lap=racer.lap,
                s=racer.progress_s,
                finished=racer.finished,
                finish_time=racer.finish_time or 0.0,
            )
            if key > player_key:
                better += 1
        return better + 1

    @staticmethod
    def _entrant_key(
        *,
        lap: int,
        s: float,
        finished: bool,
        finish_time: float,
    ) -> tuple:
        # Finished: earlier finish_time ranks higher (negate for > compare).
        # In progress: more laps / distance ranks higher.
        if finished:
            return (2, -finish_time)
        return (1, lap, s)

    def _countdown_label(self) -> str:
        if self.phase == "countdown":
            n = max(1, int(math.ceil(self._countdown_t)))
            return str(n)
        if self.phase == "racing" and self._go_t > 0.0:
            return "GO!"
        if self.phase == "finished":
            place = self._player_finish_place
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(place, "th")
            return (
                f"FINISHED  {place}{suffix}  {format_race_time(self._player_finish_time)}"
            )
        return ""

    # ------------------------------------------------------------------
    # NPC drive
    # ------------------------------------------------------------------

    def _hold_grid_speeds(self, *, freeze: bool = False) -> None:
        for racer in self.racers:
            racer.speed = 0.0
            racer.speed_cmd = 0.0
            racer.yaw_rate = 0.0
            if freeze and racer.taillight_mat is not None:
                racer.taillight_mat.setEmission((0.95, 0.08, 0.04, 1))

    def _drive_racers(
        self,
        dt: float,
        player_x: float,
        player_y: float,
        player_speed: float,
        *,
        freeze_all: bool = False,
    ) -> None:
        player_dist = self._player_lap * self._loop_length + self._player_s
        poses = [
            (r.node.getX(), r.node.getY(), r.heading, r.speed, r.lane)
            for r in self.racers
        ]
        for index, racer in enumerate(self.racers):
            if freeze_all or racer.finished:
                racer.speed = max(0.0, racer.speed - _BRAKE * dt)
                racer.speed_cmd = racer.speed
                racer.braking = racer.speed > 0.2
                if racer.speed < 0.15:
                    racer.speed = 0.0
                    racer.braking = False
                    self._apply_lights(racer)
                    continue
            else:
                if racer.launch_delay > 0.0:
                    racer.launch_delay = max(0.0, racer.launch_delay - dt)
                    racer.speed = 0.0
                    racer.speed_cmd = 0.0
                    racer.braking = False
                    self._apply_lights(racer)
                    continue

                self._apply_rubber_band(racer, player_dist)
                self._update_lane_choice(
                    racer, poses, index, player_x, player_y, player_speed, dt
                )
                corner = self._corner_speed_cap(racer)
                follow = self._follow_cap(
                    racer, poses, index, player_x, player_y, player_speed
                )
                target = min(racer.cruise_speed, corner, follow)
                blend = 1.0 - math.exp(-_SPEED_FILTER_HZ * dt)
                racer.speed_cmd += (target - racer.speed_cmd) * blend

                prev = racer.speed
                if racer.speed < racer.speed_cmd:
                    accel = _ACCEL
                    if racer.speed < 5.5:
                        # Stronger launch off the line / out of slow corners.
                        t = racer.speed / 5.5
                        accel = _ACCEL + (_LAUNCH_ACCEL - _ACCEL) * (1.0 - t)
                    gap_up = racer.speed_cmd - racer.speed
                    if gap_up < 2.5:
                        accel *= max(0.4, gap_up / 2.5)
                    racer.speed = min(racer.speed_cmd, racer.speed + accel * dt)
                    racer.braking = False
                elif racer.speed > racer.speed_cmd:
                    gap = racer.speed - racer.speed_cmd
                    if gap < 1.5:
                        brake = _COAST_BRAKE
                    elif gap < 4.0:
                        brake = _COAST_BRAKE + (_BRAKE - _COAST_BRAKE) * (
                            (gap - 1.5) / 2.5
                        )
                    else:
                        brake = _BRAKE
                    # Skilled drivers trail-brake a bit deeper into bends.
                    brake *= 0.9 + 0.2 * racer.skill
                    racer.speed = max(racer.speed_cmd, racer.speed - brake * dt)
                    racer.braking = racer.speed < prev - 0.05
                else:
                    racer.braking = False

            self._integrate(racer, dt)
            self._update_racer_lap(racer)
            self._apply_lights(racer)

        if not freeze_all:
            self._soft_separate_racers()

    def _apply_rubber_band(self, racer: _Racer, player_dist: float) -> None:
        racer_dist = racer.lap * self._loop_length + racer.progress_s
        gap = player_dist - racer_dist  # positive → player ahead
        # Smooth continuous rubber band instead of a hard step.
        if gap >= _RUBBER_SOFT:
            t = min(1.0, (gap - _RUBBER_SOFT) / (_RUBBER_GAP - _RUBBER_SOFT))
            mult = 1.0 + (_RUBBER_CATCHUP - 1.0) * (t * t)
        elif gap <= -_RUBBER_SOFT:
            t = min(1.0, (-gap - _RUBBER_SOFT) / (_RUBBER_GAP - _RUBBER_SOFT))
            mult = 1.0 + (_RUBBER_EASE - 1.0) * (t * t)
        else:
            mult = 1.0
        racer.cruise_speed = racer.base_cruise * racer.personality * mult

    def _update_lane_choice(
        self,
        racer: _Racer,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        player_speed: float,
        dt: float,
    ) -> None:
        line = self._racing_line_lane(racer)
        blocker = self._nearest_blocker(
            racer, poses, index, player_x, player_y, player_speed
        )
        if blocker is not None:
            ahead, ospeed, olane = blocker
            closing = racer.speed - ospeed
            trapped = ahead < _OVERTAKE_RANGE and (
                closing > 0.4
                or ospeed < racer.cruise_speed * 0.92
                or ospeed < 6.0
            )
            if trapped:
                racer.blocked_t += dt
            else:
                racer.blocked_t = max(0.0, racer.blocked_t - dt * 0.5)

            # Jump on a pass quickly when the car ahead is crawling.
            slow_leader = ospeed < 5.0
            ready_t = (0.12 if slow_leader else 0.35 + 0.55 * racer.patience) * (
                1.15 - 0.4 * racer.aggression
            )
            ready = racer.blocked_t > ready_t
            # Prefer outside pass; fall back to deeper inside if already outside.
            if ready and racer.pass_timer <= 0.0 and ahead > 1.6:
                clear_out = self._lane_clear(
                    racer, _PASS_LANE, poses, index, player_x, player_y
                )
                clear_in = self._lane_clear(
                    racer, _LINE_LANE, poses, index, player_x, player_y
                )
                if clear_out and abs(olane - _PASS_LANE) > 0.35:
                    racer.pass_timer = 2.2 + 0.8 * racer.aggression
                    racer.lane_target = _PASS_LANE
                elif clear_in and olane > -0.6:
                    racer.pass_timer = 1.8 + 0.5 * racer.aggression
                    racer.lane_target = _LINE_LANE
        else:
            racer.blocked_t = max(0.0, racer.blocked_t - dt)

        if racer.pass_timer > 0.0:
            racer.pass_timer = max(0.0, racer.pass_timer - dt)
            # End the pass early once the road ahead is open.
            if blocker is None or blocker[0] > 8.0:
                racer.pass_timer = min(racer.pass_timer, 0.35)
        else:
            # Mild defensive weave when the player is drafting closely behind.
            racer.lane_target = line
            px = racer.node.getX()
            py = racer.node.getY()
            hx, hy = racer.fwd_x, racer.fwd_y
            bx = player_x - px
            by = player_y - py
            behind = -(bx * hx + by * hy)
            lateral = -bx * hy + by * hx
            if (
                1.5 < behind < 7.0
                and abs(lateral) < 1.6
                and player_speed > racer.speed - 1.0
                and racer.aggression > 0.55
            ):
                # Move slightly toward the player's side to cover the pass.
                cover = math.copysign(0.28, lateral if abs(lateral) > 0.15 else 1.0)
                racer.lane_target = max(
                    _LINE_LANE, min(_PASS_LANE, line + cover)
                )

        lane_blend = 1.0 - math.exp(-_LANE_BLEND_HZ * dt)
        racer.lane += (racer.lane_target - racer.lane) * lane_blend

    def _racing_line_lane(self, racer: _Racer) -> float:
        """Bias inside through bends, unwind on straights."""
        sharpness = self._corner_sharpness(racer)
        # sharpness 0 = straight, 1 = tight.
        return _STRAIGHT_LANE + (_LINE_LANE - _STRAIGHT_LANE) * sharpness

    def _corner_sharpness(self, racer: _Racer) -> float:
        d0 = self._path_dir_at(racer, 0.0)
        if d0 is None:
            return 0.0
        worst = 1.0
        for ahead in (4.0, 8.0, 14.0, 22.0, _CORNER_LOOK):
            d1 = self._path_dir_at(racer, ahead)
            if d1 is None:
                break
            dot = max(-1.0, min(1.0, d0[0] * d1[0] + d0[1] * d1[1]))
            worst = min(worst, dot)
        if worst >= _CORNER_DOT_FULL:
            return 0.0
        if worst <= _CORNER_DOT_SHARP:
            return 1.0
        t = (_CORNER_DOT_FULL - worst) / (_CORNER_DOT_FULL - _CORNER_DOT_SHARP)
        return max(0.0, min(1.0, t))

    def _nearest_blocker(
        self,
        racer: _Racer,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        player_speed: float,
    ) -> tuple[float, float, float] | None:
        """Return (ahead_dist, speed, lane) for the closest car in our corridor."""
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        best: tuple[float, float, float] | None = None
        others: list[tuple[float, float, float, float, float]] = list(poses)
        others.append((player_x, player_y, 0.0, player_speed, _DRIVE_LANE))
        for j, (ox, oy, _oh, ospeed, olane) in enumerate(others):
            if j == index:
                continue
            dx = ox - px
            dy = oy - py
            ahead = dx * hx + dy * hy
            if ahead < 0.8 or ahead > _FOLLOW_RANGE:
                continue
            lateral = abs(-dx * hy + dy * hx)
            # Wider corridor while sharing a lane; ignore cars already clear beside us.
            if lateral > 1.55 and abs(olane - racer.lane) > 0.55:
                continue
            if lateral > 2.1:
                continue
            if best is None or ahead < best[0]:
                best = (ahead, ospeed, olane)
        return best

    def _lane_clear(
        self,
        racer: _Racer,
        lane: float,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
    ) -> bool:
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        left_nx, left_ny = -hy, hx
        lane_delta = lane - racer.lane
        others = [(p[0], p[1]) for i, p in enumerate(poses) if i != index]
        others.append((player_x, player_y))
        min_d = _COLLIDE_RADIUS * 2.25
        for dist in (2.0, 5.0, 8.5):
            cx = px + hx * dist + left_nx * lane_delta
            cy = py + hy * dist + left_ny * lane_delta
            for ox, oy in others:
                if math.hypot(ox - cx, oy - cy) < min_d:
                    return False
        return True

    def _soft_separate_racers(self) -> None:
        """Keep AI cars from occupying the same space after path integration."""
        n = len(self.racers)
        min_dist = _COLLIDE_RADIUS * 2.05
        for i in range(n):
            a = self.racers[i]
            if a.node.isHidden() or a.finished:
                continue
            ax, ay = a.node.getX(), a.node.getY()
            for j in range(i + 1, n):
                b = self.racers[j]
                if b.node.isHidden() or b.finished:
                    continue
                bx, by = b.node.getX(), b.node.getY()
                dx = ax - bx
                dy = ay - by
                d2 = dx * dx + dy * dy
                if d2 >= min_dist * min_dist or d2 < 1e-8:
                    continue
                d = math.sqrt(d2)
                push = (min_dist - d) * 0.5
                ux, uy = dx / d, dy / d
                ax2 = ax + ux * push
                ay2 = ay + uy * push
                bx2 = bx - ux * push
                by2 = by - uy * push
                ax2, ay2, _ = self._barriers.resolve_circle(ax2, ay2, _COLLIDE_RADIUS)
                bx2, by2, _ = self._barriers.resolve_circle(bx2, by2, _COLLIDE_RADIUS)
                a.node.setPos(ax2, ay2, self._surface_z)
                b.node.setPos(bx2, by2, self._surface_z)
                # Nudge the trailing car slower so packs don't keep interlocking.
                a_ahead = a.progress_s + a.lap * self._loop_length
                b_ahead = b.progress_s + b.lap * self._loop_length
                if a_ahead >= b_ahead:
                    b.speed = min(b.speed, a.speed * 0.92)
                    b.speed_cmd = min(b.speed_cmd, b.speed)
                else:
                    a.speed = min(a.speed, b.speed * 0.92)
                    a.speed_cmd = min(a.speed_cmd, a.speed)
                ax, ay = ax2, ay2

    def _update_racer_lap(self, racer: _Racer) -> None:
        # Project onto the closed loop so lap wraps match the player.
        s = self._nearest_progress(racer.node.getX(), racer.node.getY())
        crossed = self._crossed_finish(racer.last_s, s)
        if crossed > 0 and not racer.finished:
            racer.lap += crossed
            if racer.lap >= _TOTAL_LAPS:
                racer.finished = True
                racer.finish_time = self.elapsed
                racer.lap = _TOTAL_LAPS
        racer.last_s = s
        racer.progress_s = s

    def _lane_world_offset(
        self, racer: _Racer, tfx: float, tfy: float
    ) -> tuple[float, float]:
        left_nx, left_ny = -tfy, tfx
        delta = racer.lane - _DRIVE_LANE
        return left_nx * delta, left_ny * delta

    def _integrate(self, racer: _Racer, dt: float) -> None:
        if len(racer.path) < 2:
            return
        turn_cut = max(0.5, 1.0 - min(0.55, abs(racer.yaw_rate) / _MAX_STEER_RATE))
        look_ahead = max(
            _LOOK_AHEAD_MIN * 0.75,
            min(_LOOK_AHEAD_MAX, max(racer.speed, 1.0) * _LOOK_AHEAD_TIME) * turn_cut,
        )
        look = self._sample_path_point(racer, look_ahead)
        if look is None:
            return

        path_x, path_y, tfx, tfy = self._path_pose(racer)
        off_x, off_y = self._lane_world_offset(racer, tfx, tfy)
        # Offset the chase point into the racer's current lane.
        look_off_x, look_off_y = self._lane_world_offset(racer, tfx, tfy)
        # Prefer tangent at the look-ahead for better corner entry.
        look_dir = self._path_dir_at(racer, look_ahead)
        if look_dir is not None:
            look_off_x, look_off_y = self._lane_world_offset(
                racer, look_dir[0], look_dir[1]
            )

        px = racer.node.getX()
        py = racer.node.getY()
        dx = (look.x + look_off_x) - px
        dy = (look.y + look_off_y) - py
        ld2 = dx * dx + dy * dy
        if ld2 > 1e-8:
            chase = math.degrees(math.atan2(-dx, dy))
            tangent = math.degrees(math.atan2(-tfx, tfy))
            desired = _lerp_angle(chase, tangent, _PATH_TANGENT_BLEND)
            alpha = math.radians(_angle_delta(racer.heading, desired))
            alpha = max(-math.radians(50.0), min(math.radians(50.0), alpha))
            curvature = 2.0 * math.sin(alpha) / math.sqrt(ld2)
        else:
            curvature = 0.0

        target_yaw = math.degrees(racer.speed * curvature)
        target_yaw = max(-_MAX_STEER_RATE, min(_MAX_STEER_RATE, target_yaw))
        # Give slow cars enough yaw to finish the apex.
        if racer.speed < 3.0 and abs(target_yaw) < 10.0 and abs(curvature) > 0.015:
            target_yaw = math.copysign(max(abs(target_yaw), 20.0), target_yaw)

        yaw_blend = 1.0 - math.exp(-_YAW_FILTER_HZ * dt)
        racer.yaw_rate += (target_yaw - racer.yaw_rate) * yaw_blend
        racer.heading = (racer.heading + racer.yaw_rate * dt) % 360.0
        hx = -math.sin(math.radians(racer.heading))
        hy = math.cos(math.radians(racer.heading))
        racer.fwd_x, racer.fwd_y = hx, hy

        travel = racer.speed * dt
        nx = px + hx * travel
        ny = py + hy * travel

        target_x = path_x + off_x
        target_y = path_y + off_y
        ex = target_x - nx
        ey = target_y - ny
        err = math.hypot(ex, ey)
        if err > 0.05:
            soft = 1.0 - math.exp(-2.8 * dt)
            t = min(1.0, err / _LATERAL_REJOIN)
            strength = _LATERAL_SOFT + (_LATERAL_PULL - _LATERAL_SOFT) * (t * t)
            nx += ex * soft * strength
            ny += ey * soft * strength

        nx, ny, hit = self._barriers.resolve_circle(nx, ny, _COLLIDE_RADIUS)
        if hit:
            racer.speed = min(racer.speed, max(_CORNER_SPEED_MIN, racer.speed * 0.78))
            racer.speed_cmd = min(racer.speed_cmd, racer.speed)
            racer.braking = True
            self._project_progress(racer, nx, ny)
        elif err > _LATERAL_REJOIN:
            self._project_progress(racer, nx, ny)
        else:
            self._advance(racer, travel)
            # Closed path ends with a duplicate of the start vertex.
            if racer.seg_i >= len(racer.path) - 1:
                racer.seg_i = 0
                racer.dist = 0.0

        # Resync cursor from world pose so seam / lane offsets cannot desync.
        if hit or err > _LATERAL_REJOIN * 0.65:
            self._set_arc_progress(
                racer, self._nearest_progress(nx, ny) % max(self._loop_length, 1.0)
            )

        racer.node.setPos(nx, ny, self._surface_z)
        racer.node.setH(racer.heading)

    def _apply_lights(self, racer: _Racer) -> None:
        if racer.taillight_mat is None:
            return
        emit = (0.95, 0.08, 0.04, 1) if racer.braking else (0.18, 0.02, 0.01, 1)
        racer.taillight_mat.setEmission(emit)

    def _corner_speed_cap(self, racer: _Racer) -> float:
        """Brake early using distance-to-apex style caps, scaled by skill."""
        d0 = self._path_dir_at(racer, 0.0)
        if d0 is None:
            return racer.cruise_speed

        # Find the tightest bend ahead and how far away it is.
        worst_dot = 1.0
        worst_ahead = _CORNER_LOOK
        samples = (3.0, 6.0, 10.0, 15.0, 21.0, _CORNER_LOOK)
        for ahead in samples:
            d1 = self._path_dir_at(racer, ahead)
            if d1 is None:
                break
            dot = max(-1.0, min(1.0, d0[0] * d1[0] + d0[1] * d1[1]))
            if dot < worst_dot:
                worst_dot = dot
                worst_ahead = ahead

        if worst_dot >= _CORNER_DOT_FULL:
            return racer.cruise_speed

        if worst_dot <= _CORNER_DOT_SHARP:
            apex = _CORNER_SPEED_MIN
        else:
            t = (worst_dot - _CORNER_DOT_SHARP) / (
                _CORNER_DOT_FULL - _CORNER_DOT_SHARP
            )
            t = t * t * (3.0 - 2.0 * t)
            apex = _CORNER_SPEED_MIN + (racer.cruise_speed - _CORNER_SPEED_MIN) * t

        # Skilled drivers carry more speed; cautious ones lift earlier.
        apex *= 0.88 + 0.22 * racer.skill
        apex = max(_CORNER_SPEED_MIN * 0.85, min(racer.cruise_speed, apex))

        if racer.speed <= apex + 0.4:
            return max(apex, racer.speed * 0.98)

        # Required brake distance from current speed down to apex.
        v2 = racer.speed * racer.speed
        a2 = apex * apex
        need = max(0.0, (v2 - a2) / (2.0 * _BRAKE_DECEL))
        # Aggression shortens the brake point a little (late braking).
        need *= 1.12 - 0.25 * racer.aggression
        if worst_ahead > need + 4.0:
            # Still far — only a gentle lift.
            return min(racer.cruise_speed, apex + (racer.speed - apex) * 0.85)
        if worst_ahead <= need:
            return apex
        # Blend toward apex as we enter the braking zone.
        u = (worst_ahead - need) / 4.0
        u = max(0.0, min(1.0, u))
        return apex + (racer.cruise_speed - apex) * u

    def _follow_cap(
        self,
        racer: _Racer,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        player_speed: float,
    ) -> float:
        blocker = self._nearest_blocker(
            racer, poses, index, player_x, player_y, player_speed
        )
        if blocker is None:
            return racer.cruise_speed
        ahead, ospeed, olane = blocker
        lane_delta = abs(olane - racer.lane)
        # Committed pass / already beside them: don't sit on their bumper speed.
        if racer.pass_timer > 0.0 and lane_delta > 0.35:
            return racer.cruise_speed
        if lane_delta > 0.75:
            return racer.cruise_speed

        min_gap = _FOLLOW_MIN_GAP * (1.15 - 0.35 * racer.aggression)
        time_gap = _FOLLOW_TIME_GAP * (1.2 - 0.4 * racer.aggression)
        desired = min_gap + max(racer.speed, 1.0) * time_gap
        gap = ahead - (_COLLIDE_RADIUS * 2.0)
        if gap <= 0.25:
            # Still allow a crawl so we can steer out for a pass.
            return 1.8 if racer.pass_timer > 0.0 or racer.blocked_t > 0.4 else 0.0
        if gap >= desired + 3.0:
            return racer.cruise_speed

        # Match leader speed with a closing/opening term.
        closing = racer.speed - ospeed
        cap = ospeed + (gap - desired) * 1.6 - max(0.0, closing) * 0.7
        if gap < desired:
            cap = min(cap, ospeed * 0.98 + (gap / desired) * 2.0)

        # Creep up on a near-stopped car instead of freezing the whole pack.
        if ospeed < 4.0 and gap > 1.2:
            creep = 5.5 + 3.0 * racer.aggression
            if racer.pass_timer > 0.0:
                creep = max(creep, 9.0)
            cap = max(cap, min(creep, racer.cruise_speed * 0.55))

        return max(0.0, min(racer.cruise_speed, cap))

    # ------------------------------------------------------------------
    # Path utilities
    # ------------------------------------------------------------------

    def _crossed_finish(self, prev_s: float, new_s: float) -> int:
        """+1 forward finish cross, -1 reverse, 0 none.

        Uses unwrapped frame delta so projection spikes cannot invent laps.
        """
        loop = self._loop_length
        finish = self._finish_s
        delta = new_s - prev_s
        if delta > loop * 0.5:
            delta -= loop
        elif delta < -loop * 0.5:
            delta += loop
        # Ignore teleports / unstable projections (more than ~15 m in one tick).
        if abs(delta) < 1e-5 or abs(delta) > 15.0:
            return 0
        if delta > 0.0:
            dist_to_finish = (finish - prev_s) % loop
            if 0.0 < dist_to_finish <= delta:
                return 1
        else:
            dist_to_finish = (prev_s - finish) % loop
            if 0.0 < dist_to_finish <= -delta:
                return -1
        return 0

    @staticmethod
    def _polyline_length(points: list[Vec3]) -> float:
        total = 0.0
        for i in range(len(points) - 1):
            a, b = points[i], points[i + 1]
            total += math.hypot(b.x - a.x, b.y - a.y)
        # Close the loop.
        if len(points) >= 2:
            a, b = points[-1], points[0]
            total += math.hypot(b.x - a.x, b.y - a.y)
        return total

    def _nearest_progress(self, x: float, y: float) -> float:
        best_s = 0.0
        best_d2 = 1e30
        s_at = 0.0
        pts = self._path
        n = len(pts)
        if n < 2:
            return 0.0
        # Path is explicitly closed (last == first); iterate open segments only.
        for i in range(n - 1):
            a = pts[i]
            b = pts[i + 1]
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
            seg_len = math.sqrt(ab_len2)
            if d2 < best_d2:
                best_d2 = d2
                best_s = s_at + t * seg_len
            s_at += seg_len
        return best_s % self._loop_length

    def _pose_at_progress(self, s: float) -> tuple[float, float, float, float]:
        s = s % self._loop_length
        remaining = s
        pts = self._path
        n = len(pts)
        for i in range(n - 1):
            a = pts[i]
            b = pts[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                continue
            if remaining <= seg_len:
                t = remaining / seg_len
                fx, fy = (b.x - a.x) / seg_len, (b.y - a.y) / seg_len
                return a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, fx, fy
            remaining -= seg_len
        a = pts[-2]
        b = pts[-1]
        seg_len = math.hypot(b.x - a.x, b.y - a.y) or 1.0
        return a.x, a.y, (b.x - a.x) / seg_len, (b.y - a.y) / seg_len

    def _arc_length_progress(self, racer: _Racer) -> float:
        if len(racer.path) < 2:
            return 0.0
        s = 0.0
        for i in range(min(racer.seg_i, len(racer.path) - 1)):
            a = racer.path[i]
            b = racer.path[i + 1]
            s += math.hypot(b.x - a.x, b.y - a.y)
        return s + racer.dist

    def _set_arc_progress(self, racer: _Racer, s: float) -> None:
        # Map loop progress onto open polyline + implicit close edge.
        s = s % self._loop_length
        remaining = s
        racer.seg_i = 0
        racer.dist = 0.0
        pts = racer.path
        n = len(pts)
        # Use open segments only; if s falls on close edge, snap near end.
        open_len = 0.0
        for i in range(n - 1):
            open_len += math.hypot(pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y)
        if s > open_len:
            racer.seg_i = max(0, n - 2)
            a = pts[racer.seg_i]
            b = pts[racer.seg_i + 1]
            racer.dist = math.hypot(b.x - a.x, b.y - a.y)
            return
        while racer.seg_i < n - 1:
            a = pts[racer.seg_i]
            b = pts[racer.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                racer.seg_i += 1
                continue
            if remaining <= seg_len:
                racer.dist = remaining
                return
            remaining -= seg_len
            racer.seg_i += 1
        racer.seg_i = max(0, n - 2)
        racer.dist = 0.0

    def _advance(self, racer: _Racer, travel: float) -> None:
        remaining = travel
        while remaining > 0.0 and racer.seg_i < len(racer.path) - 1:
            a = racer.path[racer.seg_i]
            b = racer.path[racer.seg_i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                racer.seg_i += 1
                racer.dist = 0.0
                continue
            left = seg_len - racer.dist
            if remaining < left:
                racer.dist += remaining
                remaining = 0.0
            else:
                remaining -= left
                racer.seg_i += 1
                racer.dist = 0.0
        if racer.seg_i >= len(racer.path) - 1 and remaining > 0.0:
            # Continue onto the close edge by wrapping.
            a = racer.path[-1]
            b = racer.path[0]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if remaining >= seg_len:
                racer.seg_i = 0
                racer.dist = remaining - seg_len
                while racer.seg_i < len(racer.path) - 1 and racer.dist > 0.0:
                    a = racer.path[racer.seg_i]
                    b = racer.path[racer.seg_i + 1]
                    seg_len = math.hypot(b.x - a.x, b.y - a.y)
                    if racer.dist <= seg_len:
                        break
                    racer.dist -= seg_len
                    racer.seg_i += 1
            else:
                # Park at end; next integrate wrap will reset.
                racer.seg_i = len(racer.path) - 2
                racer.dist = math.hypot(
                    racer.path[-1].x - racer.path[-2].x,
                    racer.path[-1].y - racer.path[-2].y,
                )

    def _project_progress(self, racer: _Racer, x: float, y: float) -> None:
        if len(racer.path) < 2:
            return
        best_i = 0
        best_dist = 0.0
        best_d2 = 1e30
        start = max(0, racer.seg_i - 4)
        end = min(len(racer.path) - 1, racer.seg_i + 14)
        for i in range(start, end):
            a = racer.path[i]
            b = racer.path[i + 1]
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
        racer.seg_i = best_i
        racer.dist = best_dist

    def _sample_path_point(self, racer: _Racer, ahead: float) -> Vec3 | None:
        if len(racer.path) < 2:
            return None
        # Walk forward on the closed path (last vertex duplicates first).
        i = min(racer.seg_i, len(racer.path) - 2)
        dist = racer.dist + ahead
        n_seg = len(racer.path) - 1
        guard = 0
        while guard < n_seg + 2:
            a = racer.path[i]
            b = racer.path[i + 1]
            seg_len = math.hypot(b.x - a.x, b.y - a.y)
            if seg_len < 1e-4:
                i = (i + 1) % n_seg
                guard += 1
                continue
            if dist <= seg_len:
                t = dist / seg_len
                return Vec3(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z)
            dist -= seg_len
            i = (i + 1) % n_seg
            guard += 1
        return Vec3(racer.path[0])

    def _path_pose(self, racer: _Racer) -> tuple[float, float, float, float]:
        if len(racer.path) < 2:
            return racer.node.getX(), racer.node.getY(), racer.fwd_x, racer.fwd_y
        i = min(racer.seg_i, len(racer.path) - 2)
        a = racer.path[i]
        b = racer.path[i + 1]
        dx = b.x - a.x
        dy = b.y - a.y
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-4:
            return a.x, a.y, racer.fwd_x, racer.fwd_y
        t = max(0.0, min(1.0, racer.dist / seg_len))
        return a.x + dx * t, a.y + dy * t, dx / seg_len, dy / seg_len

    def _path_dir_at(self, racer: _Racer, ahead: float) -> tuple[float, float] | None:
        pt = self._sample_path_point(racer, ahead)
        pt2 = self._sample_path_point(racer, ahead + 0.5)
        if pt is None or pt2 is None:
            return None
        dx = pt2.x - pt.x
        dy = pt2.y - pt.y
        length = math.hypot(dx, dy)
        if length < 1e-6:
            return racer.fwd_x, racer.fwd_y
        return dx / length, dy / length
