"""Accelerated day/night clock and atmosphere keyframes."""

from __future__ import annotations

from dataclasses import dataclass

# Real seconds for a full 24 in-game hours.
_DAY_SECONDS = 600.0


@dataclass(frozen=True)
class Atmosphere:
    ambient: tuple[float, float, float]
    sun: tuple[float, float, float]
    sun_hpr: tuple[float, float, float]
    sky: tuple[float, float, float]
    fog_color: tuple[float, float, float]
    fog_density: float
    window_glow: float
    headlight_boost: float


def _atm(
    ambient: tuple[float, float, float],
    sun: tuple[float, float, float],
    sun_hpr: tuple[float, float, float],
    sky: tuple[float, float, float],
    fog_color: tuple[float, float, float],
    fog_density: float,
    window_glow: float,
    headlight_boost: float,
) -> Atmosphere:
    return Atmosphere(
        ambient=ambient,
        sun=sun,
        sun_hpr=sun_hpr,
        sky=sky,
        fog_color=fog_color,
        fog_density=fog_density,
        window_glow=window_glow,
        headlight_boost=headlight_boost,
    )


# Hour → look. Ordered ascending; sample() wraps across midnight.
_KEYFRAMES: list[tuple[float, Atmosphere]] = [
    (
        2.0,
        _atm(
            ambient=(0.08, 0.09, 0.14),
            sun=(0.04, 0.05, 0.1),
            sun_hpr=(200.0, 15.0, 0.0),
            sky=(0.04, 0.05, 0.1),
            fog_color=(0.05, 0.06, 0.1),
            fog_density=0.0018,
            window_glow=1.0,
            headlight_boost=1.0,
        ),
    ),
    (
        5.5,
        _atm(
            ambient=(0.22, 0.2, 0.28),
            sun=(0.85, 0.45, 0.35),
            sun_hpr=(100.0, -8.0, 0.0),
            sky=(0.55, 0.4, 0.55),
            fog_color=(0.45, 0.35, 0.45),
            fog_density=0.0009,
            window_glow=0.55,
            headlight_boost=0.45,
        ),
    ),
    (
        8.0,
        _atm(
            ambient=(0.4, 0.42, 0.48),
            sun=(0.95, 0.88, 0.75),
            sun_hpr=(70.0, -35.0, 0.0),
            sky=(0.65, 0.74, 0.88),
            fog_color=(0.7, 0.76, 0.85),
            fog_density=0.00015,
            window_glow=0.0,
            headlight_boost=0.0,
        ),
    ),
    (
        12.0,
        _atm(
            ambient=(0.45, 0.48, 0.5),
            sun=(0.95, 0.92, 0.85),
            sun_hpr=(45.0, -55.0, 0.0),
            sky=(0.7, 0.78, 0.88),
            fog_color=(0.72, 0.78, 0.86),
            fog_density=0.00008,
            window_glow=0.0,
            headlight_boost=0.0,
        ),
    ),
    (
        17.5,
        _atm(
            ambient=(0.42, 0.38, 0.4),
            sun=(0.95, 0.7, 0.45),
            sun_hpr=(20.0, -28.0, 0.0),
            sky=(0.75, 0.55, 0.45),
            fog_color=(0.7, 0.55, 0.48),
            fog_density=0.00035,
            window_glow=0.15,
            headlight_boost=0.1,
        ),
    ),
    (
        19.0,
        _atm(
            ambient=(0.28, 0.24, 0.32),
            sun=(0.9, 0.4, 0.25),
            sun_hpr=(-10.0, -6.0, 0.0),
            sky=(0.45, 0.28, 0.42),
            fog_color=(0.35, 0.25, 0.35),
            fog_density=0.0009,
            window_glow=0.7,
            headlight_boost=0.55,
        ),
    ),
    (
        22.0,
        _atm(
            ambient=(0.1, 0.11, 0.16),
            sun=(0.06, 0.08, 0.14),
            sun_hpr=(-40.0, 12.0, 0.0),
            sky=(0.05, 0.06, 0.12),
            fog_color=(0.06, 0.07, 0.12),
            fog_density=0.0016,
            window_glow=1.0,
            headlight_boost=1.0,
        ),
    ),
]


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp3(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    return (_lerp(a[0], b[0], t), _lerp(a[1], b[1], t), _lerp(a[2], b[2], t))


def sample(hour: float) -> Atmosphere:
    """Linear blend between neighboring keyframes; wraps across midnight."""
    h = hour % 24.0
    keys = _KEYFRAMES
    for i, (hour_b, atm_b) in enumerate(keys):
        hour_a, atm_a = keys[i - 1]
        if i == 0:
            # Wrap: last keyframe → first (e.g. 22 → 2).
            if h > keys[-1][0] or h <= hour_b:
                span = (24.0 - keys[-1][0]) + hour_b
                if h > keys[-1][0]:
                    t = (h - keys[-1][0]) / span
                else:
                    t = (h + 24.0 - keys[-1][0]) / span
                return _blend(atm_a, atm_b, t)
            continue
        if h <= hour_b:
            span = hour_b - hour_a
            t = 0.0 if span <= 1e-6 else (h - hour_a) / span
            return _blend(atm_a, atm_b, t)
    return keys[-1][1]


def _blend(a: Atmosphere, b: Atmosphere, t: float) -> Atmosphere:
    t = max(0.0, min(1.0, t))
    return Atmosphere(
        ambient=_lerp3(a.ambient, b.ambient, t),
        sun=_lerp3(a.sun, b.sun, t),
        sun_hpr=_lerp3(a.sun_hpr, b.sun_hpr, t),
        sky=_lerp3(a.sky, b.sky, t),
        fog_color=_lerp3(a.fog_color, b.fog_color, t),
        fog_density=_lerp(a.fog_density, b.fog_density, t),
        window_glow=_lerp(a.window_glow, b.window_glow, t),
        headlight_boost=_lerp(a.headlight_boost, b.headlight_boost, t),
    )


class TimeOfDay:
    """In-game clock; one full day lasts `_DAY_SECONDS` of real time."""

    def __init__(self, hour: float = 10.0) -> None:
        self.hour = hour % 24.0

    def advance(self, dt: float) -> None:
        self.hour = (self.hour + dt * (24.0 / _DAY_SECONDS)) % 24.0

    def sample(self) -> Atmosphere:
        return sample(self.hour)

    def clock_text(self) -> str:
        h = int(self.hour) % 24
        m = int((self.hour % 1.0) * 60.0)
        return f"{h:02d}:{m:02d}"
