"""Weather cycle: clear / rain / Chicago light snow / lake-effect blizzard.

Camera-local concentric precipitation shells (1 draw call), fog, ColorScale
snow accumulation, and winter grip / tire-spray helpers. Designed to sit
beside ``DayNightCycle`` without rebuilding city geometry.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

from panda3d.core import (
    CardMaker,
    ColorBlendAttrib,
    CompassEffect,
    Fog,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
    PNMImage,
    Texture,
    TextureStage,
    TransparencyAttrib,
)

if TYPE_CHECKING:
    from city.daycycle import CycleSample

# ---------------------------------------------------------------------------
# Cycle weights (relative). Light Snow 15%, Blizzard 8%.
# ---------------------------------------------------------------------------
class WeatherState(Enum):
    CLEAR = auto()
    OVERCAST = auto()
    LIGHT_RAIN = auto()
    HEAVY_RAIN = auto()
    LIGHT_SNOW = auto()
    BLIZZARD = auto()


_STATE_WEIGHTS: dict[WeatherState, float] = {
    WeatherState.CLEAR: 35.0,
    WeatherState.OVERCAST: 15.0,
    WeatherState.LIGHT_RAIN: 12.0,
    WeatherState.HEAVY_RAIN: 15.0,
    WeatherState.LIGHT_SNOW: 15.0,
    WeatherState.BLIZZARD: 8.0,
}

# Debug cycle order (W / Shift-W).
_DEBUG_ORDER = (
    WeatherState.CLEAR,
    WeatherState.OVERCAST,
    WeatherState.LIGHT_RAIN,
    WeatherState.HEAVY_RAIN,
    WeatherState.LIGHT_SNOW,
    WeatherState.BLIZZARD,
)

# State dwell times (wall-clock seconds) before a weighted roll.
_STATE_DURATION = {
    WeatherState.CLEAR: (90.0, 160.0),
    WeatherState.OVERCAST: (50.0, 90.0),
    WeatherState.LIGHT_RAIN: (45.0, 80.0),
    WeatherState.HEAVY_RAIN: (35.0, 70.0),
    WeatherState.LIGHT_SNOW: (55.0, 100.0),
    WeatherState.BLIZZARD: (40.0, 75.0),
}

SNOW_WHITE = (0.92, 0.95, 0.98, 1.0)
PLOWED_ROAD = (0.32, 0.35, 0.39, 1.0)
FROSTED_MINOR = (0.62, 0.66, 0.72, 1.0)

# Approximate dry material diffuse used to derive ColorScale multipliers.
_BASE_TURF = (0.20, 0.42, 0.14)
_BASE_ROAD = (0.14, 0.14, 0.145)
_BASE_ROOF = (0.20, 0.20, 0.22)

LIGHT_SNOW_DAY_SKY = (0.66, 0.70, 0.76)
LIGHT_SNOW_NIGHT_SKY = (0.06, 0.09, 0.16)
BLIZZARD_SKY = (0.58, 0.62, 0.68)

ACCUM_RATE_LIGHT = 0.035  # → ~28s to full under light snow
ACCUM_RATE_BLIZZARD = 0.085
ACCUM_MELT_RATE = 0.012

LATERAL_GRIP_SNOW = 0.78
BRAKE_FACTOR_SNOW = 0.82
SNOW_GRIP_THRESHOLD = 0.4

SHELL_RADII = (3.0, 6.5, 12.0)
SHELL_HEIGHT = 9.0
SHELL_SEGMENTS = 8  # 8*2 tris × 3 shells ≈ 48 tris


def _clamp(t: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if t < lo else hi if t > hi else t


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp3(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    return (_lerp(a[0], b[0], t), _lerp(a[1], b[1], t), _lerp(a[2], b[2], t))


def _smoothstep(t: float) -> float:
    t = _clamp(t)
    return t * t * (3.0 - 2.0 * t)


@dataclass(frozen=True)
class WeatherSample:
    """Resolved weather parameters for one frame / apply tick."""

    state: WeatherState
    rain_intensity: float
    snow_intensity: float
    fall_speed: float
    wind_drift: float
    fog_density: float
    sky_day: tuple[float, float, float]
    sky_night: tuple[float, float, float]
    snow_accumulation: float
    lights_forced: bool
    lateral_grip: float
    brake_factor: float


def _params_for(
    state: WeatherState, *, snow_accumulation: float
) -> WeatherSample:
    lights = state in (WeatherState.LIGHT_SNOW, WeatherState.BLIZZARD)
    grip = 1.0
    brake = 1.0
    if snow_accumulation > SNOW_GRIP_THRESHOLD and state in (
        WeatherState.LIGHT_SNOW,
        WeatherState.BLIZZARD,
    ):
        grip = LATERAL_GRIP_SNOW
        brake = BRAKE_FACTOR_SNOW
    elif snow_accumulation > SNOW_GRIP_THRESHOLD:
        # Residual slush after a front moves out.
        u = _smoothstep((snow_accumulation - SNOW_GRIP_THRESHOLD) / 0.6)
        grip = _lerp(1.0, LATERAL_GRIP_SNOW, u)
        brake = _lerp(1.0, BRAKE_FACTOR_SNOW, u)

    if state == WeatherState.CLEAR:
        return WeatherSample(
            state, 0.0, 0.0, 0.0, 0.0, 0.0,
            (0.22, 0.42, 0.78), (0.02, 0.04, 0.1),
            snow_accumulation, False, grip, brake,
        )
    if state == WeatherState.OVERCAST:
        return WeatherSample(
            state, 0.0, 0.0, 0.0, 0.0, 0.0006,
            (0.55, 0.58, 0.62), (0.05, 0.06, 0.09),
            snow_accumulation, False, grip, brake,
        )
    if state == WeatherState.LIGHT_RAIN:
        return WeatherSample(
            state, 0.45, 0.0, 1.6, 0.05, 0.0012,
            (0.42, 0.46, 0.52), (0.04, 0.05, 0.08),
            snow_accumulation, False, grip, brake,
        )
    if state == WeatherState.HEAVY_RAIN:
        return WeatherSample(
            state, 1.0, 0.0, 2.4, 0.18, 0.0024,
            (0.32, 0.36, 0.42), (0.03, 0.04, 0.07),
            snow_accumulation, False, grip, brake,
        )
    if state == WeatherState.LIGHT_SNOW:
        return WeatherSample(
            state, 0.0, 0.55, 0.45, 0.12, 0.0018,
            LIGHT_SNOW_DAY_SKY, LIGHT_SNOW_NIGHT_SKY,
            snow_accumulation, True, grip, brake,
        )
    # Blizzard
    return WeatherSample(
        state, 0.0, 1.0, 1.15, 0.85, 0.0042,
        BLIZZARD_SKY, BLIZZARD_SKY,
        snow_accumulation, True, grip, brake,
    )


# ---------------------------------------------------------------------------
# Procedural textures + camera-local shells
# ---------------------------------------------------------------------------
def _soft_dot(img: PNMImage, cx: int, cy: int, radius: float, alpha: float) -> None:
    r = int(math.ceil(radius)) + 1
    w, h = img.getXSize(), img.getYSize()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            dist = math.hypot(dx, dy)
            if dist > radius:
                continue
            fall = 1.0 - dist / max(radius, 1e-3)
            a = alpha * fall * fall
            x = (cx + dx) % w
            y = (cy + dy) % h
            prev = img.getAlpha(x, y)
            img.setAlpha(x, y, min(1.0, prev + a))
            # Keep RGB white for snow / bright for rain streaks.
            img.setXel(x, y, 1.0, 1.0, 1.0)


def make_snowflake_texture(size: int = 128) -> Texture:
    """Tileable 128² soft circular flakes (2–5 px)."""
    img = PNMImage(size, size, 4)
    img.fill(0.0, 0.0, 0.0)
    img.alphaFill(0.0)
    rng = random.Random(42)
    for _ in range(70):
        cx = rng.randrange(size)
        cy = rng.randrange(size)
        rad = rng.uniform(2.0, 5.0)
        _soft_dot(img, cx, cy, rad, rng.uniform(0.45, 0.95))
    tex = Texture("snow_flakes")
    tex.load(img)
    tex.setWrapU(Texture.WMRepeat)
    tex.setWrapV(Texture.WMRepeat)
    tex.setMinfilter(Texture.FTLinearMipmapLinear)
    tex.setMagfilter(Texture.FTLinear)
    return tex


def make_rain_streak_texture(size: int = 128) -> Texture:
    """Tileable vertical rain streaks for the shared shell renderer."""
    img = PNMImage(size, size, 4)
    img.fill(0.75, 0.8, 0.9)
    img.alphaFill(0.0)
    rng = random.Random(7)
    for _ in range(48):
        x = rng.randrange(size)
        length = rng.randint(10, 28)
        y0 = rng.randrange(size)
        thickness = rng.choice((1, 1, 2))
        alpha = rng.uniform(0.25, 0.7)
        for i in range(length):
            y = (y0 + i) % size
            edge = 1.0 - abs(i / length - 0.5) * 1.6
            a = alpha * max(0.0, edge)
            for t in range(thickness):
                xx = (x + t) % size
                prev = img.getAlpha(xx, y)
                img.setAlpha(xx, y, min(1.0, prev + a))
    tex = Texture("rain_streaks")
    tex.load(img)
    tex.setWrapU(Texture.WMRepeat)
    tex.setWrapV(Texture.WMRepeat)
    tex.setMinfilter(Texture.FTLinearMipmapLinear)
    tex.setMagfilter(Texture.FTLinear)
    return tex


def _make_shell_cylinder(
    radius: float,
    height: float,
    segments: int,
    *,
    name: str,
    v_tiles: float,
    u_tiles: float,
) -> GeomNode:
    """Open cylinder / prism shell; inward-facing so the camera sits inside."""
    fmt = GeomVertexFormat.getV3n3t2()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    normal = GeomVertexWriter(vdata, "normal")
    texcoord = GeomVertexWriter(vdata, "texcoord")
    tris = GeomTriangles(Geom.UHStatic)
    hz = height * 0.5
    for i in range(segments + 1):
        t = i / segments
        ang = t * math.tau
        c = math.cos(ang)
        s = math.sin(ang)
        x, y = radius * c, radius * s
        # Inward normal.
        nx, ny = -c, -s
        u = t * u_tiles
        vertex.addData3(x, y, -hz)
        normal.addData3(nx, ny, 0.0)
        texcoord.addData2(u, 0.0)
        vertex.addData3(x, y, hz)
        normal.addData3(nx, ny, 0.0)
        texcoord.addData2(u, v_tiles)
    for i in range(segments):
        i0 = 2 * i
        i1 = i0 + 1
        i2 = i0 + 2
        i3 = i0 + 3
        # CCW from inside.
        tris.addVertices(i0, i2, i1)
        tris.addVertices(i1, i2, i3)
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


class PrecipitationShell:
    """Camera-local 3-layer concentric shell — rain or snow, 1 GeomNode batch."""

    def __init__(self, camera: NodePath, render: NodePath, *, kind: str) -> None:
        self.kind = kind
        self.root = camera.attachNewNode(f"{kind}_volume_node")
        self.root.setEffect(CompassEffect.make(render))
        self.root.setLightOff(1)
        self.root.setDepthWrite(False)
        self.root.setTransparency(TransparencyAttrib.MAlpha)
        self.root.setBin("fixed", 40)
        self.root.setAttrib(
            ColorBlendAttrib.make(
                ColorBlendAttrib.MAdd,
                ColorBlendAttrib.OIncomingAlpha,
                ColorBlendAttrib.OOne,
            )
        )
        self.root.hide()

        tex = make_snowflake_texture() if kind == "snow" else make_rain_streak_texture()
        batch = self.root.attachNewNode(f"{kind}_shells")
        for i, radius in enumerate(SHELL_RADII):
            shell = batch.attachNewNode(
                _make_shell_cylinder(
                    radius,
                    SHELL_HEIGHT,
                    SHELL_SEGMENTS,
                    name=f"{kind}_shell_{i}",
                    v_tiles=2.5 + i * 0.4,
                    u_tiles=3.0 + i * 0.5,
                )
            )
            # Bias shells slightly so near/far layers don't z-fight.
            shell.setZ(-1.5 + i * 0.05)
        batch.flattenStrong()
        batch.setTexture(tex, 1)
        # Soft overall opacity; intensity modulates ColorScale alpha.
        batch.setColorScale(1, 1, 1, 0.55 if kind == "snow" else 0.4)
        self._mesh = batch
        self._u = 0.0
        self._v = 0.0
        self._intensity = 0.0

    def set_intensity(self, intensity: float) -> None:
        intensity = _clamp(intensity)
        self._intensity = intensity
        if intensity <= 0.001:
            self.root.hide()
            return
        self.root.show()
        a = 0.35 + 0.55 * intensity if self.kind == "snow" else 0.25 + 0.5 * intensity
        self._mesh.setColorScale(1, 1, 1, a)

    def update(self, dt: float, *, fall_speed: float, wind_drift: float, clock_t: float) -> None:
        if self._intensity <= 0.001:
            return
        self._v = (self._v + fall_speed * dt) % 1.0
        self._u = (self._u + wind_drift * dt) % 1.0
        sway = math.sin(clock_t * 1.4) * 0.08
        self._mesh.setTexOffset(TextureStage.getDefault(), self._u + sway, self._v)


# ---------------------------------------------------------------------------
# Snow dust kick-up (pooled billboards behind tires)
# ---------------------------------------------------------------------------
class SnowDustEmitter:
    """Low-poly white spray cards behind rear wheels when moving on snow."""

    _POOL = 28

    def __init__(self, parent: NodePath) -> None:
        self.root = parent.attachNewNode("snow_dust_root")
        self.root.setLightOff(1)
        self.root.setTransparency(TransparencyAttrib.MAlpha)
        self.root.setDepthWrite(False)
        self.root.setBin("transparent", 25)
        cm = CardMaker("snow_dust_card")
        cm.setFrame(-0.04, 0.04, -0.04, 0.04)
        self._cards: list[dict] = []
        for i in range(self._POOL):
            np = self.root.attachNewNode(cm.generate())
            np.setName(f"dust_{i}")
            np.setBillboardPointEye()
            np.setColor(0.95, 0.97, 1.0, 0.0)
            np.hide()
            self._cards.append(
                {"np": np, "life": 0.0, "max": 0.0, "vx": 0.0, "vy": 0.0, "vz": 0.0}
            )
        self._cursor = 0

    def emit(self, x: float, y: float, z: float, hx: float, hy: float) -> None:
        slot = self._cards[self._cursor]
        self._cursor = (self._cursor + 1) % self._POOL
        # Behind the car along -heading, with a little lateral jitter.
        side = random.choice((-1.0, 1.0))
        px = x - hx * 0.08 + (-hy) * side * 0.03
        py = y - hy * 0.08 + hx * side * 0.03
        np = slot["np"]
        np.setPos(px, py, z + 0.02)
        np.setScale(random.uniform(0.7, 1.4))
        np.setColor(0.95, 0.97, 1.0, 0.55)
        np.show()
        slot["life"] = 0.0
        slot["max"] = random.uniform(0.25, 0.45)
        slot["vx"] = -hx * random.uniform(0.3, 0.7) + random.uniform(-0.2, 0.2)
        slot["vy"] = -hy * random.uniform(0.3, 0.7) + random.uniform(-0.2, 0.2)
        slot["vz"] = random.uniform(0.4, 0.9)

    def update(self, dt: float) -> None:
        for slot in self._cards:
            if slot["max"] <= 0.0:
                continue
            slot["life"] += dt
            u = slot["life"] / slot["max"]
            if u >= 1.0:
                slot["max"] = 0.0
                slot["np"].hide()
                continue
            np = slot["np"]
            p = np.getPos()
            np.setPos(
                p.x + slot["vx"] * dt,
                p.y + slot["vy"] * dt,
                p.z + slot["vz"] * dt,
            )
            slot["vz"] -= 1.8 * dt
            np.setColor(0.95, 0.97, 1.0, 0.55 * (1.0 - u))
            np.setScale(0.7 + u * 1.2)


# ---------------------------------------------------------------------------
# Headlight ground cones (daytime snow / night)
# ---------------------------------------------------------------------------
def _attach_headlight_cone(car_np: NodePath, *, name: str = "headlight_cone") -> NodePath:
    """Elongated additive ground pool ahead of the vehicle."""
    cm = CardMaker(name)
    cm.setFrame(-0.06, 0.06, 0.0, 0.55)
    cone = car_np.attachNewNode(cm.generate())
    cone.setName(name)
    cone.setP(-90.0)
    cone.setPos(0.55, 0.0, -0.48)
    cone.setLightOff(1)
    cone.setDepthWrite(False)
    cone.setTransparency(TransparencyAttrib.MAlpha)
    cone.setAttrib(
        ColorBlendAttrib.make(
            ColorBlendAttrib.MAdd,
            ColorBlendAttrib.OIncomingAlpha,
            ColorBlendAttrib.OOne,
        )
    )
    cone.setColor(1.0, 0.95, 0.8, 0.35)
    cone.hide()
    return cone


# ---------------------------------------------------------------------------
# Accumulation ColorScale helpers
# ---------------------------------------------------------------------------
def _scale_toward(
    base: tuple[float, float, float],
    target: tuple[float, float, float, float],
    t: float,
) -> tuple[float, float, float, float] | None:
    if t <= 0.001:
        return None
    t = _smoothstep(t)
    return (
        _lerp(1.0, target[0] / max(base[0], 0.05), t),
        _lerp(1.0, target[1] / max(base[1], 0.05), t),
        _lerp(1.0, target[2] / max(base[2], 0.05), t),
        1.0,
    )


def _apply_scale(node: NodePath | None, scale: tuple[float, float, float, float] | None) -> None:
    if node is None or node.isEmpty():
        return
    if scale is None:
        node.clearColorScale()
    else:
        node.setColorScale(*scale)


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------
class WeatherCycleManager:
    """Weighted weather state machine + precipitation / accumulation / grip."""

    def __init__(self, app) -> None:
        self.app = app
        self.state = WeatherState.CLEAR
        self.snow_accumulation = 0.0
        self._manual = False
        self._timer = 0.0
        self._duration = self._roll_duration(self.state)
        self._blend = 1.0
        self._sample = _params_for(self.state, snow_accumulation=0.0)
        self._fog = Fog("weather_fog")
        self._fog.setMode(Fog.MExponential)
        self._fog_on = False
        self._last_accum_key = -1.0
        self._last_housing_n = -1
        self._forced_lights = False

        cam = app.camera
        render = app.render
        self.rain_shell = PrecipitationShell(cam, render, kind="rain")
        self.snow_shell = PrecipitationShell(cam, render, kind="snow")
        self.dust = SnowDustEmitter(render)

        self._player_cone: NodePath | None = None
        self._police_cones: list[NodePath] = []
        self._dust_emit_age = 0.0

        # Roll an initial dwell; stay clear so boot isn't a whiteout.
        self._arm_state(WeatherState.CLEAR, manual=False)

    # -- public API ---------------------------------------------------------
    @property
    def sample(self) -> WeatherSample:
        return self._sample

    @property
    def lateral_grip(self) -> float:
        return self._sample.lateral_grip

    @property
    def brake_factor(self) -> float:
        return self._sample.brake_factor

    def debug_cycle(self) -> None:
        """Shift-W / W debug: step through every weather state."""
        idx = _DEBUG_ORDER.index(self.state) if self.state in _DEBUG_ORDER else -1
        nxt = _DEBUG_ORDER[(idx + 1) % len(_DEBUG_ORDER)]
        self._arm_state(nxt, manual=True)
        self._apply_now()

    def setup_vehicle_fx(self) -> None:
        """Attach headlight ground cones once cars exist."""
        player = getattr(self.app, "_player_car", None)
        if player is not None and self._player_cone is None:
            self._player_cone = _attach_headlight_cone(player.car)
        police = getattr(self.app, "_police", None)
        if police is not None and not self._police_cones:
            for cruiser in police.cruisers:
                self._police_cones.append(_attach_headlight_cone(cruiser.node))

    def update(self, task):
        app = self.app
        dt = app.clock.getDt()
        if dt <= 0.0:
            return task.cont

        if not self._manual:
            self._timer += dt
            if self._timer >= self._duration:
                self._arm_state(self._pick_next(), manual=False)

        self._update_accumulation(dt)
        self._sample = _params_for(self.state, snow_accumulation=self.snow_accumulation)
        self._update_precipitation(dt)
        self._update_fog()
        self._update_accumulation_tints()
        self._update_forced_lights()
        self._update_headlight_cones()
        self._update_tire_dust(dt)
        return task.cont

    def compose_day_sample(self, day: "CycleSample") -> None:
        """Override sky / ambient after the day-night cycle applies."""
        s = self._sample
        if s.state == WeatherState.CLEAR and s.fog_density <= 0.0 and s.snow_intensity <= 0.0:
            return
        night = bool(getattr(day, "vehicle_lights_on", False))
        sky = s.sky_night if night else s.sky_day
        # Soft override — keep dawn/dusk warmth partially for clear/overcast.
        if s.state in (WeatherState.LIGHT_SNOW, WeatherState.BLIZZARD, WeatherState.HEAVY_RAIN):
            strength = 0.85 if s.state == WeatherState.BLIZZARD else 0.7
        elif s.state == WeatherState.OVERCAST:
            strength = 0.55
        else:
            strength = 0.45
        zenith = _lerp3(day.zenith, sky, strength)
        horizon = _lerp3(day.horizon_cool, sky, strength * 0.9)
        warm = _lerp3(day.horizon_warm, sky, strength * 0.75)
        bg = _lerp3(day.background, sky, strength)
        app = self.app
        app.setBackgroundColor(*bg, 1)
        # Dim the sun under storm / snow.
        dim = 1.0 - 0.55 * max(s.rain_intensity, s.snow_intensity)
        if s.state == WeatherState.OVERCAST:
            dim = 0.7
        sr, sg, sb = day.sun_color
        app._sun_light.setColor((sr * dim, sg * dim, sb * dim, 1))
        ar, ag, ab = day.ambient
        # Slight cool lift in snow so white tints read.
        if s.snow_intensity > 0.0:
            cool = 0.08 * s.snow_intensity
            ar, ag, ab = ar + cool * 0.5, ag + cool * 0.6, ab + cool
        app._ambient_light.setColor((ar, ag, ab, 1))
        # Force sky rebuild with weathered palette.
        if hasattr(app, "_sky_root"):
            key = (
                round(zenith[0], 2),
                round(zenith[1], 2),
                round(zenith[2], 2),
                round(horizon[0], 2),
                round(horizon[1], 2),
                round(horizon[2], 2),
                round(warm[0], 2),
                round(warm[1], 2),
                round(warm[2], 2),
                round(day.sun_phi_deg, 0),
                s.state.name,
            )
            if key != getattr(app, "_weather_sky_key", None):
                app._weather_sky_key = key
                from city.mesh import make_sky_dome

                if app._sky_geom is not None:
                    app._sky_geom.removeNode()
                glow = 0.12
                app._sky_geom = app._sky_root.attachNewNode(
                    make_sky_dome(
                        zenith=zenith,
                        horizon_cool=horizon,
                        horizon_warm=warm,
                        sun_phi_deg=day.sun_phi_deg,
                        glow_strength=glow,
                    )
                )
                app._sky_geom.setBin("background", 0)
                app._sky_geom.setDepthWrite(False)
                app._sky_geom.setDepthTest(False)
                app._sky_geom.setLightOff()
                app._sky_key = None  # prevent day-cycle from fighting next tick

    # -- internals ----------------------------------------------------------
    def _arm_state(self, state: WeatherState, *, manual: bool) -> None:
        self.state = state
        self._manual = manual
        self._timer = 0.0
        self._duration = 1e9 if manual else self._roll_duration(state)
        self._sample = _params_for(state, snow_accumulation=self.snow_accumulation)

    def _roll_duration(self, state: WeatherState) -> float:
        lo, hi = _STATE_DURATION[state]
        return random.uniform(lo, hi)

    def _pick_next(self) -> WeatherState:
        # Avoid instantly re-picking the same state.
        weights = []
        states = []
        for st, w in _STATE_WEIGHTS.items():
            if st == self.state:
                w *= 0.25
            states.append(st)
            weights.append(w)
        total = sum(weights) or 1.0
        r = random.random() * total
        acc = 0.0
        for st, w in zip(states, weights):
            acc += w
            if r <= acc:
                return st
        return WeatherState.CLEAR

    def _apply_now(self) -> None:
        self._sample = _params_for(self.state, snow_accumulation=self.snow_accumulation)
        self._update_precipitation(0.0)
        self._update_fog()
        self._update_accumulation_tints(force=True)
        self._update_forced_lights()
        day = getattr(self.app, "_day_cycle", None)
        if day is not None:
            self.compose_day_sample(day.sample())

    def _update_accumulation(self, dt: float) -> None:
        if self.state == WeatherState.LIGHT_SNOW:
            self.snow_accumulation = min(
                1.0, self.snow_accumulation + ACCUM_RATE_LIGHT * dt
            )
        elif self.state == WeatherState.BLIZZARD:
            self.snow_accumulation = min(
                1.0, self.snow_accumulation + ACCUM_RATE_BLIZZARD * dt
            )
        elif self.state in (WeatherState.CLEAR, WeatherState.OVERCAST):
            self.snow_accumulation = max(
                0.0, self.snow_accumulation - ACCUM_MELT_RATE * dt
            )
        elif self.state in (WeatherState.LIGHT_RAIN, WeatherState.HEAVY_RAIN):
            # Rain washes snow away faster.
            self.snow_accumulation = max(
                0.0, self.snow_accumulation - ACCUM_MELT_RATE * 2.5 * dt
            )

    def _update_precipitation(self, dt: float) -> None:
        s = self._sample
        clock_t = self.app.clock.getFrameTime()
        self.rain_shell.set_intensity(s.rain_intensity)
        self.snow_shell.set_intensity(s.snow_intensity)
        if s.rain_intensity > 0.0:
            self.rain_shell.update(
                dt, fall_speed=s.fall_speed, wind_drift=s.wind_drift, clock_t=clock_t
            )
        if s.snow_intensity > 0.0:
            self.snow_shell.update(
                dt, fall_speed=s.fall_speed, wind_drift=s.wind_drift, clock_t=clock_t
            )

    def _update_fog(self) -> None:
        dens = self._sample.fog_density
        render = self.app.render
        if dens <= 1e-6:
            if self._fog_on:
                render.clearFog()
                self._fog_on = False
            return
        sky = self._sample.sky_day
        night = bool(getattr(self.app, "_vehicle_lights_on", False)) and not self._sample.lights_forced
        if self._sample.lights_forced:
            # Prefer the wintry sky colour for fog even with lights on.
            night = bool(getattr(self.app, "_day_cycle", None) and
                         self.app._day_cycle.sample().vehicle_lights_on)
        col = self._sample.sky_night if night else sky
        self._fog.setColor(*col)
        self._fog.setExpDensity(dens)
        render.setFog(self._fog)
        self._fog_on = True

    def _update_accumulation_tints(self, *, force: bool = False) -> None:
        # Quantize so we don't touch thousands of nodes every frame.
        app = self.app
        housing = getattr(app, "_housing_tiles", None) or []
        key = round(self.snow_accumulation * 40.0) / 40.0
        housing_n = len(housing)
        if (
            not force
            and abs(key - self._last_accum_key) < 1e-6
            and housing_n == self._last_housing_n
        ):
            return
        self._last_accum_key = key
        self._last_housing_n = housing_n
        a = self.snow_accumulation
        turf = _scale_toward(_BASE_TURF, SNOW_WHITE, a)
        roof = _scale_toward(_BASE_ROOF, SNOW_WHITE, a)
        minor = _scale_toward(_BASE_ROAD, FROSTED_MINOR, a)
        plowed = _scale_toward(_BASE_ROAD, PLOWED_ROAD, a * 0.85)

        for entry in getattr(app, "_park_tiles", None) or []:
            node = entry[2] if len(entry) >= 3 else None
            _apply_scale(node, turf)
        airports = getattr(app, "airports", None)
        _apply_scale(airports, turf)
        ground = getattr(app, "_ground", None)
        _apply_scale(ground, turf)

        for entry in housing:
            node = entry[2] if len(entry) >= 3 else None
            _apply_scale(node, roof)

        # Downtown high-rises / civic roofs — soft white cap via sector roots.
        for attr in ("downtown", "_civic_landmarks_root", "_repair_stations_root"):
            root = getattr(app, attr, None)
            _apply_scale(root, roof)

        _apply_scale(getattr(app, "minor_streets_node", None), minor)
        _apply_scale(getattr(app, "arterials_node", None), plowed)
        _apply_scale(getattr(app, "expressways_node", None), plowed)
        # Collectors stay mostly plowed for readable chase routes.
        _apply_scale(getattr(app, "collectors_node", None), plowed)

    def _update_forced_lights(self) -> None:
        want = self._sample.lights_forced
        app = self.app
        night = bool(getattr(app, "_vehicle_lights_on", False))
        # Vehicle lamps: force on during snow even in daytime.
        if want and not night:
            if not getattr(app, "_weather_vehicle_lights", False):
                app._weather_vehicle_lights = True
                app._vehicle_lights_on = True
                player = getattr(app, "_player_car", None)
                if player is not None:
                    player._car_lamp_applied = None
                    player._refresh_lamps(braking=False, reversing=False)
                police = getattr(app, "_police", None)
                if police is not None:
                    for cruiser in police.cruisers:
                        cruiser._lamp_key = None
                        cruiser._refresh_lamps()
            if not getattr(app, "_street_lights_on", False):
                app._set_street_lights(True, warm_up=False)
                self._forced_lights = True
        elif self._forced_lights and not want:
            self._forced_lights = False
            app._weather_vehicle_lights = False
            # Restore day-cycle lighting ownership.
            day = getattr(app, "_day_cycle", None)
            if day is not None:
                sample = day.sample()
                app._vehicle_lights_on = sample.vehicle_lights_on
                app._set_street_lights(sample.vehicle_lights_on, warm_up=False)
                player = getattr(app, "_player_car", None)
                if player is not None:
                    player._car_lamp_applied = None
                    player._refresh_lamps(braking=False, reversing=False)

    def _update_headlight_cones(self) -> None:
        on = bool(getattr(self.app, "_vehicle_lights_on", False))
        if self._player_cone is not None and not self._player_cone.isEmpty():
            if on:
                self._player_cone.show()
            else:
                self._player_cone.hide()
        police = getattr(self.app, "_police", None)
        if police is None:
            return
        for cone, cruiser in zip(self._police_cones, police.cruisers):
            if cone is None or cone.isEmpty():
                continue
            if on and cruiser.active:
                cone.show()
            else:
                cone.hide()

    def _update_tire_dust(self, dt: float) -> None:
        self.dust.update(dt)
        if self.snow_accumulation <= 0.05:
            return
        self._dust_emit_age += dt
        if self._dust_emit_age < 0.05:
            return
        self._dust_emit_age = 0.0
        # Player
        player = getattr(self.app, "_player_car", None)
        if player is not None and abs(getattr(player, "_car_speed", 0.0)) > 2.0:
            if getattr(self.app, "_car_mode", False) or True:
                rad = math.radians(player._car_heading)
                self.dust.emit(
                    player._car_pos[0],
                    player._car_pos[1],
                    player._car_z - player._car_body_half_z,
                    math.cos(rad),
                    math.sin(rad),
                )
        police = getattr(self.app, "_police", None)
        if police is None:
            return
        for cruiser in police.cruisers:
            if not cruiser.active or abs(cruiser.speed) <= 2.0:
                continue
            rad = math.radians(cruiser.heading)
            z = cruiser._road_top
            self.dust.emit(
                cruiser.pos[0],
                cruiser.pos[1],
                z,
                math.cos(rad),
                math.sin(rad),
            )
