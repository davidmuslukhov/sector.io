"""Procedural fare passengers: curb wait, hop-in, hop-out, thanks."""

from __future__ import annotations

import math
import random

from panda3d.core import Material, NodePath, Point3, TextNode, Vec3

from city.car import CAR_MESH_SCALE
from city.mesh import box_instance, cylinder_instance

_CURB_OFFSET = 2.2 * CAR_MESH_SCALE
_BOARD_SECONDS = 0.4
_ALIGHT_SECONDS = 0.4
_THANKS_SECONDS = 1.2

# Rear-door hop target in taxi local space (+Y forward).
_DOOR_LOCAL = Vec3(0.45 * CAR_MESH_SCALE, -0.22 * CAR_MESH_SCALE, 0.0)

_SHIRT_COLORS: tuple[tuple[float, float, float], ...] = (
    (0.85, 0.25, 0.22),
    (0.2, 0.45, 0.75),
    (0.2, 0.62, 0.38),
    (0.9, 0.55, 0.15),
    (0.55, 0.3, 0.65),
)
_PANTS_COLORS: tuple[tuple[float, float, float], ...] = (
    (0.18, 0.22, 0.35),
    (0.25, 0.25, 0.28),
    (0.35, 0.28, 0.2),
)
_SKIN_TONES: tuple[tuple[float, float, float], ...] = (
    (0.92, 0.74, 0.58),
    (0.55, 0.38, 0.28),
)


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


def make_passenger(
    parent: NodePath,
    *,
    shirt: tuple[float, float, float],
    pants: tuple[float, float, float],
    skin: tuple[float, float, float],
) -> NodePath:
    """Low-poly pedestrian; sized like the Free Roam player. Feet on Z=0."""
    root = parent.attachNewNode("passenger")
    shirt_m = _mat(shirt)
    pants_m = _mat(pants, ambient_scale=0.35, shininess=8.0)
    skin_m = _mat(skin, ambient_scale=0.45, specular=(0.08, 0.08, 0.08), shininess=10.0)
    shoe_m = _mat((0.12, 0.1, 0.09), ambient_scale=0.5, shininess=6.0)
    hair_m = _mat((0.15, 0.1, 0.08), ambient_scale=0.4, shininess=8.0)

    # Legs (player-matched proportions).
    for x in (-0.09, 0.09):
        leg = box_instance(root, 0.12, 0.14, 0.55)
        leg.setPos(x, 0.0, 0.275)
        leg.setMaterial(pants_m, 1)
        shoe = box_instance(root, 0.14, 0.22, 0.08)
        shoe.setPos(x, 0.04, 0.04)
        shoe.setMaterial(shoe_m, 1)

    # Pelvis + torso
    pelvis = box_instance(root, 0.32, 0.18, 0.16)
    pelvis.setPos(0.0, 0.0, 0.48)
    pelvis.setMaterial(pants_m, 1)

    torso = box_instance(root, 0.34, 0.2, 0.42)
    torso.setPos(0.0, 0.0, 0.78)
    torso.setMaterial(shirt_m, 1)

    # Arms
    for x in (-0.22, 0.22):
        arm = box_instance(root, 0.1, 0.12, 0.4)
        arm.setPos(x, 0.0, 0.72)
        arm.setMaterial(shirt_m, 1)
        hand = box_instance(root, 0.09, 0.09, 0.09)
        hand.setPos(x, 0.0, 0.48)
        hand.setMaterial(skin_m, 1)

    # Head
    head = cylinder_instance(root, 0.12, 0.22, segments=12)
    head.setPos(0.0, 0.0, 1.12)
    head.setR(90.0)
    head.setMaterial(skin_m, 1)

    hair = box_instance(root, 0.22, 0.22, 0.08)
    hair.setPos(0.0, 0.0, 1.24)
    hair.setMaterial(hair_m, 1)

    return root


def _door_world_pos(taxi_np: NodePath) -> Vec3:
    """Parent-space position of the taxi rear-door hop target."""
    parent = taxi_np.getParent()
    if parent.isEmpty():
        return taxi_np.getPos() + _DOOR_LOCAL
    pt = parent.getRelativePoint(
        taxi_np, Point3(_DOOR_LOCAL.x, _DOOR_LOCAL.y, _DOOR_LOCAL.z)
    )
    return Vec3(pt.x, pt.y, pt.z)


def _look_heading(from_pos: Vec3, to_pos: Vec3) -> float:
    """Panda heading (degrees) so local +Y faces toward ``to_pos``."""
    dx = to_pos.x - from_pos.x
    dy = to_pos.y - from_pos.y
    if dx * dx + dy * dy < 1e-8:
        return 0.0
    return math.degrees(math.atan2(-dx, dy))


