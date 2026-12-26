"""Procedural game audio: generated WAV clips plus a small mode mixer."""

from __future__ import annotations

import math
import random
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

from panda3d.core import Filename

_SAMPLE_RATE = 22050
_CACHE_VERSION = 1
_CACHE_DIR = Path.home() / ".crazy_taxi_audio" / f"v{_CACHE_VERSION}"

# One-shot names that GameAudio.play() accepts.
_ONESHOTS = (
    "ui_click",
    "collision",
    "gun_pistol",
    "gun_shotgun",
    "gun_sniper",
    "gun_empty",
    "reload",
    "reload_done",
    "cop_shot",
    "punch",
    "hit",
    "hurt",
    "fare_pickup",
    "fare_complete",
    "fare_skip",
    "shift_start",
    "time_up",
    "low_time",
    "ticket",
    "escape",
    "warning",
    "wanted",
    "radio",
    "busted",
    "wasted",
    "loot",
    "door",
    "jump",
    "land",
    "chute",
    "countdown",
    "go",
    "lap",
    "finish",
    "wrong_way",
    "horn",
)

_LOOPS = (
    "engine",
    "plane",
    "siren",
    "rain",
    "snow",
    "city_day",
    "city_night",
    "wind",
    "footsteps",
    "menu",
    "garage",
)


@dataclass
class AudioSnapshot:
    """Per-frame mix state gathered from the running CityApp."""

    mode: str = "title"  # title | taxi | freeroam | racing | garage | map
    speed: float = 0.0
    max_speed: float = 24.0
    throttle: bool = False
    in_vehicle: bool = False
    in_plane: bool = False
    parachuting: bool = False
    walking: bool = False
    sprinting: bool = False
    grounded: bool = True
    rain: float = 0.0
    snow: float = 0.0
    night: float = 0.0
    siren: bool = False
    hit_solid: bool = False
    reloading: bool = False
    race_phase: str = ""
    race_countdown: str = ""
    race_wrong_way: bool = False
    race_lap_split: str = ""
    race_finished: bool = False
    shift_low: bool = False


