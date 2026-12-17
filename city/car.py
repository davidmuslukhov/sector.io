"""Procedural player car with a more realistic sedan silhouette."""

from __future__ import annotations

from typing import TYPE_CHECKING

from panda3d.core import Material, NodePath, TransparencyAttrib

from city.materials import car_material
from city.mesh import box_instance, cylinder_instance

if TYPE_CHECKING:
    from city.customization import CarLook

# Sedans were authored ~half as tall as the Free Roam player (~1.29). Scale so
# a standing ped reads as human-sized next to any car mesh.
CAR_MESH_SCALE = 1.9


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
    look: CarLook | None = None,
) -> NodePath:
    """Yellow taxi sedan; local +Y is forward, wheels sit on Z=0.

    Body / stripe / rim / underglow use private materials (not the shared
    ``car_material`` cache) so Garage recolors never tint city traffic.
    """
    root = parent.attachNewNode("player-car")
    body_rgb = look.body if look is not None else colour
    # Private glossy paint — safe to mutate at runtime.
    paint = _mat(
        body_rgb,
        specular=(0.35, 0.35, 0.32),
        shininess=40,
    )
    stripe_rgb = look.stripe if look is not None else (0.92, 0.93, 0.95)
    stripe = _mat(
        stripe_rgb,
        specular=(0.35, 0.35, 0.32),
        shininess=40,
    )
    dark = _mat((0.08, 0.08, 0.09), specular=(0.15, 0.15, 0.15), shininess=20)
    rubber = _mat((0.05, 0.05, 0.05), ambient_scale=0.5, specular=(0.05, 0.05, 0.05), shininess=8)
    rim = _mat((0.55, 0.55, 0.58), specular=(0.45, 0.45, 0.48), shininess=48)
    chrome = _mat((0.72, 0.72, 0.75), specular=(0.7, 0.7, 0.72), shininess=80)
    glass_rgb = look.glass if look is not None else (0.18, 0.28, 0.38)
    glass = _mat(
        glass_rgb,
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
    lamp_rgb = look.lamp_color if look is not None else (0.98, 0.95, 0.55)
    lr, lg, lb = lamp_rgb
    taxi_lamp = _mat(
        lamp_rgb,
        specular=(0.5, 0.5, 0.35),
        shininess=40,
        emission=(lr * 0.45, lg * 0.42, lb * 0.35),
    )
    underglow = _mat(
        (0.35, 0.75, 1.0),
        ambient_scale=0.2,
        specular=(0, 0, 0),
        shininess=1,
        emission=(0.3, 0.65, 0.85),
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

    # --- Optional door stripes (Garage toggle) ---
    stripe_nodes: list[NodePath] = []
    for x in (-0.3, 0.3):
        door = box_instance(root, 0.04, 0.72, 0.11)
        door.setPos(x, -0.02, floor_z + 0.14)
        door.setMaterial(stripe, 1)
        door.hide()
        stripe_nodes.append(door)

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

    # --- Taxi roof lamp (group for show/hide) ---
    lamp_group = root.attachNewNode("taxi-lamp")
    lamp_base = box_instance(lamp_group, 0.22, 0.12, 0.04)
    lamp_base.setPos(0.0, 0.02, floor_z + 0.5)
    lamp_base.setMaterial(dark, 1)
    lamp = box_instance(lamp_group, 0.2, 0.1, 0.08)
    lamp.setPos(0.0, 0.02, floor_z + 0.56)
    lamp.setMaterial(taxi_lamp, 1)

    # --- Wheels ---
    rim_nodes: list[NodePath] = []
    for x in (-track * 0.5, track * 0.5):
        for y in (wheelbase_y, -wheelbase_y):
            tire = cylinder_instance(root, wheel_r, wheel_w, segments=18)
            tire.setPos(x, y, wheel_r)
            tire.setMaterial(rubber, 1)

            hub = cylinder_instance(root, wheel_r * 0.55, wheel_w * 1.05, segments=14)
            hub.setPos(x, y, wheel_r)
            hub.setMaterial(rim, 1)
            rim_nodes.append(hub)

    # --- Underglow pools (Garage cosmetic; hidden by default) ---
    glow_root = root.attachNewNode("underglow")
    glow = box_instance(glow_root, 0.95, 1.35, 0.02)
    glow.setPos(0.0, 0.0, 0.015)
    glow.setMaterial(underglow, 1)
    glow.setLightOff(1)
    glow.setTransparency(TransparencyAttrib.MAlpha)
    glow.setColorScale(1, 1, 1, 0.0)
    glow_root.hide()

    root.setPythonTag("paint_material", paint)
    root.setPythonTag("paint_nodes", [rocker, hood, cabin, trunk])
    root.setPythonTag("stripe_material", stripe)
    root.setPythonTag("stripe_nodes", stripe_nodes)
    root.setPythonTag("taxi_lamp_node", lamp_group)
    root.setPythonTag("taxi_lamp_material", taxi_lamp)
    root.setPythonTag("glass_material", glass)
    root.setPythonTag("rim_material", rim)
    root.setPythonTag("rim_nodes", rim_nodes)
    root.setPythonTag("underglow_material", underglow)
    root.setPythonTag("underglow_node", glow_root)

    # Slightly longer nose so it reads as a cab, not a van.
    root.setScale(CAR_MESH_SCALE)

    if look is not None:
        from city.customization import apply_car_look

        apply_car_look(root, look)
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
    # Per-car taillight so brake glow can change without affecting the fleet.
    taillight = _mat(
        (0.75, 0.08, 0.06),
        specular=(0.4, 0.1, 0.08),
        shininess=60,
        emission=(0.18, 0.02, 0.01),
    )
    indicator_l = _mat(
        (0.55, 0.28, 0.04),
        specular=(0.35, 0.2, 0.05),
        shininess=40,
        emission=(0.04, 0.02, 0.0),
    )
    indicator_r = _mat(
        (0.55, 0.28, 0.04),
        specular=(0.35, 0.2, 0.05),
        shininess=40,
        emission=(0.04, 0.02, 0.0),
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

    # Amber corner markers (front + rear) for turn signals.
    for x, mat in ((-0.26, indicator_l), (0.26, indicator_r)):
        front = box_instance(root, 0.06, 0.03, 0.04)
        front.setPos(x, 0.58, floor_z + 0.14)
        front.setMaterial(mat, 1)
        rear = box_instance(root, 0.06, 0.03, 0.04)
        rear.setPos(x, -0.58, floor_z + 0.14)
        rear.setMaterial(mat, 1)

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

    root.setPythonTag("taillight_material", taillight)
    root.setPythonTag("indicator_left_mat", indicator_l)
    root.setPythonTag("indicator_right_mat", indicator_r)
    root.setScale(CAR_MESH_SCALE)
    return root


def make_police_cruiser(parent: NodePath) -> NodePath:
    """Traffic-enforcement cruiser with split lightbar and ground glow pools.

    Local +Y is forward; wheels sit on Z=0 so the app can snap the root to the
    road deck. Lightbar / glow materials are tagged for pursuit strobing.
    """
    root = parent.attachNewNode("police-cruiser")
    # Dark navy body with a pale door stripe so it reads as a patrol unit.
    paint = car_material((0.08, 0.12, 0.22))
    stripe = car_material((0.92, 0.93, 0.95))
    dark = _mat((0.08, 0.08, 0.09), specular=(0.15, 0.15, 0.15), shininess=20)
    rubber = _mat(
        (0.05, 0.05, 0.05),
        ambient_scale=0.5,
        specular=(0.05, 0.05, 0.05),
        shininess=8,
    )
    rim = _mat((0.45, 0.45, 0.48), specular=(0.4, 0.4, 0.42), shininess=48)
    glass = _mat(
        (0.12, 0.18, 0.28),
        ambient_scale=0.4,
        specular=(0.55, 0.6, 0.65),
        shininess=90,
    )
    headlight = npc_headlight_material()
    taillight = _mat(
        (0.75, 0.08, 0.06),
        specular=(0.4, 0.1, 0.08),
        shininess=60,
        emission=(0.22, 0.02, 0.01),
    )
    lightbar_red = _mat(
        (0.7, 0.05, 0.05),
        specular=(0.4, 0.1, 0.08),
        shininess=50,
        emission=(0.08, 0.01, 0.01),
    )
    lightbar_blue = _mat(
        (0.05, 0.12, 0.7),
        specular=(0.1, 0.15, 0.45),
        shininess=50,
        emission=(0.01, 0.02, 0.1),
    )
    glow_red = _mat(
        (0.55, 0.05, 0.05),
        ambient_scale=0.2,
        specular=(0, 0, 0),
        shininess=1,
        emission=(0.15, 0.02, 0.02),
    )
    glow_blue = _mat(
        (0.05, 0.1, 0.55),
        ambient_scale=0.2,
        specular=(0, 0, 0),
        shininess=1,
        emission=(0.02, 0.04, 0.18),
    )

    wheel_r = 0.125
    wheel_w = 0.09
    track = 0.5
    wheelbase_y = 0.36
    floor_z = wheel_r * 0.92

    body = box_instance(root, 0.58, 1.26, 0.2)
    body.setPos(0.0, 0.0, floor_z + 0.14)
    body.setMaterial(paint, 1)

    # Pale side stripe / door panel.
    for x in (-0.3, 0.3):
        door = box_instance(root, 0.04, 0.7, 0.12)
        door.setPos(x, -0.02, floor_z + 0.16)
        door.setMaterial(stripe, 1)

    cabin = box_instance(root, 0.52, 0.58, 0.26)
    cabin.setPos(0.0, -0.04, floor_z + 0.34)
    cabin.setMaterial(paint, 1)

    hood = box_instance(root, 0.54, 0.38, 0.1)
    hood.setPos(0.0, 0.4, floor_z + 0.2)
    hood.setP(-5.0)
    hood.setMaterial(paint, 1)

    trunk = box_instance(root, 0.54, 0.3, 0.11)
    trunk.setPos(0.0, -0.5, floor_z + 0.21)
    trunk.setP(4.0)
    trunk.setMaterial(paint, 1)

    windshield = box_instance(root, 0.48, 0.04, 0.2)
    windshield.setPos(0.0, 0.24, floor_z + 0.38)
    windshield.setP(-36.0)
    windshield.setMaterial(glass, 1)

    rear_glass = box_instance(root, 0.48, 0.04, 0.18)
    rear_glass.setPos(0.0, -0.32, floor_z + 0.38)
    rear_glass.setP(30.0)
    rear_glass.setMaterial(glass, 1)

    front_bumper = box_instance(root, 0.6, 0.1, 0.09)
    front_bumper.setPos(0.0, 0.64, floor_z + 0.09)
    front_bumper.setMaterial(dark, 1)
    rear_bumper = box_instance(root, 0.6, 0.1, 0.09)
    rear_bumper.setPos(0.0, -0.66, floor_z + 0.09)
    rear_bumper.setMaterial(dark, 1)

    grille = box_instance(root, 0.26, 0.03, 0.07)
    grille.setPos(0.0, 0.69, floor_z + 0.15)
    grille.setMaterial(dark, 1)

    for x in (-0.2, 0.2):
        lamp = box_instance(root, 0.12, 0.04, 0.055)
        lamp.setPos(x, 0.69, floor_z + 0.15)
        lamp.setMaterial(headlight, 1)
        tail = box_instance(root, 0.13, 0.04, 0.045)
        tail.setPos(x, -0.71, floor_z + 0.15)
        tail.setMaterial(taillight, 1)

    # Split red / blue roof lightbar.
    bar_base = box_instance(root, 0.42, 0.16, 0.04)
    bar_base.setPos(0.0, 0.0, floor_z + 0.5)
    bar_base.setMaterial(dark, 1)
    red_bar = box_instance(root, 0.18, 0.14, 0.08)
    red_bar.setPos(-0.11, 0.0, floor_z + 0.56)
    red_bar.setMaterial(lightbar_red, 1)
    blue_bar = box_instance(root, 0.18, 0.14, 0.08)
    blue_bar.setPos(0.11, 0.0, floor_z + 0.56)
    blue_bar.setMaterial(lightbar_blue, 1)

    # Soft ground glow pools under the chassis (strobed in pursuit).
    red_glow = box_instance(root, 0.9, 0.7, 0.02)
    red_glow.setPos(-0.15, 0.05, 0.015)
    red_glow.setMaterial(glow_red, 1)
    red_glow.setLightOff(1)
    red_glow.setTransparency(TransparencyAttrib.MAlpha)
    blue_glow = box_instance(root, 0.9, 0.7, 0.02)
    blue_glow.setPos(0.15, 0.05, 0.015)
    blue_glow.setMaterial(glow_blue, 1)
    blue_glow.setLightOff(1)
    blue_glow.setTransparency(TransparencyAttrib.MAlpha)
    # Start dim / off until pursuit activates strobes.
    red_glow.setColorScale(1, 1, 1, 0.15)
    blue_glow.setColorScale(1, 1, 1, 0.15)

    for x in (-track * 0.5, track * 0.5):
        for y in (wheelbase_y, -wheelbase_y):
            tire = cylinder_instance(root, wheel_r, wheel_w, segments=14)
            tire.setPos(x, y, wheel_r)
            tire.setMaterial(rubber, 1)
            hub = cylinder_instance(root, wheel_r * 0.5, wheel_w * 1.05, segments=10)
            hub.setPos(x, y, wheel_r)
            hub.setMaterial(rim, 1)

    root.setPythonTag("headlight_material", headlight)
    root.setPythonTag("lightbar_red_mat", lightbar_red)
    root.setPythonTag("lightbar_blue_mat", lightbar_blue)
    root.setPythonTag("glow_red_mat", glow_red)
    root.setPythonTag("glow_blue_mat", glow_blue)
    root.setPythonTag("glow_red_node", red_glow)
    root.setPythonTag("glow_blue_node", blue_glow)
    root.setScale(CAR_MESH_SCALE)
    return root
