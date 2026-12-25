"""On-foot player mesh for Free Roam."""

from __future__ import annotations

import math

from panda3d.core import Material, NodePath

from city.gun import (
    WEAPON_PISTOL,
    WEAPON_SHOTGUN,
    WEAPON_SNIPER,
    make_pistol,
    make_shotgun,
    make_sniper,
)
from city.mesh import box_instance, cylinder_instance

# Walk / sprint limb swing (degrees) and cadence.
_WALK_SWING = 28.0
_SPRINT_SWING = 42.0
_WALK_ARM_SCALE = 0.85
_IDLE_BOB = 0.02


def _mat(
    rgb: tuple[float, float, float],
    *,
    ambient_scale: float = 0.4,
    specular: tuple[float, float, float] = (0.12, 0.12, 0.12),
    shininess: float = 12.0,
) -> Material:
    material = Material()
    r, g, b = rgb
    material.setAmbient((r * ambient_scale, g * ambient_scale, b * ambient_scale, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((*specular, 1))
    material.setShininess(shininess)
    return material


def make_player_pedestrian(parent: NodePath) -> NodePath:
    """Simple standing figure; local +Y is forward, feet on Z=0.

    Limbs hang from tagged hip/shoulder joints so Free Roam can drive a
    walk / sprint cycle by pitching those pivots.
    """
    root = parent.attachNewNode("player-pedestrian")
    skin = _mat((0.82, 0.62, 0.48))
    shirt = _mat((0.18, 0.42, 0.72))
    pants = _mat((0.18, 0.2, 0.28))
    shoes = _mat((0.12, 0.1, 0.1), ambient_scale=0.5)
    hair = _mat((0.18, 0.12, 0.08))

    hip_z = 0.55
    shoulder_z = 0.92
    joints: dict[str, NodePath] = {}

    # Legs (pivot at hip so pitch swings forward/back).
    for side, x in (("left", -0.09), ("right", 0.09)):
        joint = root.attachNewNode(f"{side}-leg-joint")
        joint.setPos(x, 0.0, hip_z)
        leg = box_instance(joint, 0.12, 0.14, 0.55)
        leg.setPos(0.0, 0.0, -0.275)
        leg.setMaterial(pants, 1)
        shoe = box_instance(joint, 0.14, 0.22, 0.08)
        shoe.setPos(0.0, 0.04, -0.51)
        shoe.setMaterial(shoes, 1)
        joints[f"{side}_leg"] = joint

    # Torso
    torso = box_instance(root, 0.34, 0.2, 0.42)
    torso.setPos(0.0, 0.0, 0.78)
    torso.setMaterial(shirt, 1)
    joints["torso"] = torso

    # Arms (pivot at shoulder).
    for side, x in (("left", -0.22), ("right", 0.22)):
        joint = root.attachNewNode(f"{side}-arm-joint")
        joint.setPos(x, 0.0, shoulder_z)
        arm = box_instance(joint, 0.1, 0.12, 0.4)
        arm.setPos(0.0, 0.0, -0.2)
        arm.setMaterial(shirt, 1)
        hand = box_instance(joint, 0.09, 0.09, 0.09)
        hand.setPos(0.0, 0.0, -0.44)
        hand.setMaterial(skin, 1)
        joints[f"{side}_arm"] = joint

    # Guns on the right hand (hidden until Free Roam equip).
    # Barrel is local +Y; P=-90 aligns it with the arm's -Z (toward the hand).
    # Positive arm pitch then aims the muzzle forward (+Y on the ped).
    pistol = make_pistol(joints["right_arm"])
    pistol.setPos(0.02, 0.0, -0.42)
    pistol.setH(0.0)
    pistol.setP(-90.0)
    pistol.setR(0.0)
    shotgun = make_shotgun(joints["right_arm"])
    shotgun.setPos(0.02, 0.0, -0.42)
    shotgun.setH(0.0)
    shotgun.setP(-90.0)
    shotgun.setR(0.0)
    sniper = make_sniper(joints["right_arm"])
    sniper.setPos(0.02, 0.0, -0.42)
    sniper.setH(0.0)
    sniper.setP(-90.0)
    sniper.setR(0.0)

    # Head
    head = cylinder_instance(root, 0.12, 0.22, segments=10)
    head.setPos(0.0, 0.0, 1.12)
    head.setR(90.0)
    head.setMaterial(skin, 1)
    hair_cap = box_instance(root, 0.22, 0.22, 0.08)
    hair_cap.setPos(0.0, 0.0, 1.24)
    hair_cap.setMaterial(hair, 1)

    # Pack + canopy (hidden until a midair bailout).
    chute = root.attachNewNode("parachute")
    canopy_mat = _mat((0.92, 0.22, 0.18), ambient_scale=0.45, shininess=18.0)
    cord_mat = _mat((0.75, 0.72, 0.65), ambient_scale=0.5, shininess=8.0)
    canopy = box_instance(chute, 2.4, 2.2, 0.14)
    canopy.setPos(0.0, 0.05, 2.55)
    canopy.setMaterial(canopy_mat, 1)
    canopy_lip = box_instance(chute, 2.55, 2.35, 0.05)
    canopy_lip.setPos(0.0, 0.05, 2.46)
    canopy_lip.setMaterial(canopy_mat, 1)
    for x, y in ((-0.7, 0.5), (0.7, 0.5), (-0.7, -0.4), (0.7, -0.4)):
        cord = box_instance(chute, 0.03, 0.03, 1.15)
        cord.setPos(x * 0.55, y * 0.35, 1.85)
        cord.setMaterial(cord_mat, 1)
    chute.hide()

    root.setPythonTag("anim_joints", joints)
    root.setPythonTag("parachute", chute)
    root.setPythonTag("pistol", pistol)
    root.setPythonTag("shotgun", shotgun)
    root.setPythonTag("sniper", sniper)
    root.setPythonTag("anim_phase", 0.0)
    root.setPythonTag("anim_base_z", 0.0)
    return root


def set_parachute_visible(root: NodePath, visible: bool) -> None:
    """Show or hide the bailout canopy above the pedestrian."""
    chute = root.getPythonTag("parachute")
    if chute is None or chute.isEmpty():
        return
    if visible:
        chute.show()
    else:
        chute.hide()


def set_weapon_visible(root: NodePath, weapon_id: str | None) -> None:
    """Show the selected Free Roam gun; hide the rest when holstered."""
    pistol = root.getPythonTag("pistol")
    shotgun = root.getPythonTag("shotgun")
    sniper = root.getPythonTag("sniper")
    if pistol is not None and not pistol.isEmpty():
        if weapon_id == WEAPON_PISTOL:
            pistol.show()
        else:
            pistol.hide()
    if shotgun is not None and not shotgun.isEmpty():
        if weapon_id == WEAPON_SHOTGUN:
            shotgun.show()
        else:
            shotgun.hide()
    if sniper is not None and not sniper.isEmpty():
        if weapon_id == WEAPON_SNIPER:
            sniper.show()
        else:
            sniper.hide()


def reset_player_anim(root: NodePath, *, surface_z: float | None = None) -> None:
    """Snap limbs back to a standing pose."""
    joints = root.getPythonTag("anim_joints")
    if not joints:
        return
    for key in ("left_leg", "right_leg", "left_arm", "right_arm"):
        joints[key].setP(0.0)
        joints[key].setR(0.0)
    if "torso" in joints:
        joints["torso"].setP(0.0)
    set_parachute_visible(root, False)
    set_weapon_visible(root, None)
    root.setPythonTag("anim_phase", 0.0)
    if surface_z is not None:
        root.setPythonTag("anim_base_z", surface_z)
        root.setZ(surface_z)


def _apply_punch_pose(
    right_arm: NodePath,
    left_arm: NodePath,
    torso: NodePath | None,
    *,
    punch_t: float,
    punch_duration: float,
) -> None:
    """Wind-up then jab the right arm; slight torso twist."""
    if punch_duration <= 1e-6:
        return
    u = 1.0 - max(0.0, min(1.0, punch_t / punch_duration))
    if u < 0.4:
        blend = u / 0.4
        right_arm.setP(-50.0 * blend)
        right_arm.setR(28.0 * blend)
        left_arm.setP(18.0 * blend)
        if torso is not None:
            torso.setP(-4.0 * blend)
    else:
        blend = min(1.0, (u - 0.4) / 0.3)
        right_arm.setP(-50.0 + 155.0 * blend)
        right_arm.setR(28.0 - 36.0 * blend)
        left_arm.setP(18.0 - 8.0 * blend)
        if torso is not None:
            torso.setP(-4.0 + 10.0 * blend)


def update_player_anim(
    root: NodePath,
    dt: float,
    *,
    moving: bool,
    sprinting: bool,
    surface_z: float,
    airborne: bool = False,
    parachuting: bool = False,
    armed: bool = False,
    two_handed: bool = False,
    punch_t: float = 0.0,
    punch_duration: float = 0.36,
) -> None:
    """Advance the walk / sprint / jump / parachute limb cycle."""
    joints = root.getPythonTag("anim_joints")
    if not joints:
        return

    phase = float(root.getPythonTag("anim_phase") or 0.0)
    left_leg = joints["left_leg"]
    right_leg = joints["right_leg"]
    left_arm = joints["left_arm"]
    right_arm = joints["right_arm"]
    torso = joints.get("torso")
    punching = punch_t > 0.0 and not armed and not parachuting

    if parachuting:
        set_parachute_visible(root, True)
        # Hang from the risers: arms up, legs soft, slight sway.
        phase += dt * 3.0
        sway = math.sin(phase) * 6.0
        left_leg.setP(-12.0 + sway)
        right_leg.setP(-18.0 - sway)
        left_arm.setP(-125.0)
        right_arm.setP(-125.0)
        left_arm.setR(-18.0)
        right_arm.setR(18.0)
        if torso is not None:
            torso.setP(4.0 + math.sin(phase * 0.7) * 2.0)
        root.setZ(surface_z)
    elif airborne:
        set_parachute_visible(root, False)
        # Tucked legs / open arms while in the air.
        left_leg.setP(-38.0)
        right_leg.setP(-22.0)
        if armed:
            # Positive pitch swings the limb forward (same as the walk cycle).
            right_arm.setP(95.0)
            right_arm.setR(-8.0)
            if two_handed:
                left_arm.setP(82.0)
                left_arm.setR(16.0)
            else:
                left_arm.setP(48.0)
                left_arm.setR(0.0)
        else:
            left_arm.setP(48.0)
            left_arm.setR(0.0)
            right_arm.setP(-42.0)
            right_arm.setR(0.0)
        if torso is not None:
            torso.setP(-10.0)
        root.setZ(surface_z)
    elif moving:
        set_parachute_visible(root, False)
        cadence = 14.0 if sprinting else 9.5
        phase += dt * cadence * math.tau
        swing = _SPRINT_SWING if sprinting else _WALK_SWING
        leg_p = math.sin(phase) * swing
        arm_p = -leg_p * _WALK_ARM_SCALE
        left_leg.setP(leg_p)
        right_leg.setP(-leg_p)
        if armed:
            right_arm.setP(95.0)
            right_arm.setR(-8.0)
            if two_handed:
                left_arm.setP(82.0)
                left_arm.setR(16.0)
            else:
                left_arm.setP(arm_p)
                left_arm.setR(0.0)
        else:
            left_arm.setP(arm_p)
            left_arm.setR(0.0)
            right_arm.setP(-arm_p)
            right_arm.setR(0.0)
        if torso is not None:
            lean = -6.0 if sprinting else -2.5
            torso.setP(lean + math.sin(phase * 2.0) * 1.5)
        bob = abs(math.sin(phase)) * (0.06 if sprinting else 0.035)
        root.setZ(surface_z + bob)
    else:
        set_parachute_visible(root, False)
        # Ease limbs toward rest; soft idle bob so the figure still feels alive.
        ease = min(1.0, dt * 10.0)
        for joint in (left_leg, right_leg):
            joint.setP(joint.getP() * (1.0 - ease))
        if armed:
            right_arm.setP(95.0)
            right_arm.setR(-8.0)
            if two_handed:
                left_arm.setP(82.0)
                left_arm.setR(16.0)
            else:
                left_arm.setP(left_arm.getP() * (1.0 - ease))
                left_arm.setR(0.0)
        else:
            left_arm.setP(left_arm.getP() * (1.0 - ease))
            left_arm.setR(0.0)
            right_arm.setP(right_arm.getP() * (1.0 - ease))
            right_arm.setR(0.0)
        if torso is not None:
            torso.setP(torso.getP() * (1.0 - ease))
        phase += dt * 2.4
        root.setZ(surface_z + math.sin(phase) * _IDLE_BOB)

    if punching:
        _apply_punch_pose(
            right_arm,
            left_arm,
            torso,
            punch_t=punch_t,
            punch_duration=punch_duration,
        )

    root.setPythonTag("anim_phase", phase)
    root.setPythonTag("anim_base_z", surface_z)