def _clamp(value: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return lo if value < lo else hi if value > hi else value


def _env(t: float, dur: float, attack: float = 0.004, release: float = 0.04) -> float:
    if t < 0.0 or t > dur:
        return 0.0
    a = 1.0 if attack <= 1e-6 else min(1.0, t / attack)
    remain = dur - t
    r = 1.0 if release <= 1e-6 else min(1.0, remain / release)
    return a * r


def _tone(
    freq: float,
    dur: float,
    *,
    vol: float = 0.35,
    attack: float = 0.004,
    release: float = 0.05,
    harmonic: float = 0.0,
) -> list[float]:
    n = max(1, int(_SAMPLE_RATE * dur))
    out = [0.0] * n
    for i in range(n):
        t = i / _SAMPLE_RATE
        phase = 2.0 * math.pi * freq * t
        sample = math.sin(phase)
        if harmonic:
            sample += harmonic * math.sin(phase * 2.0)
        out[i] = sample * vol * _env(t, dur, attack, release)
    return out


def _sweep(
    f0: float,
    f1: float,
    dur: float,
    *,
    vol: float = 0.32,
    attack: float = 0.004,
    release: float = 0.06,
) -> list[float]:
    n = max(1, int(_SAMPLE_RATE * dur))
    out = [0.0] * n
    phase = 0.0
    for i in range(n):
        t = i / _SAMPLE_RATE
        u = t / max(dur, 1e-6)
        freq = f0 + (f1 - f0) * u
        phase += 2.0 * math.pi * freq / _SAMPLE_RATE
        out[i] = math.sin(phase) * vol * _env(t, dur, attack, release)
    return out


def _noise(
    dur: float,
    *,
    vol: float = 0.28,
    attack: float = 0.002,
    release: float = 0.05,
    seed: int = 1,
    lowpass: float = 0.35,
) -> list[float]:
    rng = random.Random(seed)
    n = max(1, int(_SAMPLE_RATE * dur))
    out = [0.0] * n
    prev = 0.0
    alpha = max(0.02, min(0.95, lowpass))
    for i in range(n):
        t = i / _SAMPLE_RATE
        white = rng.uniform(-1.0, 1.0)
        prev = prev + alpha * (white - prev)
        out[i] = prev * vol * _env(t, dur, attack, release)
    return out


def _mix(*parts: list[float]) -> list[float]:
    n = max((len(p) for p in parts), default=0)
    out = [0.0] * n
    for part in parts:
        for i, sample in enumerate(part):
            out[i] += sample
    peak = max((abs(s) for s in out), default=1.0)
    if peak > 0.98:
        scale = 0.98 / peak
        out = [s * scale for s in out]
    return out


def _silence(dur: float) -> list[float]:
    return [0.0] * max(1, int(_SAMPLE_RATE * dur))


def _concat(*parts: list[float]) -> list[float]:
    out: list[float] = []
    for part in parts:
        out.extend(part)
    return out


def _loop_noise(
    dur: float,
    *,
    vol: float,
    seed: int,
    lowpass: float,
    rumble_hz: float = 0.0,
) -> list[float]:
    rng = random.Random(seed)
    n = max(1, int(_SAMPLE_RATE * dur))
    raw = [0.0] * n
    prev = 0.0
    alpha = max(0.02, min(0.95, lowpass))
    for i in range(n):
        white = rng.uniform(-1.0, 1.0)
        prev = prev + alpha * (white - prev)
        sample = prev
        if rumble_hz > 0.0:
            sample += 0.35 * math.sin(2.0 * math.pi * rumble_hz * i / _SAMPLE_RATE)
        raw[i] = sample
    # Crossfade the tail into the head so the loop does not click.
    fade = min(n // 4, int(_SAMPLE_RATE * 0.08))
    for i in range(fade):
        w = i / fade
        raw[i] = raw[i] * w + raw[n - fade + i] * (1.0 - w)
    peak = max((abs(s) for s in raw), default=1.0)
    scale = vol / max(peak, 1e-6)
    return [s * scale for s in raw]


def _engine_loop() -> list[float]:
    dur = 1.0
    n = int(_SAMPLE_RATE * dur)
    out = [0.0] * n
    for i in range(n):
        t = i / _SAMPLE_RATE
        # Periodic so a 1s loop stays seamless at playRate 1.
        sample = (
            0.55 * math.sin(2.0 * math.pi * 72.0 * t)
            + 0.28 * math.sin(2.0 * math.pi * 144.0 * t)
            + 0.12 * math.sin(2.0 * math.pi * 216.0 * t)
            + 0.08 * math.sin(2.0 * math.pi * 36.0 * t)
        )
        pulse = 0.82 + 0.18 * math.sin(2.0 * math.pi * 18.0 * t)
        out[i] = sample * pulse * 0.42
    return out


def _plane_loop() -> list[float]:
    dur = 1.0
    n = int(_SAMPLE_RATE * dur)
    out = [0.0] * n
    rng = random.Random(9)
    prev = 0.0
    for i in range(n):
        t = i / _SAMPLE_RATE
        prev = prev + 0.25 * (rng.uniform(-1.0, 1.0) - prev)
        sample = (
            0.4 * math.sin(2.0 * math.pi * 110.0 * t)
            + 0.22 * math.sin(2.0 * math.pi * 220.0 * t)
            + 0.18 * prev
        )
        out[i] = sample * 0.38
    fade = int(_SAMPLE_RATE * 0.06)
    for i in range(fade):
        w = i / fade
        out[i] = out[i] * w + out[n - fade + i] * (1.0 - w)
    return out


def _siren_loop() -> list[float]:
    dur = 0.9
    n = int(_SAMPLE_RATE * dur)
    out = [0.0] * n
    for i in range(n):
        t = i / _SAMPLE_RATE
        freq = 680.0 if (t % 0.9) < 0.45 else 920.0
        out[i] = math.sin(2.0 * math.pi * freq * t) * 0.28
    return out


def _footstep_loop() -> list[float]:
    step = _mix(
        _noise(0.07, vol=0.45, seed=21, lowpass=0.55, release=0.05),
        _tone(90.0, 0.07, vol=0.18, release=0.05),
    )
    gap = _silence(0.27)
    return _concat(step, gap, step, gap)


def _build_bank() -> dict[str, list[float]]:
    bank: dict[str, list[float]] = {
        "ui_click": _tone(880.0, 0.045, vol=0.22, release=0.03),
        "collision": _mix(
            _noise(0.16, vol=0.55, seed=3, lowpass=0.45, release=0.12),
            _tone(70.0, 0.18, vol=0.4, release=0.14),
        ),
        "gun_pistol": _mix(
            _noise(0.09, vol=0.7, seed=11, lowpass=0.8, release=0.06),
            _tone(180.0, 0.08, vol=0.28, release=0.05),
        ),
        "gun_shotgun": _mix(
            _noise(0.22, vol=0.85, seed=12, lowpass=0.5, release=0.16),
            _tone(90.0, 0.2, vol=0.45, release=0.16),
        ),
        "gun_sniper": _mix(
            _noise(0.28, vol=0.8, seed=13, lowpass=0.7, release=0.2),
            _sweep(420.0, 90.0, 0.22, vol=0.28, release=0.16),
        ),
        "gun_empty": _tone(1400.0, 0.04, vol=0.18, release=0.025),
        "reload": _concat(
            _tone(420.0, 0.05, vol=0.2, release=0.03),
            _silence(0.08),
            _tone(280.0, 0.06, vol=0.22, release=0.03),
        ),
        "reload_done": _concat(
            _tone(520.0, 0.04, vol=0.2, release=0.02),
            _tone(760.0, 0.05, vol=0.18, release=0.03),
        ),
        "cop_shot": _mix(
            _noise(0.08, vol=0.42, seed=17, lowpass=0.75, release=0.05),
            _tone(210.0, 0.07, vol=0.16, release=0.04),
        ),
        "punch": _mix(
            _noise(0.08, vol=0.28, seed=19, lowpass=0.4, release=0.05),
            _sweep(240.0, 90.0, 0.09, vol=0.2),
        ),
        "hit": _mix(
            _noise(0.07, vol=0.4, seed=23, lowpass=0.5, release=0.05),
            _tone(110.0, 0.08, vol=0.28, release=0.06),
        ),
        "hurt": _mix(
            _noise(0.12, vol=0.32, seed=29, lowpass=0.35, release=0.09),
            _sweep(300.0, 140.0, 0.12, vol=0.22),
        ),
        "fare_pickup": _concat(
            _tone(523.25, 0.09, vol=0.28),
            _tone(659.25, 0.12, vol=0.3),
        ),
        "fare_complete": _concat(
            _tone(659.25, 0.08, vol=0.28),
            _tone(783.99, 0.08, vol=0.3),
            _tone(987.77, 0.16, vol=0.32, release=0.1),
        ),
        "fare_skip": _concat(
            _tone(392.0, 0.08, vol=0.22),
            _tone(293.66, 0.12, vol=0.22),
        ),
        "shift_start": _concat(
            _tone(349.23, 0.1, vol=0.26),
            _tone(440.0, 0.16, vol=0.3, release=0.1),
        ),
        "time_up": _concat(
            _tone(220.0, 0.18, vol=0.32, release=0.08),
            _tone(164.81, 0.28, vol=0.3, release=0.16),
        ),
        "low_time": _tone(740.0, 0.07, vol=0.18, release=0.04),
        "ticket": _concat(
            _tone(880.0, 0.08, vol=0.26),
            _silence(0.04),
            _tone(880.0, 0.1, vol=0.26),
        ),
        "escape": _concat(
            _tone(587.33, 0.08, vol=0.24),
            _tone(880.0, 0.14, vol=0.28, release=0.08),
        ),
        "warning": _concat(
            _tone(494.0, 0.08, vol=0.24),
            _tone(370.0, 0.12, vol=0.24),
        ),
        "wanted": _concat(
            _tone(311.13, 0.1, vol=0.28),
            _tone(415.3, 0.1, vol=0.28),
            _tone(311.13, 0.16, vol=0.26),
        ),
        "radio": _mix(
            _noise(0.12, vol=0.28, seed=31, lowpass=0.85, release=0.06),
            _tone(980.0, 0.08, vol=0.12, release=0.05),
        ),
        "busted": _concat(
            _tone(196.0, 0.16, vol=0.34),
            _tone(146.83, 0.28, vol=0.32, release=0.18),
        ),
        "wasted": _concat(
            _sweep(280.0, 70.0, 0.35, vol=0.34, release=0.18),
            _noise(0.2, vol=0.22, seed=37, lowpass=0.3, release=0.16),
        ),
        "loot": _concat(
            _tone(987.77, 0.06, vol=0.24),
            _tone(1318.5, 0.1, vol=0.26, release=0.07),
        ),
        "door": _mix(
            _noise(0.08, vol=0.28, seed=41, lowpass=0.4, release=0.05),
            _tone(120.0, 0.09, vol=0.22, release=0.06),
        ),
        "jump": _sweep(180.0, 280.0, 0.08, vol=0.16, release=0.04),
        "land": _mix(
            _noise(0.07, vol=0.3, seed=43, lowpass=0.4, release=0.05),
            _tone(80.0, 0.08, vol=0.22, release=0.05),
        ),
        "chute": _noise(0.28, vol=0.3, seed=47, lowpass=0.28, attack=0.04, release=0.12),
        "countdown": _tone(523.25, 0.12, vol=0.3, release=0.06),
        "go": _tone(784.0, 0.18, vol=0.34, release=0.1),
        "lap": _concat(
            _tone(659.25, 0.08, vol=0.24),
            _tone(880.0, 0.12, vol=0.26),
        ),
        "finish": _concat(
            _tone(523.25, 0.1, vol=0.28),
            _tone(659.25, 0.1, vol=0.3),
            _tone(783.99, 0.1, vol=0.3),
            _tone(1046.5, 0.22, vol=0.32, release=0.14),
        ),
        "wrong_way": _concat(
            _tone(220.0, 0.1, vol=0.26),
            _tone(196.0, 0.12, vol=0.26),
        ),
        "horn": _mix(
            _tone(392.0, 0.28, vol=0.22, release=0.08),
            _tone(494.0, 0.28, vol=0.18, release=0.08),
        ),
        "engine": _engine_loop(),
        "plane": _plane_loop(),
        "siren": _siren_loop(),
        "rain": _loop_noise(1.4, vol=0.28, seed=51, lowpass=0.72),
        "snow": _loop_noise(1.6, vol=0.16, seed=53, lowpass=0.22),
        "city_day": _loop_noise(2.0, vol=0.14, seed=57, lowpass=0.12, rumble_hz=48.0),
        "city_night": _loop_noise(2.2, vol=0.1, seed=59, lowpass=0.08, rumble_hz=36.0),
        "wind": _loop_noise(1.5, vol=0.22, seed=61, lowpass=0.18),
        "footsteps": _footstep_loop(),
        "menu": _loop_noise(2.4, vol=0.07, seed=67, lowpass=0.06, rumble_hz=42.0),
        "garage": _loop_noise(2.0, vol=0.08, seed=71, lowpass=0.07, rumble_hz=55.0),
    }
    return bank


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for sample in samples:
        frames.extend(struct.pack("<h", int(_clamp(sample) * 32767.0)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(_SAMPLE_RATE)
        wav.writeframes(bytes(frames))


def ensure_audio_cache() -> Path:
    """Generate any missing procedural WAVs and return the cache directory."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    needed = [name for name in (*_ONESHOTS, *_LOOPS) if not (_CACHE_DIR / f"{name}.wav").is_file()]
    if not needed:
        return _CACHE_DIR
    bank = _build_bank()
    for name in needed:
        _write_wav(_CACHE_DIR / f"{name}.wav", bank[name])
    return _CACHE_DIR


def _panda_path(path: Path) -> str:
    return Filename.fromOsSpecific(str(path)).getFullpath()


class GameAudio:
    """Load generated clips and keep loops in sync with the current mode."""

    def __init__(self, base, *, enabled: bool = True) -> None:
        self._base = base
        self.enabled = bool(enabled)
        self._oneshots: dict[str, object] = {}
        self._loops: dict[str, object] = {}
        self._mode = ""
        self._hit_solid = False
        self._was_grounded = True
        self._was_reloading = False
        self._last_countdown = ""
        self._was_wrong_way = False
        self._last_lap_split = ""
        self._was_finished = False
        self._low_time_t = 0.0
        if not self.enabled:
            return
        try:
            managers = getattr(base, "sfxManagerList", None)
            if not managers:
                self.enabled = False
                return
            manager = managers[0]
            if hasattr(manager, "isValid") and not manager.isValid():
                self.enabled = False
                return
            cache = ensure_audio_cache()
            for name in _ONESHOTS:
                sound = base.loader.loadSfx(_panda_path(cache / f"{name}.wav"))
                if sound is None or sound.length() <= 0.0:
                    raise RuntimeError(f"Could not load {name}")
                self._oneshots[name] = sound
            for name in _LOOPS:
                sound = base.loader.loadSfx(_panda_path(cache / f"{name}.wav"))
                if sound is None or sound.length() <= 0.0:
                    raise RuntimeError(f"Could not load loop {name}")
                sound.setLoop(True)
                self._loops[name] = sound
        except Exception:
            self.enabled = False
            self._oneshots.clear()
            self._loops.clear()

    def play(self, name: str, *, volume: float = 1.0, rate: float = 1.0) -> None:
        if not self.enabled:
            return
        sound = self._oneshots.get(name)
        if sound is None:
            return
        try:
            sound.stop()
            sound.setVolume(max(0.0, min(1.0, volume)))
            sound.setPlayRate(max(0.25, rate))
            sound.play()
        except Exception:
            pass

    def enter_mode(self, mode: str) -> None:
        self._mode = mode
        self._hit_solid = False
        self._last_countdown = ""
        self._was_wrong_way = False
        self._last_lap_split = ""
        self._was_finished = False
        self._was_reloading = False
        self._low_time_t = 0.0
        if not self.enabled:
            return
        self._stop_loops()
        if mode == "title":
            self._start_loop("menu", 0.55)
        elif mode == "garage":
            self._start_loop("garage", 0.7)
        elif mode in {"taxi", "freeroam", "racing", "map"}:
            self._start_loop("city_day", 0.45)

    def stop(self) -> None:
        self._stop_loops()

    def update(self, dt: float, snap: AudioSnapshot) -> None:
        if not self.enabled:
            return
        if snap.mode != self._mode:
            self.enter_mode(snap.mode)

        night = max(0.0, min(1.0, snap.night))
        rain = max(0.0, min(1.0, snap.rain))
        snow = max(0.0, min(1.0, snap.snow))
        outdoor = snap.mode in {"taxi", "freeroam", "racing", "map"}

        self._set_loop_volume("city_day", (0.42 * (1.0 - night) if outdoor else 0.0))
        self._set_loop_volume("city_night", (0.38 * night if outdoor else 0.0))
        self._set_loop_volume("rain", 0.55 * rain if outdoor else 0.0)
        self._set_loop_volume("snow", 0.4 * snow if outdoor else 0.0)

        engine_on = snap.in_vehicle and not snap.in_plane and snap.mode in {
            "taxi",
            "freeroam",
            "racing",
        }
        plane_on = snap.in_plane and snap.mode == "freeroam"
        wind_on = snap.parachuting or (plane_on and snap.speed > 8.0)
        walk_on = snap.walking and snap.grounded and snap.mode == "freeroam"

        if engine_on:
            ratio = abs(snap.speed) / max(snap.max_speed, 1.0)
            vol = 0.12 + 0.38 * min(1.0, ratio) + (0.08 if snap.throttle else 0.0)
            rate = 0.72 + 0.85 * min(1.2, ratio)
            self._ensure_loop("engine")
            self._set_loop_volume("engine", vol)
            self._set_loop_rate("engine", rate)
        else:
            self._set_loop_volume("engine", 0.0)

        if plane_on:
            ratio = abs(snap.speed) / 48.0
            self._ensure_loop("plane")
            self._set_loop_volume("plane", 0.18 + 0.4 * min(1.0, ratio))
            self._set_loop_rate("plane", 0.8 + 0.7 * min(1.0, ratio))
        else:
            self._set_loop_volume("plane", 0.0)

        if wind_on:
            self._ensure_loop("wind")
            self._set_loop_volume("wind", 0.45 if snap.parachuting else 0.28)
        else:
            self._set_loop_volume("wind", 0.0)

        if walk_on:
            self._ensure_loop("footsteps")
            self._set_loop_volume("footsteps", 0.55 if snap.sprinting else 0.38)
            self._set_loop_rate("footsteps", 1.28 if snap.sprinting else 1.0)
        else:
            self._set_loop_volume("footsteps", 0.0)

        if snap.siren and snap.mode in {"taxi", "freeroam"}:
            self._ensure_loop("siren")
            self._set_loop_volume("siren", 0.42)
        else:
            self._set_loop_volume("siren", 0.0)

        if snap.hit_solid and not self._hit_solid and snap.in_vehicle:
            self.play("collision", volume=0.7)
        self._hit_solid = bool(snap.hit_solid)

        if snap.mode == "freeroam":
            if self._was_grounded and not snap.grounded and not snap.parachuting:
                self.play("jump", volume=0.45)
            elif (not self._was_grounded) and snap.grounded:
                self.play("land", volume=0.5)
            self._was_grounded = bool(snap.grounded)

            if snap.reloading and not self._was_reloading:
                self.play("reload", volume=0.7)
            elif self._was_reloading and not snap.reloading:
                self.play("reload_done", volume=0.65)
            self._was_reloading = bool(snap.reloading)

        if snap.mode == "racing":
            label = snap.race_countdown
            if label and label != self._last_countdown:
                if label == "GO!":
                    self.play("go", volume=0.8)
                elif label.isdigit():
                    self.play("countdown", volume=0.75)
            self._last_countdown = label
            if snap.race_wrong_way and not self._was_wrong_way:
                self.play("wrong_way", volume=0.7)
            self._was_wrong_way = bool(snap.race_wrong_way)
            if snap.race_lap_split and snap.race_lap_split != self._last_lap_split:
                self.play("lap", volume=0.7)
            self._last_lap_split = snap.race_lap_split
            if snap.race_finished and not self._was_finished:
                self.play("finish", volume=0.85)
            self._was_finished = bool(snap.race_finished)

        if snap.mode == "taxi" and snap.shift_low:
            self._low_time_t -= dt
            if self._low_time_t <= 0.0:
                self.play("low_time", volume=0.4)
                self._low_time_t = 1.0
        else:
            self._low_time_t = 0.0

    def _start_loop(self, name: str, volume: float) -> None:
        sound = self._loops.get(name)
        if sound is None:
            return
        try:
            sound.setVolume(volume)
            sound.setPlayRate(1.0)
            if sound.status() != sound.PLAYING:
                sound.play()
        except Exception:
            pass

    def _ensure_loop(self, name: str) -> None:
        sound = self._loops.get(name)
        if sound is None:
            return
        try:
            if sound.status() != sound.PLAYING:
                sound.play()
        except Exception:
            pass

    def _set_loop_volume(self, name: str, volume: float) -> None:
        sound = self._loops.get(name)
        if sound is None:
            return
        try:
            if volume <= 0.001:
                if sound.status() == sound.PLAYING:
                    sound.stop()
                return
            sound.setVolume(max(0.0, min(1.0, volume)))
            if sound.status() != sound.PLAYING:
                sound.play()
        except Exception:
            pass

    def _set_loop_rate(self, name: str, rate: float) -> None:
        sound = self._loops.get(name)
        if sound is None:
            return
        try:
            sound.setPlayRate(max(0.25, rate))
        except Exception:
            pass

    def _stop_loops(self) -> None:
        for sound in self._loops.values():
            try:
                sound.stop()
            except Exception:
                pass
