"""Customizable player-car trail ribbons and particles."""

from __future__ import annotations

import colorsys
import math
import random
from dataclasses import dataclass

from panda3d.core import (
    BitMask32,
    ColorBlendAttrib,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
    TransparencyAttrib,
    Vec4,
)

from city.mesh import box_instance

TRAIL_STYLES: tuple[tuple[str, str], ...] = (
    ("off", "Off"),
    ("neon", "Neon"),
    ("dual", "Dual"),
    ("smoke", "Smoke"),
    ("fire", "Fire"),
    ("spark", "Spark"),
    ("rainbow", "Rainbow"),
)

TRAIL_LENGTHS: tuple[tuple[str, str], ...] = (
    ("short", "Short"),
    ("medium", "Med"),
    ("long", "Long"),
)

TRAIL_STYLE_IDS = {style_id for style_id, _label in TRAIL_STYLES}
TRAIL_LENGTH_IDS = {length_id for length_id, _label in TRAIL_LENGTHS}

_RIBBON_STYLES = {"neon", "dual", "rainbow"}
_PARTICLE_STYLES = {"smoke", "fire", "spark"}
_ADDITIVE_STYLES = {"neon", "dual", "rainbow", "spark", "fire"}

_LENGTH_LIFE = {
    "short": 0.42,
    "medium": 0.82,
    "long": 1.35,
}

_MAX_SAMPLES = 96
_SAMPLE_SPACING = 0.07
_TELEPORT_DIST = 3.2
_PARTICLE_POOL = 80
_EMIT_SPEED = 1.15
_REAR_Y = -0.70
_HALF_TRACK = 0.26


def trail_style_label(style: str) -> str:
    for style_id, label in TRAIL_STYLES:
        if style_id == style:
            return label
    return "Off"


def _life_for(length: str) -> float:
    return _LENGTH_LIFE.get(length, _LENGTH_LIFE["medium"])


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


@dataclass
class _Sample:
    x: float
    y: float
    z: float
    sx: float
    sy: float
    age: float
    half_track: float


@dataclass
class _Particle:
    np: NodePath
    vx: float
    vy: float
    vz: float
    age: float
    life: float
    size: float
    grow: float
    r: float
    g: float
    b: float
    active: bool = False


