"""Need for Speed-style drive-through repair & gas stations (Chicago 2×).

Places 14 open-canopy stations at arterial / highway corners. Each station
restores player health on drive-through, runs a per-station cooldown, and
publishes cyan wrench blips for the minimap / pause map.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from direct.gui.OnscreenText import OnscreenText
from panda3d.core import (
    CardMaker,
    ColorBlendAttrib,
    Material,
    NodePath,
    TextNode,
    TransparencyAttrib,
)

from city.collision2d import register_building, register_pillar
from city.materials import rgba_material
from city.mesh import (
    box_instance,
    flat_deck_surface_z,
    make_glow_disk,
    z_cylinder_instance,
)

if TYPE_CHECKING:
    from city.app import CityApp

# ---------------------------------------------------------------------------
# Scale / layout (2× Chicago)
# ---------------------------------------------------------------------------
UNITS_PER_MILE = 42.2
BLOCK_100 = 5.275

PAD_SIZE = 0.85
PAD_HALF = PAD_SIZE * 0.5
# Nudge pad centres off the intersection into a corner lot.
CORNER_OFFSET = 0.58

STATION_W = 0.72
STATION_D = 0.65
LANE_W = 0.22
ISLAND_W = 0.04
ISLAND_D = 0.24
KIOSK_W = 0.22
KIOSK_D = 0.36
KIOSK_H = 0.16
CANOPY_W = 0.52
CANOPY_D = 0.44
CANOPY_H = 0.04
CANOPY_Z = 0.26
COLUMN_R = 0.018
PILLAR_COLLIDER_R = 0.025
TRIGGER_R = 0.34
HOLO_Z = 0.42
# Relative lifts above the drivable apron top (matched to arterial asphalt).
APRON_H = 0.010
APRON_LIFT = 0.001  # tiny lift so the pad clears the road card without a step
POOL_LIFT = 0.003
ISLAND_H = 0.05
# Default arterial hierarchy offset (calibrate_chicago_2x.ARTERIAL_Z).
ARTERIAL_Z_OFFSET = 0.02

COOLDOWN_SEC = 25.0
REPAIR_FX_SEC = 0.6
BANNER_SEC = 2.0
VIGNETTE_SEC = 0.45
EMERGENCY_HP = 40

APRON_RGBA = (0.42, 0.44, 0.47, 1.0)
STEEL_RGBA = (0.28, 0.30, 0.32, 1.0)
KIOSK_RGBA = (0.18, 0.20, 0.22, 1.0)
GLASS_RGBA = (0.35, 0.72, 0.78, 1.0)
NEON_READY = (0.05, 0.92, 0.85, 1.0)
NEON_FLASH = (0.10, 1.0, 0.65, 1.0)
NEON_COOLDOWN = (0.42, 0.38, 0.30, 1.0)
HOLO_READY = (0.08, 0.95, 0.82, 1.0)
HOLO_COOLDOWN = (0.45, 0.42, 0.38, 1.0)
POOL_RGBA = (0.55, 0.95, 1.0, 0.55)
BLIP_RGBA = (0.08, 0.95, 0.82, 1.0)
BLIP_COOLDOWN_RGBA = (0.48, 0.44, 0.38, 0.85)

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
    mat.setShininess(32)
    _EMISSIVE_CACHE[key] = mat
    return mat


# ---------------------------------------------------------------------------
# Station catalogue — intersection XY + corner quadrant + lane heading
# ---------------------------------------------------------------------------
# heading 0 = lanes along +X (E–W drive-through); 90 = along +Y (N–S).
# sx/sy = ±1 pick the corner lot relative to the cross.
_STATION_DEFS: tuple[tuple[str, float, float, int, int, float], ...] = (
    # Downtown & Near Core
    ("south_loop", 2.6, -63.3, 1, 1, 0.0),  # Wabash & Roosevelt → NE
    ("west_loop", -42.2, 0.0, 1, 1, 90.0),  # Halsted & Madison → NE
    ("river_north", -7.9, 42.2, -1, -1, 0.0),  # LaSalle & Chicago → SW
    # North & Northwest
    ("lincoln_park", -84.4, 126.6, 1, -1, 90.0),  # Ashland & Fullerton
    ("logan_square", -168.8, 168.8, 1, -1, 0.0),  # Kedzie & Belmont
    ("jefferson_park", -253.2, 253.2, 1, -1, 90.0),  # Cicero & Lawrence
    ("ohare_corridor", -548.6, 350.0, 1, -1, 0.0),  # Mannheim & Higgins
    # West Side & West Suburbs
    ("garfield_park", -211.0, -15.8, 1, 1, 0.0),  # Pulaski & Congress
    ("oak_park", -379.8, 0.0, 1, 1, 90.0),  # Harlem & Madison
    # South & Southwest
    ("pilsen", -126.6, -116.0, 1, 1, 0.0),  # Western & Cermak
    ("midway", -253.2, -290.1, 1, 1, 90.0),  # Cicero & 55th (NE of void)
    ("bronzeville", 0.0, -247.9, 1, 1, 0.0),  # State & 47th
    ("hyde_park", 42.2, -332.3, -1, 1, 90.0),  # Stony Island & 63rd
    ("chatham", 0.0, -501.1, 1, 1, 0.0),  # State & 95th
)


@dataclass(frozen=True)
class StationSite:
    key: str
    name: str
    ix: float
    iy: float
    cx: float
    cy: float
    heading: float  # degrees; lane axis
    void: tuple[float, float, float, float]


def _pretty(key: str) -> str:
    return key.replace("_", " ").title()


def _site_from_def(
    key: str, ix: float, iy: float, sx: int, sy: int, heading: float
) -> StationSite:
    cx = round(ix + sx * CORNER_OFFSET, 3)
    cy = round(iy + sy * CORNER_OFFSET, 3)
    void = (cx - PAD_HALF, cy - PAD_HALF, cx + PAD_HALF, cy + PAD_HALF)
    return StationSite(key, _pretty(key), ix, iy, cx, cy, heading, void)


_STATION_SITES: tuple[StationSite, ...] | None = None


def station_sites() -> tuple[StationSite, ...]:
    global _STATION_SITES
    if _STATION_SITES is None:
        _STATION_SITES = tuple(_site_from_def(*row) for row in _STATION_DEFS)
    return _STATION_SITES


def repair_station_voids() -> tuple[tuple[float, float, float, float], ...]:
    """0.85×0.85 AABB keep-outs so housing / downtown infill skip station pads."""
    return tuple(site.void for site in station_sites())


def in_repair_station_void(x: float, y: float) -> bool:
    for x0, y0, x1, y1 in repair_station_voids():
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


# ---------------------------------------------------------------------------
# Procedural station mesh
# ---------------------------------------------------------------------------
def _local_to_world(
    lx: float, ly: float, cx: float, cy: float, heading: float
) -> tuple[float, float]:
    rad = math.radians(heading)
    c, s = math.cos(rad), math.sin(rad)
    return (cx + lx * c - ly * s, cy + lx * s + ly * c)


def _build_hologram(parent: NodePath) -> NodePath:
    """Low-poly rotating wrench / shield emblem."""
    root = parent.attachNewNode("holo-wrench")
    mat = _emissive(HOLO_READY[:3], strength=1.35)
    # Shield plate
    plate = box_instance(root, 0.055, 0.01, 0.07)
    plate.setPos(0.0, 0.0, 0.0)
    plate.setMaterial(mat, 1)
    plate.setLightOff(1)
    # Wrench handle
    handle = box_instance(root, 0.012, 0.012, 0.09)
    handle.setPos(0.0, 0.0, 0.02)
    handle.setMaterial(mat, 1)
    handle.setLightOff(1)
    # Wrench jaw
    jaw = box_instance(root, 0.04, 0.012, 0.018)
    jaw.setPos(0.0, 0.0, 0.055)
    jaw.setMaterial(mat, 1)
    jaw.setLightOff(1)
    root.setLightOff(1)
    return root


def _build_station_mesh(
    parent: NodePath,
    site: StationSite,
    night_parent: NodePath,
    *,
    grade_z: float,
) -> dict[str, Any]:
    """Assemble one nfs_repair_station; apron top matches arterial asphalt Z."""
    root = parent.attachNewNode(f"nfs_repair_station-{site.key}")
    root.setPos(site.cx, site.cy, 0.0)
    root.setH(site.heading)

    # Drivable deck — flush with the road the player is already on.
    deck_z = grade_z + APRON_LIFT

    apron_mat = rgba_material(APRON_RGBA)
    steel_mat = rgba_material(STEEL_RGBA)
    kiosk_mat = rgba_material(KIOSK_RGBA)
    glass_mat = _emissive(GLASS_RGBA[:3], strength=0.85)
    neon_mat = _emissive(NEON_READY[:3], strength=1.4)

    # Forecourt apron (top face == deck_z)
    apron = box_instance(root, STATION_W, STATION_D, APRON_H, top=True, bottom=False)
    apron.setPos(0.0, 0.0, deck_z - APRON_H * 0.5)
    apron.setMaterial(apron_mat, 1)

    # Two pump islands flanking the drive-through lanes (local Y)
    island_ys = (-LANE_W * 0.55, LANE_W * 0.55)
    island_nodes: list[NodePath] = []
    for iy in island_ys:
        island = box_instance(root, ISLAND_D, ISLAND_W, ISLAND_H)
        island.setPos(0.0, iy, deck_z + ISLAND_H * 0.5)
        island.setMaterial(steel_mat, 1)
        island_nodes.append(island)
        # Pump body
        pump = box_instance(root, 0.03, 0.03, 0.09)
        pump.setPos(0.0, iy, deck_z + ISLAND_H + 0.045)
        pump.setMaterial(steel_mat, 1)

    # Convenience store kiosk — back corner of the lot (local −X, +Y)
    kx = -(STATION_W * 0.5 - KIOSK_W * 0.5 - 0.02)
    ky = STATION_D * 0.5 - KIOSK_D * 0.5 - 0.02
    kiosk = box_instance(root, KIOSK_W, KIOSK_D, KIOSK_H)
    kiosk.setPos(kx, ky, deck_z + KIOSK_H * 0.5)
    kiosk.setMaterial(kiosk_mat, 1)
    # Illuminated glass display windows
    win_front = box_instance(root, 0.008, KIOSK_D * 0.7, KIOSK_H * 0.55)
    win_front.setPos(kx + KIOSK_W * 0.5 + 0.002, ky, deck_z + KIOSK_H * 0.55)
    win_front.setMaterial(glass_mat, 1)
    win_front.setLightOff(1)
    win_side = box_instance(root, KIOSK_W * 0.7, 0.008, KIOSK_H * 0.55)
    win_side.setPos(kx, ky + KIOSK_D * 0.5 + 0.002, deck_z + KIOSK_H * 0.55)
    win_side.setMaterial(glass_mat, 1)
    win_side.setLightOff(1)

    # Canopy roof + 4 slim columns (heights relative to the deck)
    canopy_z = deck_z + CANOPY_Z
    canopy = box_instance(root, CANOPY_W, CANOPY_D, CANOPY_H)
    canopy.setPos(0.06, -0.04, canopy_z)
    canopy.setMaterial(steel_mat, 1)

    col_hx = CANOPY_W * 0.5 - 0.03
    col_hy = CANOPY_D * 0.5 - 0.03
    col_positions = (
        (0.06 - col_hx, -0.04 - col_hy),
        (0.06 + col_hx, -0.04 - col_hy),
        (0.06 - col_hx, -0.04 + col_hy),
        (0.06 + col_hx, -0.04 + col_hy),
    )
    col_h = max(0.05, CANOPY_Z - 0.01)
    for i, (px, py) in enumerate(col_positions):
        col = z_cylinder_instance(root, COLUMN_R, col_h, segments=8)
        col.setPos(px, py, deck_z + col_h * 0.5)
        col.setMaterial(steel_mat, 1)

    # Neon trim band around canopy edge
    neon_root = root.attachNewNode("neon-trim")
    trim_pieces = (
        (CANOPY_W + 0.01, 0.012, 0.012, 0.06, -0.04, canopy_z + 0.01),
        (CANOPY_W + 0.01, 0.012, 0.012, 0.06, -0.04, canopy_z - CANOPY_H * 0.5),
        (0.012, CANOPY_D + 0.01, 0.012, 0.06 - CANOPY_W * 0.5, -0.04, canopy_z + 0.01),
        (0.012, CANOPY_D + 0.01, 0.012, 0.06 + CANOPY_W * 0.5, -0.04, canopy_z + 0.01),
    )
    neon_parts: list[NodePath] = []
    for sx, sy, sz, px, py, pz in trim_pieces:
        band = box_instance(neon_root, sx, sy, sz)
        band.setPos(px, py, pz)
        band.setMaterial(neon_mat, 1)
        band.setLightOff(1)
        neon_parts.append(band)
    neon_root.setLightOff(1)

    # Additive light pool under canopy (night boost parent)
    pool = NodePath(make_glow_disk(0.28, POOL_RGBA, segments=10))
    pool.reparentTo(night_parent)
    pool.setPos(site.cx, site.cy, deck_z + POOL_LIFT)
    pool.setH(site.heading)
    pool.setLightOff(1)
    pool.setAttrib(
        ColorBlendAttrib.make(
            ColorBlendAttrib.MAdd,
            ColorBlendAttrib.OIncomingAlpha,
            ColorBlendAttrib.OOne,
        )
    )
    pool.setDepthWrite(False)

    # Floating holographic beacon
    holo_z = deck_z + HOLO_Z
    holo = _build_hologram(root)
    holo.setPos(0.06, -0.04, holo_z)

    # Collision: kiosk building + 4 canopy posts only — lanes stay open.
    kiosk_wx, kiosk_wy = _local_to_world(kx, ky, site.cx, site.cy, site.heading)
    register_building(
        kiosk_wx,
        kiosk_wy,
        KIOSK_W * 0.5,
        KIOSK_D * 0.5,
        site.heading,
    )
    for px, py in col_positions:
        wx, wy = _local_to_world(px, py, site.cx, site.cy, site.heading)
        register_pillar(wx, wy, radius=PILLAR_COLLIDER_R)
    # Pump island posts
    for iy in island_ys:
        wx, wy = _local_to_world(0.0, iy, site.cx, site.cy, site.heading)
        register_pillar(wx, wy, radius=PILLAR_COLLIDER_R)

    return {
        "root": root,
        "neon_root": neon_root,
        "neon_parts": neon_parts,
        "holo": holo,
        "holo_z": holo_z,
        "pool": pool,
        "canopy": canopy,
        "deck_z": deck_z,
    }


@dataclass
class RepairStation:
    site: StationSite
    root: NodePath
    neon_root: NodePath
    neon_parts: list[NodePath]
    holo: NodePath
    pool: NodePath
    holo_z: float = HOLO_Z
    deck_z: float = 0.0
    cooldown_timer: float = 0.0
    flash_t: float = 0.0

    @property
    def ready(self) -> bool:
        return self.cooldown_timer <= 0.0

    def set_neon_color(self, rgba: tuple[float, float, float, float], strength: float) -> None:
        mat = _emissive(rgba[:3], strength=strength)
        for part in self.neon_parts:
            part.setMaterial(mat, 1)
        holo_mat = _emissive(rgba[:3], strength=strength * 0.95)
        for child in self.holo.getChildren():
            child.setMaterial(holo_mat, 1)


# ---------------------------------------------------------------------------
# Runtime system
# ---------------------------------------------------------------------------
@dataclass
class RepairStationSystem:
    app: CityApp
    stations: list[RepairStation] = field(default_factory=list)
    root: NodePath | None = None
    night_glow: NodePath | None = None
    _banner_t: float = 0.0
    _vignette_t: float = 0.0
    _fx_t: float = 0.0
    _sparks: list[tuple[NodePath, float, float, float, float]] = field(default_factory=list)
    _effects_root: NodePath | None = None
    _banner: OnscreenText | None = None
    _vignette: NodePath | None = None
    _holo_spin: float = 0.0

    def update(self, dt: float) -> None:
        if getattr(self.app, "_sim_paused", False):
            return
        if getattr(self.app, "_pursuit_game_over", False):
            return
        player = getattr(self.app, "_player_car", None)
        if player is None or not getattr(self.app, "_car_mode", False):
            self._tick_visuals(dt, player_xy=None)
            return

        px, py = float(player._car_pos[0]), float(player._car_pos[1])
        for station in self.stations:
            if station.cooldown_timer > 0.0:
                station.cooldown_timer = max(0.0, station.cooldown_timer - dt)
                if station.cooldown_timer <= 0.0:
                    station.set_neon_color(NEON_READY, 1.4)
            if station.flash_t > 0.0:
                station.flash_t = max(0.0, station.flash_t - dt)
                if station.flash_t <= 0.0 and station.ready:
                    station.set_neon_color(NEON_READY, 1.4)
                elif station.flash_t <= 0.0:
                    station.set_neon_color(NEON_COOLDOWN, 0.55)

            if not station.ready:
                continue
            dx = px - station.site.cx
            dy = py - station.site.cy
            if dx * dx + dy * dy <= TRIGGER_R * TRIGGER_R:
                self._trigger_repair(station, px, py)

        self._tick_visuals(dt, player_xy=(px, py))

    def _trigger_repair(self, station: RepairStation, px: float, py: float) -> None:
        police = getattr(self.app, "_police", None)
        if police is not None and hasattr(police, "repair_player"):
            police.repair_player()
        elif police is not None:
            police.player_health = getattr(police, "max_health", 100)
            if hasattr(police, "_refresh_health_hud"):
                police._refresh_health_hud(force=True)

        station.cooldown_timer = COOLDOWN_SEC
        station.flash_t = REPAIR_FX_SEC
        station.set_neon_color(NEON_FLASH, 1.8)
        self._spawn_repair_fx(px, py)
        self._pulse_vignette()
        self._show_banner()

    def _spawn_repair_fx(self, x: float, y: float) -> None:
        if self._effects_root is None:
            return
        z = 0.05
        player = getattr(self.app, "_player_car", None)
        if player is not None:
            z = float(getattr(player, "_car_z", 0.05)) + 0.04
        cm = CardMaker("repair-spark")
        cm.setFrame(-0.01, 0.01, -0.01, 0.01)
        for _ in range(14):
            spark = self._effects_root.attachNewNode(cm.generate())
            spark.setPos(x, y, z)
            spark.setColor(0.55, 1.0, 0.85, 1.0)
            spark.setBillboardPointEye()
            spark.setLightOff(1)
            ang = random.uniform(0.0, math.tau)
            spd = random.uniform(0.5, 1.6)
            self._sparks.append(
                (spark, math.cos(ang) * spd, math.sin(ang) * spd, REPAIR_FX_SEC, z)
            )
        # Soft steam puffs
        cm2 = CardMaker("repair-steam")
        cm2.setFrame(-0.025, 0.025, -0.025, 0.025)
        for _ in range(6):
            puff = self._effects_root.attachNewNode(cm2.generate())
            puff.setPos(
                x + random.uniform(-0.04, 0.04),
                y + random.uniform(-0.04, 0.04),
                z,
            )
            puff.setColor(0.75, 0.95, 0.92, 0.55)
            puff.setTransparency(TransparencyAttrib.MAlpha)
            puff.setBillboardPointEye()
            puff.setLightOff(1)
            self._sparks.append((puff, 0.0, 0.0, REPAIR_FX_SEC * 1.1, z))
        self._fx_t = REPAIR_FX_SEC

    def _pulse_vignette(self) -> None:
        if self._vignette is None:
            return
        self._vignette_t = VIGNETTE_SEC
        self._vignette.show()

    def _show_banner(self) -> None:
        if self._banner is None:
            return
        self._banner_t = BANNER_SEC
        self._banner.show()

    def _tick_visuals(
        self, dt: float, player_xy: tuple[float, float] | None
    ) -> None:
        del player_xy
        self._holo_spin = (self._holo_spin + dt * 95.0) % 360.0
        for station in self.stations:
            station.holo.setH(self._holo_spin)
            # Gentle bob above the deck-relative hologram height.
            bob = 0.012 * math.sin(self._holo_spin * 0.04 + hash(station.site.key) % 7)
            station.holo.setZ(station.holo_z + bob)
            if not station.ready and station.flash_t <= 0.0:
                # Keep cooldown look dimmed
                pass

        if self._banner_t > 0.0:
            self._banner_t = max(0.0, self._banner_t - dt)
            if self._banner_t <= 0.0 and self._banner is not None:
                self._banner.hide()

        if self._vignette_t > 0.0 and self._vignette is not None:
            self._vignette_t = max(0.0, self._vignette_t - dt)
            alpha = min(0.42, self._vignette_t * 1.2)
            for child in self._vignette.getChildren():
                child.setColor(0.10, 0.95, 0.75, alpha)
            if self._vignette_t <= 0.0:
                self._vignette.hide()

        alive: list[tuple[NodePath, float, float, float, float]] = []
        for spark, vx, vy, life, z in self._sparks:
            life -= dt
            if life <= 0.0:
                spark.removeNode()
                continue
            spark.setPos(spark.getX() + vx * dt, spark.getY() + vy * dt, z + dt * 0.35)
            spark.setScale(max(0.15, life * 1.4))
            if spark.getName().startswith("repair-steam"):
                spark.setAlphaScale(max(0.0, life * 0.5))
            alive.append((spark, vx * 0.9, vy * 0.9, life, z + dt * 0.35))
        self._sparks = alive

    def nearest_ready(
        self, px: float, py: float
    ) -> tuple[RepairStation | None, float]:
        best: RepairStation | None = None
        best_d = float("inf")
        for station in self.stations:
            if not station.ready:
                continue
            d = math.hypot(station.site.cx - px, station.site.cy - py)
            if d < best_d:
                best_d = d
                best = station
        return best, best_d

    def station_at_world(
        self, wx: float, wy: float, radius: float = 8.0
    ) -> RepairStation | None:
        """Snap a pause-map click to the nearest station icon."""
        best: RepairStation | None = None
        best_d = float("inf")
        for station in self.stations:
            d = math.hypot(station.site.cx - wx, station.site.cy - wy)
            if d < best_d and d <= radius:
                best_d = d
                best = station
        return best


def build_repair_stations(
    parent: NodePath,
    *,
    road_z: float = 0.0,
    road_thickness: float = 0.1,
    z_offset: float = ARTERIAL_Z_OFFSET,
) -> dict[str, Any]:
    """Bake all NFS repair stations. Call after housing / downtown so voids apply.

    Apron tops sit on the same ``flat_deck_surface_z`` grade the player car uses
    for arterial asphalt, so drive-through lanes are level with the road.
    """
    root = parent.attachNewNode("nfs_repair_stations")
    night = root.attachNewNode("nfs_repair_night_glow")
    night.setLightOff(1)
    night.hide()

    grade_z = flat_deck_surface_z(road_z + z_offset, road_thickness, top_only=True)

    stations: list[RepairStation] = []
    for site in station_sites():
        built = _build_station_mesh(root, site, night, grade_z=grade_z)
        stations.append(
            RepairStation(
                site=site,
                root=built["root"],
                neon_root=built["neon_root"],
                neon_parts=built["neon_parts"],
                holo=built["holo"],
                pool=built["pool"],
                holo_z=float(built["holo_z"]),
                deck_z=float(built["deck_z"]),
            )
        )

    # Flatten static day geometry; keep neon/holo/pool live for cooldown tint.
    for station in stations:
        # Don't flatten roots that still need material swaps / holo spin.
        pass

    return {
        "root": root,
        "night_glow": night,
        "stations": stations,
        "count": len(stations),
    }


def install_repair_station_system(app: CityApp, built: dict[str, Any]) -> RepairStationSystem:
    """Attach HUD chrome + return a live system bound to ``app``."""
    system = RepairStationSystem(
        app=app,
        stations=list(built["stations"]),
        root=built["root"],
        night_glow=built["night_glow"],
    )
    system._effects_root = app.render.attachNewNode("repair-station-fx")

    a2d = app.aspect2d
    # Banner sits just above the bottom-left minimap.
    system._banner = OnscreenText(
        text="VEHICLE REPAIRED — 100% HEALTH",
        parent=a2d,
        pos=(-1.14, -0.48),
        scale=0.032,
        fg=(0.55, 1.0, 0.85, 1.0),
        shadow=(0.0, 0.0, 0.0, 0.85),
        align=TextNode.ACenter,
        mayChange=False,
    )
    system._banner.setBin("fixed", 70)
    system._banner.hide()

    system._vignette = a2d.attachNewNode("repair-vignette")
    for name, frame, pos in (
        ("rv-left", (-0.12, 0.0, -1.05, 1.05), (-1.0, 0, 0)),
        ("rv-right", (0.0, 0.12, -1.05, 1.05), (1.0, 0, 0)),
        ("rv-top", (-1.05, 1.05, 0.0, 0.10), (0, 0, 1.0)),
        ("rv-bottom", (-1.05, 1.05, -0.10, 0.0), (0, 0, -1.0)),
    ):
        cmv = CardMaker(name)
        cmv.setFrame(*frame)
        card = system._vignette.attachNewNode(cmv.generate())
        card.setPos(*pos)
        card.setColor(0.10, 0.95, 0.75, 0.0)
        card.setTransparency(TransparencyAttrib.MAlpha)
    system._vignette.hide()

    return system
