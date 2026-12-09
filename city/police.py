"""Chicago PD pursuit AI, wanted stars, health HUD, and game-over loop (2× scale)."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from direct.gui.OnscreenText import OnscreenText
from panda3d.core import (
    CardMaker,
    ColorBlendAttrib,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    LineSegs,
    NodePath,
    TextNode,
    TransparencyAttrib,
    Vec4,
)

from city.car import (
    ROAD_SHOULDER,
    _CAR_LENGTH,
    _CAR_WIDTH,
    _UNITS_PER_M,
    _apply_drive_lamps,
)
from city.collision2d import (
    COLLIDER_BUILDING,
    COLLIDER_HOUSE,
    COLLIDER_PILLAR,
    COLLIDER_TRAFFIC,
    COP_HALF_L,
    COP_HALF_W,
    PLAYER_HALF_L,
    PLAYER_HALF_W,
    CollisionWorld2D,
    OBB2D,
    resolve_static_world_collisions,
    sat_overlap,
)
from city.mesh import _dist2_point_segment, cpd_cruiser_template
from city.road_graph import TrafficLanesGraph, build_traffic_lanes_graph

# ---- Spec constants (world units @ 42.2 u / mile) ----
CPD_LENGTH = COP_HALF_L * 2.0
CPD_WIDTH = COP_HALF_W * 2.0
CPD_HEIGHT = 0.052
CPD_HALF_L = COP_HALF_L
CPD_HALF_W = COP_HALF_W
CPD_BODY_HALF_Z = CPD_HEIGHT * 0.5

SPAWN_MIN = 18.0
SPAWN_MAX = 28.0
DESPAWN_DIST = 40.0
CLOSE_RANGE = 3.5
# Legacy fraction kept as a soft chase assist under tier caps.
PLAYER_SPEED_FACTOR = 0.9
# Slow crawl floor (world u/s) so idle/spawn approach still works.
SPEED_FLOOR = 0.2
# Match PlayerCar._OFF_ROAD_SPEED — grass / off-pavement crawl.
OFF_ROAD_SPEED = 0.5
FOLLOW_BACK = 1.4
ATTACK_COOLDOWN = 7.0
DAMAGE_PER_HIT = 20
MAX_HEALTH = 100
PURSUIT_INDICATOR_DIST = 15.0
# Far cruisers: full steer / whiskers / static SAT at this rate (near = every frame).
FAR_AI_HZ = 15.0
FAR_AI_INTERVAL = 1.0 / FAR_AI_HZ
STROBE_INTERVAL = 0.18
SHAKE_DURATION = 0.22
PREDICT_LEAD = 1.2
UNIT_COUNT = 8  # pool size = 5-star max active cruisers

# Wanted-level escalation / decay (world units @ 2× scale).
EVASION_RANGE = 65.0
EVASION_DROP_TIME = 20.0
# Spec: > 3.5 u/s. Off-road crawl (0.5×) rarely reaches that, so we also accept
# a practical reckless floor (~75 km/h ≈ 0.55 u/s) while off pavement.
OFF_ROAD_HEAT_SPEED = 3.5
OFF_ROAD_HEAT_SPEED_PRACTICAL = 0.55
TRAFFIC_HIT_WINDOW = 15.0
TRAFFIC_HITS_FOR_2 = 3
STAR2_SURVIVE = 30.0
STAR3_SURVIVE = 45.0
STAR4_SURVIVE = 60.0
STAR5_TOTAL_PURSUIT = 150.0  # 2.5 minutes without escaping
MAJOR_IMPACTS_FOR_4 = 5
COP_HITS_FOR_3 = 2
TRAFFIC_HIT_COOLDOWN = 0.55
OFF_ROAD_HEAT_COOLDOWN = 4.0
TRAFFIC_HALF_L = _CAR_LENGTH * 0.5
TRAFFIC_HALF_W = _CAR_WIDTH * 0.5

# Star HUD (aspect2d top-right cluster).
STAR_HUD_POS = (1.12, 0.0, 0.88)
STAR_SPACING = 0.065
STAR_STROBE = 0.20
STAR_EVADE_HZ = 1.2
_STAR_INACTIVE = (0.25, 0.28, 0.34, 0.55)
_STAR_ACTIVE = (1.0, 0.84, 0.15, 1.0)
_STAR_RED = (1.0, 0.15, 0.15, 1.0)
_STAR_BLUE = (0.15, 0.55, 1.0, 1.0)
_STAR_WHITE = (1.0, 1.0, 1.0, 1.0)
_STAR_SILVER = (0.72, 0.76, 0.82, 1.0)


@dataclass(frozen=True)
class StarTier:
    max_cruisers: int
    express_speed: float
    city_speed: float
    ram_speed: float
    spawn_min: float
    spawn_max: float
    aggression: float  # 0..1 tactic intensity


STAR_TIERS: dict[int, StarTier] = {
    0: StarTier(0, 0.0, 0.0, 0.0, SPAWN_MIN, SPAWN_MAX, 0.0),
    1: StarTier(1, 4.6, 3.2, 3.6, 24.0, 32.0, 0.15),
    2: StarTier(2, 5.0, 3.5, 4.0, 20.0, 28.0, 0.30),
    3: StarTier(4, 5.4, 3.9, 4.4, 18.0, 25.0, 0.55),
    4: StarTier(6, 5.9, 4.3, 4.9, 16.0, 22.0, 0.80),
    5: StarTier(8, 6.5, 4.8, 5.5, 15.0, 20.0, 1.00),
}

# Whisker wall-avoidance (close-range alley / yard intercept).
WHISKER_LEN = 0.85
WHISKER_ANGLE = 28.0
STEER_AVOID = 220.0  # deg/s bias when a side whisker hits
REVERSE_HOLD = 0.8
REVERSE_THROTTLE = -0.6
STUCK_WINDOW = 2.5
STUCK_MIN_DISP = 0.25
STUCK_PLAYER_CLEAR = 12.0
HITBOX_DEBUG_RADIUS = 15.0
_WHISKER_CATEGORIES = {COLLIDER_BUILDING, COLLIDER_HOUSE, COLLIDER_PILLAR}

# Proximity threat tiers (Euclidean world units; never shown as exact numbers).
TIER_CRITICAL = 100.0
TIER_CLOSE = 250.0
TIER_AREA = 500.0
PROXIMITY_HZ = 10.0
PROXIMITY_INTERVAL = 1.0 / PROXIMITY_HZ
CRITICAL_STROBE = 0.15
CLOSE_PULSE = 0.5

_TIER_DISTANT = (
    "distant",
    "CPD: DISTANT (> 500)",
    1,
    (0.35, 0.65, 0.85, 0.85),
)
_TIER_AREA = (
    "area",
    "CPD: IN AREA (251–500)",
    2,
    (0.96, 0.76, 0.12, 1.0),
)
_TIER_CLOSE = (
    "close",
    "CPD: CLOSE (101–250)",
    3,
    (1.0, 0.28, 0.10, 1.0),
)
_TIER_CRITICAL = (
    "critical",
    "CPD: CRITICAL (≤ 100)",
    4,
    (1.0, 0.15, 0.12, 1.0),
)
_BAR_UNLIT = (0.20, 0.22, 0.26, 0.6)


class WantedLevelManager:
    """1–5 star heat state machine: escalate on crimes, decay when evading."""

    def __init__(self, pursuit: "PolicePursuitManager") -> None:
        self.pursuit = pursuit
        self.wanted_stars = 0
        self.evasion_timer = 0.0
        self.tier_pursuit_timer = 0.0
        self.total_pursuit_timer = 0.0
        self.traffic_hit_times: list[float] = []
        self.cop_hits_at_tier = 0
        self.major_impacts = 0
        self._traffic_cd = 0.0
        self._offroad_cd = 0.0
        self._colliding = False
        self._frozen = False
        self._hiding = False

    def reset(self) -> None:
        self.wanted_stars = 0
        self.evasion_timer = 0.0
        self.tier_pursuit_timer = 0.0
        self.total_pursuit_timer = 0.0
        self.traffic_hit_times.clear()
        self.cop_hits_at_tier = 0
        self.major_impacts = 0
        self._traffic_cd = 0.0
        self._offroad_cd = 0.0
        self._colliding = False
        self._frozen = False
        self._hiding = False

    def freeze(self) -> None:
        self._frozen = True

    @property
    def tier(self) -> StarTier:
        return STAR_TIERS[self.wanted_stars]

    def set_stars(self, stars: int) -> None:
        stars = max(0, min(5, int(stars)))
        if stars == self.wanted_stars:
            return
        prev = self.wanted_stars
        self.wanted_stars = stars
        self.tier_pursuit_timer = 0.0
        self.cop_hits_at_tier = 0
        if stars == 0:
            self.evasion_timer = 0.0
            self.total_pursuit_timer = 0.0
            self.major_impacts = 0
            self.traffic_hit_times.clear()
        elif stars > prev:
            # Fresh heat — pursuit is active again.
            self.evasion_timer = 0.0
        self.pursuit._on_wanted_stars_changed(prev, stars)

    def _bump(self, to_star: int) -> None:
        if self._frozen:
            return
        if to_star > self.wanted_stars:
            self.set_stars(to_star)

    def notify_traffic_collision(self, now: float) -> None:
        if self._frozen or self._traffic_cd > 0.0:
            return
        self._traffic_cd = TRAFFIC_HIT_COOLDOWN
        self._colliding = True
        self.traffic_hit_times.append(now)
        cutoff = now - TRAFFIC_HIT_WINDOW
        self.traffic_hit_times = [t for t in self.traffic_hit_times if t >= cutoff]
        self.major_impacts += 1
        if self.wanted_stars == 0:
            self._bump(1)
        elif self.wanted_stars == 1 and len(self.traffic_hit_times) >= TRAFFIC_HITS_FOR_2:
            self._bump(2)
        self._try_major_impact_escalate()

    def notify_police_collision(self) -> None:
        if self._frozen:
            return
        self._colliding = True
        self.major_impacts += 1
        if self.wanted_stars == 0:
            self._bump(1)
            return
        if self.wanted_stars == 1:
            self._bump(2)
            return
        self.cop_hits_at_tier += 1
        if self.wanted_stars == 2 and self.cop_hits_at_tier >= COP_HITS_FOR_3:
            self._bump(3)
        self._try_major_impact_escalate()

    def notify_offroad_reckless(self) -> None:
        if self._frozen or self._offroad_cd > 0.0:
            return
        if self.wanted_stars == 0:
            self._offroad_cd = OFF_ROAD_HEAT_COOLDOWN
            self._bump(1)

    def _try_major_impact_escalate(self) -> None:
        if self.wanted_stars == 3 and self.major_impacts >= MAJOR_IMPACTS_FOR_4:
            self._bump(4)

    def update_wanted_system(
        self,
        dt: float,
        *,
        min_cop_dist: float,
        player_speed_u: float,
        on_road: bool,
        colliding: bool,
        hiding: bool = False,
    ) -> None:
        if self._frozen:
            return

        self._traffic_cd = max(0.0, self._traffic_cd - dt)
        self._offroad_cd = max(0.0, self._offroad_cd - dt)
        self._colliding = colliding
        self._hiding = bool(hiding)

        if not on_road and player_speed_u > min(
            OFF_ROAD_HEAT_SPEED, OFF_ROAD_HEAT_SPEED_PRACTICAL
        ):
            self.notify_offroad_reckless()

        # Hide spots only break when a cruiser is in CLOSE_RANGE; otherwise
        # parked players can shed heat even if CPD is still "in the area".
        pursuit_contact = (
            self.wanted_stars > 0
            and math.isfinite(min_cop_dist)
            and (
                min_cop_dist <= CLOSE_RANGE
                if self._hiding
                else min_cop_dist <= EVASION_RANGE
            )
        )
        if pursuit_contact:
            self.evasion_timer = 0.0
            self.tier_pursuit_timer += dt
            self.total_pursuit_timer += dt
            self._check_survive_escalation()
            return

        # No cops in proximity (or none active) — tick evasion cooldown.
        if self.wanted_stars <= 0:
            self.evasion_timer = 0.0
            self._hiding = False
            return
        if colliding:
            return
        # Park / stadium hide spots decay heat twice as fast while parked.
        rate = 2.0 if self._hiding else 1.0
        self.evasion_timer += dt * rate
        if self.evasion_timer >= EVASION_DROP_TIME:
            self.evasion_timer = 0.0
            self.set_stars(self.wanted_stars - 1)

    def _check_survive_escalation(self) -> None:
        stars = self.wanted_stars
        t = self.tier_pursuit_timer
        if stars == 2 and t >= STAR2_SURVIVE:
            self._bump(3)
        elif stars == 3 and t >= STAR3_SURVIVE:
            self._bump(4)
        elif stars == 4 and (
            t >= STAR4_SURVIVE or self.total_pursuit_timer >= STAR5_TOTAL_PURSUIT
        ):
            self._bump(5)


def _make_star_geom(outer_r: float = 0.028, inner_r: float = 0.012) -> NodePath:
    """Procedural filled 5-point star in the XZ plane (aspect2d)."""
    fmt = GeomVertexFormat.getV3()
    vdata = GeomVertexData("wanted-star", fmt, Geom.UHStatic)
    writer = GeomVertexWriter(vdata, "vertex")
    writer.addData3(0.0, 0.0, 0.0)
    pts: list[tuple[float, float]] = []
    for i in range(10):
        ang = math.radians(-90.0 + i * 36.0)
        r = outer_r if i % 2 == 0 else inner_r
        pts.append((r * math.cos(ang), r * math.sin(ang)))
        writer.addData3(pts[-1][0], 0.0, pts[-1][1])
    tris = GeomTriangles(Geom.UHStatic)
    for i in range(10):
        tris.addVertices(0, i + 1, ((i + 1) % 10) + 1)
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("wanted-star-geom")
    node.addGeom(geom)
    np = NodePath(node)
    np.setTransparency(TransparencyAttrib.MAlpha)
    return np


class PoliceCruiser:
    """One CPD interceptor with lightbar strobes and pursuit state."""

    def __init__(
        self,
        app,
        road_top: float,
        *,
        parent: NodePath | None = None,
    ) -> None:
        self.app = app
        self._road_top = float(road_top)
        root_parent = parent or getattr(app, "_fleet_root", None) or app.render
        self.node = cpd_cruiser_template().copyTo(root_parent)
        self.node.setName("cpd_cruiser_node")

        self._lightbar_red = self.node.find("**/lightbar-red")
        self._lightbar_blue = self.node.find("**/lightbar-blue")
        self._pool_red = self.node.find("**/pool-red")
        self._pool_blue = self.node.find("**/pool-blue")
        for pool in (self._pool_red, self._pool_blue):
            if pool is not None and not pool.isEmpty():
                pool.setLightOff(1)
                pool.setDepthWrite(False)
                pool.setAttrib(
                    ColorBlendAttrib.make(
                        ColorBlendAttrib.MAdd,
                        ColorBlendAttrib.OIncomingAlpha,
                        ColorBlendAttrib.OOne,
                    )
                )
        self._headlights = {
            "left": self.node.find("**/headlight-left"),
            "right": self.node.find("**/headlight-right"),
        }
        self._taillights = {
            "left": self.node.find("**/taillight-left"),
            "right": self.node.find("**/taillight-right"),
        }
        self._lamp_key: tuple | None = None

        self.pos = [0.0, 0.0]
        self.heading = 0.0
        self.speed = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self.attack_cooldown_timer = 0.0
        self.target_node: int | None = None
        self._strobe_t = random.uniform(0.0, STROBE_INTERVAL)
        self._strobe_red = True
        self._active = False
        self._reverse_t = 0.0
        self._stuck_t = 0.0
        self._stuck_origin = (0.0, 0.0)
        self._ai_accum = 0.0
        self._place()
        self.node.hide()

    @property
    def active(self) -> bool:
        return self._active

    def activate(self, x: float, y: float, heading: float) -> None:
        self.pos = [float(x), float(y)]
        self.heading = float(heading)
        self.speed = SPEED_FLOOR
        self.vx = self.vy = 0.0
        self.attack_cooldown_timer = 0.0
        self.target_node = None
        self._reverse_t = 0.0
        self._stuck_t = 0.0
        self._stuck_origin = (float(x), float(y))
        self._ai_accum = 0.0
        self._active = True
        self.node.show()
        self._place()
        self._refresh_lamps()

    def deactivate(self) -> None:
        self._active = False
        self.speed = 0.0
        self.vx = self.vy = 0.0
        self._reverse_t = 0.0
        self._stuck_t = 0.0
        self.node.hide()

    def _place(self) -> None:
        z = self._road_top + CPD_BODY_HALF_Z
        self.node.setHpr(self.heading, 0.0, 0.0)
        self.node.setPos(self.pos[0], self.pos[1], z)

    def obb(self) -> OBB2D:
        return OBB2D(
            self.pos[0],
            self.pos[1],
            CPD_HALF_L,
            CPD_HALF_W,
            self.heading,
            self.vx,
            self.vy,
            tag=self,
        )

    def set_lightbars(self, *, enabled: bool) -> None:
        """Toggle roof lightbar / ground pools (off when heat clears)."""
        if not enabled:
            if not self._lightbar_red.isEmpty():
                self._lightbar_red.setColorScale(0.05, 0.05, 0.05, 1)
            if not self._lightbar_blue.isEmpty():
                self._lightbar_blue.setColorScale(0.05, 0.05, 0.05, 1)
            if not self._pool_red.isEmpty():
                self._pool_red.hide()
            if not self._pool_blue.isEmpty():
                self._pool_blue.hide()
            return
        self.update_strobes(0.0)

    def update_strobes(self, dt: float) -> None:
        if not self._active:
            return
        self._strobe_t += dt
        if self._strobe_t >= STROBE_INTERVAL:
            self._strobe_t = 0.0
            self._strobe_red = not self._strobe_red
        on = 1.35
        off = 0.08
        if not self._lightbar_red.isEmpty():
            s = on if self._strobe_red else off
            self._lightbar_red.setColorScale(s, s, s, 1)
        if not self._lightbar_blue.isEmpty():
            s = on if not self._strobe_red else off
            self._lightbar_blue.setColorScale(s, s, s, 1)
        if not self._pool_red.isEmpty():
            if self._strobe_red:
                self._pool_red.show()
            else:
                self._pool_red.hide()
        if not self._pool_blue.isEmpty():
            if not self._strobe_red:
                self._pool_blue.show()
            else:
                self._pool_blue.hide()

    def _refresh_lamps(self) -> None:
        night = bool(getattr(self.app, "_vehicle_lights_on", False))
        key = (night,)
        if self._lamp_key == key:
            return
        self._lamp_key = key
        _apply_drive_lamps(
            self._headlights,
            self._taillights,
            night=night,
            braking=False,
            reversing=False,
        )


class PolicePursuitManager:
    """Spawns / steers CPD interceptors, applies damage, drives HUD + game over."""

    def __init__(
        self,
        app,
        arterials: list[dict],
        road_top: float,
        *,
        unit_count: int = UNIT_COUNT,
        collision_world: CollisionWorld2D | None = None,
    ) -> None:
        self.app = app
        self.road_top = float(road_top)
        self.graph: TrafficLanesGraph = build_traffic_lanes_graph(arterials)
        self.collision = collision_world or CollisionWorld2D()
        self.app._collision_world = self.collision
        self.app._traffic_lanes_graph = self.graph
        self._express_segs = self._build_express_segs(arterials)

        parent = getattr(app, "_fleet_root", None) or app.render
        pool = max(UNIT_COUNT, int(unit_count))
        self.cruisers: list[PoliceCruiser] = [
            PoliceCruiser(app, road_top, parent=parent) for _ in range(pool)
        ]

        self.player_health = MAX_HEALTH
        self.max_health = MAX_HEALTH
        self.game_over = False
        self.survival_time = 0.0
        self._shake_t = 0.0
        self._vignette_t = 0.0
        self._sparks: list[tuple[NodePath, float, float, float, float]] = []
        self._smoke: list[tuple[NodePath, float]] = []
        self._effects_root = app.render.attachNewNode("pursuit-fx")
        self._pursuit_near = False
        self.min_cop_distance = float("inf")
        self._proximity_tier_id = "distant"
        self._proximity_accum = 0.0
        self._radar_pulse_t = 0.0
        self._hitbox_debug = False
        self._hitbox_debug_np: NodePath | None = None
        self.spawn_min = SPAWN_MIN
        self.spawn_max = SPAWN_MAX
        self._pending_despawn: set[int] = set()
        self.wanted = WantedLevelManager(self)
        self._setup_hud()
        # Start at 0 stars — no active pursuit until heat is earned.
        self._deactivate_all_cruisers()

        app.taskMgr.add(self.update_police_ai, "police-pursuit-ai")
        app.accept("r", self._on_restart_key)
        app.accept("R", self._on_restart_key)
        app.accept("f3", self._toggle_hitbox_debug)
        app.accept("F3", self._toggle_hitbox_debug)

    @staticmethod
    def _build_express_segs(
        arterials: list[dict],
    ) -> list[tuple[float, float, float, float, float]]:
        segs: list[tuple[float, float, float, float, float]] = []
        for arterial in arterials:
            if str(arterial.get("layer", "")) != "expressway":
                continue
            pts = list(arterial.get("points") or ())
            if len(pts) < 2:
                continue
            half = float(arterial.get("width", 2.0)) * 0.5 + ROAD_SHOULDER
            for i in range(len(pts) - 1):
                segs.append(
                    (
                        float(pts[i][0]),
                        float(pts[i][1]),
                        float(pts[i + 1][0]),
                        float(pts[i + 1][1]),
                        half,
                    )
                )
        return segs

    def _deactivate_all_cruisers(self) -> None:
        self._pending_despawn.clear()
        for cruiser in self.cruisers:
            cruiser.deactivate()

    def _on_wanted_stars_changed(self, prev: int, stars: int) -> None:
        tier = STAR_TIERS[stars]
        self.spawn_min = tier.spawn_min
        self.spawn_max = tier.spawn_max
        if stars == 0:
            # Disengage: kill lightbars, despawn once far enough off-screen.
            for i, cruiser in enumerate(self.cruisers):
                if cruiser.active:
                    cruiser.set_lightbars(enabled=False)
                    self._pending_despawn.add(i)
            return
        if stars > prev:
            self._sync_cruiser_count(tier.max_cruisers)
        else:
            # Dropping stars — mark excess units for soft despawn.
            active_idx = [i for i, c in enumerate(self.cruisers) if c.active]
            excess = len(active_idx) - tier.max_cruisers
            if excess > 0:
                for i in active_idx[-excess:]:
                    self._pending_despawn.add(i)

    # ------------------------------------------------------------------ HUD
    def _setup_hud(self) -> None:
        a2d = self.app.aspect2d
        self._hud_root = a2d.attachNewNode("pursuit-hud")

        cm = CardMaker("health-bar-bg")
        cm.setFrame(0.0, 0.42, -0.018, 0.018)
        self._health_bg = self.app.a2dTopLeft.attachNewNode(cm.generate())
        self._health_bg.setPos(0.05, 0, -0.16)
        self._health_bg.setColor(0.08, 0.09, 0.1, 0.65)
        self._health_bg.setTransparency(TransparencyAttrib.MAlpha)

        cm2 = CardMaker("health-bar-fill")
        cm2.setFrame(0.0, 0.42, -0.014, 0.014)
        self._health_fill = self.app.a2dTopLeft.attachNewNode(cm2.generate())
        self._health_fill.setPos(0.05, 0, -0.16)
        self._health_fill.setTransparency(TransparencyAttrib.MAlpha)

        self._health_text = OnscreenText(
            text="HEALTH: 100 / 100",
            parent=self.app.a2dTopLeft,
            pos=(0.05, -0.22),
            scale=0.042,
            fg=(0.96, 0.97, 0.99, 1),
            shadow=(0.0, 0.0, 0.0, 0.7),
            align=TextNode.ALeft,
            mayChange=True,
        )

        self._pursuit_text = OnscreenText(
            text="",
            parent=self.app.a2dTopCenter,
            pos=(0.0, -0.2),
            scale=0.05,
            fg=(1.0, 0.2, 0.2, 1),
            shadow=(0.0, 0.0, 0.0, 0.75),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._pursuit_text.hide()
        self._setup_pursuit_arrow()

        self._setup_proximity_hud()
        self._setup_wanted_hud()

        self._game_over_root = a2d.attachNewNode("game-over")
        cm3 = CardMaker("go-panel")
        cm3.setFrame(-0.7, 0.7, -0.32, 0.32)
        panel = self._game_over_root.attachNewNode(cm3.generate())
        panel.setColor(0.02, 0.03, 0.05, 0.82)
        panel.setTransparency(TransparencyAttrib.MAlpha)
        panel.setPos(0, 0, 0.05)

        self._go_title = OnscreenText(
            text="BUSTED / WRECKED — GAME OVER",
            parent=self._game_over_root,
            pos=(0.0, 0.14),
            scale=0.07,
            fg=(1.0, 0.85, 0.75, 1),
            shadow=(0.0, 0.0, 0.0, 0.85),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._go_stats = OnscreenText(
            text="",
            parent=self._game_over_root,
            pos=(0.0, 0.0),
            scale=0.05,
            fg=(0.9, 0.92, 0.95, 1),
            shadow=(0.0, 0.0, 0.0, 0.7),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._go_prompt = OnscreenText(
            text="Press R to Restart",
            parent=self._game_over_root,
            pos=(0.0, -0.14),
            scale=0.055,
            fg=(0.7, 0.85, 1.0, 1),
            shadow=(0.0, 0.0, 0.0, 0.7),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._game_over_root.hide()

        # Red edge vignette cards.
        self._vignette = a2d.attachNewNode("damage-vignette")
        for name, frame, pos in (
            ("v-left", (-0.15, 0.0, -1.05, 1.05), (-1.0, 0, 0)),
            ("v-right", (0.0, 0.15, -1.05, 1.05), (1.0, 0, 0)),
            ("v-top", (-1.05, 1.05, 0.0, 0.12), (0, 0, 1.0)),
            ("v-bottom", (-1.05, 1.05, -0.12, 0.0), (0, 0, -1.0)),
        ):
            cmv = CardMaker(name)
            cmv.setFrame(*frame)
            card = self._vignette.attachNewNode(cmv.generate())
            card.setPos(*pos)
            card.setColor(0.85, 0.05, 0.02, 0.0)
            card.setTransparency(TransparencyAttrib.MAlpha)
        self._vignette.hide()

        self._refresh_health_hud(force=True)
        self._apply_proximity_tier(_TIER_DISTANT, force=True)
        self._refresh_wanted_hud(force=True)
        # Hidden until Enter car mode (app shows them).
        self.hide_tactical_hud()

    def _setup_wanted_hud(self) -> None:
        """Top-right 5-star wanted meter with pursuit strobe / evasion pulse."""
        self._wanted_root = self.app.aspect2d.attachNewNode("wanted-star-meter")
        self._wanted_root.setPos(*STAR_HUD_POS)

        pill_w = STAR_SPACING * 4 + 0.09
        pill_h = 0.055
        cm = CardMaker("wanted-pill")
        cm.setFrame(-pill_w * 0.5, pill_w * 0.5, -pill_h * 0.5, pill_h * 0.5)
        pill = self._wanted_root.attachNewNode(cm.generate())
        pill.setColor(0.06, 0.08, 0.11, 0.72)
        pill.setTransparency(TransparencyAttrib.MAlpha)
        pill.setBin("fixed", 50)

        self._wanted_stars_np: list[NodePath] = []
        origin_x = -2.0 * STAR_SPACING
        for i in range(5):
            star = _make_star_geom()
            star.reparentTo(self._wanted_root)
            star.setPos(origin_x + i * STAR_SPACING, 0.0, 0.0)
            star.setColor(*_STAR_INACTIVE)
            star.setBin("fixed", 51)
            self._wanted_stars_np.append(star)

        # Slim evasion cooldown bar under the stars.
        bar_w = pill_w * 0.92
        cm_bg = CardMaker("wanted-cd-bg")
        cm_bg.setFrame(-bar_w * 0.5, bar_w * 0.5, -0.006, 0.006)
        self._wanted_cd_bg = self._wanted_root.attachNewNode(cm_bg.generate())
        self._wanted_cd_bg.setPos(0.0, 0.0, -0.042)
        self._wanted_cd_bg.setColor(0.12, 0.14, 0.18, 0.55)
        self._wanted_cd_bg.setTransparency(TransparencyAttrib.MAlpha)
        self._wanted_cd_bg.setBin("fixed", 50)
        cm_fill = CardMaker("wanted-cd-fill")
        cm_fill.setFrame(0.0, bar_w, -0.0045, 0.0045)
        self._wanted_cd_fill = self._wanted_root.attachNewNode(cm_fill.generate())
        self._wanted_cd_fill.setPos(-bar_w * 0.5, 0.0, -0.042)
        self._wanted_cd_fill.setColor(0.75, 0.78, 0.85, 0.85)
        self._wanted_cd_fill.setTransparency(TransparencyAttrib.MAlpha)
        self._wanted_cd_fill.setBin("fixed", 51)
        self._wanted_cd_bar_w = bar_w
        self._wanted_cd_bg.hide()
        self._wanted_cd_fill.hide()

        self._hiding_text = OnscreenText(
            text="HIDING",
            parent=self._wanted_root,
            pos=(0.0, -0.078),
            scale=0.028,
            fg=(0.55, 0.92, 0.72, 1.0),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._hiding_text.setBin("fixed", 52)
        self._hiding_text.hide()

    def _setup_proximity_hud(self) -> None:
        """Police proximity scanner — bracketed threat tier, no exact coords."""
        panel_w, panel_h = 0.56, 0.11
        half_w, half_h = panel_w * 0.5, panel_h * 0.5
        border = 0.004
        # Same a2dTopLeft anchor as health; sit just under HEALTH readout.
        # Health bar z=-0.16, label z=-0.22 → panel center below that.
        self._radar_root = self.app.a2dTopLeft.attachNewNode("cpd-proximity-radar")
        self._radar_root.setPos(0.05 + half_w, 0.0, -0.22 - 0.04 - half_h)

        cm_bg = CardMaker("prox-panel")
        cm_bg.setFrame(-half_w, half_w, -half_h, half_h)
        self._radar_panel = self._radar_root.attachNewNode(cm_bg.generate())
        self._radar_panel.setColor(0.06, 0.08, 0.11, 0.78)
        self._radar_panel.setTransparency(TransparencyAttrib.MAlpha)

        # Thin border frame (four edge cards) — color tracks threat tier.
        self._radar_border_parts: list[NodePath] = []
        edges = (
            (-half_w, half_w, half_h, half_h + border),  # top
            (-half_w, half_w, -half_h - border, -half_h),  # bottom
            (-half_w - border, -half_w, -half_h, half_h),  # left
            (half_w, half_w + border, -half_h, half_h),  # right
        )
        for i, frame in enumerate(edges):
            cm_b = CardMaker(f"prox-border-{i}")
            cm_b.setFrame(*frame)
            edge = self._radar_root.attachNewNode(cm_b.generate())
            edge.setColor(0.35, 0.65, 0.85, 0.85)
            edge.setTransparency(TransparencyAttrib.MAlpha)
            self._radar_border_parts.append(edge)

        # 4 stepped signal bars on the left.
        self._radar_bars: list[NodePath] = []
        bar_heights = (0.025, 0.035, 0.045, 0.055)
        bar_w = 0.018
        gap = 0.008
        bar_origin_x = -half_w + 0.03
        for i, bh in enumerate(bar_heights):
            cm_bar = CardMaker(f"prox-bar-{i}")
            cm_bar.setFrame(0.0, bar_w, 0.0, bh)
            bar = self._radar_root.attachNewNode(cm_bar.generate())
            bar.setPos(bar_origin_x + i * (bar_w + gap), 0.0, -bh * 0.5)
            bar.setColor(*_BAR_UNLIT)
            bar.setTransparency(TransparencyAttrib.MAlpha)
            self._radar_bars.append(bar)

        self._radar_label = OnscreenText(
            text=_TIER_DISTANT[1],
            parent=self._radar_root,
            pos=(-0.08, -0.012),
            scale=0.036,
            fg=(0.35, 0.65, 0.85, 0.95),
            shadow=(0.0, 0.0, 0.0, 0.75),
            align=TextNode.ALeft,
            mayChange=True,
        )

        # Non-directional concentric radar sweep on the right edge.
        self._radar_icon = self._radar_root.attachNewNode("radar-icon")
        self._radar_icon.setPos(half_w - 0.045, 0.0, 0.0)
        self._radar_rings: list[NodePath] = []
        radius = 0.032
        for i, r_scale in enumerate((0.45, 0.75, 1.0)):
            ring = self._make_hud_circle(radius * r_scale, segments=28)
            ring.reparentTo(self._radar_icon)
            ring.setColor(0.35, 0.65, 0.85, 0.55 - i * 0.12)
            ring.setTransparency(TransparencyAttrib.MAlpha)
            self._radar_rings.append(ring)
        # Expanding pulse rings (recycled).
        self._radar_pulses: list[NodePath] = []
        for i in range(2):
            pulse = self._make_hud_circle(radius, segments=24)
            pulse.reparentTo(self._radar_icon)
            pulse.setScale(0.2)
            pulse.setColor(0.35, 0.65, 0.85, 0.0)
            pulse.setTransparency(TransparencyAttrib.MAlpha)
            self._radar_pulses.append(pulse)
        self._radar_pulse_phases = [0.0, 0.5]

    @staticmethod
    def _make_hud_circle(radius: float, *, segments: int = 24) -> NodePath:
        segs = LineSegs()
        segs.setThickness(1.4)
        for i in range(segments + 1):
            ang = (2.0 * math.pi) * (i / segments)
            x = radius * math.cos(ang)
            z = radius * math.sin(ang)
            if i == 0:
                segs.moveTo(x, 0.0, z)
            else:
                segs.drawTo(x, 0.0, z)
        return NodePath(segs.create())

    def _setup_pursuit_arrow(self) -> None:
        """Screen-space arrow: tip = nearest cop relative to player heading."""
        self._pursuit_arrow_root = self.app.a2dTopCenter.attachNewNode("pursuit-arrow")
        self._pursuit_arrow_root.setPos(0.0, 0.0, -0.32)
        # Shaft + chevron tip in local +Z (screen up = player forward).
        segs = LineSegs()
        segs.setThickness(3.0)
        segs.moveTo(0.0, 0.0, -0.04)
        segs.drawTo(0.0, 0.0, 0.05)
        segs.moveTo(-0.028, 0.0, 0.012)
        segs.drawTo(0.0, 0.0, 0.05)
        segs.drawTo(0.028, 0.0, 0.012)
        self._pursuit_arrow = self._pursuit_arrow_root.attachNewNode(segs.create())
        self._pursuit_arrow.setColor(1.0, 0.2, 0.15, 1)
        self._pursuit_arrow.setTransparency(TransparencyAttrib.MAlpha)
        # Soft disc behind the arrow so it reads on bright sky.
        cm = CardMaker("pursuit-arrow-bg")
        cm.setFrame(-0.055, 0.055, -0.055, 0.055)
        bg = self._pursuit_arrow_root.attachNewNode(cm.generate())
        bg.setColor(0.04, 0.05, 0.07, 0.55)
        bg.setTransparency(TransparencyAttrib.MAlpha)
        bg.setBin("fixed", 40)
        self._pursuit_arrow.setBin("fixed", 41)
        self._pursuit_arrow_root.hide()

    def show_tactical_hud(self) -> None:
        self._health_bg.show()
        self._health_fill.show()
        self._health_text.show()
        self._wanted_root.show()
        if not self.game_over:
            self._radar_root.show()

    def hide_tactical_hud(self) -> None:
        self._health_bg.hide()
        self._health_fill.hide()
        self._health_text.hide()
        self._wanted_root.hide()
        self._hiding_text.hide()
        self._radar_root.hide()
        self._pursuit_text.hide()
        self._pursuit_arrow_root.hide()

    def _refresh_wanted_hud(self, *, force: bool = False) -> None:
        stars = self.wanted.wanted_stars
        evade_t = self.wanted.evasion_timer
        hiding = bool(getattr(self.wanted, "_hiding", False))
        t = self.app.clock.getFrameTime()

        if stars <= 0:
            key = (0, -1, False, False)
            if not force and key == getattr(self, "_wanted_hud_key", None):
                return
            self._wanted_hud_key = key
            for star in self._wanted_stars_np:
                star.setColor(
                    _STAR_INACTIVE[0],
                    _STAR_INACTIVE[1],
                    _STAR_INACTIVE[2],
                    0.25,
                )
            self._wanted_cd_bg.hide()
            self._wanted_cd_fill.hide()
            self._hiding_text.hide()
            return

        # Active pursuit strobe vs evasion cooldown pulse.
        if evade_t <= 0.0:
            phase = int(t / STAR_STROBE) % 3
            lit = (_STAR_RED, _STAR_BLUE, _STAR_WHITE)[phase]
            cd_frac = -1.0
            key = (stars, phase, hiding, False)
        else:
            # Quantize pulse so we don't rewrite materials every frame.
            pulse_q = int(t * STAR_EVADE_HZ * 8.0)
            pulse = 0.35 + 0.50 * (
                0.5 + 0.5 * math.sin(t * math.tau * STAR_EVADE_HZ)
            )
            lit = (_STAR_SILVER[0], _STAR_SILVER[1], _STAR_SILVER[2], pulse)
            cd_frac = max(0.0, min(1.0, evade_t / EVASION_DROP_TIME))
            key = (stars, pulse_q, hiding, True, round(cd_frac, 2))

        if not force and key == getattr(self, "_wanted_hud_key", None):
            return
        self._wanted_hud_key = key

        if evade_t <= 0.0:
            self._wanted_cd_bg.hide()
            self._wanted_cd_fill.hide()
        else:
            self._wanted_cd_bg.show()
            self._wanted_cd_fill.show()
            self._wanted_cd_fill.setScale(cd_frac, 1.0, 1.0)

        for i, star in enumerate(self._wanted_stars_np):
            if i < stars:
                star.setColor(*lit)
            else:
                star.setColor(*_STAR_INACTIVE)

        if hiding:
            self._hiding_text.show()
        else:
            self._hiding_text.hide()

    def _refresh_health_hud(self, *, force: bool = False) -> None:
        hp = self.player_health
        frac = max(0.0, min(1.0, hp / float(self.max_health)))
        if hp > 60:
            color = (0.2, 0.78, 0.28, 0.95)
            color_key = ("ok",)
        elif hp > 40:
            color = (0.92, 0.7, 0.12, 0.95)
            color_key = ("warn",)
        else:
            pulse = 0.55 + 0.45 * abs(math.sin(self.app.clock.getFrameTime() * 8.0))
            color = (0.95, 0.12, 0.1, pulse)
            color_key = ("crit", int(self.app.clock.getFrameTime() * 16.0))
        hud_key = (int(hp), round(frac, 2), color_key)
        if force or hud_key != getattr(self, "_health_hud_key", None):
            self._health_hud_key = hud_key
            self._health_fill.setScale(frac, 1, 1)
            self._health_fill.setColor(*color)
        text = f"HEALTH: {int(hp)} / {self.max_health}"
        if force or text != getattr(self, "_health_label", ""):
            self._health_label = text
            self._health_text.setText(text)

    def _nearest_cop(self, player) -> tuple[PoliceCruiser | None, float]:
        px, py = player._car_pos[0], player._car_pos[1]
        best: PoliceCruiser | None = None
        best_d = float("inf")
        for cop in self.cruisers:
            if not cop.active:
                continue
            d = math.hypot(cop.pos[0] - px, cop.pos[1] - py)
            if d < best_d:
                best_d = d
                best = cop
        return best, best_d

    def _min_cop_distance(self, player) -> float:
        _cop, dist = self._nearest_cop(player)
        return dist

    @staticmethod
    def _tier_for_distance(min_dist: float) -> tuple:
        if min_dist <= TIER_CRITICAL:
            return _TIER_CRITICAL
        if min_dist <= TIER_CLOSE:
            return _TIER_CLOSE
        if min_dist <= TIER_AREA:
            return _TIER_AREA
        return _TIER_DISTANT

    def _apply_proximity_tier(self, tier: tuple, *, force: bool = False) -> None:
        tier_id, label, bars_lit, color = tier
        if not force and tier_id == self._proximity_tier_id:
            return
        self._proximity_tier_id = tier_id
        self._radar_label.setText(label)
        self._radar_label.setFg(Vec4(*color))
        for i, bar in enumerate(self._radar_bars):
            if i < bars_lit:
                bar.setColor(*color)
            else:
                bar.setColor(*_BAR_UNLIT)
        for edge in self._radar_border_parts:
            edge.setColor(*color)
        for ring in self._radar_rings:
            ring.setColor(color[0], color[1], color[2], 0.55)

    def _update_proximity_hud(self, dt: float, player, *, force: bool = False) -> None:
        """Throttled tier refresh (10 Hz) + every-frame pulse / strobe polish."""
        if self.game_over:
            return

        self._proximity_accum += dt
        if force or self._proximity_accum >= PROXIMITY_INTERVAL:
            self._proximity_accum = 0.0
            self.min_cop_distance = self._min_cop_distance(player)
            tier = self._tier_for_distance(self.min_cop_distance)
            self._apply_proximity_tier(tier, force=force)

        tier_id = self._proximity_tier_id
        t = self.app.clock.getFrameTime()
        color = _TIER_DISTANT[3]
        if tier_id == "critical":
            color = _TIER_CRITICAL[3]
            # Fast red/blue strobe on label, bars, and border.
            red_lead = (int(t / CRITICAL_STROBE) % 2) == 0
            strobe = (
                (1.0, 0.12, 0.1, 1.0) if red_lead else (0.2, 0.35, 1.0, 1.0)
            )
            pulse = 0.7 + 0.3 * abs(math.sin(t * math.pi / CRITICAL_STROBE))
            border_c = (strobe[0], strobe[1], strobe[2], pulse)
            self._radar_label.setFg(Vec4(*strobe))
            for i, bar in enumerate(self._radar_bars):
                if i < 4:
                    bar.setColor(*strobe)
            for edge in self._radar_border_parts:
                edge.setColor(*border_c)
            sweep_rate = 2.8
        elif tier_id == "close":
            color = _TIER_CLOSE[3]
            pulse = 0.72 + 0.28 * abs(math.sin(t * math.pi / CLOSE_PULSE))
            c = (color[0], color[1], color[2], pulse)
            self._radar_label.setFg(Vec4(*c))
            for i, bar in enumerate(self._radar_bars):
                if i < 3:
                    bar.setColor(*c)
            for edge in self._radar_border_parts:
                edge.setColor(*c)
            sweep_rate = 1.6
        elif tier_id == "area":
            color = _TIER_AREA[3]
            sweep_rate = 0.9
        else:
            color = _TIER_DISTANT[3]
            sweep_rate = 0.45

        # Concentric non-directional pulse rings — faster when closer.
        for i, pulse_np in enumerate(self._radar_pulses):
            phase = (self._radar_pulse_phases[i] + dt * sweep_rate) % 1.0
            self._radar_pulse_phases[i] = phase
            scale = 0.25 + phase * 1.15
            alpha = max(0.0, 0.65 * (1.0 - phase))
            pulse_np.setScale(scale)
            pulse_np.setColor(color[0], color[1], color[2], alpha)

    def _set_pursuit_indicator(self, active: bool, player) -> None:
        if not active or self.game_over:
            if self._pursuit_near:
                self._pursuit_text.hide()
                self._pursuit_arrow_root.hide()
            self._pursuit_near = False
            return
        self._pursuit_near = True
        t = self.app.clock.getFrameTime()
        red_lead = (int(t / STROBE_INTERVAL) % 2) == 0
        if red_lead:
            fg = Vec4(1.0, 0.18, 0.15, 1)
            arrow_rgb = (1.0, 0.18, 0.15, 1)
        else:
            fg = Vec4(0.25, 0.45, 1.0, 1)
            arrow_rgb = (0.25, 0.45, 1.0, 1)
        self._pursuit_text.setFg(fg)
        self._pursuit_text.setText("CPD PURSUIT ACTIVE")
        self._pursuit_text.show()
        self._pursuit_arrow.setColor(*arrow_rgb)
        self._update_pursuit_arrow(player)
        self._pursuit_arrow_root.show()

    def _update_pursuit_arrow(self, player) -> None:
        """Rotate arrow so tip aims at nearest cop (screen-up = car forward)."""
        cop, dist = self._nearest_cop(player)
        if cop is None or dist < 1e-6:
            return
        dx = cop.pos[0] - player._car_pos[0]
        dy = cop.pos[1] - player._car_pos[1]
        rad = math.radians(player._car_heading)
        fx, fy = math.cos(rad), math.sin(rad)
        # Forward / left in player frame → screen up / left.
        fwd = dx * fx + dy * fy
        left = -dx * fy + dy * fx
        # aspect2d +R is clockwise; negate so left-of-car rotates arrow CCW.
        self._pursuit_arrow_root.setR(-math.degrees(math.atan2(left, fwd)))

    # ----------------------------------------------------------- Spawning
    def _seed_all(self) -> None:
        """Activate up to the current star-tier cruiser cap around the player."""
        self._deactivate_all_cruisers()
        self._sync_cruiser_count(self.wanted.tier.max_cruisers)

    def _sync_cruiser_count(self, target: int) -> None:
        target = max(0, min(target, len(self.cruisers)))
        active = [c for c in self.cruisers if c.active]
        # Drop pending-despawn flags for units we still need.
        if target > 0:
            keep = {id(c) for c in active[:target]}
            self._pending_despawn = {
                i
                for i in self._pending_despawn
                if id(self.cruisers[i]) not in keep
            }
        while len(active) < target:
            spawned = self._spawn_one_cruiser()
            if spawned is None:
                break
            active.append(spawned)
        # Excess: soft-despawn (handled in AI tick when far / stars==0).
        if len(active) > target:
            for cruiser in active[target:]:
                idx = self.cruisers.index(cruiser)
                self._pending_despawn.add(idx)

    def _spawn_one_cruiser(self) -> PoliceCruiser | None:
        inactive = next((c for c in self.cruisers if not c.active), None)
        if inactive is None:
            return None
        player = getattr(self.app, "_player_car", None)
        px = py = 0.0
        hx, hy = 0.0, -1.0
        if player is not None:
            px, py = player._car_pos[0], player._car_pos[1]
            rad = math.radians(player._car_heading)
            hx, hy = math.cos(rad), math.sin(rad)
        used = {
            c.target_node
            for c in self.cruisers
            if c.active and c.target_node is not None
        }
        nid = self._pick_spawn_node(px, py, hx, hy, used)
        if nid is None:
            return None
        node = self.graph.nodes[nid]
        heading = math.degrees(math.atan2(py - node.y, px - node.x))
        inactive.activate(node.x, node.y, heading)
        inactive.target_node = self._pick_next_node(inactive, px, py, 0.0, 0.0)
        return inactive

    def _pick_spawn_node(
        self,
        px: float,
        py: float,
        hx: float,
        hy: float,
        used: set[int],
    ) -> int | None:
        spawn_min = self.spawn_min
        spawn_max = self.spawn_max
        mid = 0.5 * (spawn_min + spawn_max)
        candidates = self.graph.nodes_in_ring(px, py, spawn_min, spawn_max)
        if not candidates:
            # Fallback: nearest nodes outside spawn_min.
            scored = []
            for n in self.graph.nodes:
                d = math.hypot(n.x - px, n.y - py)
                if d < spawn_min:
                    continue
                scored.append((abs(d - mid), n.id))
            scored.sort()
            candidates = [i for _, i in scored[:40]]
        aggression = self.wanted.tier.aggression
        stars = self.wanted.wanted_stars
        # Prefer flanks / ahead of travel; 3+ stars bias hard to the nose.
        ranked: list[tuple[float, int]] = []
        for nid in candidates:
            if nid in used:
                continue
            n = self.graph.nodes[nid]
            dx, dy = n.x - px, n.y - py
            d = math.hypot(dx, dy) or 1.0
            ahead = (dx * hx + dy * hy) / d
            side = abs(-dx * hy + dy * hx) / d
            if stars >= 5:
                # Swarm: value surrounding angles, not just forward.
                score = -0.35 * ahead - 0.45 * side + random.uniform(-0.2, 0.2)
            elif stars >= 3:
                # Flanking ahead of heading vector.
                score = -ahead * (1.0 + aggression) - 0.35 * side + random.uniform(
                    -0.12, 0.12
                )
            else:
                score = -ahead + random.uniform(-0.15, 0.15)
            ranked.append((score, nid))
        if not ranked:
            return None
        ranked.sort()
        return ranked[0][1]

    def _recycle(self, cruiser: PoliceCruiser) -> None:
        idx = self.cruisers.index(cruiser)
        if idx in self._pending_despawn or self.wanted.wanted_stars <= 0:
            self._pending_despawn.discard(idx)
            cruiser.deactivate()
            return
        # Stay within star-tier fleet size.
        active_n = sum(1 for c in self.cruisers if c.active)
        if active_n > self.wanted.tier.max_cruisers:
            cruiser.deactivate()
            return
        player = getattr(self.app, "_player_car", None)
        if player is None:
            cruiser.deactivate()
            return
        px, py = player._car_pos[0], player._car_pos[1]
        rad = math.radians(player._car_heading)
        hx, hy = math.cos(rad), math.sin(rad)
        used = {
            c.target_node
            for c in self.cruisers
            if c is not cruiser and c.active and c.target_node is not None
        }
        nid = self._pick_spawn_node(px, py, hx, hy, used)
        if nid is None:
            cruiser.deactivate()
            return
        node = self.graph.nodes[nid]
        heading = math.degrees(math.atan2(py - node.y, px - node.x))
        cruiser.activate(node.x, node.y, heading)
        cruiser.target_node = self._pick_next_node(cruiser, px, py, 0.0, 0.0)

    # ----------------------------------------------------------- AI
    def _player_vel_world(self, player) -> tuple[float, float]:
        rad = math.radians(player._car_heading)
        # Player speed is m/s → world units/sec.
        speed_u = float(player._car_speed) * _UNITS_PER_M
        return math.cos(rad) * speed_u, math.sin(rad) * speed_u

    def _pick_next_node(
        self,
        cruiser: PoliceCruiser,
        px: float,
        py: float,
        pvx: float,
        pvy: float,
    ) -> int | None:
        pred_x = px + pvx * PREDICT_LEAD
        pred_y = py + pvy * PREDICT_LEAD
        here = self.graph.nearest_node(cruiser.pos[0], cruiser.pos[1], max_dist=12.0)
        if here is None:
            return self.graph.nearest_node(pred_x, pred_y, max_dist=40.0)
        best: tuple[float, int] | None = None
        for nid, _length, _ex in self.graph.neighbors(here):
            n = self.graph.nodes[nid]
            # Heading from cruiser toward neighbor vs toward predicted player.
            to_n = (n.x - cruiser.pos[0], n.y - cruiser.pos[1])
            to_p = (pred_x - cruiser.pos[0], pred_y - cruiser.pos[1])
            ln = math.hypot(*to_n) or 1.0
            lp = math.hypot(*to_p) or 1.0
            align = (to_n[0] * to_p[0] + to_n[1] * to_p[1]) / (ln * lp)
            # Prefer alignment; slight bias to closer nodes.
            score = -align + 0.02 * ln
            if best is None or score < best[0]:
                best = (score, nid)
        if best is None:
            return self.graph.nearest_node(pred_x, pred_y, max_dist=40.0)
        return best[1]

    def _player_on_expressway(self, px: float, py: float) -> bool:
        for ax, ay, bx, by, half_w in self._express_segs:
            d2, _qx, _qy = _dist2_point_segment(px, py, ax, ay, bx, by)
            if d2 <= half_w * half_w:
                return True
        return False

    def _cop_max_speed(
        self,
        player_speed_u: float,
        *,
        dist: float,
        on_expressway: bool,
    ) -> float:
        """Star-tier pursuit caps: expressway / city / close-range ramming."""
        tier = self.wanted.tier
        if tier.max_cruisers <= 0:
            return SPEED_FLOOR
        if dist <= CLOSE_RANGE:
            cap = tier.ram_speed
        elif on_expressway:
            cap = tier.express_speed
        else:
            cap = tier.city_speed
        # Never lag far behind a blazing player; still respect the tier floor.
        assist = PLAYER_SPEED_FACTOR * abs(player_speed_u)
        return max(SPEED_FLOOR, min(cap * 1.15, max(cap, assist)))

    def _cruiser_on_road(self, cruiser: PoliceCruiser) -> bool:
        """True when the cruiser is on/near any drivable pavement (incl. minors)."""
        px, py = cruiser.pos[0], cruiser.pos[1]
        nearby = getattr(self.app, "nearby_drive_roads", None)
        if nearby is not None:
            for ax, ay, bx, by, half_w in nearby(px, py, 2.0):
                d2, _qx, _qy = _dist2_point_segment(px, py, ax, ay, bx, by)
                limit = half_w + ROAD_SHOULDER
                if d2 <= limit * limit:
                    return True
            return False
        nearby_named = getattr(self.app, "nearby_roads", None)
        if nearby_named is None:
            roads = getattr(self.app, "_named_roads", None) or ()
            if not roads:
                return True
        else:
            roads = nearby_named(px, py, 2.0)
        for entry in roads:
            if len(entry) == 6:
                _name, ax, ay, bx, by, half_w = entry
            else:
                ax, ay, bx, by, half_w = entry
            d2, _qx, _qy = _dist2_point_segment(px, py, ax, ay, bx, by)
            limit = half_w + ROAD_SHOULDER
            if d2 <= limit * limit:
                return True
        return False

    def _whisker_bias(self, cruiser: PoliceCruiser) -> float:
        """3-whisker building probe → steering bias (deg/s). May start reverse."""
        rad = math.radians(cruiser.heading)
        fx, fy = math.cos(rad), math.sin(rad)
        # Front bumper origin.
        ox = cruiser.pos[0] + fx * CPD_HALF_L
        oy = cruiser.pos[1] + fy * CPD_HALF_L

        def _probe(angle_deg: float) -> bool:
            a = math.radians(cruiser.heading + angle_deg)
            hx, hy = math.cos(a), math.sin(a)
            hit = self.collision.segment_hits_static(
                ox,
                oy,
                ox + hx * WHISKER_LEN,
                oy + hy * WHISKER_LEN,
                categories=_WHISKER_CATEGORIES,
                samples=2,
            )
            return hit is not None

        left_hit = _probe(+WHISKER_ANGLE)
        right_hit = _probe(-WHISKER_ANGLE)
        center_hit = _probe(0.0)

        if center_hit and left_hit and right_hit:
            cruiser._reverse_t = REVERSE_HOLD
            return 0.0
        if left_hit and not right_hit:
            return -STEER_AVOID  # strong rightward
        if right_hit and not left_hit:
            return +STEER_AVOID  # strong leftward
        if left_hit and right_hit:
            # Both sides blocked but centre clear — pick a side by heading noise.
            return STEER_AVOID if (cruiser.heading % 2.0) < 1.0 else -STEER_AVOID
        return 0.0

    def _steer_toward(
        self,
        cruiser: PoliceCruiser,
        tx: float,
        ty: float,
        dt: float,
        max_speed: float,
        *,
        avoid_walls: bool = True,
    ) -> None:
        bias_rate = 0.0
        if cruiser._reverse_t <= 0.0 and avoid_walls:
            bias_rate = self._whisker_bias(cruiser)

        # Reverse-and-turn failsafe when whiskers are boxed in head-on.
        if cruiser._reverse_t > 0.0:
            cruiser._reverse_t = max(0.0, cruiser._reverse_t - dt)
            turn_rate = 160.0
            cruiser.heading += turn_rate * dt
            cruiser.speed = REVERSE_THROTTLE * max(max_speed, SPEED_FLOOR)
            rad = math.radians(cruiser.heading)
            cruiser.vx = math.cos(rad) * cruiser.speed
            cruiser.vy = math.sin(rad) * cruiser.speed
            cruiser.pos[0] += cruiser.vx * dt
            cruiser.pos[1] += cruiser.vy * dt
            return

        dx = tx - cruiser.pos[0]
        dy = ty - cruiser.pos[1]
        dist = math.hypot(dx, dy)
        if dist < 1e-4:
            return
        desired_h = math.degrees(math.atan2(dy, dx))
        # Turn toward target (unwrap).
        delta = (desired_h - cruiser.heading + 180.0) % 360.0 - 180.0
        turn_rate = 160.0  # deg/s
        # Winter grip from WeatherCycleManager (−22% lateral in blizzard/slush).
        weather = getattr(self.app, "_weather", None)
        grip = float(getattr(weather, "lateral_grip", 1.0)) if weather else 1.0
        brake_factor = float(getattr(weather, "brake_factor", 1.0)) if weather else 1.0
        grip = max(0.35, min(1.0, grip))
        brake_factor = max(0.35, min(1.0, brake_factor))
        turn_rate *= grip
        steer = max(-turn_rate * dt, min(turn_rate * dt, delta))
        steer += bias_rate * dt * grip
        cruiser.heading += steer
        # Grass / off-pavement: same half-speed penalty as the player car.
        if not self._cruiser_on_road(cruiser):
            max_speed *= OFF_ROAD_SPEED
        # Accelerate / match speed (longer braking distance on snow).
        accel = 6.0
        decel = 8.0 * brake_factor
        if cruiser.speed < max_speed:
            cruiser.speed = min(max_speed, cruiser.speed + accel * dt)
        else:
            cruiser.speed = max(max_speed, cruiser.speed - decel * dt)
        rad = math.radians(cruiser.heading)
        # Mild side slip on snow so chase turns read as wintry.
        slip = (1.0 - grip) * cruiser.speed * 0.12 * (1.0 if abs(steer) > 1e-4 else 0.0)
        fx, fy = math.cos(rad), math.sin(rad)
        lx, ly = -fy, fx
        cruiser.vx = fx * cruiser.speed + lx * slip
        cruiser.vy = fy * cruiser.speed + ly * slip
        cruiser.pos[0] += cruiser.vx * dt
        cruiser.pos[1] += cruiser.vy * dt

    def _separate_static(self, cruiser: PoliceCruiser) -> None:
        box = cruiser.obb()
        resolve_static_world_collisions(box)
        # Also use barrier capsules (L pillars / fences when present).
        nearby = getattr(self.app, "nearby_barriers", None)
        if nearby is not None:
            radius = max(CPD_HALF_L, CPD_HALF_W) + 0.08
            for ax, ay, bx, by, half_w in nearby(box.x, box.y, radius + 0.5):
                d2, qx, qy = _dist2_point_segment(box.x, box.y, ax, ay, bx, by)
                min_d = half_w + radius
                if d2 >= min_d * min_d:
                    continue
                dist = math.sqrt(max(d2, 1e-12))
                nx = (box.x - qx) / dist
                ny = (box.y - qy) / dist
                pen = min_d - dist
                box.x += nx * pen
                box.y += ny * pen
        cruiser.pos[0] = box.x
        cruiser.pos[1] = box.y
        cruiser.vx, cruiser.vy = box.vx, box.vy
        rad = math.radians(cruiser.heading)
        cruiser.speed = box.vx * math.cos(rad) + box.vy * math.sin(rad)

    def _update_stuck(self, cruiser: PoliceCruiser, dt: float, px: float, py: float) -> None:
        """Snap a pinned cruiser back onto an open road node away from the player."""
        ox, oy = cruiser._stuck_origin
        disp = math.hypot(cruiser.pos[0] - ox, cruiser.pos[1] - oy)
        if disp >= STUCK_MIN_DISP:
            cruiser._stuck_origin = (cruiser.pos[0], cruiser.pos[1])
            cruiser._stuck_t = 0.0
            return
        cruiser._stuck_t += dt
        if cruiser._stuck_t < STUCK_WINDOW:
            return
        cruiser._stuck_t = 0.0
        # Prefer a centreline node clear of the player.
        candidates = self.graph.nodes_in_ring(
            px, py, STUCK_PLAYER_CLEAR, STUCK_PLAYER_CLEAR + 20.0
        )
        if not candidates:
            nid = self.graph.nearest_node(cruiser.pos[0], cruiser.pos[1], max_dist=40.0)
            if nid is None:
                return
            node = self.graph.nodes[nid]
            if math.hypot(node.x - px, node.y - py) < STUCK_PLAYER_CLEAR:
                return
        else:
            nid = random.choice(candidates)
            node = self.graph.nodes[nid]
        cruiser.pos[0] = node.x
        cruiser.pos[1] = node.y
        cruiser.heading = math.degrees(math.atan2(py - node.y, px - node.x))
        cruiser.speed = SPEED_FLOOR
        cruiser.vx = cruiser.vy = 0.0
        cruiser.target_node = nid
        cruiser._reverse_t = 0.0
        cruiser._stuck_origin = (node.x, node.y)
        cruiser._place()

    def _toggle_hitbox_debug(self) -> None:
        self._hitbox_debug = not self._hitbox_debug
        if not self._hitbox_debug and self._hitbox_debug_np is not None:
            self._hitbox_debug_np.removeNode()
            self._hitbox_debug_np = None

    def _draw_obb_wire(
        self, segs: LineSegs, box: OBB2D, rgba: tuple[float, float, float, float]
    ) -> None:
        segs.setColor(*rgba)
        corners = box.corners()
        for i in range(4):
            x0, y0 = corners[i]
            x1, y1 = corners[(i + 1) % 4]
            segs.moveTo(x0, y0, self.road_top + 0.06)
            segs.drawTo(x1, y1, self.road_top + 0.06)

    def _refresh_hitbox_debug(self, player) -> None:
        if self._hitbox_debug_np is not None:
            self._hitbox_debug_np.removeNode()
            self._hitbox_debug_np = None
        if not self._hitbox_debug or player is None:
            return
        px, py = player._car_pos[0], player._car_pos[1]
        segs = LineSegs("hitbox-debug")
        segs.setThickness(2.0)
        # Green static houses / buildings / pillars nearby.
        for box in self.collision.nearby_static(px, py, HITBOX_DEBUG_RADIUS):
            self._draw_obb_wire(segs, box, (0.25, 0.95, 0.35, 1.0))
        # Cyan player OBB.
        pvx, pvy = self._player_vel_world(player)
        player_obb = OBB2D(
            px, py, PLAYER_HALF_L, PLAYER_HALF_W, player._car_heading, pvx, pvy
        )
        self._draw_obb_wire(segs, player_obb, (0.2, 0.95, 1.0, 1.0))
        # Red pursuing cruisers.
        for cruiser in self.cruisers:
            if not cruiser.active:
                continue
            if math.hypot(cruiser.pos[0] - px, cruiser.pos[1] - py) > HITBOX_DEBUG_RADIUS:
                continue
            self._draw_obb_wire(segs, cruiser.obb(), (1.0, 0.2, 0.15, 1.0))
        np = self.app.render.attachNewNode(segs.create())
        np.setLightOff(1)
        np.setBin("fixed", 60)
        self._hitbox_debug_np = np

    def _scan_traffic_collisions(self, player, player_obb: OBB2D) -> bool:
        """Detect player vs civilian AI traffic (COLLIDER_TRAFFIC). Returns hit."""
        del player
        # CivilianTrafficManager already applies knockback + wanted notify.
        traffic_mgr = getattr(self.app, "_civilian_traffic", None)
        if traffic_mgr is not None and getattr(traffic_mgr, "consumed_hit", None):
            if traffic_mgr.consumed_hit():
                return True
            return False
        cars = getattr(self.app, "_cars", None) or ()
        if not cars:
            return False
        px, py = player_obb.x, player_obb.y
        now = self.app.clock.getFrameTime()
        for car in cars:
            if not getattr(car, "active", True):
                continue
            cx = car._car_pos[0]
            cy = car._car_pos[1]
            if abs(cx - px) > 0.35 or abs(cy - py) > 0.35:
                continue
            if math.hypot(cx - px, cy - py) > 0.28:
                continue
            heading = float(getattr(car, "_car_heading", 0.0))
            half_l = float(getattr(car, "half_l", TRAFFIC_HALF_L))
            half_w = float(getattr(car, "half_w", TRAFFIC_HALF_W))
            traffic = OBB2D(
                cx,
                cy,
                half_l,
                half_w,
                heading,
                tag=COLLIDER_TRAFFIC,
            )
            if sat_overlap(player_obb, traffic) is None:
                continue
            self.wanted.notify_traffic_collision(now)
            return True
        return False

    def update_police_ai(self, task):
        dt = min(self.app.clock.getDt(), 0.05)
        if dt <= 0.0:
            return task.cont

        player = getattr(self.app, "_player_car", None)
        if player is None:
            return task.cont

        # Pause map (M) freezes pursuit + traffic simulation.
        if getattr(self.app, "_sim_paused", False) and not self.game_over:
            return task.cont

        # Pursuit loop is a drive-mode game feature.
        if not getattr(self.app, "_car_mode", False) and not self.game_over:
            if self._hitbox_debug:
                self._refresh_hitbox_debug(player)
            return task.cont

        if not self.game_over:
            self.survival_time += dt

        self._update_effects(dt)
        self._refresh_health_hud()
        self._refresh_wanted_hud()
        if not self.game_over:
            self._update_proximity_hud(dt, player)

        if self.game_over:
            self._update_smoke(dt, player)
            for c in self.cruisers:
                if c.active:
                    c.update_strobes(dt)
                    c._place()
            if self._hitbox_debug:
                self._refresh_hitbox_debug(player)
            return task.cont

        px, py = player._car_pos[0], player._car_pos[1]
        pvx, pvy = self._player_vel_world(player)
        player_speed_u = math.hypot(pvx, pvy)
        on_expressway = self._player_on_expressway(px, py)
        pursuit_near = False
        colliding = False

        # ---- 1) Player OBB (static already solved in PlayerCar.update) ----
        player_obb = OBB2D(
            px,
            py,
            PLAYER_HALF_L,
            PLAYER_HALF_W,
            player._car_heading,
            pvx,
            pvy,
            tag=player,
        )

        # Civilian traffic heat (COLLIDER_TRAFFIC).
        if self._scan_traffic_collisions(player, player_obb):
            colliding = True

        # Keep fleet sized to current star tier (spawn reinforcements).
        if self.wanted.wanted_stars > 0:
            need = self.wanted.tier.max_cruisers
            active_n = sum(1 for c in self.cruisers if c.active)
            if active_n < need:
                self._sync_cruiser_count(need)

        # Far cruisers skip steer/whiskers/SAT between AI ticks; near always run.
        far_ai_ticks: set[int] = set()
        for idx, cruiser in enumerate(self.cruisers):
            if not cruiser.active:
                continue
            cruiser.attack_cooldown_timer = max(0.0, cruiser.attack_cooldown_timer - dt)
            lights_on = (
                self.wanted.wanted_stars > 0 and idx not in self._pending_despawn
            )
            if lights_on:
                cruiser.update_strobes(dt)
            else:
                cruiser.set_lightbars(enabled=False)
            cruiser._refresh_lamps()

            dx = cruiser.pos[0] - px
            dy = cruiser.pos[1] - py
            dist = math.hypot(dx, dy)

            # Soft despawn when cooling out / excess units / far recycle.
            if idx in self._pending_despawn and (
                dist > EVASION_RANGE or self.wanted.wanted_stars <= 0
            ):
                self._pending_despawn.discard(idx)
                cruiser.deactivate()
                continue
            if dist > DESPAWN_DIST:
                self._recycle(cruiser)
                continue
            if dist <= PURSUIT_INDICATOR_DIST and self.wanted.wanted_stars > 0:
                pursuit_near = True

            near_player = dist <= PURSUIT_INDICATOR_DIST
            if not near_player:
                cruiser._ai_accum += dt
                if cruiser._ai_accum < FAR_AI_INTERVAL:
                    # Coast on last velocity between AI ticks (visuals via _place).
                    cruiser.pos[0] += cruiser.vx * dt
                    cruiser.pos[1] += cruiser.vy * dt
                    continue
                ai_dt = cruiser._ai_accum
                cruiser._ai_accum = 0.0
                far_ai_ticks.add(idx)
            else:
                cruiser._ai_accum = 0.0
                ai_dt = dt
                far_ai_ticks.add(idx)

            # Pending despawn / zero heat: coast without ramming.
            if self.wanted.wanted_stars <= 0 or idx in self._pending_despawn:
                cruiser.speed = max(SPEED_FLOOR, cruiser.speed - 4.0 * ai_dt)
                rad = math.radians(cruiser.heading)
                cruiser.vx = math.cos(rad) * cruiser.speed
                cruiser.vy = math.sin(rad) * cruiser.speed
                cruiser.pos[0] += cruiser.vx * ai_dt
                cruiser.pos[1] += cruiser.vy * ai_dt
                self._separate_static(cruiser)
                continue

            cop_cap = self._cop_max_speed(
                player_speed_u, dist=dist, on_expressway=on_expressway
            )
            aggression = self.wanted.tier.aggression

            backing_off = cruiser.attack_cooldown_timer > 0.0
            # Whiskers only near the player — graph cruise skips the 3-probe.
            close_whiskers = dist < CLOSE_RANGE * 2.0
            if backing_off:
                rad = math.radians(player._car_heading)
                fx, fy = math.cos(rad), math.sin(rad)
                tx = px - fx * FOLLOW_BACK
                ty = py - fy * FOLLOW_BACK
                self._steer_toward(
                    cruiser, tx, ty, ai_dt, cop_cap, avoid_walls=close_whiskers
                )
            elif dist > CLOSE_RANGE:
                if cruiser.target_node is None:
                    cruiser.target_node = self._pick_next_node(
                        cruiser, px, py, pvx, pvy
                    )
                else:
                    tn = self.graph.nodes[cruiser.target_node]
                    if math.hypot(tn.x - cruiser.pos[0], tn.y - cruiser.pos[1]) < 0.55:
                        here = cruiser.target_node
                        cruiser.target_node = self._pick_next_node(
                            cruiser, px, py, pvx, pvy
                        )
                        if cruiser.target_node == here:
                            nbrs = self.graph.neighbors(here)
                            if nbrs:
                                cruiser.target_node = random.choice(nbrs)[0]
                if cruiser.target_node is not None:
                    tn = self.graph.nodes[cruiser.target_node]
                    # 4+ stars: diagonal shortcut — peel off graph toward player.
                    if aggression >= 0.75 and dist < 12.0 and random.random() < 0.08:
                        self._steer_toward(
                            cruiser,
                            px,
                            py,
                            ai_dt,
                            cop_cap,
                            avoid_walls=close_whiskers,
                        )
                    else:
                        self._steer_toward(
                            cruiser, tn.x, tn.y, ai_dt, cop_cap, avoid_walls=False
                        )
            else:
                # Close-range intercept; 4+ stars bias into a PIT angle.
                tx, ty = px, py
                if aggression >= 0.75:
                    rad = math.radians(player._car_heading)
                    fx, fy = math.cos(rad), math.sin(rad)
                    # Aim at rear-quarter for a PIT / push.
                    side = 1.0 if (idx % 2 == 0) else -1.0
                    tx = px - fx * 0.55 + (-fy) * side * 0.35
                    ty = py - fy * 0.55 + fx * side * 0.35
                self._steer_toward(
                    cruiser, tx, ty, ai_dt, cop_cap, avoid_walls=True
                )

            self._separate_static(cruiser)
            self._update_stuck(cruiser, ai_dt, px, py)

        # Refresh player OBB after any earlier static push (cops may have moved).
        px, py = player._car_pos[0], player._car_pos[1]
        pvx, pvy = self._player_vel_world(player)
        player_obb = OBB2D(
            px,
            py,
            PLAYER_HALF_L,
            PLAYER_HALF_W,
            player._car_heading,
            pvx,
            pvy,
            tag=player,
        )

        # ---- 2) Dynamic player ↔ cop OBB collisions ----
        for idx, cruiser in enumerate(self.cruisers):
            if not cruiser.active:
                continue
            cop_obb = cruiser.obb()
            hit = self.collision.resolve_pair(
                player_obb, cop_obb, mass_a=1.0, mass_b=1.15
            )
            if hit is not None:
                colliding = True
                player._car_pos[0] = player_obb.x
                player._car_pos[1] = player_obb.y
                cruiser.pos[0] = cop_obb.x
                cruiser.pos[1] = cop_obb.y
                rad = math.radians(player._car_heading)
                fx, fy = math.cos(rad), math.sin(rad)
                player._car_speed = (
                    player_obb.vx * fx + player_obb.vy * fy
                ) / max(_UNITS_PER_M, 1e-9)
                cruiser.vx, cruiser.vy = cop_obb.vx, cop_obb.vy
                cruiser.speed = math.hypot(cruiser.vx, cruiser.vy)

                # Despawning / disengaged units still escalate heat on contact,
                # but only active pursuers deal the −20 HP ram strike.
                disengaged = (
                    self.wanted.wanted_stars <= 0 or idx in self._pending_despawn
                )
                if disengaged:
                    self.wanted.notify_police_collision()
                elif cruiser.attack_cooldown_timer <= 0.0:
                    self._apply_damage(cruiser, hit)

        # ---- 3) Final static pass (no shoving into brick after a ram) ----
        resolve_static_world_collisions(player_obb)
        player._car_pos[0] = player_obb.x
        player._car_pos[1] = player_obb.y
        rad = math.radians(player._car_heading)
        fx, fy = math.cos(rad), math.sin(rad)
        player._car_speed = (
            player_obb.vx * fx + player_obb.vy * fy
        ) / max(_UNITS_PER_M, 1e-9)

        for idx, cruiser in enumerate(self.cruisers):
            if not cruiser.active:
                continue
            # Final SAT only on AI ticks (near every frame; far ~15 Hz).
            if idx in far_ai_ticks:
                self._separate_static(cruiser)
            cruiser._place()

        player._place()

        # Wanted state machine (evasion decay + survive escalations).
        min_dist = self._min_cop_distance(player)
        self.min_cop_distance = min_dist
        on_road = True
        if hasattr(player, "_on_road"):
            on_road = bool(player._on_road())
        hiding = False
        landmarks = getattr(self.app, "_landmarks", None)
        if landmarks is not None:
            hiding = landmarks.update_hiding(
                px=px,
                py=py,
                speed_u=player_speed_u,
                min_cop_dist=min_dist,
                wanted_stars=self.wanted.wanted_stars,
            )
        self.wanted.update_wanted_system(
            dt,
            min_cop_dist=min_dist,
            player_speed_u=player_speed_u,
            on_road=on_road,
            colliding=colliding,
            hiding=hiding,
        )
        self._refresh_wanted_hud()

        self._set_pursuit_indicator(
            pursuit_near and self.wanted.wanted_stars > 0, player
        )
        if self._hitbox_debug:
            self._refresh_hitbox_debug(player)
        return task.cont

    # ----------------------------------------------------------- Combat FX
    def _apply_damage(self, cruiser: PoliceCruiser, hit: tuple[float, float, float]) -> None:
        self.wanted.notify_police_collision()
        self.player_health = max(0, self.player_health - DAMAGE_PER_HIT)
        cruiser.attack_cooldown_timer = ATTACK_COOLDOWN
        self._shake_t = SHAKE_DURATION
        self._vignette_t = 0.35
        self._vignette.show()
        # Sparks at contact midpoint.
        nx, ny, _pen = hit
        cx = cruiser.pos[0] - nx * CPD_HALF_L * 0.4
        cy = cruiser.pos[1] - ny * CPD_HALF_L * 0.4
        self._spawn_sparks(cx, cy)
        self._refresh_health_hud(force=True)
        self._refresh_wanted_hud(force=True)
        if self.player_health <= 0:
            self._trigger_game_over()

    def _spawn_sparks(self, x: float, y: float) -> None:
        z = self.road_top + 0.04
        cm = CardMaker("spark")
        cm.setFrame(-0.008, 0.008, -0.008, 0.008)
        for _ in range(10):
            spark = self._effects_root.attachNewNode(cm.generate())
            spark.setPos(x, y, z)
            spark.setColor(1.0, 0.85, 0.35, 1)
            spark.setBillboardPointEye()
            spark.setLightOff(1)
            ang = random.uniform(0.0, math.tau)
            spd = random.uniform(0.4, 1.4)
            self._sparks.append(
                (spark, math.cos(ang) * spd, math.sin(ang) * spd, random.uniform(0.8, 1.6), z)
            )

    def _update_effects(self, dt: float) -> None:
        self._shake_t = max(0.0, self._shake_t - dt)
        if self._vignette_t > 0.0:
            self._vignette_t = max(0.0, self._vignette_t - dt)
            alpha = min(0.55, self._vignette_t * 1.6)
            for child in self._vignette.getChildren():
                child.setColor(0.85, 0.05, 0.02, alpha)
            if self._vignette_t <= 0.0:
                self._vignette.hide()

        alive: list[tuple[NodePath, float, float, float, float]] = []
        for spark, vx, vy, life, z in self._sparks:
            life -= dt
            if life <= 0.0:
                spark.removeNode()
                continue
            spark.setPos(spark.getX() + vx * dt, spark.getY() + vy * dt, z + dt * 0.4)
            spark.setScale(max(0.2, life))
            alive.append((spark, vx * 0.92, vy * 0.92, life, z + dt * 0.4))
        self._sparks = alive

    def _update_smoke(self, dt: float, player) -> None:
        # Keep a few smoke puffs rising from the hood.
        if len(self._smoke) < 8 and random.random() < 0.35:
            cm = CardMaker("smoke")
            cm.setFrame(-0.03, 0.03, -0.03, 0.03)
            puff = self._effects_root.attachNewNode(cm.generate())
            rad = math.radians(player._car_heading)
            hx, hy = math.cos(rad), math.sin(rad)
            px = player._car_pos[0] + hx * _CAR_LENGTH * 0.35
            py = player._car_pos[1] + hy * _CAR_LENGTH * 0.35
            puff.setPos(px, py, player._car_z + 0.04)
            puff.setColor(0.35, 0.35, 0.36, 0.55)
            puff.setTransparency(TransparencyAttrib.MAlpha)
            puff.setBillboardPointEye()
            puff.setLightOff(1)
            self._smoke.append((puff, random.uniform(1.2, 2.2)))
        alive: list[tuple[NodePath, float]] = []
        for puff, life in self._smoke:
            life -= dt
            if life <= 0.0:
                puff.removeNode()
                continue
            puff.setZ(puff.getZ() + dt * 0.18)
            puff.setScale(1.0 + (2.2 - life) * 0.6)
            puff.setAlphaScale(max(0.0, life * 0.35))
            alive.append((puff, life))
        self._smoke = alive

    # ----------------------------------------------------------- Game over
    def _trigger_game_over(self) -> None:
        if self.game_over:
            return
        self.game_over = True
        self.wanted.freeze()
        player = getattr(self.app, "_player_car", None)
        if player is not None:
            player._car_speed = 0.0
            player._place()
        self.app._pursuit_game_over = True
        mins = int(self.survival_time // 60)
        secs = int(self.survival_time % 60)
        stars = self.wanted.wanted_stars
        self._go_title.setText(f"BUSTED AT {stars} STAR{'S' if stars != 1 else ''}")
        self._go_stats.setText(f"Survived {mins:02d}:{secs:02d}")
        self._game_over_root.show()
        self._pursuit_text.hide()
        self._pursuit_arrow_root.hide()
        # Dim / hide scanner during GAME OVER; keep final star meter visible.
        self._radar_root.hide()
        self._wanted_root.show()
        self._refresh_wanted_hud(force=True)

    def repair_player(self) -> None:
        """Instant NFS drive-through heal — full HP, clear wreck FX; wanted stays."""
        self.player_health = self.max_health
        for puff, _life in self._smoke:
            puff.removeNode()
        self._smoke.clear()
        self._refresh_health_hud(force=True)

    def _on_restart_key(self) -> None:
        if not self.game_over:
            return
        self.restart()

    def restart(self) -> None:
        self.game_over = False
        self.app._pursuit_game_over = False
        self.player_health = MAX_HEALTH
        self.survival_time = 0.0
        self._shake_t = 0.0
        self._vignette_t = 0.0
        self._vignette.hide()
        self._game_over_root.hide()
        for spark, *_rest in self._sparks:
            spark.removeNode()
        self._sparks.clear()
        for puff, _life in self._smoke:
            puff.removeNode()
        self._smoke.clear()

        player = getattr(self.app, "_player_car", None)
        if player is not None:
            # State & Madison origin — match spawn (right lane, southbound).
            start_x = getattr(self, "_player_start_x", -0.0)
            start_y = getattr(self, "_player_start_y", -1.5)
            start_h = getattr(self, "_player_start_heading", -90.0)
            # Prefer values recorded at build time.
            sx = getattr(self.app, "_player_spawn_xyh", None)
            if sx is not None:
                start_x, start_y, start_h = sx
            player._car_pos[0] = float(start_x)
            player._car_pos[1] = float(start_y)
            player._car_heading = float(start_h)
            player._car_speed = 0.0
            player._brake_hold_t = 0.0
            player._place()

        self.wanted.reset()
        self.spawn_min = STAR_TIERS[0].spawn_min
        self.spawn_max = STAR_TIERS[0].spawn_max
        self._deactivate_all_cruisers()
        self._go_title.setText("BUSTED / WRECKED — GAME OVER")
        self._refresh_health_hud(force=True)
        self._refresh_wanted_hud(force=True)
        # Spec: restart snaps scanner to DISTANT; 10 Hz tick re-evaluates next.
        self.min_cop_distance = float("inf")
        self._proximity_accum = 0.0
        self._apply_proximity_tier(_TIER_DISTANT, force=True)
        if getattr(self.app, "_car_mode", False):
            self._radar_root.show()
            self._wanted_root.show()
            self.app._update_chase_camera()
