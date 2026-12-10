"""Procedural player car with a more realistic sedan silhouette."""

from __future__ import annotations

from panda3d.core import Material, NodePath

from city.materials import car_material
from city.mesh import box_instance, cylinder_instance


def _mat(
    rgb: tuple[float, float, float],
    *,
    ambient_scale: float = 0.35,
    specular: tuple[float, float, float] = (0.25, 0.25, 0.25),
    shininess: float = 32.0,
    emission: tuple[float, float, float] | None = None,
) -> Material:
    material = Material()
    r, g, b = rgb
    material.setAmbient((r * ambient_scale, g * ambient_scale, b * ambient_scale, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((*specular, 1))
    material.setShininess(shininess)
    if emission is not None:
        material.setEmission((*emission, 1))
    return material


def make_player_car(
    parent: NodePath,
    *,
    colour: tuple[float, float, float] = (0.95, 0.82, 0.12),
) -> NodePath:
    """Yellow taxi sedan; local +Y is forward, wheels sit on Z=0."""
    root = parent.attachNewNode("player-car")
    paint = car_material(colour)
    dark = _mat((0.08, 0.08, 0.09), specular=(0.15, 0.15, 0.15), shininess=20)
    rubber = _mat((0.05, 0.05, 0.05), ambient_scale=0.5, specular=(0.05, 0.05, 0.05), shininess=8)
    rim = _mat((0.55, 0.55, 0.58), specular=(0.45, 0.45, 0.48), shininess=48)
    chrome = _mat((0.72, 0.72, 0.75), specular=(0.7, 0.7, 0.72), shininess=80)
    glass = _mat(
        (0.18, 0.28, 0.38),
        ambient_scale=0.4,
        specular=(0.55, 0.6, 0.65),
        shininess=90,
    )
    headlight = _mat(
        (0.95, 0.95, 0.85),
        specular=(0.8, 0.8, 0.7),
        shininess=100,
        emission=(0.35, 0.35, 0.28),
    )
    taillight = _mat(
        (0.75, 0.08, 0.06),
        specular=(0.4, 0.1, 0.08),
        shininess=60,
        emission=(0.25, 0.02, 0.01),
    )
    taxi_lamp = _mat(
        (0.98, 0.95, 0.55),
        specular=(0.5, 0.5, 0.35),
        shininess=40,
        emission=(0.45, 0.4, 0.15),
    )

    # Ride height: wheel radius sets the underbody clearance.
    wheel_r = 0.13
    wheel_w = 0.09
    track = 0.52
    wheelbase_y = 0.38
    floor_z = wheel_r * 0.92

    # --- Lower body / rocker ---
    rocker = box_instance(root, 0.58, 1.28, 0.14)
    rocker.setPos(0.0, 0.0, floor_z + 0.07)
    rocker.setMaterial(paint, 1)

    # --- Hood (slightly lower / longer front) ---
    hood = box_instance(root, 0.56, 0.42, 0.1)
    hood.setPos(0.0, 0.38, floor_z + 0.2)
    hood.setP(-6.0)
    hood.setMaterial(paint, 1)

    # --- Cabin greenhouse ---
    cabin = box_instance(root, 0.54, 0.62, 0.28)
    cabin.setPos(0.0, -0.02, floor_z + 0.34)
    cabin.setMaterial(paint, 1)

    # --- Trunk ---
    trunk = box_instance(root, 0.56, 0.34, 0.12)
    trunk.setPos(0.0, -0.48, floor_z + 0.22)
    trunk.setP(5.0)
    trunk.setMaterial(paint, 1)

    # --- Bumpers ---
    front_bumper = box_instance(root, 0.6, 0.1, 0.1)
    front_bumper.setPos(0.0, 0.64, floor_z + 0.1)
    front_bumper.setMaterial(dark, 1)

    rear_bumper = box_instance(root, 0.6, 0.1, 0.1)
    rear_bumper.setPos(0.0, -0.66, floor_z + 0.1)
    rear_bumper.setMaterial(dark, 1)

    # --- Grille ---
    grille = box_instance(root, 0.28, 0.03, 0.07)
    grille.setPos(0.0, 0.695, floor_z + 0.16)
    grille.setMaterial(dark, 1)

    # --- Glass ---
    windshield = box_instance(root, 0.5, 0.04, 0.22)
    windshield.setPos(0.0, 0.28, floor_z + 0.38)
    windshield.setP(-38.0)
    windshield.setMaterial(glass, 1)

    rear_glass = box_instance(root, 0.5, 0.04, 0.2)
    rear_glass.setPos(0.0, -0.32, floor_z + 0.38)
    rear_glass.setP(32.0)
    rear_glass.setMaterial(glass, 1)

    for x in (-0.265, 0.265):
        side = box_instance(root, 0.03, 0.42, 0.18)
        side.setPos(x, -0.02, floor_z + 0.36)
        side.setMaterial(glass, 1)

    # --- Lights ---
    for x in (-0.2, 0.2):
        lamp = box_instance(root, 0.12, 0.04, 0.06)
        lamp.setPos(x, 0.69, floor_z + 0.16)
        lamp.setMaterial(headlight, 1)

        tail = box_instance(root, 0.14, 0.04, 0.05)
        tail.setPos(x, -0.71, floor_z + 0.16)
        tail.setMaterial(taillight, 1)

    # Shared material so day/night can boost headlight emission.
    root.setPythonTag("headlight_material", headlight)

    # --- Mirrors ---
    for x, sx in ((-0.32, -1.0), (0.32, 1.0)):
        mirror = box_instance(root, 0.08, 0.05, 0.05)
        mirror.setPos(x, 0.18, floor_z + 0.34)
        mirror.setMaterial(chrome, 1)

    # --- Taxi roof lamp ---
    lamp_base = box_instance(root, 0.22, 0.12, 0.04)
    lamp_base.setPos(0.0, 0.02, floor_z + 0.5)
    lamp_base.setMaterial(dark, 1)
    lamp = box_instance(root, 0.2, 0.1, 0.08)
    lamp.setPos(0.0, 0.02, floor_z + 0.56)
    lamp.setMaterial(taxi_lamp, 1)

    # --- Wheels ---
    for x in (-track * 0.5, track * 0.5):
        for y in (wheelbase_y, -wheelbase_y):
            tire = cylinder_instance(root, wheel_r, wheel_w, segments=18)
            tire.setPos(x, y, wheel_r)
            tire.setMaterial(rubber, 1)

            hub = cylinder_instance(root, wheel_r * 0.55, wheel_w * 1.05, segments=14)
            hub.setPos(x, y, wheel_r)
            hub.setMaterial(rim, 1)

    # Slightly longer nose so it reads as a cab, not a van.
    return root


# Shared so day/night can boost every NPC headlight at once.
_NPC_HEADLIGHT: Material | None = None


def npc_headlight_material() -> Material:
    """Shared NPC headlight material (emission driven by time-of-day)."""
    global _NPC_HEADLIGHT
    if _NPC_HEADLIGHT is None:
        _NPC_HEADLIGHT = _mat(
            (0.95, 0.95, 0.85),
            specular=(0.8, 0.8, 0.7),
            shininess=100,
            emission=(0.28, 0.28, 0.22),
        )
    return _NPC_HEADLIGHT


def make_npc_car(
    parent: NodePath,
    *,
    colour: tuple[float, float, float] = (0.75, 0.2, 0.18),
) -> NodePath:
    """Cheap sedan silhouette for traffic — body, cabin, wheels, lamps."""
    root = parent.attachNewNode("npc-car")
    paint = car_material(colour)
    dark = _mat((0.08, 0.08, 0.09), specular=(0.15, 0.15, 0.15), shininess=20)
    rubber = _mat(
        (0.05, 0.05, 0.05),
        ambient_scale=0.5,
        specular=(0.05, 0.05, 0.05),
        shininess=8,
    )
    glass = _mat(
        (0.18, 0.28, 0.38),
        ambient_scale=0.4,
        specular=(0.55, 0.6, 0.65),
        shininess=90,
    )
    headlight = npc_headlight_material()
    taillight = _mat(
        (0.75, 0.08, 0.06),
        specular=(0.4, 0.1, 0.08),
        shininess=60,
        emission=(0.2, 0.02, 0.01),
    )

    wheel_r = 0.12
    floor_z = wheel_r * 0.92

    body = box_instance(root, 0.56, 1.2, 0.22)
    body.setPos(0.0, 0.0, floor_z + 0.14)
    body.setMaterial(paint, 1)

    cabin = box_instance(root, 0.5, 0.55, 0.24)
    cabin.setPos(0.0, -0.05, floor_z + 0.34)
    cabin.setMaterial(paint, 1)

    windshield = box_instance(root, 0.46, 0.04, 0.18)
    windshield.setPos(0.0, 0.22, floor_z + 0.36)
    windshield.setP(-35.0)
    windshield.setMaterial(glass, 1)

    for x in (-0.18, 0.18):
        lamp = box_instance(root, 0.1, 0.03, 0.05)
        lamp.setPos(x, 0.62, floor_z + 0.15)
        lamp.setMaterial(headlight, 1)
        tail = box_instance(root, 0.12, 0.03, 0.04)
        tail.setPos(x, -0.62, floor_z + 0.15)
        tail.setMaterial(taillight, 1)

    bumper_f = box_instance(root, 0.58, 0.08, 0.08)
    bumper_f.setPos(0.0, 0.58, floor_z + 0.08)
    bumper_f.setMaterial(dark, 1)
    bumper_r = box_instance(root, 0.58, 0.08, 0.08)
    bumper_r.setPos(0.0, -0.58, floor_z + 0.08)
    bumper_r.setMaterial(dark, 1)

    for x in (-0.24, 0.24):
        for y in (0.34, -0.34):
            tire = cylinder_instance(root, wheel_r, 0.08, segments=12)
            tire.setPos(x, y, wheel_r)
            tire.setMaterial(rubber, 1)

    return root
