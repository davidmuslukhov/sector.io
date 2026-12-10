"""Working traffic signals at major arterial intersections."""

from __future__ import annotations

from dataclasses import dataclass, field

from panda3d.core import Material, NodePath

from city.mesh import box_instance

# Phase timing (seconds).
_NS_GREEN = 8.0
_YELLOW = 2.0
_ALL_RED = 1.0
_EW_GREEN = 8.0
_CYCLE = _NS_GREEN + _YELLOW + _ALL_RED + _EW_GREEN + _YELLOW + _ALL_RED

_POLE = (0.22, 0.22, 0.24)
_HOUSING = (0.12, 0.12, 0.13)


def _mat(
    rgb: tuple[float, float, float],
    *,
    emission: tuple[float, float, float] | None = None,
    shininess: float = 20.0,
) -> Material:
    material = Material()
    r, g, b = rgb
    material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((0.15, 0.15, 0.15, 1))
    material.setShininess(shininess)
    if emission is not None:
        material.setEmission((*emission, 1))
    else:
        material.setEmission((0, 0, 0, 1))
    return material


_POLE_MAT = _mat(_POLE, shininess=8)
_HOUSING_MAT = _mat(_HOUSING, shininess=12)
_RED_ON = _mat((0.55, 0.05, 0.04), emission=(0.95, 0.08, 0.05))
_RED_OFF = _mat((0.18, 0.05, 0.04))
_YEL_ON = _mat((0.55, 0.4, 0.05), emission=(0.95, 0.75, 0.08))
_YEL_OFF = _mat((0.2, 0.14, 0.04))
_GRN_ON = _mat((0.05, 0.45, 0.12), emission=(0.08, 0.95, 0.2))
_GRN_OFF = _mat((0.04, 0.16, 0.06))


@dataclass
class SignalHead:
    """One 3-lamp head facing an approach; axis is ``\"ns\"`` or ``\"ew\"``."""

    red: NodePath
    yellow: NodePath
    green: NodePath
    axis: str


@dataclass
class TrafficLightSystem:
    heads: list[SignalHead] = field(default_factory=list)
    _phase: str = ""

    def update(self, time_s: float) -> None:
        phase = _phase_at(time_s)
        if phase == self._phase:
            return
        self._phase = phase
        ns_state, ew_state = _states_for_phase(phase)
        for head in self.heads:
            state = ns_state if head.axis == "ns" else ew_state
            _apply_state(head, state)


def _phase_at(time_s: float) -> str:
    t = time_s % _CYCLE
    if t < _NS_GREEN:
        return "ns_green"
    t -= _NS_GREEN
    if t < _YELLOW:
        return "ns_yellow"
    t -= _YELLOW
    if t < _ALL_RED:
        return "all_red_a"
    t -= _ALL_RED
    if t < _EW_GREEN:
        return "ew_green"
    t -= _EW_GREEN
    if t < _YELLOW:
        return "ew_yellow"
    return "all_red_b"


def _states_for_phase(phase: str) -> tuple[str, str]:
    if phase == "ns_green":
        return "green", "red"
    if phase == "ns_yellow":
        return "yellow", "red"
    if phase == "ew_green":
        return "red", "green"
    if phase == "ew_yellow":
        return "red", "yellow"
    return "red", "red"


def _apply_state(head: SignalHead, state: str) -> None:
    head.red.setMaterial(_RED_ON if state == "red" else _RED_OFF, 1)
    head.yellow.setMaterial(_YEL_ON if state == "yellow" else _YEL_OFF, 1)
    head.green.setMaterial(_GRN_ON if state == "green" else _GRN_OFF, 1)


