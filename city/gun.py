"""Free Roam guns: pistol, pump shotgun, sniper, fire, reload, and bullets."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath

from city.mesh import box_instance, cylinder_instance
from city.pedestrians import NpcPedestrians

WEAPON_PISTOL = "pistol"
WEAPON_SHOTGUN = "shotgun"
WEAPON_SNIPER = "sniper"

# Keyboard slots 1–0. Empty slots are reserved for later guns.
WEAPON_SLOTS: dict[str, str | None] = {
    "1": WEAPON_PISTOL,
    "2": WEAPON_SHOTGUN,
    "3": WEAPON_SNIPER,
    "4": None,
    "5": None,
    "6": None,
    "7": None,
    "8": None,
    "9": None,
    "0": None,
}

_RELOAD_S = 5.0
_BULLET_SPEED = 42.0
_BULLET_LIFE = 0.85
_BULLET_HIT_RADIUS = 0.35
_MUZZLE_FORWARD = 0.55
_BULLET_Z = 0.95


@dataclass(frozen=True)
class WeaponSpec:
    """Stats and projectile shape for one Free Roam gun."""

    weapon_id: str
    name: str
    mag_size: int
    pellets: int = 1
    spread_deg: float = 0.0
    bullet_speed: float = _BULLET_SPEED
    bullet_life: float = _BULLET_LIFE
    hit_radius: float = _BULLET_HIT_RADIUS
    muzzle_forward: float = _MUZZLE_FORWARD
    fire_shake: float = 0.18
    bullet_size: tuple[float, float, float] = (0.06, 0.14, 0.06)
    has_scope: bool = False
    reload_s: float = _RELOAD_S


WEAPONS: dict[str, WeaponSpec] = {
    WEAPON_PISTOL: WeaponSpec(
        weapon_id=WEAPON_PISTOL,
        name="Pistol",
        mag_size=6,
    ),
    WEAPON_SHOTGUN: WeaponSpec(
        weapon_id=WEAPON_SHOTGUN,
        name="Shotgun",
        mag_size=4,
        pellets=6,
        spread_deg=9.0,
        bullet_speed=34.0,
        bullet_life=0.42,
        hit_radius=0.42,
        muzzle_forward=0.78,
        fire_shake=0.34,
        bullet_size=(0.05, 0.09, 0.05),
    ),
    WEAPON_SNIPER: WeaponSpec(
        weapon_id=WEAPON_SNIPER,
        name="Sniper",
        mag_size=5,
        bullet_speed=96.0,
        bullet_life=1.75,
        hit_radius=0.32,
        muzzle_forward=0.98,
        fire_shake=0.44,
        bullet_size=(0.04, 0.22, 0.04),
        has_scope=True,
        reload_s=5.5,
    ),
}


def _mat(
    rgb: tuple[float, float, float],
    *,
    ambient_scale: float = 0.35,
    specular: tuple[float, float, float] = (0.35, 0.35, 0.38),
    shininess: float = 40.0,
) -> Material:
    material = Material()
    r, g, b = rgb
    material.setAmbient((r * ambient_scale, g * ambient_scale, b * ambient_scale, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((*specular, 1))
    material.setShininess(shininess)
    return material


def make_pistol(parent: NodePath) -> NodePath:
    """Small procedural pistol; local +Y is barrel-forward. Hidden by default."""
    root = parent.attachNewNode("pistol")
    metal = _mat((0.18, 0.18, 0.2))
    grip = _mat((0.12, 0.1, 0.09), ambient_scale=0.4, shininess=12.0)

    slide = box_instance(root, 0.06, 0.28, 0.08)
    slide.setPos(0.0, 0.1, 0.04)
    slide.setMaterial(metal, 1)

    barrel = box_instance(root, 0.035, 0.14, 0.035)
    barrel.setPos(0.0, 0.28, 0.035)
    barrel.setMaterial(metal, 1)

    handle = box_instance(root, 0.055, 0.08, 0.16)
    handle.setPos(0.0, -0.02, -0.08)
    handle.setMaterial(grip, 1)

    root.hide()
    return root


def make_shotgun(parent: NodePath) -> NodePath:
    """Procedural pump shotgun; local +Y is barrel-forward. Hidden by default."""
    root = parent.attachNewNode("shotgun")
    metal = _mat((0.16, 0.16, 0.18))
    dark = _mat((0.1, 0.1, 0.11), shininess=28.0)
    wood = _mat((0.38, 0.24, 0.12), ambient_scale=0.42, shininess=10.0)
    pump_mat = _mat((0.22, 0.14, 0.08), ambient_scale=0.4, shininess=8.0)

    receiver = box_instance(root, 0.07, 0.22, 0.09)
    receiver.setPos(0.0, 0.02, 0.03)
    receiver.setMaterial(metal, 1)

    barrel = box_instance(root, 0.04, 0.46, 0.04)
    barrel.setPos(0.0, 0.34, 0.05)
    barrel.setMaterial(dark, 1)

    tube = box_instance(root, 0.03, 0.38, 0.03)
    tube.setPos(0.0, 0.3, 0.01)
    tube.setMaterial(metal, 1)

    pump = box_instance(root, 0.06, 0.12, 0.055)
    pump.setPos(0.0, 0.22, 0.005)
    pump.setMaterial(pump_mat, 1)

    grip = box_instance(root, 0.05, 0.07, 0.13)
    grip.setPos(0.0, -0.04, -0.06)
    grip.setMaterial(wood, 1)

    stock = box_instance(root, 0.05, 0.22, 0.08)
    stock.setPos(0.0, -0.2, -0.01)
    stock.setMaterial(wood, 1)

    root.hide()
    return root


def make_sniper(parent: NodePath) -> NodePath:
    """Procedural scoped rifle; local +Y is barrel-forward. Hidden by default."""
    root = parent.attachNewNode("sniper")
    metal = _mat((0.14, 0.15, 0.16), shininess=36.0)
    dark = _mat((0.08, 0.08, 0.09), shininess=24.0)
    wood = _mat((0.34, 0.22, 0.12), ambient_scale=0.42, shininess=10.0)
    glass = _mat(
        (0.22, 0.42, 0.58),
        ambient_scale=0.55,
        specular=(0.7, 0.8, 0.9),
        shininess=80.0,
    )

    receiver = box_instance(root, 0.065, 0.28, 0.08)
    receiver.setPos(0.0, 0.04, 0.03)
    receiver.setMaterial(metal, 1)

    barrel = box_instance(root, 0.032, 0.62, 0.032)
    barrel.setPos(0.0, 0.46, 0.045)
    barrel.setMaterial(dark, 1)

    muzzle = box_instance(root, 0.04, 0.06, 0.04)
    muzzle.setPos(0.0, 0.78, 0.045)
    muzzle.setMaterial(metal, 1)

    bolt = box_instance(root, 0.08, 0.05, 0.03)
    bolt.setPos(0.05, 0.02, 0.05)
    bolt.setMaterial(dark, 1)

    grip = box_instance(root, 0.045, 0.07, 0.13)
    grip.setPos(0.0, -0.06, -0.06)
    grip.setMaterial(wood, 1)

    stock = box_instance(root, 0.05, 0.28, 0.09)
    stock.setPos(0.0, -0.26, -0.005)
    stock.setMaterial(wood, 1)

    cheek = box_instance(root, 0.045, 0.12, 0.04)
    cheek.setPos(0.0, -0.2, 0.05)
    cheek.setMaterial(wood, 1)

    # Scope tube sits above the receiver; cylinders are authored along +X.
    mount_f = box_instance(root, 0.03, 0.03, 0.05)
    mount_f.setPos(0.0, 0.14, 0.085)
    mount_f.setMaterial(dark, 1)
    mount_r = box_instance(root, 0.03, 0.03, 0.05)
    mount_r.setPos(0.0, 0.0, 0.085)
    mount_r.setMaterial(dark, 1)

    tube = cylinder_instance(root, 0.028, 0.2, segments=10)
    tube.setH(90.0)
    tube.setPos(0.0, 0.07, 0.125)
    tube.setMaterial(dark, 1)

    bell_f = cylinder_instance(root, 0.038, 0.045, segments=10)
    bell_f.setH(90.0)
    bell_f.setPos(0.0, 0.18, 0.125)
    bell_f.setMaterial(metal, 1)

    bell_r = cylinder_instance(root, 0.034, 0.04, segments=10)
    bell_r.setH(90.0)
    bell_r.setPos(0.0, -0.04, 0.125)
    bell_r.setMaterial(metal, 1)

    lens = cylinder_instance(root, 0.03, 0.012, segments=10)
    lens.setH(90.0)
    lens.setPos(0.0, 0.205, 0.125)
    lens.setMaterial(glass, 1)

    root.hide()
    return root


@dataclass
class _Bullet:
    node: NodePath
    x: float
    y: float
    vx: float
    vy: float
    life: float
    hit_radius: float
    age: float = 0.0


@dataclass
class GunState:
    """Ammo, reload timers, and live projectiles for Free Roam guns."""

    world: NodePath
    surface_z: float = 0.0
    equipped: bool = False
    weapon_id: str = WEAPON_PISTOL
    bullets: list[_Bullet] = field(default_factory=list)
    hit_pedestrian: bool = False
    hit_cop: bool = False
    _bullet_root: NodePath | None = field(default=None, repr=False)
    _ammo: dict[str, int] = field(default_factory=dict, repr=False)
    _reload_t: dict[str, float] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._bullet_root = self.world.attachNewNode("gun-bullets")
        self._reset_mags()

    def _reset_mags(self) -> None:
        self._ammo = {wid: spec.mag_size for wid, spec in WEAPONS.items()}
        self._reload_t = {wid: 0.0 for wid in WEAPONS}

    @property
    def spec(self) -> WeaponSpec:
        return WEAPONS[self.weapon_id]

    @property
    def weapon_name(self) -> str:
        return self.spec.name

    @property
    def mag_size(self) -> int:
        return self.spec.mag_size

    @property
    def ammo(self) -> int:
        return self._ammo[self.weapon_id]

    @property
    def two_handed(self) -> bool:
        return self.weapon_id in (WEAPON_SHOTGUN, WEAPON_SNIPER)

    @property
    def has_scope(self) -> bool:
        return self.spec.has_scope

    @property
    def fire_shake(self) -> float:
        return self.spec.fire_shake

    @property
    def reloading(self) -> bool:
        return self._reload_t[self.weapon_id] > 0.0

    def select(self, weapon_id: str) -> bool:
        """Switch the drawn gun. Returns False if that weapon is not implemented."""
        if weapon_id not in WEAPONS:
            return False
        self.weapon_id = weapon_id
        return True

    def reset_session(self) -> None:
        """Full magazines, pistol selected, holstered, clear projectiles."""
        self.equipped = False
        self.weapon_id = WEAPON_PISTOL
        self.hit_pedestrian = False
        self.hit_cop = False
        self._reset_mags()
        self.clear_bullets()

    def clear_bullets(self) -> None:
        for b in self.bullets:
            if b.node is not None and not b.node.isEmpty():
                b.node.removeNode()
        self.bullets.clear()

    def try_fire(self, origin_x: float, origin_y: float, heading_deg: float) -> bool:
        """Spawn pellet(s) along heading. Returns False if blocked."""
        if not self.equipped or self.ammo <= 0 or self.reloading:
            return False
        spec = self.spec
        brass = _mat((0.92, 0.78, 0.28), ambient_scale=0.5, shininess=60.0)
        sx, sy, sz = spec.bullet_size
        pellets = max(1, spec.pellets)
        for i in range(pellets):
            if pellets == 1:
                yaw = 0.0
            else:
                yaw = -spec.spread_deg + (2.0 * spec.spread_deg) * i / (pellets - 1)
            shot_h = heading_deg + yaw
            heading = math.radians(shot_h)
            fx = -math.sin(heading)
            fy = math.cos(heading)
            bx = origin_x + fx * spec.muzzle_forward
            by = origin_y + fy * spec.muzzle_forward
            node = box_instance(self._bullet_root, sx, sy, sz)
            node.setMaterial(brass, 1)
            node.setPos(bx, by, self.surface_z + _BULLET_Z)
            node.setH(shot_h)
            self.bullets.append(
                _Bullet(
                    node=node,
                    x=bx,
                    y=by,
                    vx=fx * spec.bullet_speed,
                    vy=fy * spec.bullet_speed,
                    life=spec.bullet_life,
                    hit_radius=spec.hit_radius,
                )
            )
        self._ammo[self.weapon_id] -= 1
        if self._ammo[self.weapon_id] <= 0:
            self._reload_t[self.weapon_id] = spec.reload_s
        return True

    def update(
        self,
        dt: float,
        pedestrians: NpcPedestrians | None,
        foot_cops=None,
    ) -> float:
        """Advance reloads + bullets. Returns camera-shake strength from hits."""
        shake = 0.0
        self.hit_pedestrian = False
        self.hit_cop = False
        for wid, spec in WEAPONS.items():
            reload_t = self._reload_t[wid]
            if reload_t <= 0.0:
                continue
            reload_t = max(0.0, reload_t - dt)
            self._reload_t[wid] = reload_t
            if reload_t <= 0.0:
                self._ammo[wid] = spec.mag_size

        alive: list[_Bullet] = []
        for b in self.bullets:
            b.age += dt
            b.x += b.vx * dt
            b.y += b.vy * dt
            if b.node is not None and not b.node.isEmpty():
                b.node.setPos(b.x, b.y, self.surface_z + _BULLET_Z)

            hit = False
            heading = math.degrees(math.atan2(-b.vx, b.vy))
            if foot_cops is not None:
                cop_shake = foot_cops.hit_by_shot(
                    b.x,
                    b.y,
                    b.hit_radius,
                    heading_deg=heading,
                )
                if cop_shake > 0.0:
                    shake = max(shake, cop_shake)
                    hit = True
                    self.hit_cop = True
            if pedestrians is not None:
                hit_shake = pedestrians.hit_by_shot(
                    b.x,
                    b.y,
                    b.hit_radius,
                    heading_deg=heading,
                )
                if hit_shake > 0.0:
                    shake = max(shake, hit_shake)
                    hit = True
                    self.hit_pedestrian = True

            if hit or b.age >= b.life:
                if b.node is not None and not b.node.isEmpty():
                    b.node.removeNode()
                continue
            alive.append(b)
        self.bullets = alive
        return shake
