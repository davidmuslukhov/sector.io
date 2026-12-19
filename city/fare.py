"""Pickup/dropoff timers, par times, and speed-tier payouts."""

from __future__ import annotations

import math
from dataclasses import dataclass

from panda3d.core import Vec3

# Expected cruise speed for "on time" (player top speed is ~24).
_PAR_SPEED = 14.0
_PAR_OVERHEAD = 2.5

_BASE_FARE = 8.0
_FARE_PER_UNIT = 0.12
_MAX_LEG_BONUS = 14.0
_BONUS_PER_SECOND = 1.6

# Drive-mode shift: short session clock that speed bonuses refill.
SHIFT_START_SECONDS = 120.0
SHIFT_SKIP_PENALTY = 8.0
SHIFT_LOW_TIME = 15.0


@dataclass(frozen=True)
class SpeedTier:
    name: str
    multiplier: float
    bonus_time: float


_LIGHTNING = SpeedTier("LIGHTNING!", 1.5, 5.0)
_EXPRESS = SpeedTier("EXPRESS!", 1.25, 3.0)
_ON_TIME = SpeedTier("ON TIME", 1.0, 0.0)
_SLOW = SpeedTier("SLOW", 0.85, 0.0)


@dataclass(frozen=True)
class FarePayout:
    rank: str
    multiplier: float
    bonus_time: float
    base_fare: float
    pickup_elapsed: float
    pickup_par: float
    pickup_bonus: float
    dropoff_elapsed: float
    dropoff_par: float
    dropoff_bonus: float
    total: float


def path_length(points: list[Vec3]) -> float:
    """Sum XY lengths along a waypoint polyline."""
    total = 0.0
    for a, b in zip(points, points[1:]):
        total += math.hypot(b.x - a.x, b.y - a.y)
    return total


def par_time(distance: float) -> float:
    """Target seconds for a leg of the given road-path distance."""
    return _PAR_OVERHEAD + max(0.0, distance) / _PAR_SPEED


def base_fare(dropoff_distance: float) -> float:
    """Distance-scaled fare paid before speed bonuses / tier multiplier."""
    return _BASE_FARE + max(0.0, dropoff_distance) * _FARE_PER_UNIT


def leg_speed_bonus(elapsed: float, par: float) -> float:
    """Cash bonus for finishing a leg under par (0 if at/over par)."""
    if elapsed >= par or par <= 1e-6:
        return 0.0
    return min(_MAX_LEG_BONUS, (par - elapsed) * _BONUS_PER_SECOND)


def speed_tier(
    pickup_elapsed: float,
    pickup_par: float,
    dropoff_elapsed: float,
    dropoff_par: float,
) -> SpeedTier:
    """Rank both legs against par (average of elapsed/par ratios)."""
    rp = pickup_elapsed / max(pickup_par, 0.01)
    rd = dropoff_elapsed / max(dropoff_par, 0.01)
    avg = 0.5 * (rp + rd)
    if avg <= 0.65:
        return _LIGHTNING
    if avg <= 0.85:
        return _EXPRESS
    if avg <= 1.05:
        return _ON_TIME
    return _SLOW


def compute_payout(
    *,
    dropoff_distance: float,
    pickup_elapsed: float,
    pickup_par: float,
    dropoff_elapsed: float,
    dropoff_par: float,
) -> FarePayout:
    """Full settlement for a completed fare."""
    base = base_fare(dropoff_distance)
    pick_bonus = leg_speed_bonus(pickup_elapsed, pickup_par)
    drop_bonus = leg_speed_bonus(dropoff_elapsed, dropoff_par)
    tier = speed_tier(pickup_elapsed, pickup_par, dropoff_elapsed, dropoff_par)
    subtotal = base + pick_bonus + drop_bonus
    total = subtotal * tier.multiplier
    return FarePayout(
        rank=tier.name,
        multiplier=tier.multiplier,
        bonus_time=tier.bonus_time,
        base_fare=base,
        pickup_elapsed=pickup_elapsed,
        pickup_par=pickup_par,
        pickup_bonus=pick_bonus,
        dropoff_elapsed=dropoff_elapsed,
        dropoff_par=dropoff_par,
        dropoff_bonus=drop_bonus,
        total=total,
    )


def estimate_payout(
    *,
    dropoff_distance: float,
    pickup_elapsed: float,
    pickup_par: float,
    dropoff_elapsed: float,
    dropoff_par: float,
) -> FarePayout:
    """Live estimate while the dropoff leg is still running."""
    return compute_payout(
        dropoff_distance=dropoff_distance,
        pickup_elapsed=pickup_elapsed,
        pickup_par=pickup_par,
        dropoff_elapsed=dropoff_elapsed,
        dropoff_par=dropoff_par,
    )


def format_seconds(seconds: float) -> str:
    return f"{max(0.0, seconds):.1f}s"


def format_shift_clock(seconds: float) -> str:
    """M:SS clock for the remaining shift time."""
    total = max(0, int(math.ceil(seconds - 1e-9)))
    return f"{total // 60}:{total % 60:02d}"


@dataclass
class TaxiShift:
    """Countdown session for Drive mode. Fast fares add time; skips cost it."""

    remaining: float = SHIFT_START_SECONDS
    fares: int = 0
    bonus_earned: float = 0.0
    over: bool = False

    def reset(self) -> None:
        self.remaining = SHIFT_START_SECONDS
        self.fares = 0
        self.bonus_earned = 0.0
        self.over = False

    def tick(self, dt: float) -> bool:
        """Advance the clock. Returns True on the frame the shift expires."""
        if self.over:
            return False
        self.remaining = max(0.0, self.remaining - max(0.0, dt))
        if self.remaining <= 1e-6:
            self.remaining = 0.0
            self.over = True
            return True
        return False

    def add_bonus(self, seconds: float) -> None:
        if self.over or seconds <= 0.0:
            return
        self.remaining += seconds
        self.bonus_earned += seconds

    def record_fare(self) -> None:
        if not self.over:
            self.fares += 1

    def apply_skip_penalty(self) -> bool:
        """Charge a skip. Returns True if the penalty ends the shift."""
        if self.over:
            return False
        self.remaining = max(0.0, self.remaining - SHIFT_SKIP_PENALTY)
        if self.remaining <= 1e-6:
            self.remaining = 0.0
            self.over = True
            return True
        return False

    @property
    def low_time(self) -> bool:
        return (not self.over) and self.remaining <= SHIFT_LOW_TIME