def build_traffic_lights(
    parent: NodePath,
    *,
    arterial_x: float,
    arterial_y: float,
    arterial_half_w: float,
    highway_half: float,
    highway_half_w: float,
    surface_z: float,
) -> tuple[NodePath, TrafficLightSystem]:
    """Signals at the arterial cross and the four highway junctions."""
    root = parent.attachNewNode("traffic-lights")
    system = TrafficLightSystem()

    # Main downtown / city crossroads.
    _add_cross(
        root,
        system,
        arterial_x,
        arterial_y,
        arterial_half_w,
        arterial_half_w,
        surface_z,
    )

    # Arterial × highway ring (four T / cross junctions).
    _add_cross(
        root,
        system,
        arterial_x,
        highway_half,
        arterial_half_w,
        highway_half_w,
        surface_z,
    )
    _add_cross(
        root,
        system,
        arterial_x,
        -highway_half,
        arterial_half_w,
        highway_half_w,
        surface_z,
    )
    _add_cross(
        root,
        system,
        highway_half,
        arterial_y,
        highway_half_w,
        arterial_half_w,
        surface_z,
    )
    _add_cross(
        root,
        system,
        -highway_half,
        arterial_y,
        highway_half_w,
        arterial_half_w,
        surface_z,
    )

    system.update(0.0)
    return root, system


def _add_cross(
    parent: NodePath,
    system: TrafficLightSystem,
    cx: float,
    cy: float,
    half_x: float,
    half_y: float,
    surface_z: float,
) -> None:
    """Four corner poles; each faces one approach."""
    # Corner inset from the asphalt edge.
    ox = half_x + 1.1
    oy = half_y + 1.1
    # (pole_x, pole_y, face_heading_deg, axis)
    # Heading: direction the lamps point (toward oncoming traffic).
    # Lamps point toward oncoming traffic (local +Y after heading).
    corners = (
        (cx + ox, cy + oy, 0.0, "ns"),  # NE — faces north (southbound)
        (cx - ox, cy - oy, 180.0, "ns"),  # SW — faces south (northbound)
        (cx + ox, cy - oy, -90.0, "ew"),  # SE — faces east (westbound)
        (cx - ox, cy + oy, 90.0, "ew"),  # NW — faces west (eastbound)
    )
    for px, py, heading, axis in corners:
        system.heads.append(_signal_pole(parent, px, py, surface_z, heading, axis))


def _signal_pole(
    parent: NodePath,
    x: float,
    y: float,
    surface_z: float,
    heading: float,
    axis: str,
) -> SignalHead:
    """Vertical pole + housing with red/yellow/green lamps facing ``heading``."""
    root = parent.attachNewNode("signal")
    root.setPos(x, y, 0.0)
    root.setH(heading)

    # Static hardware is flattened; lamps stay separate so phase swaps work.
    static = root.attachNewNode("static")
    pole_h = 4.2
    pole = box_instance(static, 0.18, 0.18, pole_h, bottom=False)
    pole.setPos(0.0, 0.0, surface_z + pole_h * 0.5)
    pole.setMaterial(_POLE_MAT, 1)

    # Short arm toward the roadway (local +Y after heading).
    arm = box_instance(static, 0.12, 1.1, 0.12, bottom=False)
    arm.setPos(0.0, 0.55, surface_z + pole_h - 0.15)
    arm.setMaterial(_POLE_MAT, 1)

    housing = box_instance(static, 0.45, 0.35, 1.35, bottom=False)
    housing.setPos(0.0, 1.15, surface_z + pole_h - 0.2)
    housing.setMaterial(_HOUSING_MAT, 1)
    static.flattenStrong()

    # Lamps on the face toward oncoming traffic.
    lamp_y = 1.35
    red = box_instance(root, 0.28, 0.12, 0.28, bottom=False)
    red.setPos(0.0, lamp_y, surface_z + pole_h + 0.25)
    yellow = box_instance(root, 0.28, 0.12, 0.28, bottom=False)
    yellow.setPos(0.0, lamp_y, surface_z + pole_h - 0.15)
    green = box_instance(root, 0.28, 0.12, 0.28, bottom=False)
    green.setPos(0.0, lamp_y, surface_z + pole_h - 0.55)

    head = SignalHead(red=red, yellow=yellow, green=green, axis=axis)
    _apply_state(head, "red")
    return head
