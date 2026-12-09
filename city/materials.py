"""Cached Panda3D materials."""

from __future__ import annotations

from panda3d.core import Material

_LAWN_MATERIAL: Material | None = None
_ROAD_MATERIAL: Material | None = None
_CAR_MATERIALS: dict[tuple[float, float, float], Material] = {}


def lawn_material() -> Material:
    """Muted midsummer grass; low specular so it reads as turf, not plastic."""
    global _LAWN_MATERIAL
    if _LAWN_MATERIAL is None:
        material = Material()
        material.setAmbient((0.07, 0.15, 0.05, 1))
        material.setDiffuse((0.2, 0.42, 0.14, 1))
        material.setSpecular((0.025, 0.04, 0.018, 1))
        material.setShininess(2)
        _LAWN_MATERIAL = material
    return _LAWN_MATERIAL


def road_material() -> Material:
    """Flat asphalt grey for the city grid."""
    global _ROAD_MATERIAL
    if _ROAD_MATERIAL is None:
        material = Material()
        material.setAmbient((0.12, 0.12, 0.13, 1))
        material.setDiffuse((0.28, 0.28, 0.3, 1))
        material.setSpecular((0.04, 0.04, 0.045, 1))
        material.setShininess(4)
        _ROAD_MATERIAL = material
    return _ROAD_MATERIAL


def car_material(rgb: tuple[float, float, float] = (0.92, 0.78, 0.12)) -> Material:
    """Glossy body paint for the player car."""
    key = rgb
    material = _CAR_MATERIALS.get(key)
    if material is None:
        material = Material()
        r, g, b = rgb
        material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
        material.setDiffuse((r, g, b, 1))
        material.setSpecular((0.35, 0.35, 0.32, 1))
        material.setShininess(40)
        _CAR_MATERIALS[key] = material
    return material
