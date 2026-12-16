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
# Pass/line offsets must exceed ~2× collide radius (~1.64) or soft-sep aborts overtakes.
_DRIVE_LANE = -0.55
_LINE_LANE = -1.45  # inside racing line / inside pass
_STRAIGHT_LANE = -0.35
_PASS_LANE = 1.25  # outside pass — ~1.8m from drive lane
_FILLET_RADIUS = 2.8
_FILLET_SAMPLES = 10
_COLLIDE_RADIUS = 0.42 * CAR_MESH_SCALE
_GRID_SPACING = 4.6
_BASE_CRUISE = 22.5
_CRUISE_SPREAD = 2.8
_RUBBER_CATCHUP = 1.12
_RUBBER_EASE = 0.97
_RUBBER_GAP = 35.0
_RUBBER_SOFT = 18.0

# Tuned closer to the player taxi so packs don't feel glued or floaty.
_ACCEL = 26.0
_LAUNCH_ACCEL = 34.0
_OVERTAKE_ACCEL = 44.0
_OVERTAKE_SPEED_MULT = 1.18  # burst above cruise while completing a pass
_BRAKE = 36.0
_HARD_BRAKE = 52.0
_COAST_BRAKE = 7.0
_SPEED_FILTER_HZ = 3.2
_SPEED_FILTER_BRAKE_HZ = 7.5  # snap speed_cmd down when lifting / yielding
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
_PASS_LANE_BLEND_HZ = 6.5  # snap into the pass lane once committed
_FOLLOW_TIME_GAP = 0.30
_FOLLOW_MIN_GAP = 2.05
_FOLLOW_RANGE = 16.0
_OVERTAKE_RANGE = 11.0
_PASS_CLEAR_LAT = 0.45  # ignore cars this far from the target lane
_WRONG_WAY_SECONDS = 1.1
_LAP_SPLIT_HOLD = 2.0
_CONTACT_STUN = 0.55
_RECOVER_HOLD = 0.85
_SLIPSTREAM_RANGE = 7.5
_SLIPSTREAM_BOOST = 1.09
_PASS_CORNER_ABORT = 0.55  # sharpness above this → don't start / abort dive
_PASS_COOLDOWN = 1.45
_SWITCHBACK_HOLD = 2.4
_BARRIER_THICK = 0.65
_ARTERIAL_SEAL = 3.6