class TrailFX:
    """World-space trail that follows a car's trailing bumper."""

    def __init__(self, parent: NodePath) -> None:
        self.root = parent.attachNewNode("car-trails")
        self.root.setLightOff(1)
        self.root.setTransparency(TransparencyAttrib.MAlpha)
        self.root.setDepthWrite(False)
        self.root.setBin("fixed", 35)
        # Keep the chase-cam trail off the overhead minimap pass.
        self.root.hide(BitMask32.bit(1))

        self._ribbon_holder = self.root.attachNewNode("trail-ribbon")
        self._ribbon_np: NodePath | None = None
        self._samples: list[_Sample] = []
        self._particles: list[_Particle] = []
        self._style = "off"
        self._color = (0.35, 0.75, 1.0)
        self._length = "medium"
        self._scale = 1.0
        self._spawn_acc = 0.0
        self._time = 0.0
        self._last_emit: tuple[float, float] | None = None
        self._build_particle_pool()

    def set_parent(self, parent: NodePath) -> None:
        self.root.reparentTo(parent)
        self.root.hide(BitMask32.bit(1))
        self.clear()

    def clear(self) -> None:
        self._samples.clear()
        self._last_emit = None
        self._spawn_acc = 0.0
        self._clear_ribbon()
        for particle in self._particles:
            particle.active = False
            particle.np.hide()

    def update(
        self,
        car: NodePath,
        *,
        dt: float,
        speed: float,
        style: str,
        color: tuple[float, float, float],
        length: str,
        preview: bool = False,
    ) -> None:
        dt = max(0.0, min(dt, 0.05))
        self._time += dt
        style = style if style in TRAIL_STYLE_IDS else "off"
        length = length if length in TRAIL_LENGTH_IDS else "medium"
        color = (_clamp01(color[0]), _clamp01(color[1]), _clamp01(color[2]))

        if style != self._style or length != self._length:
            self.clear()
        self._style = style
        self._length = length
        self._color = color
        self._scale = max(0.2, abs(float(car.getScale()[0])))

        if style == "off" or car.isEmpty() or car.isHidden():
            self.clear()
            return

        life = _life_for(length)
        self._age_samples(dt, life)
        self._age_particles(dt)

        emit_speed = 8.0 if preview else speed
        moving = preview or abs(speed) >= _EMIT_SPEED
        if moving:
            self._emit(car, emit_speed, dt, preview=preview)

        if style in _RIBBON_STYLES:
            self._rebuild_ribbon()
            self._hide_particles()
        elif style in _PARTICLE_STYLES:
            self._clear_ribbon()
            self._draw_particles()
        else:
            self.clear()

    def _build_particle_pool(self) -> None:
        for i in range(_PARTICLE_POOL):
            np = box_instance(self.root, 0.08, 0.08, 0.08)
            np.setLightOff(1)
            np.setTransparency(TransparencyAttrib.MAlpha)
            np.setDepthWrite(False)
            np.hide()
            self._particles.append(
                _Particle(
                    np=np,
                    vx=0.0,
                    vy=0.0,
                    vz=0.0,
                    age=0.0,
                    life=0.4,
                    size=0.08,
                    grow=0.0,
                    r=1.0,
                    g=1.0,
                    b=1.0,
                )
            )

    def _hide_particles(self) -> None:
        for particle in self._particles:
            if particle.active:
                particle.active = False
                particle.np.hide()

    def _clear_ribbon(self) -> None:
        if self._ribbon_np is not None:
            self._ribbon_np.removeNode()
            self._ribbon_np = None

    def _age_samples(self, dt: float, life: float) -> None:
        kept: list[_Sample] = []
        for sample in self._samples:
            sample.age += dt
            if sample.age <= life:
                kept.append(sample)
        self._samples = kept

    def _bumper_point(self, car: NodePath) -> tuple[float, float, float, float, float, float]:
        pos = car.getPos(self.root)
        heading = math.radians(car.getH(self.root))
        # Local +Y is forward; H=0 faces +Y. Trails always leave the rear bumper.
        fx = -math.sin(heading)
        fy = math.cos(heading)
        sx = math.cos(heading)
        sy = math.sin(heading)
        scale = max(0.2, abs(float(car.getScale()[0])))
        x = float(pos.x) + fx * _REAR_Y * scale
        y = float(pos.y) + fy * _REAR_Y * scale
        z = float(pos.z) + 0.10 * scale
        return x, y, z, sx, sy, _HALF_TRACK * scale

    def _emit(self, car: NodePath, speed: float, dt: float, *, preview: bool) -> None:
        x, y, z, sx, sy, half_track = self._bumper_point(car)
        if self._last_emit is not None:
            dx = x - self._last_emit[0]
            dy = y - self._last_emit[1]
            dist = math.hypot(dx, dy)
            if dist > _TELEPORT_DIST:
                self.clear()
            elif dist < _SAMPLE_SPACING and not preview:
                if self._style in _PARTICLE_STYLES:
                    self._spawn_particles(x, y, z, sx, sy, speed, dt)
                return

        sample = _Sample(x=x, y=y, z=z, sx=sx, sy=sy, age=0.0, half_track=half_track)
        self._samples.append(sample)
        if len(self._samples) > _MAX_SAMPLES:
            self._samples = self._samples[-_MAX_SAMPLES:]
        self._last_emit = (x, y)

        if self._style in _PARTICLE_STYLES:
            self._spawn_particles(x, y, z, sx, sy, speed, dt)

    def _spawn_particles(
        self,
        x: float,
        y: float,
        z: float,
        sx: float,
        sy: float,
        speed: float,
        dt: float,
    ) -> None:
        rate = 28.0 if self._style == "smoke" else 36.0 if self._style == "fire" else 42.0
        if abs(speed) > 10.0:
            rate *= 1.25
        self._spawn_acc += rate * max(dt, 0.008)
        count = int(self._spawn_acc)
        self._spawn_acc -= count
        if count <= 0:
            return

        fx = -sy  # heading forward from right vector
        fy = sx
        r, g, b = self._color
        scale = self._scale
        for _ in range(count):
            particle = self._free_particle()
            if particle is None:
                break
            jitter = random.uniform(-0.16, 0.16) * scale
            # Keep every puff behind the rear bumper, never toward the nose.
            along = random.uniform(0.0, 0.10) * scale
            particle.np.setPos(
                x + sx * jitter - fx * along,
                y + sy * jitter - fy * along,
                z + random.uniform(0.0, 0.08) * scale,
            )
            life_scale = _life_for(self._length) / 0.82
            if self._style == "smoke":
                particle.life = random.uniform(0.55, 1.05) * life_scale
                particle.size = random.uniform(0.16, 0.26) * scale
                particle.grow = random.uniform(0.22, 0.40) * scale
                particle.vx = (-fx * random.uniform(0.15, 0.55) + random.uniform(-0.28, 0.28)) * scale
                particle.vy = (-fy * random.uniform(0.15, 0.55) + random.uniform(-0.28, 0.28)) * scale
                particle.vz = random.uniform(0.22, 0.55) * scale
                particle.r = _clamp01(0.35 * r + 0.55)
                particle.g = _clamp01(0.35 * g + 0.55)
                particle.b = _clamp01(0.35 * b + 0.58)
            elif self._style == "fire":
                particle.life = random.uniform(0.28, 0.58) * life_scale
                particle.size = random.uniform(0.12, 0.22) * scale
                particle.grow = random.uniform(0.10, 0.22) * scale
                particle.vx = (-fx * random.uniform(0.35, 1.0) + random.uniform(-0.22, 0.22)) * scale
                particle.vy = (-fy * random.uniform(0.35, 1.0) + random.uniform(-0.22, 0.22)) * scale
                particle.vz = random.uniform(0.40, 0.95) * scale
                heat = random.random()
                particle.r = _clamp01(0.55 + 0.45 * r + 0.2 * heat)
                particle.g = _clamp01(0.18 + 0.55 * g * heat + 0.25 * heat)
                particle.b = _clamp01(0.04 + 0.35 * b * (1.0 - heat))
            else:  # spark
                particle.life = random.uniform(0.20, 0.46) * life_scale
                particle.size = random.uniform(0.06, 0.11) * scale
                particle.grow = random.uniform(-0.05, 0.03) * scale
                particle.vx = (-fx * random.uniform(0.8, 2.2) + random.uniform(-0.8, 0.8)) * scale
                particle.vy = (-fy * random.uniform(0.8, 2.2) + random.uniform(-0.8, 0.8)) * scale
                particle.vz = random.uniform(0.25, 1.2) * scale
                particle.r, particle.g, particle.b = r, g, b
            particle.age = 0.0
            particle.active = True
            particle.np.show()

    def _free_particle(self) -> _Particle | None:
        for particle in self._particles:
            if not particle.active:
                return particle
        return None

    def _age_particles(self, dt: float) -> None:
        drag = max(0.0, 1.0 - 1.8 * dt)
        for particle in self._particles:
            if not particle.active:
                continue
            particle.age += dt
            if particle.age >= particle.life:
                particle.active = False
                particle.np.hide()
                continue
            pos = particle.np.getPos()
            particle.vx *= drag
            particle.vy *= drag
            if self._style == "spark":
                particle.vz -= 2.4 * dt
            particle.np.setPos(
                pos.x + particle.vx * dt,
                pos.y + particle.vy * dt,
                pos.z + particle.vz * dt,
            )

    def _draw_particles(self) -> None:
        additive = self._style in _ADDITIVE_STYLES
        for particle in self._particles:
            if not particle.active:
                continue
            t = particle.age / max(1e-4, particle.life)
            fade = (1.0 - t) ** (1.15 if self._style != "smoke" else 0.9)
            size = max(0.02, particle.size + particle.grow * particle.age)
            particle.np.setScale(size / 0.08)
            r, g, b = particle.r, particle.g, particle.b
            if self._style == "fire":
                r = _clamp01(r * (1.0 - 0.15 * t) + 0.15 * (1.0 - t))
                g = _clamp01(g * (1.0 - 0.7 * t))
                b = _clamp01(b * (1.0 - t))
            alpha = fade * (0.72 if self._style == "smoke" else 0.92)
            particle.np.setColor(r, g, b, alpha)
            if additive:
                particle.np.setAttrib(ColorBlendAttrib.make(ColorBlendAttrib.MAdd))
            else:
                particle.np.setAttrib(
                    ColorBlendAttrib.make(
                        ColorBlendAttrib.MAdd,
                        ColorBlendAttrib.OIncomingAlpha,
                        ColorBlendAttrib.OOneMinusIncomingAlpha,
                    )
                )

    def _rebuild_ribbon(self) -> None:
        self._clear_ribbon()
        samples = self._samples
        if len(samples) < 2:
            return

        life = _life_for(self._length)
        ribbons = (0.0,) if self._style != "dual" else (-1.0, 1.0)
        width = 0.13 if self._style != "dual" else 0.06
        if self._style == "rainbow":
            width = 0.15

        fmt = GeomVertexFormat.getV3c4()
        vdata = GeomVertexData("trail-ribbon", fmt, Geom.UHStatic)
        vertex = GeomVertexWriter(vdata, "vertex")
        col = GeomVertexWriter(vdata, "color")
        tris = GeomTriangles(Geom.UHStatic)

        n = len(samples)
        base = 0
        cr, cg, cb = self._color
        for side_sign in ribbons:
            for i, sample in enumerate(samples):
                fade = 1.0 - (sample.age / life)
                fade = _clamp01(fade)
                along = i / max(1, n - 1)
                alpha = (fade ** 1.55) * (0.08 + 0.92 * along)
                scale = max(0.7, sample.half_track / _HALF_TRACK)
                half_w = width * (0.22 + 0.78 * along) * scale
                half_h = 0.07 * scale * (0.35 + 0.65 * along)
                ox = sample.sx * sample.half_track * side_sign
                oy = sample.sy * sample.half_track * side_sign
                cx = sample.x + ox
                cy = sample.y + oy
                lx = cx - sample.sx * half_w
                ly = cy - sample.sy * half_w
                rx = cx + sample.sx * half_w
                ry = cy + sample.sy * half_w
                z0 = sample.z
                z1 = sample.z + half_h
                vertex.addData3(lx, ly, z0)
                vertex.addData3(rx, ry, z0)
                vertex.addData3(rx, ry, z1)
                vertex.addData3(lx, ly, z1)
                if self._style == "rainbow":
                    hue = (self._time * 0.18 + along * 1.35) % 1.0
                    rr, gg, bb = colorsys.hsv_to_rgb(hue, 0.85, 1.0)
                else:
                    rr, gg, bb = cr, cg, cb
                rgba = Vec4(rr, gg, bb, alpha)
                col.addData4(rgba)
                col.addData4(rgba)
                col.addData4(rgba)
                col.addData4(rgba)
            for i in range(n - 1):
                a = base + i * 4
                b = a + 4
                # Bottom, top, and both side faces so the ribbon reads from
                # chase-cam and garage orbit angles.
                tris.addVertices(a, a + 1, b + 1)
                tris.addVertices(a, b + 1, b)
                tris.addVertices(a + 3, b + 3, b + 2)
                tris.addVertices(a + 3, b + 2, a + 2)
                tris.addVertices(a, b, b + 3)
                tris.addVertices(a, b + 3, a + 3)
                tris.addVertices(a + 1, a + 2, b + 2)
                tris.addVertices(a + 1, b + 2, b + 1)
            base += n * 4

        tris.closePrimitive()
        geom = Geom(vdata)
        geom.addPrimitive(tris)
        node = GeomNode("trail-ribbon")
        node.addGeom(geom)
        np = self._ribbon_holder.attachNewNode(node)
        np.setTransparency(TransparencyAttrib.MAlpha)
        np.setLightOff(1)
        np.setDepthWrite(False)
        np.setTwoSided(True)
        np.setAttrib(ColorBlendAttrib.make(ColorBlendAttrib.MAdd))
        np.hide(BitMask32.bit(1))
        self._ribbon_np = np
