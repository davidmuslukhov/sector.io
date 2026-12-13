"""Free-roam loot targets: green-outlined buildings that pay random cash."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from panda3d.core import Material, NodePath, TransparencyAttrib

from city.mesh import box_instance

# Axis-aligned building footprint: centre + full width/depth.
LootFootprint = tuple[float, float, float, float]

_OUTLINE_RGB = (0.15, 0.95, 0.35)
_OUTLINE_HEIGHT = 2.4
_OUTLINE_PAD = 0.35
_ACTIVE_COUNT = 6
_COOLDOWN_RANGE = (45.0, 90.0)
_PAYOUT_RANGE = (30.0, 60.0)
_REACH = 2.2


def _outline_material() -> Material:
    material = Material()
    r, g, b = _OUTLINE_RGB
    material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 0.55))
    material.setDiffuse((r, g, b, 0.45))
    material.setSpecular((0.2, 0.4, 0.2, 0.4))
    material.setShininess(8)
    material.setEmission((0.05, 0.35, 0.1, 0.35))
    return material


@dataclass
class LootSite:
    cx: float
    cy: float
    sx: float
    sy: float
    outline: NodePath | None = None
    active: bool = False
    cooldown: float = 0.0


@dataclass
class LootManager:
    """Rotating set of lootable building footprints with green outlines."""

    parent: NodePath
    surface_z: float
    sites: list[LootSite] = field(default_factory=list)
    _root: NodePath | None = field(default=None, init=False, repr=False)
    _rng: random.Random = field(default_factory=random.Random, init=False, repr=False)
    _target_active: int = field(default=_ACTIVE_COUNT, init=False)

    @classmethod
    def from_footprints(
        cls,
        parent: NodePath,
        footprints: list[LootFootprint],
        *,
        surface_z: float,
        seed: int = 20260320,
    ) -> LootManager:
        mgr = cls(parent=parent, surface_z=surface_z)
        mgr._rng = random.Random(seed)
        mgr._root = parent.attachNewNode("loot-outlines")
        for cx, cy, sx, sy in footprints:
            mgr.sites.append(LootSite(cx=cx, cy=cy, sx=sx, sy=sy))
        mgr._root.hide()
        return mgr

    def reset_session(self) -> None:
        """Clear cooldowns and pick a fresh active set for a new Free Roam run."""
        for site in self.sites:
            self._deactivate(site)
            site.cooldown = 0.0
        if self._root is not None:
            self._root.show()
        self._fill_active()

    def hide(self) -> None:
        if self._root is not None:
            self._root.hide()
        for site in self.sites:
            self._deactivate(site)
            site.cooldown = 0.0

    def update(self, dt: float) -> None:
        for site in self.sites:
            if site.cooldown > 0.0:
                site.cooldown = max(0.0, site.cooldown - dt)
        self._fill_active()

    def nearest_active(self, x: float, y: float, *, reach: float = _REACH) -> LootSite | None:
        best: LootSite | None = None
        best_d = reach
        for site in self.sites:
            if not site.active:
                continue
            d = _distance_to_rect(x, y, site.cx, site.cy, site.sx, site.sy)
            if d <= best_d:
                best_d = d
                best = site
        return best

    def try_loot(self, x: float, y: float) -> float | None:
        """Loot nearest active site; returns payout or None."""
        site = self.nearest_active(x, y)
        if site is None:
            return None
        self._deactivate(site)
        site.cooldown = self._rng.uniform(*_COOLDOWN_RANGE)
        return float(self._rng.randint(int(_PAYOUT_RANGE[0]), int(_PAYOUT_RANGE[1])))

    def _fill_active(self) -> None:
        active_n = sum(1 for s in self.sites if s.active)
        while active_n < self._target_active:
            candidates = [s for s in self.sites if not s.active and s.cooldown <= 0.0]
            if not candidates:
                break
            self._activate(self._rng.choice(candidates))
            active_n += 1

    def _activate(self, site: LootSite) -> None:
        site.active = True
        site.cooldown = 0.0
        if site.outline is None:
            site.outline = self._make_outline(site)
        else:
            site.outline.show()

    def _deactivate(self, site: LootSite) -> None:
        site.active = False
        if site.outline is not None:
            site.outline.hide()

    def _make_outline(self, site: LootSite) -> NodePath:
        assert self._root is not None
        node = box_instance(
            self._root,
            site.sx + _OUTLINE_PAD * 2.0,
            site.sy + _OUTLINE_PAD * 2.0,
            _OUTLINE_HEIGHT,
            bottom=False,
        )
        node.setPos(site.cx, site.cy, self.surface_z + _OUTLINE_HEIGHT * 0.5)
        node.setMaterial(_outline_material(), 1)
        node.setTransparency(TransparencyAttrib.MAlpha)
        node.setAlphaScale(0.42)
        node.setLightOff(1)
        return node


def _distance_to_rect(
    x: float,
    y: float,
    cx: float,
    cy: float,
    sx: float,
    sy: float,
) -> float:
    """Distance from point to AABB surface (0 if inside)."""
    hx, hy = sx * 0.5, sy * 0.5
    dx = max(abs(x - cx) - hx, 0.0)
    dy = max(abs(y - cy) - hy, 0.0)
    return math.hypot(dx, dy)