# Driver roles: how the same tools get used.
_STYLE_ATTACKER = "attacker"
_STYLE_BLOCKER = "blocker"
_STYLE_SMOOTH = "smooth"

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
    gap_ahead: float | None = None  # seconds to car ahead; None if leading
    lap_split_label: str = ""
    finish_pb_delta: float | None = None  # finish_time - previous best; None if no PB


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
    style: str = _STYLE_SMOOTH  # attacker | blocker | smooth
    lane: float = _DRIVE_LANE
    lane_target: float = _DRIVE_LANE
    pass_timer: float = 0.0
    pass_target_dist: float = -1.0  # race distance of the car we're overtaking
    blocked_t: float = 0.0
    contact_stun: float = 0.0
    recover_t: float = 0.0
    pass_cooldown_t: float = 0.0
    pass_cooldown_side: float = 0.0
    switchback_t: float = 0.0
    switchback_lane: float = _PASS_LANE
    catchup: float = 0.0  # 0..1 rubber catch-up intent
    lead_ease: float = 0.0  # 0..1 lead-ease intent (safer line / earlier brake)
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

        # Distinct roles so the pack races differently, not just at different speeds.
        # (skill, personality, aggression, patience, launch, style)
        profiles = (
            (0.96, 0.78, 0.90, 0.28, 0.08, _STYLE_ATTACKER),
            (1.10, 1.04, 0.42, 0.68, 0.18, _STYLE_SMOOTH),
            (0.92, 0.94, 0.58, 0.52, 0.10, _STYLE_BLOCKER),
            (1.12, 1.08, 0.38, 0.74, 0.22, _STYLE_SMOOTH),
            (1.00, 0.98, 0.95, 0.20, 0.05, _STYLE_ATTACKER),
        )
        self.racers: list[_Racer] = []
        for i in range(_RACER_COUNT):
            colour = _RACER_COLOURS[i % len(_RACER_COLOURS)]
            mesh = make_npc_car(self._root, colour=colour)
            mesh.hide()
            skill, personality, aggression, patience, launch, style = profiles[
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
                style=style,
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
        self._player_lane = _DRIVE_LANE
        self._lap_start_elapsed = 0.0
        self._last_lap_time = 0.0
        self._lap_split_t = 0.0
        self._finish_pb_delta: float | None = None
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
        self._player_lane = _DRIVE_LANE
        self._lap_start_elapsed = 0.0
        self._last_lap_time = 0.0
        self._lap_split_t = 0.0
        self._finish_pb_delta = None
        for i, racer in enumerate(self.racers):
            racer.node.show()
            racer.speed = 0.0
            racer.speed_cmd = 0.0
            racer.yaw_rate = 0.0
            racer.finished = False
            racer.finish_time = None
            racer.lap = 0
            racer.pass_timer = 0.0
            racer.pass_target_dist = -1.0
            racer.blocked_t = 0.0
            racer.contact_stun = 0.0
            racer.recover_t = 0.0
            racer.pass_cooldown_t = 0.0
            racer.pass_cooldown_side = 0.0
            racer.switchback_t = 0.0
            racer.switchback_lane = _PASS_LANE
            racer.catchup = 0.0
            racer.lead_ease = 0.0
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
        self,
        x: float,
        y: float,
        radius: float,
        *,
        speed: float = 0.0,
        heading_deg: float = 0.0,
    ) -> tuple[float, float, float]:
        """Separate from AI cars and return (x, y, player_speed_scale)."""
        other_r = _COLLIDE_RADIUS
        heading = math.radians(heading_deg)
        pvx = -math.sin(heading) * speed
        pvy = math.cos(heading) * speed
        speed_scale = 1.0
        for racer in self.racers:
            if racer.node.isHidden() or racer.finished:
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
            ux, uy = dx / d, dy / d
            overlap = min_dist - d
            # Positional separation plus a slight lateral shove so bumps glance.
            shove = overlap + 0.08
            x += ux * shove
            y += uy * shove
            rvx = racer.fwd_x * racer.speed
            rvy = racer.fwd_y * racer.speed
            closing = (pvx - rvx) * (-ux) + (pvy - rvy) * (-uy)
            impact = max(0.0, closing) + overlap * 4.0
            player_damp = max(0.42, 1.0 - min(0.55, impact * 0.045))
            speed_scale = min(speed_scale, player_damp)
            # Transfer hit onto the AI so the player can force a pass.
            ai_cut = max(0.35, 1.0 - min(0.5, impact * 0.04))
            racer.speed *= ai_cut
            racer.speed_cmd = min(racer.speed_cmd, racer.speed)
            racer.contact_stun = max(racer.contact_stun, _CONTACT_STUN)
            racer.recover_t = max(racer.recover_t, _RECOVER_HOLD)
            racer.pass_timer = 0.0
            racer.blocked_t = 0.0
            # Nudge AI toward the clearer side instead of re-stabbing the bumper.
            left_nx, left_ny = -racer.fwd_y, racer.fwd_x
            lateral = ux * left_nx + uy * left_ny
            prefer = _PASS_LANE if lateral >= 0.0 else _LINE_LANE
            racer.lane_target = prefer
            nx = cx - ux * (overlap * 0.35)
            ny = cy - uy * (overlap * 0.35)
            nx, ny, _ = self._barriers.resolve_circle(nx, ny, _COLLIDE_RADIUS)
            racer.node.setPos(nx, ny, self._surface_z)
        return x, y, speed_scale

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
                self._lap_start_elapsed = 0.0
                self._go_t = _GO_HOLD
            self._hold_grid_speeds()
            self._sync_player_progress(player_x, player_y, advancing=False)
        elif self.phase == "racing":
            self.elapsed += dt
            if self._go_t > 0.0:
                self._go_t = max(0.0, self._go_t - dt)
            if self._wrong_way_t > 0.0:
                self._wrong_way_t = max(0.0, self._wrong_way_t - dt)
            if self._lap_split_t > 0.0:
                self._lap_split_t = max(0.0, self._lap_split_t - dt)
            self._sync_player_progress(player_x, player_y, advancing=True)
            self._drive_racers(dt, player_x, player_y, player_speed)
            if self._player_lap >= _TOTAL_LAPS and not self._player_finished:
                self._finish_player()
        elif self.phase == "finished":
            if self._lap_split_t > 0.0:
                self._lap_split_t = max(0.0, self._lap_split_t - dt)
            # Keep NPCs that haven't finished easing to a stop on-path.
            self._drive_racers(dt, player_x, player_y, player_speed, freeze_all=True)

        place = self._player_place()
        gap_ahead = None
        if self.phase in ("racing", "finished") and not self._player_finished:
            gap_ahead = self._gap_ahead_seconds(player_speed)
        split_label = ""
        if self._lap_split_t > 0.0 and self._last_lap_time > 0.0:
            split_label = f"LAP {format_race_time(self._last_lap_time)}"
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
            gap_ahead=gap_ahead,
            lap_split_label=split_label,
            finish_pb_delta=self._finish_pb_delta,
        )

    def maybe_update_high_scores(self) -> tuple[float, int]:
        """Write best time / place after a finish. Returns (best_time, best_place)."""
        if not self._player_finished or self._scores_written:
            return self.best_time, self.best_place
        self._scores_written = True
        time_s = self._player_finish_time
        place = self._player_finish_place
        if self.best_time > 0.0:
            self._finish_pb_delta = time_s - self.best_time
        else:
            self._finish_pb_delta = None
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
        self._player_lane = self._estimate_lane(x, y, s)
        if advancing:
            crossed = self._crossed_finish(self._player_last_s, s)
            if crossed > 0:
                # Record split for completed laps (not the finish flag itself).
                lap_time = self.elapsed - self._lap_start_elapsed
                if lap_time > 0.15:
                    self._last_lap_time = lap_time
                    self._lap_split_t = _LAP_SPLIT_HOLD
                self._lap_start_elapsed = self.elapsed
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

    def _estimate_lane(self, x: float, y: float, s: float) -> float:
        """Project world position onto path left-normal as a lane offset."""
        pose = self._pose_at_progress(s)
        if pose is None:
            return _DRIVE_LANE
        px, py, fx, fy = pose
        left_nx, left_ny = -fy, fx
        lateral = (x - px) * left_nx + (y - py) * left_ny
        return max(_LINE_LANE - 0.2, min(_PASS_LANE + 0.2, _DRIVE_LANE + lateral))

    def _gap_ahead_seconds(self, player_speed: float) -> float | None:
        """Signed interval to the next car ahead; None when leading."""
        player_dist = self._player_lap * self._loop_length + self._player_s
        best_gap = None
        leader_speed = abs(player_speed)
        for racer in self.racers:
            if racer.node.isHidden():
                continue
            racer_dist = racer.lap * self._loop_length + racer.progress_s
            gap = racer_dist - player_dist
            if gap <= 0.05:
                continue
            if best_gap is None or gap < best_gap:
                best_gap = gap
                leader_speed = max(1.5, abs(racer.speed), abs(player_speed) * 0.85)
        if best_gap is None:
            return None
        return best_gap / leader_speed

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
            if racer.contact_stun > 0.0:
                racer.contact_stun = max(0.0, racer.contact_stun - dt)
            if racer.recover_t > 0.0:
                racer.recover_t = max(0.0, racer.recover_t - dt)
            if racer.pass_cooldown_t > 0.0:
                racer.pass_cooldown_t = max(0.0, racer.pass_cooldown_t - dt)
            if racer.switchback_t > 0.0:
                racer.switchback_t = max(0.0, racer.switchback_t - dt)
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

                self._apply_pack_intent(racer, index, player_dist)
                slip = self._slipstream_mult(
                    racer, poses, index, player_x, player_y, player_speed
                )
                racer.cruise_speed *= slip
                self._update_lane_choice(
                    racer, poses, index, player_x, player_y, player_speed, dt
                )
                corner = self._corner_speed_cap(racer)
                follow = self._follow_cap(
                    racer, poses, index, player_x, player_y, player_speed
                )
                passing = racer.pass_timer > 0.0
                cruise = racer.cruise_speed
                if passing:
                    # Burst above cruise so overtakes of player / AI actually complete.
                    # Still respect a hard traffic follow cap when the lane isn't clear yet.
                    burst = cruise * _OVERTAKE_SPEED_MULT * (
                        0.94 + 0.12 * racer.aggression + 0.08 * racer.catchup
                    )
                    target = min(burst, corner, follow)
                else:
                    target = min(cruise, corner, follow)
                if racer.contact_stun > 0.0:
                    # Brief post-bump cruise cut so packs break apart.
                    target *= 0.72
                elif racer.recover_t > 0.0:
                    target *= 0.88
                # Track targets faster when lifting so decel isn't mushy.
                filt_hz = (
                    _SPEED_FILTER_BRAKE_HZ
                    if target < racer.speed_cmd - 0.75
                    else _SPEED_FILTER_HZ
                )
                blend = 1.0 - math.exp(-filt_hz * dt)
                racer.speed_cmd += (target - racer.speed_cmd) * blend

                prev = racer.speed
                if racer.speed < racer.speed_cmd:
                    if passing or (racer.catchup > 0.25 and target > cruise * 0.98):
                        accel = _OVERTAKE_ACCEL * (0.9 + 0.2 * racer.skill)
                    else:
                        accel = _ACCEL * (0.92 + 0.16 * racer.skill)
                    if racer.speed < 5.5:
                        # Stronger launch off the line / out of slow corners.
                        t = racer.speed / 5.5
                        accel = max(
                            accel,
                            (_ACCEL + (_LAUNCH_ACCEL - _ACCEL) * (1.0 - t))
                            * (0.9 + 0.2 * racer.skill),
                        )
                    gap_up = racer.speed_cmd - racer.speed
                    if gap_up < 2.5 and not passing:
                        accel *= max(0.4, gap_up / 2.5)
                    racer.speed = min(racer.speed_cmd, racer.speed + accel * dt)
                    racer.braking = False
                elif racer.speed > racer.speed_cmd:
                    gap = racer.speed - racer.speed_cmd
                    # Hard stop when traffic / corners demand a real lift.
                    yielding = follow < cruise * 0.85 or corner < cruise * 0.8
                    if gap < 1.2 and not yielding:
                        brake = _COAST_BRAKE
                    elif gap < 3.5 and not yielding:
                        brake = _COAST_BRAKE + (_BRAKE - _COAST_BRAKE) * (
                            (gap - 1.2) / 2.3
                        )
                    elif yielding or gap >= 5.0:
                        brake = _HARD_BRAKE
                    else:
                        brake = _BRAKE
                    # Skilled drivers trail-brake deeper; cautious ones scrub earlier.
                    brake *= 0.82 + 0.36 * racer.skill
                    racer.speed = max(racer.speed_cmd, racer.speed - brake * dt)
                    racer.braking = racer.speed < prev - 0.05
                else:
                    racer.braking = False

            self._integrate(racer, dt)
            self._update_racer_lap(racer)
            self._apply_lights(racer)

        if not freeze_all:
            self._soft_separate_racers()

    def _race_distance(self, lap: int, s: float) -> float:
        return lap * self._loop_length + s

    def _rival_gaps(
        self, racer: _Racer, index: int, player_dist: float
    ) -> tuple[float | None, float | None]:
        """Nearest race-distance gaps to anyone ahead / behind (player or AI)."""
        racer_dist = self._race_distance(racer.lap, racer.progress_s)
        ahead: float | None = None
        behind: float | None = None

        def _consider(other_dist: float) -> None:
            nonlocal ahead, behind
            gap = other_dist - racer_dist
            if gap > 0.4:
                ahead = gap if ahead is None else min(ahead, gap)
            elif gap < -0.4:
                behind = -gap if behind is None else min(behind, -gap)

        _consider(player_dist)
        for i, other in enumerate(self.racers):
            if i == index or other.node.isHidden():
                continue
            _consider(self._race_distance(other.lap, other.progress_s))
        return ahead, behind

    def _apply_pack_intent(
        self, racer: _Racer, index: int, player_dist: float
    ) -> None:
        """Cruise + catchup/lead intent from player balance AND AI-vs-AI place fights."""
        racer_dist = self._race_distance(racer.lap, racer.progress_s)
        player_gap = player_dist - racer_dist  # positive → player ahead
        rival_ahead, rival_behind = self._rival_gaps(racer, index, player_dist)

        # Mild player rubber for overall race pacing.
        player_catchup = 0.0
        player_ease = 0.0
        mult = 1.0
        if player_gap >= _RUBBER_SOFT:
            t = min(1.0, (player_gap - _RUBBER_SOFT) / (_RUBBER_GAP - _RUBBER_SOFT))
            player_catchup = t * t
            mult = 1.0 + (_RUBBER_CATCHUP - 1.0) * 0.45 * player_catchup
        elif player_gap <= -_RUBBER_SOFT:
            t = min(
                1.0, (-player_gap - _RUBBER_SOFT) / (_RUBBER_GAP - _RUBBER_SOFT)
            )
            player_ease = t * t
            mult = 1.0 + (_RUBBER_EASE - 1.0) * 0.35 * player_ease

        # Fight the nearest car ahead for place — player or NPC.
        rival_push = 0.0
        if rival_ahead is not None and rival_ahead < 30.0:
            u = 1.0 - min(1.0, rival_ahead / 30.0)
            rival_push = u * u
            # Small pace edge so AI-vs-AI passes can actually complete.
            mult *= 1.0 + 0.055 * rival_push * (0.75 + 0.4 * racer.aggression)

        racer.catchup = max(player_catchup, rival_push)

        # Don't "gift" the lead when still battling the pack.
        if player_ease > 0.0:
            if rival_ahead is not None and rival_ahead < 24.0:
                player_ease *= 0.2
            if rival_behind is not None and rival_behind < 16.0:
                player_ease *= 0.35
        racer.lead_ease = player_ease
        racer.cruise_speed = racer.base_cruise * racer.personality * mult

    def _late_race_heat(self, racer: _Racer) -> float:
        """1.0 early race → hotter when place is contested with anyone."""
        heat = 1.0
        if racer.lap >= _TOTAL_LAPS - 1:
            heat += 0.28
        elif racer.lap >= _TOTAL_LAPS - 2:
            heat += 0.12
        racer_dist = self._race_distance(racer.lap, racer.progress_s)
        player_dist = self._race_distance(self._player_lap, self._player_s)
        # Contested with player or any nearby AI.
        if abs(player_dist - racer_dist) < 18.0:
            heat += 0.12
        for other in self.racers:
            if other is racer or other.node.isHidden():
                continue
            if abs(self._race_distance(other.lap, other.progress_s) - racer_dist) < 16.0:
                heat += 0.10
                break
        if racer.style == _STYLE_ATTACKER:
            heat += 0.06
        if racer.catchup > 0.35:
            heat += 0.08
        return min(1.55, heat)

    def _style_pass_scale(self, racer: _Racer) -> tuple[float, float]:
        """Return (ready_scale, hold_scale) for pass timing by archetype."""
        if racer.style == _STYLE_ATTACKER:
            return 0.72, 1.2
        if racer.style == _STYLE_BLOCKER:
            return 1.45, 0.75
        return 1.0, 1.0  # smooth

    def _remember_failed_pass(self, racer: _Racer, side: float) -> None:
        racer.pass_cooldown_t = max(racer.pass_cooldown_t, _PASS_COOLDOWN)
        racer.pass_cooldown_side = side
        # Queue the opposite side as a switchback setup for the next straight.
        opposite = _LINE_LANE if side > 0.0 else _PASS_LANE
        racer.switchback_lane = opposite
        racer.switchback_t = max(racer.switchback_t, _SWITCHBACK_HOLD)

    def _side_on_cooldown(self, racer: _Racer, side: float) -> bool:
        return (
            racer.pass_cooldown_t > 0.0
            and abs(side - racer.pass_cooldown_side) < 0.4
        )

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
        corner = self._corner_sharpness(racer)
        near_corner = self._corner_sharpness_window(racer, 0.0, 12.0)
        heat = self._late_race_heat(racer)
        ready_scale, hold_scale = self._style_pass_scale(racer)
        # Catch-up intent: hungrier passes instead of only a speed cheat.
        ready_scale /= 1.0 + 0.55 * racer.catchup
        hold_scale *= 1.0 + 0.35 * racer.catchup
        blocker = self._nearest_blocker(
            racer, poses, index, player_x, player_y, player_speed
        )

        # After a bump: hold a clear recovery lane, don't re-dive the pack.
        if racer.recover_t > 0.0:
            clear_out = self._lane_clear(
                racer, _PASS_LANE, poses, index, player_x, player_y
            )
            clear_in = self._lane_clear(
                racer, _LINE_LANE, poses, index, player_x, player_y
            )
            if clear_out and not clear_in:
                racer.lane_target = _PASS_LANE
            elif clear_in and not clear_out:
                racer.lane_target = _LINE_LANE
            elif clear_out or clear_in:
                racer.lane_target = (
                    _PASS_LANE
                    if abs(racer.lane - _PASS_LANE) < abs(racer.lane - _LINE_LANE)
                    else _LINE_LANE
                )
            else:
                racer.lane_target = line
            racer.pass_timer = 0.0
            lane_blend = 1.0 - math.exp(-_LANE_BLEND_HZ * 1.4 * dt)
            racer.lane += (racer.lane_target - racer.lane) * lane_blend
            return

        committed_pass = False
        if blocker is not None:
            ahead, ospeed, olane = blocker
            closing = racer.speed - ospeed
            # Place fight: attack even when speed-matched (AI-vs-AI battles).
            place_fight = racer.catchup > 0.18 or heat > 1.2
            trapped = ahead < _OVERTAKE_RANGE and (
                closing > 0.15
                or place_fight
                or ospeed < racer.cruise_speed * 0.95
                or ospeed < 6.0
            )
            if trapped:
                racer.blocked_t += dt * (1.0 + 0.5 * racer.catchup + (0.35 if place_fight else 0.0))
            else:
                racer.blocked_t = max(0.0, racer.blocked_t - dt * 0.5)

            slow_leader = ospeed < 5.0
            # Blockers attack slow cars or when a place is on the line.
            blocker_ok = (
                racer.style != _STYLE_BLOCKER
                or slow_leader
                or racer.catchup > 0.35
                or place_fight
            )
            ready_t = (
                0.06 if slow_leader else 0.20 + 0.42 * racer.patience
            ) * (1.15 - 0.4 * racer.aggression) * (1.2 - 0.35 * racer.skill) * ready_scale / heat
            if place_fight:
                ready_t *= 0.78
            ready = racer.blocked_t > ready_t and blocker_ok
            # Smooth drivers want a cleaner window unless it's a close place scrap.
            if racer.style == _STYLE_SMOOTH and not slow_leader and not place_fight:
                ready = ready and ahead > 2.2
            pass_safe = near_corner < _PASS_CORNER_ABORT or slow_leader
            if (
                ready
                and racer.pass_timer <= 0.0
                and ahead > 1.15
                and pass_safe
            ):
                clear_out = self._lane_clear(
                    racer, _PASS_LANE, poses, index, player_x, player_y
                )
                clear_in = self._lane_clear(
                    racer, _LINE_LANE, poses, index, player_x, player_y
                )
                clear_out = clear_out and self._pass_lane_open(
                    racer, _PASS_LANE, poses, index, player_x, player_y, ahead
                )
                clear_in = clear_in and self._pass_lane_open(
                    racer, _LINE_LANE, poses, index, player_x, player_y, ahead
                )
                covered_out = self._opponent_covers_lane(
                    racer, _PASS_LANE, olane, poses, index, player_x, player_y
                )
                covered_in = self._opponent_covers_lane(
                    racer, _LINE_LANE, olane, poses, index, player_x, player_y
                )
                if covered_out:
                    clear_out = False
                if covered_in:
                    clear_in = False
                if self._side_on_cooldown(racer, _PASS_LANE):
                    clear_out = False
                if self._side_on_cooldown(racer, _LINE_LANE):
                    clear_in = False

                # Prefer an armed switchback side when the straight opens.
                prefer = None
                if racer.switchback_t > 0.0 and near_corner < 0.3:
                    prefer = racer.switchback_lane

                pass_hold = (3.2 + 1.2 * racer.aggression) * (
                    0.85 + 0.2 * racer.skill
                ) * heat * hold_scale

                def _commit(side: float, hold: float) -> None:
                    nonlocal committed_pass
                    racer.pass_timer = hold
                    racer.lane_target = side
                    racer.switchback_t = 0.0
                    # Remember who we're passing so we keep the burst until clear ahead.
                    racer.pass_target_dist = (
                        self._race_distance(racer.lap, racer.progress_s) + ahead
                    )
                    committed_pass = True

                if prefer is not None:
                    if prefer > 0.0 and clear_out and abs(olane - _PASS_LANE) > 0.25:
                        _commit(_PASS_LANE, pass_hold)
                    elif prefer <= 0.0 and clear_in and abs(olane - _LINE_LANE) > 0.25:
                        _commit(_LINE_LANE, pass_hold * 0.85)

                if not committed_pass:
                    # Prefer outside; allow inside whenever that lane isn't theirs.
                    if clear_out and abs(olane - _PASS_LANE) > 0.25:
                        _commit(_PASS_LANE, pass_hold)
                    elif clear_in and abs(olane - _LINE_LANE) > 0.25 and near_corner < 0.75:
                        _commit(_LINE_LANE, pass_hold * 0.85)
                    elif (
                        racer.pass_cooldown_t <= 0.0
                        and (covered_out or covered_in or not (clear_out or clear_in))
                    ):
                        # Can't go now — set up the opposite for the next straight.
                        if covered_out or not clear_out:
                            self._remember_failed_pass(racer, _PASS_LANE)
                        elif covered_in or not clear_in:
                            self._remember_failed_pass(racer, _LINE_LANE)
        else:
            racer.blocked_t = max(0.0, racer.blocked_t - dt)

        if racer.pass_timer > 0.0:
            side = racer.lane_target
            racer.pass_timer = max(0.0, racer.pass_timer - dt)
            my_dist = self._race_distance(racer.lap, racer.progress_s)
            passed = (
                racer.pass_target_dist >= 0.0
                and my_dist > racer.pass_target_dist + 2.5
            )
            # Abort a mid-corner dive; remember the side so we don't spam it.
            if near_corner > _PASS_CORNER_ABORT + 0.2 and corner > 0.55 and not passed:
                self._remember_failed_pass(racer, side)
                racer.pass_timer = 0.0
                racer.pass_target_dist = -1.0
                racer.lane_target = line
            elif passed:
                # Cut back to the racing line once we're clearly ahead.
                racer.pass_timer = min(racer.pass_timer, 0.4)
                racer.lane_target = line
                if racer.pass_timer <= 0.0:
                    racer.pass_target_dist = -1.0
            else:
                # Stay committed in the pass lane until we clear the target car.
                racer.lane_target = side
        else:
            racer.pass_target_dist = -1.0
            racer.lane_target = line
            # Switchback staging: drift toward the planned side on a straight.
            if (
                racer.switchback_t > 0.0
                and near_corner < 0.28
                and racer.style != _STYLE_BLOCKER
            ):
                stage = racer.switchback_lane
                racer.lane_target = line + (stage - line) * 0.55
            self._apply_situational_defense(
                racer, line, near_corner, poses, index, player_x, player_y, player_speed
            )

        blend_hz = _PASS_LANE_BLEND_HZ if racer.pass_timer > 0.0 else _LANE_BLEND_HZ
        lane_blend = 1.0 - math.exp(-blend_hz * dt)
        racer.lane += (racer.lane_target - racer.lane) * lane_blend

    def _apply_situational_defense(
        self,
        racer: _Racer,
        line: float,
        near_corner: float,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        player_speed: float,
    ) -> None:
        """Cover when closed on from behind (player or AI); ease into slow corners."""
        # Attackers skip defense only while hunting a car ahead.
        if racer.style == _STYLE_ATTACKER and racer.catchup > 0.4:
            return

        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y

        threat_lat = 0.0
        threat_behind = 0.0
        threat_closing = 0.0
        found = False
        candidates: list[tuple[float, float, float]] = [
            (player_x, player_y, player_speed)
        ]
        for j, (ox, oy, _oh, ospeed, _olane) in enumerate(poses):
            if j == index:
                continue
            candidates.append((ox, oy, ospeed))
        for ox, oy, ospeed in candidates:
            dx = ox - px
            dy = oy - py
            behind = -(dx * hx + dy * hy)
            lateral = -dx * hy + dy * hx
            if not (1.2 < behind < 8.5) or abs(lateral) > 1.85:
                continue
            closing = ospeed - racer.speed
            if closing < -0.5:
                continue
            if not found or behind < threat_behind:
                found = True
                threat_behind = behind
                threat_lat = lateral
                threat_closing = closing

        if not found:
            return

        # Into a slow corner: hold the line (blockers hug defense lane lightly).
        if near_corner > 0.4:
            if racer.style == _STYLE_BLOCKER and abs(threat_lat) > 0.1:
                cover = math.copysign(0.12, threat_lat)
                racer.lane_target = max(
                    _LINE_LANE, min(_PASS_LANE, line + cover)
                )
            else:
                racer.lane_target = line
            return

        # Defend place against player or AI closers.
        defend = (
            racer.style == _STYLE_BLOCKER
            or threat_closing > 0.25
            or threat_behind < 5.5
            or racer.lead_ease > 0.15
        )
        if defend:
            base = 0.18 + 0.22 * racer.aggression
            if racer.style == _STYLE_BLOCKER:
                base += 0.14
            elif racer.style == _STYLE_SMOOTH:
                base *= 0.7
            cover = math.copysign(
                base,
                threat_lat if abs(threat_lat) > 0.12 else 1.0,
            )
            cover *= self._late_race_heat(racer)
            # Hold position when easing a player lead or under pack pressure.
            cover *= 1.0 + 0.35 * racer.lead_ease
            racer.lane_target = max(
                _LINE_LANE, min(_PASS_LANE, line + cover)
            )

    def _racing_line_lane(self, racer: _Racer) -> float:
        """Curvature-phased line: outside on entry, apex inside, unwind on exit."""
        entry = self._corner_sharpness_window(racer, 12.0, 28.0)
        near = self._corner_sharpness_window(racer, 0.0, 12.0)
        # Skill: deeper apex, earlier/ cleaner setup.
        apex_lane = _LINE_LANE - 0.12 * (racer.skill - 1.0)
        apex_lane = max(_LINE_LANE - 0.15, min(_LINE_LANE + 0.05, apex_lane))
        setup_out = _STRAIGHT_LANE + (0.28 + 0.18 * racer.skill) * (
            _PASS_LANE - _STRAIGHT_LANE
        )
        # Smooth drivers commit harder to the line; leaders ease take a safer middle.
        if racer.style == _STYLE_SMOOTH:
            apex_lane = _LINE_LANE + (apex_lane - _LINE_LANE) * 1.15
            apex_lane = max(_LINE_LANE - 0.18, apex_lane)
        if racer.lead_ease > 0.05:
            safe = _DRIVE_LANE
            apex_lane = apex_lane + (safe - apex_lane) * (0.55 * racer.lead_ease)
            setup_out = setup_out + (safe - setup_out) * (0.4 * racer.lead_ease)
        # Catch-up: bias setup toward a pass lane rather than the perfect apex.
        if racer.catchup > 0.2 and racer.style != _STYLE_SMOOTH:
            setup_out = setup_out + (_PASS_LANE - setup_out) * (0.35 * racer.catchup)

        if entry > 0.3 and near < 0.22:
            t = min(1.0, (entry - 0.3) / 0.5)
            return _STRAIGHT_LANE + (setup_out - _STRAIGHT_LANE) * t
        if near > 0.12:
            t = min(1.0, near)
            return _STRAIGHT_LANE + (apex_lane - _STRAIGHT_LANE) * t
        return _STRAIGHT_LANE

    def _corner_sharpness(self, racer: _Racer) -> float:
        return self._corner_sharpness_window(racer, 0.0, _CORNER_LOOK)

    def _corner_sharpness_window(
        self, racer: _Racer, start: float, end: float
    ) -> float:
        # Compare current tangent to samples in [start, end] for bend severity.
        d0 = self._path_dir_at(racer, 0.0)
        if d0 is None:
            return 0.0
        worst = 1.0
        steps = max(1, int((end - start) / 4.0))
        for i in range(steps + 1):
            ahead = start + (end - start) * (i / max(1, steps))
            if ahead < 0.5:
                continue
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
        others.append(
            (player_x, player_y, 0.0, player_speed, self._player_lane)
        )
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
        """True if the target lane is free of cars already in/near that lane.

        The car we're trying to pass (different lane ahead) must not count as
        blocking — lane separation is smaller than 2× collide radius.
        """
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        left_nx, left_ny = -hy, hx
        lane_delta = lane - racer.lane
        others: list[tuple[float, float, float]] = [
            (p[0], p[1], p[4]) for i, p in enumerate(poses) if i != index
        ]
        others.append((player_x, player_y, self._player_lane))
        min_d = _COLLIDE_RADIUS * 2.05
        for dist in (2.0, 5.0, 8.5, 12.0):
            cx = px + hx * dist + left_nx * lane_delta
            cy = py + hy * dist + left_ny * lane_delta
            for ox, oy, olane in others:
                # Different lane = not blocking this pass side (geometry is why we pass).
                if abs(olane - lane) > _PASS_CLEAR_LAT:
                    continue
                if math.hypot(ox - cx, oy - cy) < min_d:
                    return False
        return True

    def _pass_lane_open(
        self,
        racer: _Racer,
        lane: float,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        blocker_ahead: float,
    ) -> bool:
        """True if no third car already sits in the pass lane near the blocker."""
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        left_nx, left_ny = -hy, hx
        others: list[tuple[float, float, float]] = [
            (p[0], p[1], p[4]) for i, p in enumerate(poses) if i != index
        ]
        others.append((player_x, player_y, self._player_lane))
        # Probe beyond the blocker; ignore cars in other lanes (including the target).
        for dist in (blocker_ahead + 1.5, blocker_ahead + 4.5, blocker_ahead + 8.0):
            cx = px + hx * dist + left_nx * (lane - racer.lane)
            cy = py + hy * dist + left_ny * (lane - racer.lane)
            for ox, oy, olane in others:
                if abs(olane - lane) > _PASS_CLEAR_LAT:
                    continue
                if math.hypot(ox - cx, oy - cy) < _COLLIDE_RADIUS * 2.05:
                    return False
        return True

    def _opponent_covers_lane(
        self,
        racer: _Racer,
        lane: float,
        opponent_lane: float,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
    ) -> bool:
        """True only when the car ahead is already occupying the pass side."""
        # Must be clearly in that lane — slight weave toward it is not a cover.
        if abs(opponent_lane - lane) < 0.28:
            return True
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        # Player already occupying that pass lane ahead — don't dive in.
        dx = player_x - px
        dy = player_y - py
        ahead = dx * hx + dy * hy
        lateral = abs(-dx * hy + dy * hx)
        if 2.0 < ahead < 12.0 and abs(self._player_lane - lane) < 0.3:
            if lateral < 1.6:
                return True
        # Another AI already mid-pass into that lane ahead of us.
        for j, (ox, oy, _oh, _ospeed, olane) in enumerate(poses):
            if j == index:
                continue
            if abs(olane - lane) > 0.3:
                continue
            adx = ox - px
            ady = oy - py
            a_ahead = adx * hx + ady * hy
            if 1.5 < a_ahead < 10.0:
                return True
        return False

    def _slipstream_mult(
        self,
        racer: _Racer,
        poses: list[tuple[float, float, float, float, float]],
        index: int,
        player_x: float,
        player_y: float,
        player_speed: float,
    ) -> float:
        """Draft boost when tucked behind a car in a similar lane."""
        px = racer.node.getX()
        py = racer.node.getY()
        hx, hy = racer.fwd_x, racer.fwd_y
        best = None
        others: list[tuple[float, float, float, float]] = [
            (p[0], p[1], p[3], p[4]) for i, p in enumerate(poses) if i != index
        ]
        others.append((player_x, player_y, player_speed, self._player_lane))
        for ox, oy, ospeed, olane in others:
            if abs(olane - racer.lane) > 0.7:
                continue
            dx = ox - px
            dy = oy - py
            ahead = dx * hx + dy * hy
            lateral = abs(-dx * hy + dy * hx)
            if ahead < 1.4 or ahead > _SLIPSTREAM_RANGE or lateral > 1.35:
                continue
            if best is None or ahead < best:
                best = ahead
        if best is None:
            return 1.0
        # Stronger draft when closer; skilled drivers use it better.
        t = 1.0 - (best - 1.4) / (_SLIPSTREAM_RANGE - 1.4)
        t = max(0.0, min(1.0, t))
        boost = 1.0 + (_SLIPSTREAM_BOOST - 1.0) * (t * t) * (
            0.85 + 0.25 * racer.skill
        )
        return boost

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
                # Active overtakes: shove apart laterally but never abort the pass.
                passing = a.pass_timer > 0.0 or b.pass_timer > 0.0
                push = (min_dist - d) * (0.7 if passing else 0.55)
                ux, uy = dx / d, dy / d
                ax2 = ax + ux * push
                ay2 = ay + uy * push
                bx2 = bx - ux * push
                by2 = by - uy * push
                ax2, ay2, _ = self._barriers.resolve_circle(ax2, ay2, _COLLIDE_RADIUS)
                bx2, by2, _ = self._barriers.resolve_circle(bx2, by2, _COLLIDE_RADIUS)
                a.node.setPos(ax2, ay2, self._surface_z)
                b.node.setPos(bx2, by2, self._surface_z)
                if passing:
                    # Help the passer keep speed; only trim the car being passed.
                    if a.pass_timer > 0.0 and b.pass_timer <= 0.0:
                        b.speed = min(b.speed, max(b.speed * 0.94, a.speed * 0.9))
                        b.speed_cmd = min(b.speed_cmd, b.speed)
                    elif b.pass_timer > 0.0 and a.pass_timer <= 0.0:
                        a.speed = min(a.speed, max(a.speed * 0.94, b.speed * 0.9))
                        a.speed_cmd = min(a.speed_cmd, a.speed)
                    ax, ay = ax2, ay2
                    continue
                # Harder trailing bias + stun so packs break apart instead of locking.
                a_ahead = a.progress_s + a.lap * self._loop_length
                b_ahead = b.progress_s + b.lap * self._loop_length
                if a_ahead >= b_ahead:
                    b.speed = min(b.speed, a.speed * 0.82)
                    b.speed_cmd = min(b.speed_cmd, b.speed)
                    b.contact_stun = max(b.contact_stun, _CONTACT_STUN * 0.7)
                    b.recover_t = max(b.recover_t, _RECOVER_HOLD * 0.65)
                    b.pass_timer = 0.0
                else:
                    a.speed = min(a.speed, b.speed * 0.82)
                    a.speed_cmd = min(a.speed_cmd, a.speed)
                    a.contact_stun = max(a.contact_stun, _CONTACT_STUN * 0.7)
                    a.recover_t = max(a.recover_t, _RECOVER_HOLD * 0.65)
                    a.pass_timer = 0.0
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

        # Skilled drivers carry more apex speed; cautious ones scrub harder.
        apex *= 0.78 + 0.36 * racer.skill
        if racer.style == _STYLE_SMOOTH:
            apex *= 1.04
        elif racer.style == _STYLE_BLOCKER:
            apex *= 0.96
        # Lead-ease: safer mid-corner speed instead of a mysterious cruise drop.
        apex *= 1.0 - 0.12 * racer.lead_ease
        apex = max(_CORNER_SPEED_MIN * 0.8, min(racer.cruise_speed, apex))

        if racer.speed <= apex + 0.4:
            return max(apex, racer.speed * 0.98)

        # Required brake distance from current speed down to apex.
        v2 = racer.speed * racer.speed
        a2 = apex * apex
        need = max(0.0, (v2 - a2) / (2.0 * _BRAKE_DECEL))
        # Aggression + skill shorten the brake point (later braking).
        need *= (1.18 - 0.28 * racer.aggression) * (1.12 - 0.22 * racer.skill)
        # Leaders ease by braking earlier; catch-up cars brake a touch later.
        need *= 1.0 + 0.22 * racer.lead_ease - 0.12 * racer.catchup
        if racer.style == _STYLE_SMOOTH:
            need *= 0.94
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
        overtake_top = racer.cruise_speed * _OVERTAKE_SPEED_MULT
        # Committed pass: pull past immediately once we've left their lane.
        if racer.pass_timer > 0.0 and lane_delta > 0.2:
            return max(overtake_top, ospeed + 3.5)
        if racer.pass_timer > 0.0:
            # Still transitioning — don't mirror bumper speed or the burst never starts.
            return max(racer.cruise_speed * 1.08, ospeed + 1.5)
        if lane_delta > 0.75:
            return racer.cruise_speed

        heat = self._late_race_heat(racer)
        min_gap = _FOLLOW_MIN_GAP * (1.15 - 0.35 * racer.aggression) / heat
        time_gap = _FOLLOW_TIME_GAP * (1.2 - 0.4 * racer.aggression) * (
            1.1 - 0.2 * racer.skill
        ) / heat
        if racer.style == _STYLE_ATTACKER:
            min_gap *= 0.88
            time_gap *= 0.88
        elif racer.style == _STYLE_SMOOTH:
            min_gap *= 1.08
            time_gap *= 1.05
        # Catch-up: tuck in for draft instead of only inflating cruise.
        min_gap *= 1.0 - 0.18 * racer.catchup
        time_gap *= 1.0 - 0.15 * racer.catchup
        desired = min_gap + max(racer.speed, 1.0) * time_gap
        gap = ahead - (_COLLIDE_RADIUS * 2.0)
        if gap <= 0.25:
            # Hard crawl / stop so packs actually decelerate instead of shoving.
            if racer.pass_timer > 0.0 or racer.blocked_t > 0.4:
                return 1.5
            return 0.0
        if gap >= desired + 3.0:
            return racer.cruise_speed

        # Match leader speed with a closing/opening term; cut harder when too close.
        closing = racer.speed - ospeed
        cap = ospeed + (gap - desired) * 1.6 - max(0.0, closing) * 0.7
        if gap < desired:
            # Decelerate below the car ahead when the gap is tight.
            cap = min(cap, ospeed * 0.92 + (gap / desired) * 1.6)
        if gap < desired * 0.55:
            cap = min(cap, ospeed * 0.82)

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
