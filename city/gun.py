"""Free Roam pistol: equip, fire, reload, and short-lived bullets."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath

from city.mesh import box_instance
from city.pedestrians import NpcPedestrians

_MAG_SIZE = 6
_RELOAD_S = 5.0
_BULLET_SPEED = 42.0
_BULLET_LIFE = 0.85
_BULLET_HIT_RADIUS = 0.35
_MUZZLE_FORWARD = 0.55
_BULLET_Z = 0.95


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


@dataclass
class _Bullet:
    node: NodePath
    x: float
    y: float
    vx: float
    vy: float
    age: float = 0.0


@dataclass
class GunState:
    """Ammo, reload timer, and live projectiles for the Free Roam pistol."""

    world: NodePath
    surface_z: float = 0.0
    equipped: bool = False
    ammo: int = _MAG_SIZE
    reload_t: float = 0.0
    bullets: list[_Bullet] = field(default_factory=list)
    _bullet_root: NodePath | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self._bullet_root = self.world.attachNewNode("gun-bullets")

    @property
    def mag_size(self) -> int:
        return _MAG_SIZE

    @property
    def reloading(self) -> bool:
        return self.reload_t > 0.0

    def reset_session(self) -> None:
        """Full magazine, holstered, clear projectiles (start of Free Roam)."""
        self.equipped = False
        self.ammo = _MAG_SIZE
        self.reload_t = 0.0
        self.clear_bullets()

    def clear_bullets(self) -> None:
        for b in self.bullets:
            if b.node is not None and not b.node.isEmpty():
                b.node.removeNode()
        self.bullets.clear()

    def try_fire(self, origin_x: float, origin_y: float, heading_deg: float) -> bool:
        """Spawn one bullet along heading. Returns False if blocked."""
        if not self.equipped or self.ammo <= 0 or self.reloading:
            return False
        heading = math.radians(heading_deg)
        fx = -math.sin(heading)
        fy = math.cos(heading)
        bx = origin_x + fx * _MUZZLE_FORWARD
        by = origin_y + fy * _MUZZLE_FORWARD
        node = box_instance(self._bullet_root, 0.06, 0.14, 0.06)
        brass = _mat((0.92, 0.78, 0.28), ambient_scale=0.5, shininess=60.0)
        node.setMaterial(brass, 1)
        node.setPos(bx, by, self.surface_z + _BULLET_Z)
        node.setH(heading_deg)
        self.bullets.append(
            _Bullet(
                node=node,
                x=bx,
                y=by,
                vx=fx * _BULLET_SPEED,
                vy=fy * _BULLET_SPEED,
            )
        )
        self.ammo -= 1
        if self.ammo <= 0:
            self.reload_t = _RELOAD_S
        return True

    def update(self, dt: float, pedestrians: NpcPedestrians | None) -> float:
        """Advance reload + bullets. Returns camera-shake strength from hits."""
        shake = 0.0
        if self.reload_t > 0.0:
            self.reload_t = max(0.0, self.reload_t - dt)
            if self.reload_t <= 0.0:
                self.ammo = _MAG_SIZE

        alive: list[_Bullet] = []
        for b in self.bullets:
            b.age += dt
            b.x += b.vx * dt
            b.y += b.vy * dt
            if b.node is not None and not b.node.isEmpty():
                b.node.setPos(b.x, b.y, self.surface_z + _BULLET_Z)

            hit = False
            if pedestrians is not None:
                heading = math.degrees(math.atan2(-b.vx, b.vy))
                hit_shake = pedestrians.hit_by_shot(
                    b.x,
                    b.y,
                    _BULLET_HIT_RADIUS,
                    heading_deg=heading,
                )
                if hit_shake > 0.0:
                    shake = max(shake, hit_shake)
                    hit = True

            if hit or b.age >= _BULLET_LIFE:
                if b.node is not None and not b.node.isEmpty():
                    b.node.removeNode()
                continue
            alive.append(b)
        self.bullets = alive
        return shake
