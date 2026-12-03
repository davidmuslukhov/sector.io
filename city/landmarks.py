"""Named Chicago landmark destinations + civic meshes (2× scale).

Catalog drives GPS snap / minimap blips / arrival banners / hide-spot heat decay.
Iconic downtown towers and park props already live elsewhere; this module owns
the shared POI table plus Navy Pier / Wrigley / United Center meshes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from panda3d.core import (
    Material,
    NodePath,
)

from city.collision2d import register_aabb, register_building
from city.materials import rgba_material
from city.mesh import box_instance, z_cylinder_instance

if TYPE_CHECKING:
    from city.app import CityApp

Kind = Literal["tower", "park", "stadium", "civic", "airport"]

# Housing / minor-street keep-outs for stadiums & pier (not already in PARK_VOIDS).
WRIGLEY_VOID = (-8.5, 186.5, -1.5, 195.5)
UNITED_CENTER_VOID = (-110.0, -4.5, -99.5, 4.5)
NAVY_PIER_VOID = (16.0, 38.0, 30.0, 48.0)
LANDMARK_VOIDS = (WRIGLEY_VOID, UNITED_CENTER_VOID, NAVY_PIER_VOID)

LIMESTONE = (0.74, 0.71, 0.65, 1.0)
IVY_GREEN = (0.18, 0.38, 0.18, 1.0)
DIRT = (0.68, 0.54, 0.38, 1.0)
FIELD_GREEN = (0.16, 0.42, 0.18, 1.0)
ARENA_GREY = (0.42, 0.44, 0.48, 1.0)
CONCRETE = (0.58, 0.58, 0.56, 1.0)
PIER_DECK = (0.55, 0.52, 0.46, 1.0)
FERRIS_RED = (0.72, 0.18, 0.16, 1.0)
FLOOD_WHITE = (0.95, 0.96, 0.90, 1.0)

_EMISSIVE_CACHE: dict[tuple, Material] = {}


def _emissive(rgb: tuple[float, float, float], strength: float = 1.0) -> Material:
    key = (round(rgb[0], 3), round(rgb[1], 3), round(rgb[2], 3), round(strength, 2))
    cached = _EMISSIVE_CACHE.get(key)
    if cached is not None:
        return cached
    mat = Material()
    em = (rgb[0] * strength, rgb[1] * strength, rgb[2] * strength)
    mat.setAmbient((*rgb, 1))
    mat.setDiffuse((*rgb, 1))
    mat.setEmission((*em, 1))
    mat.setShininess(28)
    _EMISSIVE_CACHE[key] = mat
    return mat


@dataclass(frozen=True)
class LandmarkDef:
    key: str
    title: str
    x: float
    y: float
    gps_x: float
    gps_y: float
    kind: Kind
    hide: bool
    arrive_r: float = 3.0
    # Pause-map text label (airports + major civic only).
    pause_label: bool = False


# Visual centres match existing downtown / park builders where noted.
_LANDMARK_DEFS: tuple[LandmarkDef, ...] = (
    LandmarkDef(
        "willis",
        "Willis Tower",
        -18.45,
        -13.2,
        -15.8,
        -10.6,
        "tower",
        False,
        3.0,
    ),
    LandmarkDef(
        "hancock",
        "John Hancock",
        5.3,
        44.0,
        5.3,
        42.2,
        "tower",
        False,
        3.0,
    ),
    LandmarkDef(
        "marina_city",
        "Marina City",
        -1.5,
        21.1,
        0.0,
        21.1,
        "tower",
        False,
        2.8,
    ),
    LandmarkDef(
        "mart",
        "Merchandise Mart",
        -10.5,
        21.1,
        -10.6,
        15.8,
        "tower",
        False,
        3.2,
    ),
    LandmarkDef(
        "water_tower",
        "Chicago Water Tower",
        5.3,
        40.0,
        5.3,
        39.5,
        "tower",
        False,
        2.5,
    ),
    LandmarkDef(
        "cloud_gate",
        "Cloud Gate",
        10.5,
        6.5,
        5.3,
        7.9,
        "park",
        True,
        3.0,
        True,
    ),
    LandmarkDef(
        "buckingham",
        "Buckingham Fountain",
        11.5,
        -21.1,
        5.3,
        -21.1,
        "park",
        True,
        3.2,
        True,
    ),
    LandmarkDef(
        "soldier_field",
        "Soldier Field",
        12.0,
        -55.0,
        5.3,
        -63.3,
        "stadium",
        True,
        4.0,
        True,
    ),
    LandmarkDef(
        "navy_pier",
        "Navy Pier",
        22.0,
        42.0,
        16.0,
        42.2,
        "civic",
        True,
        4.0,
        True,
    ),
    LandmarkDef(
        "wrigley",
        "Wrigley Field",
        -5.3,
        190.0,
        -5.3,
        190.0,
        "stadium",
        True,
        3.5,
        True,
    ),
    LandmarkDef(
        "united_center",
        "United Center",
        -105.0,
        0.0,
        -105.5,
        0.0,
        "stadium",
        True,
        3.5,
        True,
    ),
    LandmarkDef(
        "ohare",
        "O'Hare",
        -535.0,
        322.0,
        -548.6,
        350.0,
        "airport",
        True,
        8.0,
        True,
    ),
    LandmarkDef(
        "midway",
        "Midway",
        -274.3,
        -311.2,
        -253.2,
        -290.1,
        "airport",
        True,
        6.0,
        True,
    ),
)


def landmark_sites() -> tuple[LandmarkDef, ...]:
    return _LANDMARK_DEFS


def landmark_voids() -> tuple[tuple[float, float, float, float], ...]:
    """AABB keep-outs so housing / downtown infill skip stadium & pier pads."""
    return LANDMARK_VOIDS


def in_landmark_void(x: float, y: float) -> bool:
    for x0, y0, x1, y1 in LANDMARK_VOIDS:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


def landmark_at_world(
    wx: float, wy: float, radius: float = 18.0
) -> LandmarkDef | None:
    """Nearest catalog entry within ``radius`` of a map click (blip / GPS snap)."""
    best: LandmarkDef | None = None
    best_d = float("inf")
    for lm in _LANDMARK_DEFS:
        d = math.hypot(lm.gps_x - wx, lm.gps_y - wy)
        # Also accept clicks near the visual centre (stadiums sit off the curb).
        d_vis = math.hypot(lm.x - wx, lm.y - wy)
        d = min(d, d_vis)
        if d < best_d and d <= radius:
            best_d = d
            best = lm
    return best


def landmark_near(
    px: float, py: float, *, hide_only: bool = False
) -> LandmarkDef | None:
    """POI whose arrival radius contains the player."""
    best: LandmarkDef | None = None
    best_d = float("inf")
    for lm in _LANDMARK_DEFS:
        if hide_only and not lm.hide:
            continue
        d = math.hypot(lm.x - px, lm.y - py)
        if d <= lm.arrive_r and d < best_d:
            best_d = d
            best = lm
    return best


def hide_landmarks() -> tuple[LandmarkDef, ...]:
    return tuple(lm for lm in _LANDMARK_DEFS if lm.hide)


def pause_map_labels() -> tuple[tuple[str, float, float], ...]:
    """Titles drawn on the pause map (airports + major civic)."""
    out: list[tuple[str, float, float]] = [("THE LOOP", 0.0, 0.0)]
    for lm in _LANDMARK_DEFS:
        if lm.pause_label:
            out.append((lm.title.upper(), lm.x, lm.y))
    return tuple(out)


# ---------------------------------------------------------------------------
# Civic mesh builders (Navy Pier / Wrigley / United Center)
# ---------------------------------------------------------------------------
def _box(
    parent: NodePath,
    cx: float,
    cy: float,
    sx: float,
    sy: float,
    sz: float,
    material: Material,
    *,
    z0: float = 0.0,
) -> NodePath:
    body = box_instance(parent, sx, sy, sz)
    body.setPos(cx, cy, z0 + sz * 0.5)
    body.setMaterial(material, 1)
    return body


def _build_navy_pier(day: NodePath, night: NodePath) -> None:
    cx, cy = 22.0, 42.0
    deck = rgba_material(PIER_DECK, shininess=12.0)
    # Pier stretches east into the lake plate.
    _box(day, cx, cy, 12.0, 2.2, 0.08, deck, z0=-0.02)
    # Sheds / pavilions along the deck.
    shed = rgba_material(CONCRETE, shininess=10.0)
    for ox in (-4.0, -1.0, 2.0):
        _box(day, cx + ox, cy, 2.2, 1.4, 0.35, shed)
    # Ferris wheel — ring of thin boxes around a hub.
    wheel_x, wheel_y = cx + 5.2, cy
    hub = z_cylinder_instance(day, 0.12, 0.2, segments=10)
    hub.setPos(wheel_x, wheel_y, 1.1)
    hub.setMaterial(rgba_material(FERRIS_RED, shininess=40.0), 1)
    red = rgba_material(FERRIS_RED, shininess=36.0)
    for i in range(12):
        ang = i * math.tau / 12
        length = 1.05
        spoke = box_instance(day, 0.04, length, 0.04)
        spoke.setPos(
            wheel_x + math.cos(ang) * length * 0.5,
            wheel_y,
            1.1 + math.sin(ang) * length * 0.5,
        )
        spoke.setP(-math.degrees(ang))
        spoke.setMaterial(red, 1)
    # Flood rim at night.
    for ox in (-4.0, 0.0, 4.5):
        glow = box_instance(night, 0.35, 0.35, 0.08)
        glow.setPos(cx + ox, cy, 0.55)
        glow.setMaterial(_emissive(FLOOD_WHITE[:3], 1.2), 1)
    register_aabb(cx - 6.2, cy - 1.3, cx + 6.2, cy + 1.3)
    register_building(cx - 1.0, cy, 1.2, 0.75, 0.0)


def _build_wrigley(day: NodePath, night: NodePath) -> None:
    cx, cy = -5.3, 190.0
    concrete = rgba_material(CONCRETE, shininess=10.0)
    ivy = rgba_material(IVY_GREEN, shininess=8.0)
    dirt = rgba_material(DIRT, shininess=6.0)
    grass = rgba_material(FIELD_GREEN, shininess=8.0)
    # Outer bowl walls.
    _box(day, cx, cy, 5.4, 5.0, 0.55, concrete)
    # Ivy outfield wall (north).
    _box(day, cx, cy + 2.15, 4.6, 0.18, 0.72, ivy)
    # Infield dirt + outfield grass pads.
    _box(day, cx, cy - 0.4, 2.2, 2.2, 0.04, dirt, z0=0.02)
    _box(day, cx, cy + 0.9, 4.0, 2.4, 0.03, grass, z0=0.02)
    # Grandstand roofs (east / west / south).
    roof = rgba_material((0.22, 0.22, 0.24, 1.0), shininess=14.0)
    _box(day, cx - 2.3, cy, 0.55, 4.2, 0.12, roof, z0=0.55)
    _box(day, cx + 2.3, cy, 0.55, 4.2, 0.12, roof, z0=0.55)
    _box(day, cx, cy - 2.2, 4.0, 0.55, 0.12, roof, z0=0.55)
    # Scoreboard slab north.
    _box(day, cx, cy + 2.45, 1.6, 0.2, 0.9, rgba_material((0.12, 0.14, 0.16, 1.0)))
    for ox, oy in ((-2.0, -1.8), (2.0, -1.8), (0.0, 2.0)):
        lamp = box_instance(night, 0.25, 0.25, 0.1)
        lamp.setPos(cx + ox, cy + oy, 0.85)
        lamp.setMaterial(_emissive(FLOOD_WHITE[:3], 1.1), 1)
    register_aabb(*WRIGLEY_VOID)
    register_building(cx, cy, 2.7, 2.5, 0.0)


def _build_united_center(day: NodePath, night: NodePath) -> None:
    cx, cy = -105.0, 0.0
    podium = rgba_material(CONCRETE, shininess=12.0)
    arena = rgba_material(ARENA_GREY, shininess=22.0)
    _box(day, cx, cy, 6.5, 5.2, 0.35, podium)
    bowl = z_cylinder_instance(day, 2.4, 1.1, segments=16)
    bowl.setPos(cx, cy, 0.35 + 0.55)
    bowl.setScale(1.35, 1.1, 1.0)
    bowl.setMaterial(arena, 1)
    # Crown ring.
    rim = z_cylinder_instance(day, 2.55, 0.12, segments=16)
    rim.setPos(cx, cy, 1.55)
    rim.setScale(1.35, 1.1, 1.0)
    rim.setMaterial(rgba_material((0.85, 0.86, 0.88, 1.0), shininess=40.0), 1)
    # Entry marquees.
    _box(day, cx, cy - 2.8, 2.2, 0.5, 0.55, podium)
    for ox in (-2.5, 2.5, 0.0):
        glow = box_instance(night, 0.4, 0.4, 0.1)
        glow.setPos(cx + ox, cy, 1.65)
        glow.setMaterial(_emissive((0.9, 0.92, 1.0), 1.15), 1)
    register_aabb(*UNITED_CENTER_VOID)
    register_building(cx, cy, 3.3, 2.7, 0.0)


def build_civic_landmarks(parent: NodePath) -> dict[str, Any]:
    """Bake Navy Pier / Wrigley / United Center. Call after housing voids apply."""
    root = parent.attachNewNode("civic_landmarks")
    day = root.attachNewNode("civic_landmarks_day")
    night = root.attachNewNode("civic_landmarks_night")
    night.setLightOff(1)
    night.hide()

    _build_navy_pier(day, night)
    _build_wrigley(day, night)
    _build_united_center(day, night)

    day.flattenStrong()
    night.flattenStrong()
    return {"root": root, "day": day, "night_glow": night}


# ---------------------------------------------------------------------------
# Runtime helper (arrival label + hide queries)
# ---------------------------------------------------------------------------
@dataclass
class LandmarkSystem:
    app: CityApp
    active_key: str | None = None
    _hiding: bool = False

    def set_active(self, lm: LandmarkDef | None) -> None:
        self.active_key = None if lm is None else lm.key

    def active(self) -> LandmarkDef | None:
        if self.active_key is None:
            return None
        for lm in _LANDMARK_DEFS:
            if lm.key == self.active_key:
                return lm
        return None

    def clear_active(self) -> None:
        self.active_key = None

    def update_hiding(
        self,
        *,
        px: float,
        py: float,
        speed_u: float,
        min_cop_dist: float,
        wanted_stars: int,
    ) -> bool:
        """True when parked in a hide-tagged landmark with no close cruisers."""
        if wanted_stars <= 0:
            self._hiding = False
            return False
        lm = landmark_near(px, py, hide_only=True)
        if lm is None:
            self._hiding = False
            return False
        close = math.isfinite(min_cop_dist) and min_cop_dist <= 3.5
        self._hiding = (not close) and speed_u <= 0.5
        return self._hiding

    @property
    def hiding(self) -> bool:
        return self._hiding


def install_landmark_system(app: CityApp) -> LandmarkSystem:
    return LandmarkSystem(app=app)
