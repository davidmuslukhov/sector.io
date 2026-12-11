"""Random weather cycle: clear, cloudy, rain, snow (1–3 minutes each)."""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum

from panda3d.core import (
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
    TransparencyAttrib,
    Vec3,
    Vec4,
)

from city.timeofday import Atmosphere


_MIN_DURATION = 60.0
_MAX_DURATION = 180.0
# Soft crossfade when the next weather rolls in.
_BLEND_SECONDS = 8.0


class WeatherKind(Enum):
    CLEAR = "Clear"
    CLOUDY = "Cloudy"
    RAIN = "Rain"
    SNOW = "Snow"


@dataclass(frozen=True)
class WeatherLook:
    """How a weather type reshapes the time-of-day atmosphere."""

    ambient_scale: float
    sun_scale: float
    sky: tuple[float, float, float]
    sky_blend: float
    fog_color: tuple[float, float, float]
    fog_color_blend: float
    fog_density_scale: float
    fog_density_add: float


_LOOKS: dict[WeatherKind, WeatherLook] = {
    WeatherKind.CLEAR: WeatherLook(
        ambient_scale=1.0,
        sun_scale=1.0,
        sky=(0.7, 0.78, 0.88),
        sky_blend=0.0,
        fog_color=(0.72, 0.78, 0.86),
        fog_color_blend=0.0,
        fog_density_scale=1.0,
        fog_density_add=0.0,
    ),
    WeatherKind.CLOUDY: WeatherLook(
        ambient_scale=0.82,
        sun_scale=0.45,
        sky=(0.48, 0.52, 0.58),
        sky_blend=0.72,
        fog_color=(0.55, 0.58, 0.62),
        fog_color_blend=0.55,
        fog_density_scale=2.4,
        fog_density_add=0.00035,
    ),
    WeatherKind.RAIN: WeatherLook(
        ambient_scale=0.7,
        sun_scale=0.28,
        sky=(0.32, 0.36, 0.42),
        sky_blend=0.85,
        fog_color=(0.4, 0.44, 0.48),
        fog_color_blend=0.7,
        fog_density_scale=3.2,
        fog_density_add=0.0007,
    ),
    WeatherKind.SNOW: WeatherLook(
        ambient_scale=0.88,
        sun_scale=0.55,
        sky=(0.62, 0.66, 0.72),
        sky_blend=0.78,
        fog_color=(0.78, 0.82, 0.88),
        fog_color_blend=0.75,
        fog_density_scale=2.8,
        fog_density_add=0.00055,
    ),
}


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp3(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    return (_lerp(a[0], b[0], t), _lerp(a[1], b[1], t), _lerp(a[2], b[2], t))


def _blend_look(a: WeatherLook, b: WeatherLook, t: float) -> WeatherLook:
    t = max(0.0, min(1.0, t))
    return WeatherLook(
        ambient_scale=_lerp(a.ambient_scale, b.ambient_scale, t),
        sun_scale=_lerp(a.sun_scale, b.sun_scale, t),
        sky=_lerp3(a.sky, b.sky, t),
        sky_blend=_lerp(a.sky_blend, b.sky_blend, t),
        fog_color=_lerp3(a.fog_color, b.fog_color, t),
        fog_color_blend=_lerp(a.fog_color_blend, b.fog_color_blend, t),
        fog_density_scale=_lerp(a.fog_density_scale, b.fog_density_scale, t),
        fog_density_add=_lerp(a.fog_density_add, b.fog_density_add, t),
    )


def apply_weather(atm: Atmosphere, look: WeatherLook) -> Atmosphere:
    """Tint sky/fog and scale lights for the active weather look."""
    sky = _lerp3(atm.sky, look.sky, look.sky_blend)
    fog_color = _lerp3(atm.fog_color, look.fog_color, look.fog_color_blend)
    fog_density = atm.fog_density * look.fog_density_scale + look.fog_density_add
    return Atmosphere(
        ambient=(
            atm.ambient[0] * look.ambient_scale,
            atm.ambient[1] * look.ambient_scale,
            atm.ambient[2] * look.ambient_scale,
        ),
        sun=(
            atm.sun[0] * look.sun_scale,
            atm.sun[1] * look.sun_scale,
            atm.sun[2] * look.sun_scale,
        ),
        sun_hpr=atm.sun_hpr,
        sky=sky,
        fog_color=fog_color,
        fog_density=fog_density,
        window_glow=atm.window_glow,
        headlight_boost=atm.headlight_boost,
    )


class WeatherCycle:
    """Picks a random weather kind for 1–3 minutes, then rolls again."""

    def __init__(self, kind: WeatherKind | None = None) -> None:
        self.kind = kind if kind is not None else random.choice(list(WeatherKind))
        self._prev_kind = self.kind
        self._elapsed = 0.0
        self._duration = random.uniform(_MIN_DURATION, _MAX_DURATION)
        self._blend_t = 1.0

    def advance(self, dt: float) -> None:
        self._elapsed += dt
        if self._blend_t < 1.0:
            self._blend_t = min(1.0, self._blend_t + dt / _BLEND_SECONDS)
        if self._elapsed < self._duration:
            return
        self._prev_kind = self.kind
        choices = [k for k in WeatherKind if k is not self.kind]
        self.kind = random.choice(choices)
        self._elapsed = 0.0
        self._duration = random.uniform(_MIN_DURATION, _MAX_DURATION)
        self._blend_t = 0.0

    def look(self) -> WeatherLook:
        if self._blend_t >= 1.0:
            return _LOOKS[self.kind]
        return _blend_look(_LOOKS[self._prev_kind], _LOOKS[self.kind], self._blend_t)

    def precip_intensity(self) -> tuple[WeatherKind | None, float]:
        """Active precip type and 0–1 strength (accounts for crossfade)."""
        cur = self.kind
        prev = self._prev_kind
        t = self._blend_t
        cur_rain = 1.0 if cur is WeatherKind.RAIN else 0.0
        cur_snow = 1.0 if cur is WeatherKind.SNOW else 0.0
        prev_rain = 1.0 if prev is WeatherKind.RAIN else 0.0
        prev_snow = 1.0 if prev is WeatherKind.SNOW else 0.0
        rain = _lerp(prev_rain, cur_rain, t)
        snow = _lerp(prev_snow, cur_snow, t)
        if rain >= snow and rain > 0.02:
            return WeatherKind.RAIN, rain
        if snow > 0.02:
            return WeatherKind.SNOW, snow
        return None, 0.0

    def label(self) -> str:
        return self.kind.value


def _make_streak_geom(
    *,
    half_w: float,
    half_h: float,
    color: Vec4,
) -> GeomNode:
    """Axis-aligned quad used as a rain streak or snow flake."""
    fmt = GeomVertexFormat.getV3c4()
    vdata = GeomVertexData("precip", fmt, Geom.UHStatic)
    vdata.setNumRows(4)
    vertex = GeomVertexWriter(vdata, "vertex")
    col = GeomVertexWriter(vdata, "color")
    for x, z in (
        (-half_w, -half_h),
        (half_w, -half_h),
        (half_w, half_h),
        (-half_w, half_h),
    ):
        vertex.addData3(x, 0.0, z)
        col.addData4(color)
    tris = GeomTriangles(Geom.UHStatic)
    tris.addVertices(0, 1, 2)
    tris.addVertices(0, 2, 3)
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("precip-quad")
    node.addGeom(geom)
    return node


@dataclass
class _Drop:
    offset: Vec3
    speed: float
    drift: float
    np: NodePath
    rain_vis: NodePath
    snow_vis: NodePath


class PrecipitationFX:
    """Camera-local rain/snow quads that fall and wrap in a box around the view."""

    _COUNT = 220
    _HALF_XY = 18.0
    _TOP = 14.0
    _BOTTOM = -2.0

    def __init__(self, parent: NodePath) -> None:
        self.root = parent.attachNewNode("precipitation")
        self.root.setTransparency(TransparencyAttrib.MAlpha)
        self.root.setDepthWrite(False)
        self.root.setLightOff(1)
        self.root.setBin("fixed", 40)
        self.root.hide()

        rain_geom = _make_streak_geom(
            half_w=0.015,
            half_h=0.28,
            color=Vec4(0.55, 0.65, 0.85, 0.45),
        )
        snow_geom = _make_streak_geom(
            half_w=0.06,
            half_h=0.06,
            color=Vec4(0.95, 0.97, 1.0, 0.85),
        )
        self._rain_proto = self.root.attachNewNode(rain_geom)
        self._snow_proto = self.root.attachNewNode(snow_geom)
        self._rain_proto.hide()
        self._snow_proto.hide()

        self._drops: list[_Drop] = []
        self._mode: WeatherKind | None = None
        self._intensity = 0.0
        for _ in range(self._COUNT):
            np = self.root.attachNewNode("drop")
            rain_vis = self._rain_proto.instanceTo(np)
            snow_vis = self._snow_proto.instanceTo(np)
            rain_vis.hide()
            snow_vis.hide()
            self._drops.append(
                _Drop(
                    offset=Vec3(
                        random.uniform(-self._HALF_XY, self._HALF_XY),
                        random.uniform(-self._HALF_XY, self._HALF_XY),
                        random.uniform(self._BOTTOM, self._TOP),
                    ),
                    speed=1.0,
                    drift=0.0,
                    np=np,
                    rain_vis=rain_vis,
                    snow_vis=snow_vis,
                )
            )
            np.hide()

    def _respawn_drop(self, drop: _Drop, *, at_top: bool) -> None:
        drop.offset.setX(random.uniform(-self._HALF_XY, self._HALF_XY))
        drop.offset.setY(random.uniform(-self._HALF_XY, self._HALF_XY))
        drop.offset.setZ(
            self._TOP if at_top else random.uniform(self._BOTTOM, self._TOP)
        )
        if self._mode is WeatherKind.RAIN:
            drop.speed = random.uniform(22.0, 34.0)
            drop.drift = random.uniform(-1.5, 1.5)
            drop.snow_vis.hide()
            drop.rain_vis.show()
            drop.np.setScale(1.0, 1.0, random.uniform(0.7, 1.3))
            drop.np.setH(0.0)
        else:
            drop.speed = random.uniform(1.6, 3.4)
            drop.drift = random.uniform(-2.2, 2.2)
            drop.rain_vis.hide()
            drop.snow_vis.show()
            s = random.uniform(0.6, 1.4)
            drop.np.setScale(s, s, s)

    def set_mode(self, mode: WeatherKind | None, intensity: float) -> None:
        intensity = max(0.0, min(1.0, intensity))
        if mode is None or intensity < 0.02:
            if self._mode is not None:
                self.root.hide()
                for drop in self._drops:
                    drop.np.hide()
            self._mode = None
            self._intensity = 0.0
            return
        changed = mode is not self._mode
        self._mode = mode
        self._intensity = intensity
        self.root.show()
        if changed:
            for drop in self._drops:
                self._respawn_drop(drop, at_top=False)
                drop.np.show()

    def update(self, dt: float, center: Vec3) -> None:
        if self._mode is None:
            return
        active = max(8, int(self._COUNT * self._intensity))
        wind = 3.5 if self._mode is WeatherKind.RAIN else 1.2
        for i, drop in enumerate(self._drops):
            if i >= active:
                drop.np.hide()
                continue
            drop.np.show()
            drop.offset.setZ(drop.offset.z - drop.speed * dt)
            drop.offset.setX(drop.offset.x + (drop.drift + wind) * dt * 0.35)
            if drop.offset.z < self._BOTTOM:
                self._respawn_drop(drop, at_top=True)
            # Soft wrap in XY so the curtain stays around the camera.
            if drop.offset.x > self._HALF_XY:
                drop.offset.setX(drop.offset.x - self._HALF_XY * 2.0)
            elif drop.offset.x < -self._HALF_XY:
                drop.offset.setX(drop.offset.x + self._HALF_XY * 2.0)
            if drop.offset.y > self._HALF_XY:
                drop.offset.setY(drop.offset.y - self._HALF_XY * 2.0)
            elif drop.offset.y < -self._HALF_XY:
                drop.offset.setY(drop.offset.y + self._HALF_XY * 2.0)
            drop.np.setPos(
                center.x + drop.offset.x,
                center.y + drop.offset.y,
                center.z + drop.offset.z,
            )
            if self._mode is WeatherKind.SNOW:
                drop.np.setH(drop.np.getH() + dt * drop.drift * 40.0)
