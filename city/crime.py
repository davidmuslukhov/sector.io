"""Free Roam crime heat: witness, delayed radio, wanted stars, escape, arrest."""

from __future__ import annotations

import math
from dataclasses import dataclass

# Nearby cops see a crime inside this radius and start the chase immediately.
WITNESS_RADIUS = 24.0
# Cops keep last-known tracking while the player stays inside this range.
SIGHT_RADIUS = 26.0
RADIO_DELAY = 3.5
ESCAPE_HOLD = 10.0
ARREST_HOLD = 1.35
MAX_STARS = 5

# Arrest distances / vehicle speed gate.
FOOT_COP_ARREST_RANGE = 1.85
CRUISER_ARREST_RANGE_FOOT = 7.0
CRUISER_ARREST_RANGE_CAR = 8.5
FOOT_COP_ARREST_RANGE_CAR = 2.4
ARREST_CAR_MAX_SPEED = 3.5

_CRIME_LABELS = {
    "assault": "ASSAULT",
    "carjack": "VEHICLE THEFT",
    "loot": "ROBBERY",
    "hitrun": "HIT AND RUN",
}
# Heat added by each crime. Stars = min(MAX_STARS, heat).
_CRIME_HEAT = {
    "loot": 1,
    "carjack": 1,
    "assault": 2,
    "hitrun": 2,
}

# Response size once the player is wanted. Ambient patrol stays smaller.
_STAR_CRUISERS = (0, 1, 2, 3, 4, 5)
_STAR_FOOT = (0, 2, 3, 5, 6, 8)
_STAR_SPAWN = (10.0, 8.0, 6.0, 4.5, 3.0, 2.0)


def stars_for_heat(heat: int) -> int:
    return max(0, min(MAX_STARS, int(heat)))


def response_for_stars(stars: int) -> tuple[int, int, float]:
    """Return ``(cruisers, foot_cops, spawn_interval)`` for a wanted level."""
    level = max(0, min(MAX_STARS, int(stars)))
    return _STAR_CRUISERS[level], _STAR_FOOT[level], _STAR_SPAWN[level]


def wanted_star_text(stars: int) -> str:
    filled = max(0, min(MAX_STARS, int(stars)))
    return "★" * filled + "☆" * (MAX_STARS - filled)


@dataclass(frozen=True)
class CrimeEvent:
    """HUD side-effects produced by ``CrimeWatch``."""

    kind: str  # warning | radio | escape | arrest | heat
    message: str
    shake: float = 0.0


