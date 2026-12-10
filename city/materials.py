"""Cached Panda3D materials."""

from __future__ import annotations

from panda3d.core import Material

_LAWN_MATERIAL: Material | None = None
_ROAD_MATERIAL: Material | None = None
_HIGHWAY_MATERIAL: Material | None = None
_CONCRETE_MATERIAL: Material | None = None
_RUNWAY_MARK_MATERIAL: Material | None = None
_TERMINAL_MATERIAL: Material | None = None
_TERMINAL_GLASS_MATERIAL: Material | None = None
_BUILDING_MATERIALS: dict[tuple[float, float, float], Material] = {}
_CAR_MATERIALS: dict[tuple[float, float, float], Material] = {}
_BARK_MATERIAL: Material | None = None
_FOLIAGE_MATERIALS: dict[tuple[float, float, float], Material] = {}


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


def highway_material() -> Material:
    """Darker asphalt for the outer ring highway."""
    global _HIGHWAY_MATERIAL
    if _HIGHWAY_MATERIAL is None:
        material = Material()
        material.setAmbient((0.08, 0.08, 0.09, 1))
        material.setDiffuse((0.18, 0.18, 0.2, 1))
        material.setSpecular((0.05, 0.05, 0.055, 1))
        material.setShininess(6)
        _HIGHWAY_MATERIAL = material
    return _HIGHWAY_MATERIAL


def concrete_material() -> Material:
    """Pale apron / terminal concrete."""
    global _CONCRETE_MATERIAL
    if _CONCRETE_MATERIAL is None:
        material = Material()
        material.setAmbient((0.22, 0.22, 0.2, 1))
        material.setDiffuse((0.55, 0.54, 0.5, 1))
        material.setSpecular((0.06, 0.06, 0.055, 1))
        material.setShininess(8)
        _CONCRETE_MATERIAL = material
    return _CONCRETE_MATERIAL


def runway_mark_material() -> Material:
    """Bright runway centerline / threshold paint."""
    global _RUNWAY_MARK_MATERIAL
    if _RUNWAY_MARK_MATERIAL is None:
        material = Material()
        material.setAmbient((0.35, 0.35, 0.32, 1))
        material.setDiffuse((0.92, 0.9, 0.78, 1))
        material.setSpecular((0.08, 0.08, 0.06, 1))
        material.setShininess(12)
        _RUNWAY_MARK_MATERIAL = material
    return _RUNWAY_MARK_MATERIAL


def terminal_material() -> Material:
    """Warm terminal facade."""
    global _TERMINAL_MATERIAL
    if _TERMINAL_MATERIAL is None:
        material = Material()
        material.setAmbient((0.2, 0.18, 0.16, 1))
        material.setDiffuse((0.62, 0.55, 0.46, 1))
        material.setSpecular((0.08, 0.07, 0.06, 1))
        material.setShininess(14)
        _TERMINAL_MATERIAL = material
    return _TERMINAL_MATERIAL


def terminal_glass_material() -> Material:
    """Cool glass curtain wall."""
    global _TERMINAL_GLASS_MATERIAL
    if _TERMINAL_GLASS_MATERIAL is None:
        material = Material()
        material.setAmbient((0.1, 0.14, 0.18, 1))
        material.setDiffuse((0.28, 0.4, 0.52, 1))
        material.setSpecular((0.35, 0.4, 0.48, 1))
        material.setShininess(60)
        _TERMINAL_GLASS_MATERIAL = material
    return _TERMINAL_GLASS_MATERIAL


def building_material(rgb: tuple[float, float, float]) -> Material:
    """Matte-to-satin facade paint / curtain wall."""
    key = rgb
    material = _BUILDING_MATERIALS.get(key)
    if material is None:
        material = Material()
        r, g, b = rgb
        material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
        material.setDiffuse((r, g, b, 1))
        material.setSpecular((0.12, 0.13, 0.14, 1))
        material.setShininess(18)
        _BUILDING_MATERIALS[key] = material
    return material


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


def bark_material() -> Material:
    """Warm brown trunk bark."""
    global _BARK_MATERIAL
    if _BARK_MATERIAL is None:
        material = Material()
        material.setAmbient((0.12, 0.08, 0.05, 1))
        material.setDiffuse((0.32, 0.22, 0.14, 1))
        material.setSpecular((0.03, 0.025, 0.02, 1))
        material.setShininess(4)
        _BARK_MATERIAL = material
    return _BARK_MATERIAL


def foliage_material(rgb: tuple[float, float, float]) -> Material:
    """Soft leafy canopy colour."""
    key = rgb
    material = _FOLIAGE_MATERIALS.get(key)
    if material is None:
        material = Material()
        r, g, b = rgb
        material.setAmbient((r * 0.4, g * 0.4, b * 0.4, 1))
        material.setDiffuse((r, g, b, 1))
        material.setSpecular((0.03, 0.04, 0.025, 1))
        material.setShininess(3)
        _FOLIAGE_MATERIALS[key] = material
    return material