class PassengerActor:
    """One reusable fare passenger driven by the pickup/dropoff state machine."""

    def __init__(self, parent: NodePath) -> None:
        self._holder = parent.attachNewNode("passenger-actor")
        self._figure: NodePath | None = None
        self._thanks_np: NodePath | None = None
        self._state = "hidden"
        self._zone_pos = Vec3(0, 0, 0)
        self._curb_pos = Vec3(0, 0, 0)
        self._anim_t = 0.0
        self._anim_from = Vec3(0, 0, 0)
        self._anim_to = Vec3(0, 0, 0)
        self._idle_phase = 0.0
        self._base_z = 0.0
        self._holder.hide()

    @property
    def state(self) -> str:
        return self._state

    def clear(self) -> None:
        """Remove the figure and return to hidden."""
        self._clear_thanks()
        if self._figure is not None:
            self._figure.removeNode()
            self._figure = None
        self._state = "hidden"
        self._anim_t = 0.0
        self._holder.hide()

    def spawn_waiting(self, zone_pos: Vec3) -> None:
        """Place a fresh pedestrian beside the pickup pad."""
        self.clear()
        self._zone_pos = Vec3(zone_pos)
        # Stand off the intersection center toward +X/+Y curb.
        self._curb_pos = Vec3(
            zone_pos.x + _CURB_OFFSET * 0.707,
            zone_pos.y + _CURB_OFFSET * 0.707,
            zone_pos.z,
        )
        self._base_z = zone_pos.z
        self._figure = make_passenger(
            self._holder,
            shirt=random.choice(_SHIRT_COLORS),
            pants=random.choice(_PANTS_COLORS),
            skin=random.choice(_SKIN_TONES),
        )
        self._holder.setPos(self._curb_pos)
        self._holder.setH(_look_heading(self._curb_pos, self._zone_pos))
        self._holder.setZ(self._base_z)
        self._idle_phase = random.random() * math.tau
        self._state = "waiting"
        self._holder.show()

    def begin_board(self, taxi_np: NodePath) -> None:
        """Start hop-in toward the taxi rear door (visual only)."""
        if self._figure is None or self._state not in ("waiting", "boarding"):
            return
        self._clear_thanks()
        self._anim_from = self._holder.getPos()
        self._anim_to = _door_world_pos(taxi_np)
        self._anim_to.z = self._base_z
        self._anim_t = 0.0
        self._state = "boarding"
        self._holder.show()

    def begin_alight(self, taxi_np: NodePath, drop_pos: Vec3) -> None:
        """Hop out from the taxi rear door to the drop-off curb, then Thanks!."""
        self._clear_thanks()
        self._zone_pos = Vec3(drop_pos)
        self._curb_pos = Vec3(
            drop_pos.x + _CURB_OFFSET * 0.707,
            drop_pos.y + _CURB_OFFSET * 0.707,
            drop_pos.z,
        )
        self._base_z = drop_pos.z
        if self._figure is None:
            self._figure = make_passenger(
                self._holder,
                shirt=random.choice(_SHIRT_COLORS),
                pants=random.choice(_PANTS_COLORS),
                skin=random.choice(_SKIN_TONES),
            )
        door = _door_world_pos(taxi_np)
        door.z = self._base_z
        self._anim_from = Vec3(door)
        self._anim_to = Vec3(self._curb_pos)
        self._anim_t = 0.0
        self._state = "alighting"
        self._holder.setPos(self._anim_from)
        self._holder.setH(_look_heading(self._anim_from, self._anim_to))
        self._holder.show()

    def update(self, dt: float, taxi_np: NodePath) -> None:
        if self._state == "hidden" or self._figure is None:
            return

        if self._state == "waiting":
            self._idle_phase += dt * 3.2
            bob = math.sin(self._idle_phase) * 0.035
            self._holder.setZ(self._base_z + bob)
            # Mild arm-wave: rock heading a touch so they read as alive.
            facing = _look_heading(self._holder.getPos(), self._zone_pos)
            self._holder.setH(facing + math.sin(self._idle_phase * 0.7) * 8.0)
            return

        if self._state == "boarding":
            self._anim_to = _door_world_pos(taxi_np)
            self._anim_to.z = self._base_z
            self._anim_t = min(1.0, self._anim_t + dt / _BOARD_SECONDS)
            t = self._smooth(self._anim_t)
            pos = self._anim_from * (1.0 - t) + self._anim_to * t
            # Arc hop.
            pos.z = self._base_z + math.sin(t * math.pi) * 0.35
            self._holder.setPos(pos)
            self._holder.setH(_look_heading(self._anim_from, self._anim_to))
            if self._anim_t >= 1.0:
                self._state = "riding"
                self._holder.hide()
            return

        if self._state == "riding":
            self._holder.hide()
            return

        if self._state == "alighting":
            self._anim_t = min(1.0, self._anim_t + dt / _ALIGHT_SECONDS)
            t = self._smooth(self._anim_t)
            pos = self._anim_from * (1.0 - t) + self._anim_to * t
            pos.z = self._base_z + math.sin(t * math.pi) * 0.35
            self._holder.setPos(pos)
            self._holder.setH(_look_heading(self._anim_from, self._anim_to))
            if self._anim_t >= 1.0:
                self._holder.setPos(self._curb_pos)
                self._holder.setH(_look_heading(self._curb_pos, self._zone_pos))
                self._start_thanks()
                self._state = "thanks"
                self._anim_t = 0.0
            return

        if self._state == "thanks":
            self._anim_t += dt
            # Soft bob while saying thanks.
            bob = math.sin(self._anim_t * 6.0) * 0.02
            self._holder.setZ(self._base_z + bob)
            if self._anim_t >= _THANKS_SECONDS:
                self.clear()

    @staticmethod
    def _smooth(t: float) -> float:
        # Smoothstep ease-in-out.
        return t * t * (3.0 - 2.0 * t)

    def _start_thanks(self) -> None:
        self._clear_thanks()
        tn = TextNode("passenger-thanks")
        tn.setText("Thanks!")
        tn.setAlign(TextNode.ACenter)
        tn.setTextColor(1.0, 0.95, 0.35, 1.0)
        tn.setShadow(0.04, 0.04)
        tn.setShadowColor(0.05, 0.05, 0.08, 0.85)
        np = self._holder.attachNewNode(tn)
        np.setScale(0.45)
        np.setPos(0.0, 0.0, 1.35)
        np.setBillboardPointEye()
        np.setLightOff(1)
        self._thanks_np = np

    def _clear_thanks(self) -> None:
        if self._thanks_np is not None:
            self._thanks_np.removeNode()
            self._thanks_np = None