class CrimeWatch:
    """Tracks Free Roam wanted stars independently of Drive traffic tickets."""

    def __init__(self) -> None:
        self.wanted = False
        self.radio_pending = False
        self.radio_timer = 0.0
        self.heat = 0
        self.stars = 0
        self.last_crime = ""
        self.crime_x = 0.0
        self.crime_y = 0.0
        self.last_known_x = 0.0
        self.last_known_y = 0.0
        self.unseen_timer = 0.0
        self.arrest_progress = 0.0
        self._player_seen = False

    def reset(self) -> None:
        """Clear heat for a new Free Roam session or after a bust."""
        self.wanted = False
        self.radio_pending = False
        self.radio_timer = 0.0
        self.heat = 0
        self.stars = 0
        self.last_crime = ""
        self.crime_x = 0.0
        self.crime_y = 0.0
        self.last_known_x = 0.0
        self.last_known_y = 0.0
        self.unseen_timer = 0.0
        self.arrest_progress = 0.0
        self._player_seen = False

    @property
    def player_seen(self) -> bool:
        return self._player_seen

    @property
    def searching(self) -> bool:
        """True while wanted and no cop currently sees the player."""
        return self.wanted and not self._player_seen

    @property
    def chase_x(self) -> float:
        return self.last_known_x

    @property
    def chase_y(self) -> float:
        return self.last_known_y

    @property
    def arrest_fill(self) -> float | None:
        """0–1 arrest meter while filling, else ``None``."""
        if not self.wanted or self.arrest_progress <= 0.0:
            return None
        return max(0.0, min(1.0, self.arrest_progress / ARREST_HOLD))

    def star_hud_text(self) -> str:
        return f"WANTED {wanted_star_text(self.stars)}"

    def cop_sees(self, cop_x: float, cop_y: float, x: float, y: float, *, radius: float) -> bool:
        return math.hypot(cop_x - x, cop_y - y) <= radius

    def any_cop_sees(
        self,
        cop_positions: list[tuple[float, float]],
        x: float,
        y: float,
        *,
        radius: float,
    ) -> bool:
        return any(self.cop_sees(cx, cy, x, y, radius=radius) for cx, cy in cop_positions)

    def report_crime(
        self,
        kind: str,
        x: float,
        y: float,
        cop_positions: list[tuple[float, float]],
    ) -> list[CrimeEvent]:
        """Record a crime. Nearby cops witness it; otherwise a radio delay starts."""
        events: list[CrimeEvent] = []
        self.last_crime = kind
        self.crime_x = x
        self.crime_y = y
        self.last_known_x = x
        self.last_known_y = y
        label = _CRIME_LABELS.get(kind, "CRIME")
        previous_stars = self.stars
        self._add_heat(_CRIME_HEAT.get(kind, 1))

        witnessed = self.any_cop_sees(cop_positions, x, y, radius=WITNESS_RADIUS)
        if witnessed:
            self.radio_pending = False
            self.radio_timer = 0.0
            if not self.wanted:
                events.append(
                    CrimeEvent(
                        kind="warning",
                        message=f"{label} WITNESSED!",
                        shake=0.14,
                    )
                )
            elif self.stars > previous_stars:
                events.append(
                    CrimeEvent(
                        kind="heat",
                        message=f"WANTED {wanted_star_text(self.stars)}",
                        shake=0.12,
                    )
                )
            self._begin_wanted()
            return events

        if self.wanted:
            # Already chased: refresh last known and raise stars if heat grew.
            self.unseen_timer = 0.0
            if self.stars > previous_stars:
                events.append(
                    CrimeEvent(
                        kind="heat",
                        message=f"WANTED {wanted_star_text(self.stars)}",
                        shake=0.12,
                    )
                )
            return events

        if not self.radio_pending:
            self.radio_pending = True
            self.radio_timer = RADIO_DELAY
            events.append(
                CrimeEvent(
                    kind="warning",
                    message=f"{label} REPORTED!",
                    shake=0.08,
                )
            )
        else:
            # Another unseen crime while the first call is in flight.
            self.radio_timer = min(self.radio_timer, RADIO_DELAY)
        return events

    def update(
        self,
        dt: float,
        player_x: float,
        player_y: float,
        cop_positions: list[tuple[float, float]],
        *,
        arrest_ready: bool,
    ) -> list[CrimeEvent]:
        if dt <= 0.0:
            return []
        events: list[CrimeEvent] = []

        if self.radio_pending and not self.wanted:
            self.radio_timer = max(0.0, self.radio_timer - dt)
            if self.radio_timer <= 0.0:
                self.radio_pending = False
                self._begin_wanted()
                events.append(
                    CrimeEvent(
                        kind="radio",
                        message=f"POLICE DISPATCHED  {wanted_star_text(self.stars)}",
                        shake=0.12,
                    )
                )

        if not self.wanted:
            self._player_seen = False
            self.arrest_progress = 0.0
            return events

        seen = self.any_cop_sees(
            cop_positions, player_x, player_y, radius=SIGHT_RADIUS
        )
        self._player_seen = seen
        if seen:
            self.last_known_x = player_x
            self.last_known_y = player_y
            self.unseen_timer = 0.0
        else:
            self.unseen_timer += dt
            hold = ESCAPE_HOLD + 1.5 * max(0, self.stars - 1)
            if self.unseen_timer >= hold:
                events.extend(self._drop_star())
                return events

        if arrest_ready:
            self.arrest_progress = min(ARREST_HOLD, self.arrest_progress + dt)
        else:
            self.arrest_progress = max(0.0, self.arrest_progress - 0.65 * dt)

        if self.arrest_progress >= ARREST_HOLD:
            events.append(
                CrimeEvent(kind="arrest", message="BUSTED", shake=0.4)
            )
        return events

    def _add_heat(self, amount: int) -> None:
        self.heat = min(MAX_STARS, self.heat + max(0, amount))
        self.stars = stars_for_heat(self.heat)

    def _begin_wanted(self) -> None:
        if self.heat <= 0:
            self.heat = 1
        self.stars = stars_for_heat(self.heat)
        self.wanted = self.stars > 0
        self.unseen_timer = 0.0
        self.arrest_progress = 0.0

    def _drop_star(self) -> list[CrimeEvent]:
        self.heat = max(0, self.stars - 1)
        self.stars = stars_for_heat(self.heat)
        self.unseen_timer = 0.0
        self.arrest_progress = 0.0
        if self.stars <= 0:
            self.reset()
            return [
                CrimeEvent(
                    kind="escape",
                    message="LOST THE COPS",
                    shake=0.06,
                )
            ]
        return [
            CrimeEvent(
                kind="escape",
                message=f"WANTED {wanted_star_text(self.stars)}",
                shake=0.06,
            )
        ]


def arrest_ready_for_cops(
    *,
    player_x: float,
    player_y: float,
    player_speed: float,
    in_vehicle: bool,
    airborne: bool,
    foot_cops: list[tuple[float, float]],
    cruisers: list[tuple[float, float]],
) -> bool:
    """True when any cop is close enough to fill the shared arrest meter."""
    if airborne:
        return False
    speed = abs(player_speed)
    if in_vehicle and speed > ARREST_CAR_MAX_SPEED:
        return False

    foot_range = FOOT_COP_ARREST_RANGE_CAR if in_vehicle else FOOT_COP_ARREST_RANGE
    cruiser_range = CRUISER_ARREST_RANGE_CAR if in_vehicle else CRUISER_ARREST_RANGE_FOOT
    for cx, cy in foot_cops:
        if math.hypot(cx - player_x, cy - player_y) <= foot_range:
            return True
    for cx, cy in cruisers:
        if math.hypot(cx - player_x, cy - player_y) <= cruiser_range:
            return True
    return False
