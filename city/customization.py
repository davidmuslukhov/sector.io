"""Player-car look presets, persistence, and the Garage showroom."""

from __future__ import annotations

import colorsys
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal

from direct.gui.DirectGui import DirectButton, DirectFrame, DirectLabel
from panda3d.core import (
    AmbientLight,
    DirectionalLight,
    Material,
    NodePath,
    TextNode,
)

from city.mesh import box_instance
from city.trails import TRAIL_LENGTH_IDS, TRAIL_LENGTHS, TRAIL_STYLE_IDS, TRAIL_STYLES, trail_style_label

if TYPE_CHECKING:
    from direct.showbase.ShowBase import ShowBase

_LOOK_PATH = Path.home() / ".crazy_taxi_car_look"
_SLOTS_PATH = Path.home() / ".crazy_taxi_car_slots"

DEFAULT_BODY = (0.95, 0.82, 0.12)
DEFAULT_STRIPE = (0.92, 0.93, 0.95)
DEFAULT_UNDERGLOW = (0.35, 0.75, 1.0)
DEFAULT_GLASS = (0.18, 0.28, 0.38)
DEFAULT_LAMP = (0.98, 0.95, 0.55)
DEFAULT_TRAIL = (0.35, 0.75, 1.0)

SLOT_COUNT = 4

NextMode = Literal["taxi", "race"] | None
LightingMode = Literal["day", "night", "neon"]

BODY_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("Taxi Yellow", (0.95, 0.82, 0.12)),
    ("Hot Rod", (0.82, 0.08, 0.06)),
    ("Midnight", (0.06, 0.08, 0.14)),
    ("Pearl White", (0.92, 0.93, 0.95)),
    ("Ocean Blue", (0.12, 0.32, 0.72)),
    ("Neon Green", (0.28, 0.92, 0.22)),
    ("Sunset Orange", (0.95, 0.42, 0.08)),
    ("Royal Purple", (0.42, 0.12, 0.62)),
    ("Candy Pink", (0.95, 0.35, 0.55)),
    ("Forest", (0.12, 0.38, 0.18)),
]

STRIPE_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("White", (0.92, 0.93, 0.95)),
    ("Black", (0.08, 0.08, 0.1)),
    ("Gold", (0.85, 0.68, 0.18)),
    ("Red", (0.85, 0.12, 0.1)),
    ("Cyan", (0.2, 0.85, 0.9)),
    ("Taxi Yellow", (0.95, 0.82, 0.12)),
]

UNDERGLOW_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("Ice Blue", (0.35, 0.75, 1.0)),
    ("Neon Pink", (0.95, 0.2, 0.65)),
    ("Lime", (0.35, 0.95, 0.2)),
    ("Purple", (0.55, 0.2, 0.95)),
    ("Amber", (0.95, 0.55, 0.1)),
    ("White", (0.9, 0.92, 1.0)),
]

GLASS_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("Clear", (0.18, 0.28, 0.38)),
    ("Smoke", (0.08, 0.09, 0.1)),
    ("Blue", (0.1, 0.22, 0.45)),
    ("Green", (0.1, 0.28, 0.18)),
    ("Gold", (0.35, 0.28, 0.12)),
]

LAMP_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("Taxi", (0.98, 0.95, 0.55)),
    ("White", (0.95, 0.95, 0.98)),
    ("Red", (0.95, 0.15, 0.1)),
    ("Blue", (0.25, 0.45, 0.95)),
    ("Pink", (0.95, 0.35, 0.7)),
]

TRAIL_PRESETS: list[tuple[str, tuple[float, float, float]]] = [
    ("Ice", (0.35, 0.75, 1.0)),
    ("Pink", (0.95, 0.2, 0.65)),
    ("Lime", (0.35, 0.95, 0.2)),
    ("Gold", (0.95, 0.72, 0.18)),
    ("Red", (0.95, 0.18, 0.12)),
    ("White", (0.92, 0.94, 1.0)),
    ("Purple", (0.62, 0.28, 0.95)),
]

RIM_PRESETS: list[tuple[str, tuple[float, float, float], tuple[float, float, float], float]] = [
    ("Chrome", (0.55, 0.55, 0.58), (0.45, 0.45, 0.48), 48.0),
    ("Gunmetal", (0.22, 0.23, 0.26), (0.28, 0.28, 0.3), 36.0),
    ("Gold", (0.78, 0.62, 0.22), (0.55, 0.45, 0.2), 55.0),
]

LIGHTING_MODES: list[tuple[LightingMode, str]] = [
    ("day", "Day"),
    ("night", "Night"),
    ("neon", "Neon"),
]


@dataclass
class CarLook:
    """Saved visual options for the shared player taxi."""

    body: tuple[float, float, float] = DEFAULT_BODY
    stripe_enabled: bool = False
    stripe: tuple[float, float, float] = DEFAULT_STRIPE
    roof_lamp: bool = True
    rim: str = "Chrome"
    underglow_enabled: bool = False
    underglow: tuple[float, float, float] = DEFAULT_UNDERGLOW
    glass: tuple[float, float, float] = DEFAULT_GLASS
    lamp_color: tuple[float, float, float] = DEFAULT_LAMP
    trail_style: str = "off"
    trail: tuple[float, float, float] = DEFAULT_TRAIL
    trail_length: str = "medium"

    def copy(self) -> CarLook:
        return CarLook(
            body=tuple(self.body),  # type: ignore[arg-type]
            stripe_enabled=self.stripe_enabled,
            stripe=tuple(self.stripe),  # type: ignore[arg-type]
            roof_lamp=self.roof_lamp,
            rim=self.rim,
            underglow_enabled=self.underglow_enabled,
            underglow=tuple(self.underglow),  # type: ignore[arg-type]
            glass=tuple(self.glass),  # type: ignore[arg-type]
            lamp_color=tuple(self.lamp_color),  # type: ignore[arg-type]
            trail_style=self.trail_style,
            trail=tuple(self.trail),  # type: ignore[arg-type]
            trail_length=self.trail_length,
        )


def default_car_look() -> CarLook:
    return CarLook()


def _make_liveries() -> list[tuple[str, CarLook]]:
    return [
        ("Classic Cab", default_car_look()),
        (
            "Ghost",
            CarLook(
                body=(0.92, 0.93, 0.95),
                stripe_enabled=False,
                roof_lamp=False,
                rim="Gunmetal",
                underglow_enabled=False,
                glass=(0.08, 0.09, 0.1),
                lamp_color=DEFAULT_LAMP,
                trail_style="smoke",
                trail=(0.85, 0.88, 0.92),
                trail_length="medium",
            ),
        ),
        (
            "Neon Racer",
            CarLook(
                body=(0.06, 0.08, 0.14),
                stripe_enabled=True,
                stripe=(0.28, 0.92, 0.22),
                roof_lamp=False,
                rim="Chrome",
                underglow_enabled=True,
                underglow=(0.35, 0.95, 0.2),
                glass=(0.1, 0.22, 0.45),
                lamp_color=DEFAULT_LAMP,
                trail_style="neon",
                trail=(0.35, 0.95, 0.2),
                trail_length="long",
            ),
        ),
        (
            "Hot Rod",
            CarLook(
                body=(0.82, 0.08, 0.06),
                stripe_enabled=True,
                stripe=(0.08, 0.08, 0.1),
                roof_lamp=True,
                rim="Gold",
                underglow_enabled=False,
                glass=DEFAULT_GLASS,
                lamp_color=(0.95, 0.15, 0.1),
                trail_style="fire",
                trail=(0.95, 0.42, 0.08),
                trail_length="medium",
            ),
        ),
        (
            "Midnight Heat",
            CarLook(
                body=(0.06, 0.08, 0.14),
                stripe_enabled=True,
                stripe=(0.95, 0.2, 0.65),
                roof_lamp=False,
                rim="Gunmetal",
                underglow_enabled=True,
                underglow=(0.95, 0.2, 0.65),
                glass=(0.08, 0.09, 0.1),
                lamp_color=(0.95, 0.35, 0.7),
                trail_style="dual",
                trail=(0.95, 0.2, 0.65),
                trail_length="long",
            ),
        ),
    ]


LIVERIES: list[tuple[str, CarLook]] = _make_liveries()


@dataclass
class LookSlot:
    name: str
    look: CarLook | None = None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _rgb_tuple(value: object, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return fallback
    try:
        return (_clamp01(value[0]), _clamp01(value[1]), _clamp01(value[2]))
    except (TypeError, ValueError):
        return fallback


def car_look_from_dict(raw: object) -> CarLook:
    if not isinstance(raw, dict):
        return default_car_look()
    rim = raw.get("rim", "Chrome")
    if not isinstance(rim, str) or rim not in {name for name, *_ in RIM_PRESETS}:
        rim = "Chrome"
    trail_style = raw.get("trail_style", "off")
    if not isinstance(trail_style, str) or trail_style not in TRAIL_STYLE_IDS:
        trail_style = "off"
    trail_length = raw.get("trail_length", "medium")
    if not isinstance(trail_length, str) or trail_length not in TRAIL_LENGTH_IDS:
        trail_length = "medium"
    return CarLook(
        body=_rgb_tuple(raw.get("body"), DEFAULT_BODY),
        stripe_enabled=bool(raw.get("stripe_enabled", False)),
        stripe=_rgb_tuple(raw.get("stripe"), DEFAULT_STRIPE),
        roof_lamp=bool(raw.get("roof_lamp", True)),
        rim=rim,
        underglow_enabled=bool(raw.get("underglow_enabled", False)),
        underglow=_rgb_tuple(raw.get("underglow"), DEFAULT_UNDERGLOW),
        glass=_rgb_tuple(raw.get("glass"), DEFAULT_GLASS),
        lamp_color=_rgb_tuple(raw.get("lamp_color"), DEFAULT_LAMP),
        trail_style=trail_style,
        trail=_rgb_tuple(raw.get("trail"), DEFAULT_TRAIL),
        trail_length=trail_length,
    )


def load_car_look(path: Path = _LOOK_PATH) -> CarLook:
    """Load a saved look from the home directory, or return defaults."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return default_car_look()
    return car_look_from_dict(raw)


def save_car_look(look: CarLook, path: Path = _LOOK_PATH) -> None:
    try:
        path.write_text(json.dumps(asdict(look), indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def default_slots() -> list[LookSlot]:
    return [LookSlot(name=f"Slot {i + 1}", look=None) for i in range(SLOT_COUNT)]


def load_slots(path: Path = _SLOTS_PATH) -> list[LookSlot]:
    slots = default_slots()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return slots
    if not isinstance(raw, list):
        return slots
    for i, entry in enumerate(raw[:SLOT_COUNT]):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name", f"Slot {i + 1}")
        if not isinstance(name, str) or not name.strip():
            name = f"Slot {i + 1}"
        look_raw = entry.get("look")
        look = car_look_from_dict(look_raw) if look_raw else None
        slots[i] = LookSlot(name=name.strip()[:18], look=look)
    return slots


def save_slots(slots: list[LookSlot], path: Path = _SLOTS_PATH) -> None:
    payload = []
    for slot in slots[:SLOT_COUNT]:
        payload.append(
            {
                "name": slot.name,
                "look": asdict(slot.look) if slot.look is not None else None,
            }
        )
    try:
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _set_paint_rgb(material: Material, rgb: tuple[float, float, float], *, ambient_scale: float = 0.35) -> None:
    r, g, b = rgb
    material.setAmbient((r * ambient_scale, g * ambient_scale, b * ambient_scale, 1))
    material.setDiffuse((r, g, b, 1))


def _set_rim_finish(material: Material, rim_name: str) -> None:
    for name, diffuse, specular, shininess in RIM_PRESETS:
        if name == rim_name:
            r, g, b = diffuse
            material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
            material.setDiffuse((r, g, b, 1))
            material.setSpecular((*specular, 1))
            material.setShininess(shininess)
            return
    _set_rim_finish(material, "Chrome")


def _set_underglow(material: Material, rgb: tuple[float, float, float]) -> None:
    r, g, b = rgb
    material.setAmbient((r * 0.2, g * 0.2, b * 0.2, 1))
    material.setDiffuse((r * 0.55, g * 0.55, b * 0.55, 1))
    material.setSpecular((0, 0, 0, 1))
    material.setShininess(1)
    material.setEmission((r * 0.85, g * 0.85, b * 0.85, 1))


def _set_glass(material: Material, rgb: tuple[float, float, float]) -> None:
    r, g, b = rgb
    material.setAmbient((r * 0.4, g * 0.4, b * 0.4, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((0.55, 0.6, 0.65, 1))
    material.setShininess(90)


def _set_lamp_color(material: Material, rgb: tuple[float, float, float]) -> None:
    r, g, b = rgb
    material.setAmbient((r * 0.35, g * 0.35, b * 0.35, 1))
    material.setDiffuse((r, g, b, 1))
    material.setSpecular((0.5, 0.5, 0.35, 1))
    material.setShininess(40)
    material.setEmission((r * 0.55, g * 0.5, b * 0.4, 1))


def apply_car_look(car: NodePath, look: CarLook) -> None:
    """Mutate tagged materials / visibility on a player-car root."""
    paint = car.getPythonTag("paint_material")
    if paint is not None:
        _set_paint_rgb(paint, look.body)

    stripe_mat = car.getPythonTag("stripe_material")
    if stripe_mat is not None:
        _set_paint_rgb(stripe_mat, look.stripe)

    stripe_nodes = car.getPythonTag("stripe_nodes") or []
    for node in stripe_nodes:
        if look.stripe_enabled:
            node.show()
        else:
            node.hide()

    lamp = car.getPythonTag("taxi_lamp_node")
    if lamp is not None:
        if look.roof_lamp:
            lamp.show()
        else:
            lamp.hide()

    lamp_mat = car.getPythonTag("taxi_lamp_material")
    if lamp_mat is not None:
        _set_lamp_color(lamp_mat, look.lamp_color)

    glass_mat = car.getPythonTag("glass_material")
    if glass_mat is not None:
        _set_glass(glass_mat, look.glass)

    rim_mat = car.getPythonTag("rim_material")
    if rim_mat is not None:
        _set_rim_finish(rim_mat, look.rim)

    glow_mat = car.getPythonTag("underglow_material")
    if glow_mat is not None:
        _set_underglow(glow_mat, look.underglow)

    glow_node = car.getPythonTag("underglow_node")
    if glow_node is not None:
        if look.underglow_enabled:
            glow_node.show()
            glow_node.setColorScale(1, 1, 1, 0.85)
        else:
            glow_node.hide()
            glow_node.setColorScale(1, 1, 1, 0.0)


def body_preset_name(rgb: tuple[float, float, float]) -> str:
    for name, colour in BODY_PRESETS:
        if all(abs(a - b) < 0.02 for a, b in zip(rgb, colour)):
            return name
    return "Custom"


def _nearest_preset_name(
    rgb: tuple[float, float, float],
    presets: list[tuple[str, tuple[float, float, float]]],
) -> str:
    best_name = presets[0][0]
    best_dist = 999.0
    for name, colour in presets:
        dist = sum((a - b) ** 2 for a, b in zip(rgb, colour))
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


def shift_body_hue(rgb: tuple[float, float, float], delta: float) -> tuple[float, float, float]:
    """Rotate HSV hue while keeping a punchy cab saturation/value."""
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    if s < 0.15:
        s = 0.75
    if v < 0.25:
        v = 0.75
    h = (h + delta) % 1.0
    return colorsys.hsv_to_rgb(h, s, v)


# Showroom orbit camera (look-at is the car on the turntable).
_CAM_TARGET = (0.0, 0.1, 0.55)
_CAM_YAW0 = 36.0
_CAM_PITCH0 = 22.0
_CAM_DIST0 = 6.0
_CAM_PITCH_MIN = 6.0
_CAM_PITCH_MAX = 78.0
_CAM_DIST_MIN = 2.6
_CAM_DIST_MAX = 12.0
_CAM_ZOOM_IN = 0.9
_CAM_ZOOM_OUT = 1.0 / 0.9
_AUTO_SPIN_DEG = 22.0
_SPIN_RESUME_SEC = 2.2
# Drag only in the clear car viewport between the slim docks.
_VIEW_Y_MIN = -0.32
_VIEW_Y_MAX = 0.58

# Garage chrome — docks stay thin; swatches keep their own paint colors.
_UI_INK = (0.95, 0.94, 0.98, 1)
_UI_MUTED = (0.68, 0.66, 0.74, 1)
_UI_PANEL = (0.04, 0.04, 0.07, 0.94)
_UI_TAB = (0.22, 0.18, 0.3, 1)
_UI_TAB_ON = (0.62, 0.3, 0.88, 1)
_UI_CHIP = (0.28, 0.22, 0.4, 1)
_UI_CHIP_ON = (0.55, 0.35, 0.85, 1)
_UI_DRIVE = (0.12, 0.72, 0.28, 1)
_UI_RACE = (0.85, 0.25, 0.18, 1)
_UI_RESET = (0.55, 0.22, 0.28, 1)
_UI_SAVE = (0.15, 0.55, 0.35, 1)
_UI_CLEAR = (0.5, 0.18, 0.22, 1)
_UI_HUE = (0.42, 0.25, 0.65, 1)
_UI_LAMP_ON = (0.98, 0.9, 0.35, 1)
_UI_GLOW_ON = (0.25, 0.55, 0.95, 1)
_UI_OFF = (0.28, 0.26, 0.32, 1)


class GarageShowroom:
    """Lit turntable + DirectGUI tuner overlay for the player car."""

    def __init__(
        self,
        app: ShowBase,
        *,
        on_exit: Callable[[bool, NextMode], None] | None = None,
        on_frame: Callable[[float], None] | None = None,
    ) -> None:
        self._app = app
        self._on_exit = on_exit
        self._on_frame = on_frame
        self._look = default_car_look()
        self._original = default_car_look()
        self._slots = load_slots()
        self._category = "Paint"
        self._lighting: LightingMode = "day"
        self._open = False
        self._spin_yaw = 0.0
        self._car: NodePath | None = None
        self._car_home_parent: NodePath | None = None
        self._car_home_pos = (0.0, 0.0, 0.0)
        self._car_home_h = 0.0
        self._saved_bg: tuple[float, float, float, float] | None = None
        self._fog_was_on = False
        self._ui: DirectFrame | None = None
        self._swatch_frame: DirectFrame | None = None
        self._status_label: DirectLabel | None = None
        self._hint_label: DirectLabel | None = None
        self._category_buttons: dict[str, DirectButton] = {}
        self._lighting_buttons: dict[str, DirectButton] = {}
        self._keys = {"a": False, "d": False, "arrow_left": False, "arrow_right": False}
        self._cam_yaw = _CAM_YAW0
        self._cam_pitch = _CAM_PITCH0
        self._cam_dist = _CAM_DIST0
        self._dragging = False
        self._last_mx = 0.0
        self._last_my = 0.0
        self._spin_pause_until = 0.0

        self._root = app.render.attachNewNode("garage-showroom")
        self._root.hide()

        floor = box_instance(self._root, 9.0, 9.0, 0.08)
        floor.setPos(0.0, 0.0, -0.04)
        floor_mat = Material()
        floor_mat.setAmbient((0.04, 0.04, 0.05, 1))
        floor_mat.setDiffuse((0.1, 0.1, 0.12, 1))
        floor_mat.setSpecular((0.08, 0.08, 0.1, 1))
        floor_mat.setShininess(20)
        floor.setMaterial(floor_mat, 1)

        platform = box_instance(self._root, 3.0, 3.0, 0.1)
        platform.setPos(0.0, 0.0, 0.02)
        plat_mat = Material()
        plat_mat.setAmbient((0.08, 0.08, 0.1, 1))
        plat_mat.setDiffuse((0.22, 0.22, 0.26, 1))
        plat_mat.setSpecular((0.35, 0.35, 0.4, 1))
        plat_mat.setShininess(55)
        platform.setMaterial(plat_mat, 1)

        ring = box_instance(self._root, 3.2, 3.2, 0.04)
        ring.setPos(0.0, 0.0, 0.08)
        self._ring_mat = Material()
        self._ring_mat.setAmbient((0.15, 0.08, 0.2, 1))
        self._ring_mat.setDiffuse((0.55, 0.25, 0.7, 1))
        self._ring_mat.setSpecular((0.4, 0.25, 0.5, 1))
        self._ring_mat.setEmission((0.12, 0.04, 0.18, 1))
        self._ring_mat.setShininess(40)
        ring.setMaterial(self._ring_mat, 1)

        backdrop = box_instance(self._root, 8.0, 0.2, 4.0)
        backdrop.setPos(0.0, 3.6, 1.6)
        back_mat = Material()
        back_mat.setAmbient((0.05, 0.05, 0.07, 1))
        back_mat.setDiffuse((0.12, 0.12, 0.16, 1))
        back_mat.setSpecular((0.05, 0.05, 0.06, 1))
        back_mat.setShininess(8)
        backdrop.setMaterial(back_mat, 1)

        self._turntable = self._root.attachNewNode("garage-turntable")
        self._turntable.setPos(0.0, 0.0, 0.08)

        self._root.setLightOff(1)

        ambient = AmbientLight("garage-ambient")
        ambient.setColor((0.32, 0.32, 0.38, 1))
        self._ambient = ambient
        self._ambient_np = self._root.attachNewNode(ambient)
        self._root.setLight(self._ambient_np)

        key = DirectionalLight("garage-key")
        key.setColor((1.1, 1.02, 0.92, 1))
        self._key = key
        self._key_np = self._root.attachNewNode(key)
        self._key_np.setHpr(35, -48, 0)
        self._root.setLight(self._key_np)

        rim = DirectionalLight("garage-rim")
        rim.setColor((0.4, 0.3, 0.65, 1))
        self._rim_light = rim
        self._rim_np = self._root.attachNewNode(rim)
        self._rim_np.setHpr(-140, -25, 0)
        self._root.setLight(self._rim_np)

        fill = DirectionalLight("garage-fill")
        fill.setColor((0.28, 0.38, 0.48, 1))
        self._fill = fill
        self._fill_np = self._root.attachNewNode(fill)
        self._fill_np.setHpr(-50, -20, 0)
        self._root.setLight(self._fill_np)

    @property
    def look(self) -> CarLook:
        return self._look

    @property
    def showroom_root(self) -> NodePath:
        return self._root

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self, car: NodePath, look: CarLook) -> None:
        if self._open:
            return
        self._open = True
        self._original = look.copy()
        self._look = look.copy()
        self._slots = load_slots()
        self._category = "Paint"
        self._lighting = "day"
        self._spin_yaw = 0.0
        self._reset_camera_view()
        self._dragging = False
        self._spin_pause_until = 0.0
        self._car = car
        self._car_home_parent = car.getParent()
        self._car_home_pos = car.getPos()
        self._car_home_h = car.getH()

        car.wrtReparentTo(self._turntable)
        car.setPos(0.0, 0.0, 0.0)
        car.setH(0.0)
        car.show()
        self._turntable.setH(0.0)

        apply_car_look(car, self._look)
        self._apply_lighting_mode()

        bg = self._app.getBackgroundColor()
        self._saved_bg = (float(bg[0]), float(bg[1]), float(bg[2]), float(bg[3]))
        self._fog_was_on = self._app.render.hasFog()
        if self._fog_was_on:
            self._app.render.clearFog()
        self._root.show()
        self._build_ui()
        self._bind_controls()
        self._update_camera()
        if not self._app.taskMgr.hasTaskNamed("garage-tick"):
            self._app.taskMgr.add(self._tick, "garage-tick")

    def close(self, *, save: bool = True) -> CarLook:
        if save:
            look = self._look.copy()
            save_car_look(look)
            save_slots(self._slots)
        else:
            look = self._original.copy()
        if not self._open:
            return look

        if self._car is not None:
            apply_car_look(self._car, look)
            parent = self._car_home_parent
            if parent is not None:
                self._car.wrtReparentTo(parent)
            self._car.setPos(*self._car_home_pos)
            self._car.setH(self._car_home_h)

        self._destroy_ui()
        self._ignore_controls()
        if self._app.taskMgr.hasTaskNamed("garage-tick"):
            self._app.taskMgr.remove("garage-tick")
        if self._app.taskMgr.hasTaskNamed("garage-rebuild-ui"):
            self._app.taskMgr.remove("garage-rebuild-ui")
        self._root.hide()
        if self._saved_bg is not None:
            self._app.setBackgroundColor(*self._saved_bg)
            self._saved_bg = None
        if self._fog_was_on and hasattr(self._app, "_fog"):
            self._app.render.setFog(self._app._fog)
        self._fog_was_on = False

        self._car = None
        self._car_home_parent = None
        self._dragging = False
        self._open = False
        return look

    def _bind_controls(self) -> None:
        self._app.accept("backspace", self._request_exit, [True, None])
        self._app.accept("escape", self._request_exit, [False, None])
        self._app.accept("wheel_up", self._zoom, [_CAM_ZOOM_IN])
        self._app.accept("wheel_down", self._zoom, [_CAM_ZOOM_OUT])
        self._app.accept("mouse1", self._start_drag)
        self._app.accept("mouse1-up", self._end_drag)
        self._app.accept("r", self._reset_camera_view)
        self._app.accept("R", self._reset_camera_view)
        for key in self._keys:
            self._app.accept(key, self._set_key, [key, True])
            self._app.accept(f"{key}-up", self._set_key, [key, False])

    def _ignore_controls(self) -> None:
        self._app.ignore("backspace")
        self._app.ignore("escape")
        self._app.ignore("wheel_up")
        self._app.ignore("wheel_down")
        self._app.ignore("mouse1")
        self._app.ignore("mouse1-up")
        self._app.ignore("r")
        self._app.ignore("R")
        for key in self._keys:
            self._app.ignore(key)
            self._app.ignore(f"{key}-up")
            self._keys[key] = False

    def _set_key(self, key: str, value: bool) -> None:
        self._keys[key] = value
        if value and key in self._keys:
            self._bump_spin_pause()

    def _request_exit(self, save: bool = True, next_mode: NextMode = None) -> None:
        if self._on_exit is not None:
            self._on_exit(save, next_mode)

    def _launch(self, mode: NextMode) -> None:
        self._request_exit(True, mode)

    def _bump_spin_pause(self) -> None:
        self._spin_pause_until = self._app.clock.getFrameTime() + _SPIN_RESUME_SEC

    def _auto_spin_allowed(self) -> bool:
        if self._dragging:
            return False
        if self._keys["a"] or self._keys["d"] or self._keys["arrow_left"] or self._keys["arrow_right"]:
            return False
        return self._app.clock.getFrameTime() >= self._spin_pause_until

    def _mouse_in_view(self) -> bool:
        watcher = self._app.mouseWatcherNode
        if not watcher.hasMouse():
            return False
        return _VIEW_Y_MIN <= watcher.getMouseY() <= _VIEW_Y_MAX

    def _start_drag(self) -> None:
        if not self._open or not self._mouse_in_view():
            return
        watcher = self._app.mouseWatcherNode
        self._dragging = True
        self._last_mx = watcher.getMouseX()
        self._last_my = watcher.getMouseY()
        self._bump_spin_pause()

    def _end_drag(self) -> None:
        if self._dragging:
            self._bump_spin_pause()
        self._dragging = False

    def _zoom(self, factor: float) -> None:
        if not self._open:
            return
        self._cam_dist = min(
            _CAM_DIST_MAX,
            max(_CAM_DIST_MIN, self._cam_dist * factor),
        )
        self._bump_spin_pause()
        self._update_camera()

    def _reset_camera_view(self) -> None:
        self._cam_yaw = _CAM_YAW0
        self._cam_pitch = _CAM_PITCH0
        self._cam_dist = _CAM_DIST0
        self._bump_spin_pause()
        self._update_camera()

    def _reset_look(self) -> None:
        self._look = default_car_look()
        self._apply()

    def _set_lighting(self, mode: LightingMode) -> None:
        self._lighting = mode
        self._apply_lighting_mode()
        self._highlight_lighting()

    def _apply_lighting_mode(self) -> None:
        headlight = None if self._car is None else self._car.getPythonTag("headlight_material")
        if self._lighting == "day":
            self._app.setBackgroundColor(0.12, 0.14, 0.18, 1)
            self._ambient.setColor((0.38, 0.38, 0.42, 1))
            self._key.setColor((1.15, 1.05, 0.92, 1))
            self._rim_light.setColor((0.35, 0.35, 0.45, 1))
            self._fill.setColor((0.3, 0.38, 0.48, 1))
            self._ring_mat.setEmission((0.08, 0.04, 0.12, 1))
            if headlight is not None:
                headlight.setEmission((0.45, 0.45, 0.35, 1))
        elif self._lighting == "night":
            self._app.setBackgroundColor(0.02, 0.025, 0.05, 1)
            self._ambient.setColor((0.1, 0.12, 0.18, 1))
            self._key.setColor((0.35, 0.4, 0.55, 1))
            self._rim_light.setColor((0.15, 0.25, 0.55, 1))
            self._fill.setColor((0.12, 0.18, 0.35, 1))
            self._ring_mat.setEmission((0.05, 0.08, 0.22, 1))
            if headlight is not None:
                headlight.setEmission((1.0, 0.98, 0.8, 1))
        else:  # neon
            self._app.setBackgroundColor(0.04, 0.02, 0.08, 1)
            self._ambient.setColor((0.18, 0.1, 0.28, 1))
            self._key.setColor((0.85, 0.45, 1.05, 1))
            self._rim_light.setColor((0.2, 0.95, 0.75, 1))
            self._fill.setColor((0.55, 0.2, 0.75, 1))
            self._ring_mat.setEmission((0.35, 0.1, 0.55, 1))
            if headlight is not None:
                headlight.setEmission((0.85, 0.7, 1.0, 1))

    def _ui_label(
        self,
        text: str,
        *,
        parent: NodePath,
        pos: tuple[float, float, float],
        scale: float = 0.04,
        fg: tuple[float, float, float, float] = _UI_INK,
        align=TextNode.ACenter,
    ) -> DirectLabel:
        return DirectLabel(
            text=text,
            parent=parent,
            pos=pos,
            scale=scale,
            text_fg=fg,
            text_align=align,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )

    @staticmethod
    def _fg_for(rgb: tuple[float, float, float]) -> tuple[float, float, float, float]:
        luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        return (0.08, 0.07, 0.1, 1) if luminance > 0.48 else _UI_INK

    def _with_click(self, command: Callable) -> Callable:
        def _wrapped(*args):
            audio = getattr(self._app, "_audio", None)
            if audio is not None:
                audio.play("ui_click")
            return command(*args)

        return _wrapped

    def _ui_button(
        self,
        text: str,
        *,
        parent: NodePath,
        pos: tuple[float, float, float],
        command: Callable,
        extra_args: list | None = None,
        frame_color: tuple[float, float, float, float] = _UI_CHIP,
        text_fg: tuple[float, float, float, float] | None = None,
        scale: float = 0.03,
        pad: tuple[float, float] = (0.38, 0.2),
        border: tuple[float, float] = (0.025, 0.025),
    ) -> DirectButton:
        if text_fg is None:
            text_fg = self._fg_for(frame_color[:3])
        return DirectButton(
            text=text,
            parent=parent,
            pos=pos,
            scale=scale,
            pad=pad,
            text_fg=text_fg,
            text_align=TextNode.ACenter,
            frameColor=frame_color,
            relief=1,
            borderWidth=border,
            command=self._with_click(command),
            extraArgs=extra_args or [],
        )

    def _build_ui(self) -> None:
        self._destroy_ui()
        self._ui = DirectFrame(
            frameColor=(0, 0, 0, 0),
            frameSize=(-1.35, 1.35, -0.95, 0.95),
            parent=self._app.aspect2d,
            relief=None,
        )
        # Slim docks — leave the middle open for the car.
        DirectFrame(
            parent=self._ui,
            frameColor=_UI_PANEL,
            frameSize=(-1.35, 1.35, 0.72, 0.95),
            relief=None,
        )
        DirectFrame(
            parent=self._ui,
            frameColor=_UI_PANEL,
            frameSize=(-1.35, 1.35, -0.95, -0.38),
            relief=None,
        )

        self._ui_label("GARAGE", parent=self._ui, pos=(-1.15, 0.0, 0.82), scale=0.058, align=TextNode.ALeft)
        self._status_label = self._ui_label(
            "",
            parent=self._ui,
            pos=(-0.72, 0.0, 0.82),
            scale=0.026,
            fg=_UI_MUTED,
            align=TextNode.ALeft,
        )
        self._hint_label = self._ui_label(
            "Drag orbit  |  Wheel zoom  |  A/D spin  |  R view  |  Backspace save  |  Esc cancel",
            parent=self._ui,
            pos=(0.0, 0.0, -0.935),
            scale=0.024,
            fg=_UI_MUTED,
        )

        self._lighting_buttons = {}
        for i, (mode, label) in enumerate(LIGHTING_MODES):
            x = 0.12 + i * 0.2
            btn = self._ui_button(
                label,
                parent=self._ui,
                pos=(x, 0.0, 0.82),
                command=self._set_lighting,
                extra_args=[mode],
                frame_color=_UI_CHIP,
                text_fg=_UI_INK,
                scale=0.026,
                pad=(0.32, 0.18),
            )
            self._lighting_buttons[mode] = btn
        self._highlight_lighting()

        self._ui_button(
            "Drive",
            parent=self._ui,
            pos=(0.82, 0.0, 0.82),
            command=self._launch,
            extra_args=["taxi"],
            frame_color=_UI_DRIVE,
            text_fg=_UI_INK,
            scale=0.032,
            pad=(0.4, 0.2),
        )
        self._ui_button(
            "Race",
            parent=self._ui,
            pos=(1.12, 0.0, 0.82),
            command=self._launch,
            extra_args=["race"],
            frame_color=_UI_RACE,
            text_fg=_UI_INK,
            scale=0.032,
            pad=(0.4, 0.2),
        )

        # Tabs sit in the bottom dock, not over the car.
        self._category_buttons = {}
        categories = ("Paint", "Stripe", "Details", "Trail", "Style", "Slots")
        for i, name in enumerate(categories):
            x = -0.90 + i * 0.24
            btn = self._ui_button(
                name,
                parent=self._ui,
                pos=(x, 0.0, -0.46),
                command=self._set_category,
                extra_args=[name],
                frame_color=_UI_TAB,
                text_fg=_UI_INK,
                scale=0.028,
                pad=(0.36, 0.18),
            )
            self._category_buttons[name] = btn

        self._ui_button(
            "Reset",
            parent=self._ui,
            pos=(1.1, 0.0, -0.46),
            command=self._reset_look,
            frame_color=_UI_RESET,
            text_fg=_UI_INK,
            scale=0.028,
            pad=(0.34, 0.18),
        )

        self._swatch_frame = None
        self._rebuild_category_panel()

    def _destroy_ui(self) -> None:
        if self._ui is not None:
            self._ui.destroy()
            self._ui = None
        self._swatch_frame = None
        self._status_label = None
        self._hint_label = None
        self._category_buttons = {}
        self._lighting_buttons = {}

    def _set_category(self, name: str) -> None:
        self._category = name
        self._schedule_rebuild()

    def _schedule_rebuild(self) -> None:
        if self._app.taskMgr.hasTaskNamed("garage-rebuild-ui"):
            self._app.taskMgr.remove("garage-rebuild-ui")
        self._app.taskMgr.doMethodLater(0.0, self._rebuild_task, "garage-rebuild-ui")

    def _rebuild_task(self, task):
        if self._open:
            self._rebuild_category_panel()
        return task.done

    def _highlight_categories(self) -> None:
        for name, btn in self._category_buttons.items():
            if name == self._category:
                btn["frameColor"] = _UI_TAB_ON
                btn["borderWidth"] = (0.035, 0.035)
            else:
                btn["frameColor"] = _UI_TAB
                btn["borderWidth"] = (0.02, 0.02)

    def _highlight_lighting(self) -> None:
        for mode, btn in self._lighting_buttons.items():
            if mode == self._lighting:
                btn["frameColor"] = _UI_CHIP_ON
                btn["borderWidth"] = (0.03, 0.03)
            else:
                btn["frameColor"] = _UI_CHIP
                btn["borderWidth"] = (0.02, 0.02)

    def _reset_swatch_frame(self) -> DirectFrame | None:
        if self._ui is None:
            return None
        if self._swatch_frame is not None:
            self._swatch_frame.destroy()
            self._swatch_frame = None
        self._swatch_frame = DirectFrame(
            parent=self._ui,
            frameColor=(0, 0, 0, 0),
            frameSize=(-1.2, 1.2, -0.4, 0.12),
            pos=(0.0, 0.0, -0.68),
            relief=None,
        )
        return self._swatch_frame

    def _rebuild_category_panel(self) -> None:
        self._highlight_categories()
        frame = self._reset_swatch_frame()
        if frame is None:
            return
        if self._category == "Paint":
            self._build_paint_panel(frame)
        elif self._category == "Stripe":
            self._build_stripe_panel(frame)
        elif self._category == "Details":
            self._build_details_panel(frame)
        elif self._category == "Trail":
            self._build_trail_panel(frame)
        elif self._category == "Style":
            self._build_style_panel(frame)
        else:
            self._build_slots_panel(frame)
        self._refresh_status()

    def _make_swatch(
        self,
        parent: NodePath,
        *,
        text: str,
        rgb: tuple[float, float, float],
        pos: tuple[float, float, float],
        selected: bool,
        command: Callable,
        extra_args: list | None = None,
        scale: float = 0.028,
        pad: tuple[float, float] = (0.42, 0.28),
    ) -> DirectButton:
        return DirectButton(
            text=text,
            parent=parent,
            pos=pos,
            scale=scale,
            pad=pad,
            text_fg=self._fg_for(rgb),
            text_align=TextNode.ACenter,
            frameColor=(*rgb, 1),
            relief=1,
            borderWidth=(0.06, 0.06) if selected else (0.02, 0.02),
            command=self._with_click(command),
            extraArgs=extra_args or [],
        )

    def _build_paint_panel(self, frame: DirectFrame) -> None:
        for i, (name, rgb) in enumerate(BODY_PRESETS):
            row, col = divmod(i, 5)
            x = -0.85 + col * 0.36
            z = 0.06 - row * 0.15
            selected = all(abs(a - b) < 0.02 for a, b in zip(self._look.body, rgb))
            self._make_swatch(
                frame,
                text=name.split()[0],
                rgb=rgb,
                pos=(x, 0.0, z),
                selected=selected,
                command=self._pick_body,
                extra_args=[rgb],
            )
        self._ui_button(
            "< Hue",
            parent=frame,
            pos=(-0.22, 0.0, -0.28),
            command=self._nudge_hue,
            extra_args=[-1.0 / 24.0],
            frame_color=_UI_HUE,
            text_fg=_UI_INK,
            scale=0.028,
            pad=(0.38, 0.18),
        )
        self._ui_button(
            "Hue >",
            parent=frame,
            pos=(0.22, 0.0, -0.28),
            command=self._nudge_hue,
            extra_args=[1.0 / 24.0],
            frame_color=_UI_HUE,
            text_fg=_UI_INK,
            scale=0.028,
            pad=(0.38, 0.18),
        )

    def _build_stripe_panel(self, frame: DirectFrame) -> None:
        self._ui_button(
            "ON" if self._look.stripe_enabled else "OFF",
            parent=frame,
            pos=(-0.95, 0.0, 0.02),
            command=self._toggle_stripe,
            frame_color=(0.2, 0.7, 0.35, 1) if self._look.stripe_enabled else _UI_OFF,
            text_fg=_UI_INK,
            scale=0.028,
            pad=(0.35, 0.2),
        )
        for i, (name, rgb) in enumerate(STRIPE_PRESETS):
            x = -0.55 + i * 0.3
            selected = (
                self._look.stripe_enabled
                and all(abs(a - b) < 0.02 for a, b in zip(self._look.stripe, rgb))
            )
            self._make_swatch(
                frame,
                text=name,
                rgb=rgb,
                pos=(x, 0.0, 0.02),
                selected=selected,
                command=self._pick_stripe,
                extra_args=[rgb],
            )

    def _build_details_panel(self, frame: DirectFrame) -> None:
        self._ui_button(
            "Lamp",
            parent=frame,
            pos=(-1.05, 0.0, 0.06),
            command=self._toggle_roof_lamp,
            frame_color=_UI_LAMP_ON if self._look.roof_lamp else _UI_OFF,
            text_fg=(0.1, 0.1, 0.08, 1) if self._look.roof_lamp else _UI_INK,
            scale=0.026,
            pad=(0.32, 0.18),
        )
        self._ui_button(
            "Glow",
            parent=frame,
            pos=(-0.72, 0.0, 0.06),
            command=self._toggle_underglow,
            frame_color=_UI_GLOW_ON if self._look.underglow_enabled else _UI_OFF,
            text_fg=_UI_INK,
            scale=0.026,
            pad=(0.32, 0.18),
        )
        for i, (name, diffuse, _spec, _shine) in enumerate(RIM_PRESETS):
            x = -0.2 + i * 0.32
            self._make_swatch(
                frame,
                text=name,
                rgb=diffuse,
                pos=(x, 0.0, 0.06),
                selected=self._look.rim == name,
                command=self._pick_rim,
                extra_args=[name],
                scale=0.026,
                pad=(0.38, 0.22),
            )

        for i, (name, rgb) in enumerate(GLASS_PRESETS):
            x = -1.0 + i * 0.26
            selected = all(abs(a - b) < 0.02 for a, b in zip(self._look.glass, rgb))
            self._make_swatch(
                frame,
                text=name,
                rgb=rgb,
                pos=(x, 0.0, -0.14),
                selected=selected,
                command=self._pick_glass,
                extra_args=[rgb],
                scale=0.024,
                pad=(0.34, 0.22),
            )
        for i, (name, rgb) in enumerate(LAMP_PRESETS):
            x = 0.35 + i * 0.2
            selected = all(abs(a - b) < 0.02 for a, b in zip(self._look.lamp_color, rgb))
            self._make_swatch(
                frame,
                text=name[:1],
                rgb=rgb,
                pos=(x, 0.0, -0.14),
                selected=selected,
                command=self._pick_lamp_color,
                extra_args=[rgb],
                scale=0.024,
                pad=(0.28, 0.22),
            )

        for i, (name, rgb) in enumerate(UNDERGLOW_PRESETS):
            x = -0.75 + i * 0.28
            selected = (
                self._look.underglow_enabled
                and all(abs(a - b) < 0.02 for a, b in zip(self._look.underglow, rgb))
            )
            self._make_swatch(
                frame,
                text=name.split()[0],
                rgb=rgb,
                pos=(x, 0.0, -0.3),
                selected=selected,
                command=self._pick_underglow,
                extra_args=[rgb],
                scale=0.024,
                pad=(0.34, 0.2),
            )

    def _build_trail_panel(self, frame: DirectFrame) -> None:
        for i, (style_id, label) in enumerate(TRAIL_STYLES):
            x = -0.90 + i * 0.29
            selected = self._look.trail_style == style_id
            swatch = self._look.trail if style_id != "off" else (0.28, 0.26, 0.32)
            if style_id == "rainbow":
                swatch = (0.85, 0.35, 0.75)
            elif style_id == "fire":
                swatch = (0.95, 0.42, 0.08)
            elif style_id == "smoke":
                swatch = (0.62, 0.64, 0.68)
            self._make_swatch(
                frame,
                text=label,
                rgb=swatch,
                pos=(x, 0.0, 0.08),
                selected=selected,
                command=self._pick_trail_style,
                extra_args=[style_id],
                scale=0.024,
                pad=(0.36, 0.2),
            )

        for i, (length_id, label) in enumerate(TRAIL_LENGTHS):
            x = -0.72 + i * 0.32
            self._ui_button(
                label,
                parent=frame,
                pos=(x, 0.0, -0.08),
                command=self._pick_trail_length,
                extra_args=[length_id],
                frame_color=_UI_CHIP_ON if self._look.trail_length == length_id else _UI_CHIP,
                text_fg=_UI_INK,
                scale=0.024,
                pad=(0.34, 0.16),
            )
        self._ui_button(
            "< Hue",
            parent=frame,
            pos=(0.42, 0.0, -0.08),
            command=self._nudge_trail_hue,
            extra_args=[-1.0 / 24.0],
            frame_color=_UI_HUE,
            text_fg=_UI_INK,
            scale=0.024,
            pad=(0.32, 0.16),
        )
        self._ui_button(
            "Hue >",
            parent=frame,
            pos=(0.82, 0.0, -0.08),
            command=self._nudge_trail_hue,
            extra_args=[1.0 / 24.0],
            frame_color=_UI_HUE,
            text_fg=_UI_INK,
            scale=0.024,
            pad=(0.32, 0.16),
        )

        colors_on = self._look.trail_style not in {"off", "rainbow"}
        for i, (name, rgb) in enumerate(TRAIL_PRESETS):
            x = -0.88 + i * 0.28
            selected = colors_on and all(abs(a - b) < 0.02 for a, b in zip(self._look.trail, rgb))
            self._make_swatch(
                frame,
                text=name,
                rgb=rgb,
                pos=(x, 0.0, -0.14),
                selected=selected,
                command=self._pick_trail_color,
                extra_args=[rgb],
                scale=0.022,
                pad=(0.32, 0.18),
            )

    def _build_style_panel(self, frame: DirectFrame) -> None:
        for i, (name, look) in enumerate(LIVERIES):
            x = -0.95 + i * 0.42
            self._ui_button(
                name.split()[0],
                parent=frame,
                pos=(x, 0.0, -0.05),
                command=self._apply_livery,
                extra_args=[i],
                frame_color=(*look.body, 1),
                scale=0.028,
                pad=(0.48, 0.28),
            )

    def _build_slots_panel(self, frame: DirectFrame) -> None:
        for i, slot in enumerate(self._slots):
            x = -0.95 + i * 0.55
            filled = slot.look is not None
            swatch = slot.look.body if filled else (0.22, 0.2, 0.26)
            label = slot.name.split()[0] if filled else f"S{i + 1}"
            self._ui_button(
                label,
                parent=frame,
                pos=(x, 0.0, 0.02),
                command=self._load_slot,
                extra_args=[i],
                frame_color=(*swatch, 1),
                scale=0.026,
                pad=(0.4, 0.22),
            )
            self._ui_button(
                "Save",
                parent=frame,
                pos=(x - 0.12, 0.0, -0.2),
                command=self._save_slot,
                extra_args=[i],
                frame_color=_UI_SAVE,
                text_fg=_UI_INK,
                scale=0.022,
                pad=(0.28, 0.16),
            )
            self._ui_button(
                "Clr",
                parent=frame,
                pos=(x + 0.12, 0.0, -0.2),
                command=self._clear_slot,
                extra_args=[i],
                frame_color=_UI_CLEAR,
                text_fg=_UI_INK,
                scale=0.022,
                pad=(0.28, 0.16),
            )

    def _refresh_status(self) -> None:
        if self._status_label is None:
            return
        body = body_preset_name(self._look.body)
        bits = [body, self._look.rim, self._lighting.title()]
        if self._look.stripe_enabled:
            bits.append("stripe")
        if self._look.roof_lamp:
            bits.append("lamp")
        if self._look.underglow_enabled:
            bits.append("glow")
        if self._look.trail_style != "off":
            bits.append(trail_style_label(self._look.trail_style).lower())
        self._status_label["text"] = "  -  ".join(bits)

    def _apply(self) -> None:
        if self._car is not None:
            apply_car_look(self._car, self._look)
        self._refresh_status()
        self._schedule_rebuild()

    def _pick_body(self, rgb: tuple[float, float, float]) -> None:
        self._look.body = rgb
        self._apply()

    def _nudge_hue(self, delta: float) -> None:
        self._look.body = shift_body_hue(self._look.body, delta)
        self._apply()

    def _toggle_stripe(self) -> None:
        self._look.stripe_enabled = not self._look.stripe_enabled
        self._apply()

    def _pick_stripe(self, rgb: tuple[float, float, float]) -> None:
        self._look.stripe = rgb
        self._look.stripe_enabled = True
        self._apply()

    def _toggle_roof_lamp(self) -> None:
        self._look.roof_lamp = not self._look.roof_lamp
        self._apply()

    def _toggle_underglow(self) -> None:
        self._look.underglow_enabled = not self._look.underglow_enabled
        self._apply()

    def _pick_rim(self, name: str) -> None:
        self._look.rim = name
        self._apply()

    def _pick_underglow(self, rgb: tuple[float, float, float]) -> None:
        self._look.underglow = rgb
        self._look.underglow_enabled = True
        self._apply()

    def _pick_glass(self, rgb: tuple[float, float, float]) -> None:
        self._look.glass = rgb
        self._apply()

    def _pick_lamp_color(self, rgb: tuple[float, float, float]) -> None:
        self._look.lamp_color = rgb
        self._look.roof_lamp = True
        self._apply()

    def _pick_trail_style(self, style: str) -> None:
        if style not in TRAIL_STYLE_IDS:
            return
        self._look.trail_style = style
        self._apply()

    def _pick_trail_length(self, length: str) -> None:
        if length not in TRAIL_LENGTH_IDS:
            return
        self._look.trail_length = length
        if self._look.trail_style == "off":
            self._look.trail_style = "neon"
        self._apply()

    def _pick_trail_color(self, rgb: tuple[float, float, float]) -> None:
        self._look.trail = rgb
        if self._look.trail_style in {"off", "rainbow"}:
            self._look.trail_style = "neon"
        self._apply()

    def _nudge_trail_hue(self, delta: float) -> None:
        self._look.trail = shift_body_hue(self._look.trail, delta)
        if self._look.trail_style in {"off", "rainbow"}:
            self._look.trail_style = "neon"
        self._apply()

    def _apply_livery(self, index: int) -> None:
        if 0 <= index < len(LIVERIES):
            self._look = LIVERIES[index][1].copy()
            self._apply()

    def _save_slot(self, index: int) -> None:
        if not (0 <= index < len(self._slots)):
            return
        body = body_preset_name(self._look.body)
        self._slots[index] = LookSlot(name=body[:18], look=self._look.copy())
        save_slots(self._slots)
        self._schedule_rebuild()

    def _load_slot(self, index: int) -> None:
        if not (0 <= index < len(self._slots)):
            return
        slot = self._slots[index]
        if slot.look is None:
            return
        self._look = slot.look.copy()
        self._apply()

    def _clear_slot(self, index: int) -> None:
        if not (0 <= index < len(self._slots)):
            return
        self._slots[index] = LookSlot(name=f"Slot {index + 1}", look=None)
        save_slots(self._slots)
        self._schedule_rebuild()

    def _update_camera(self) -> None:
        tx, ty, tz = _CAM_TARGET
        yaw = math.radians(self._cam_yaw)
        pitch = math.radians(self._cam_pitch)
        dist = self._cam_dist
        cx = tx + dist * math.cos(pitch) * math.sin(yaw)
        cy = ty - dist * math.cos(pitch) * math.cos(yaw)
        cz = tz + dist * math.sin(pitch)
        self._app.camera.setPos(self._root, cx, cy, cz)
        self._app.camera.lookAt(self._root, tx, ty, tz)

    def _tick(self, task):
        if not self._open:
            return task.done
        dt = min(self._app.clock.getDt(), 0.05)

        if self._dragging and self._app.mouseWatcherNode.hasMouse():
            mx = self._app.mouseWatcherNode.getMouseX()
            my = self._app.mouseWatcherNode.getMouseY()
            dx = mx - self._last_mx
            dy = my - self._last_my
            self._last_mx = mx
            self._last_my = my
            if dx != 0.0 or dy != 0.0:
                self._cam_yaw = (self._cam_yaw - dx * 120.0) % 360.0
                self._cam_pitch = max(
                    _CAM_PITCH_MIN,
                    min(_CAM_PITCH_MAX, self._cam_pitch + dy * 55.0),
                )
                self._bump_spin_pause()

        manual = 0.0
        if self._keys["a"] or self._keys["arrow_left"]:
            manual += 70.0 * dt
        if self._keys["d"] or self._keys["arrow_right"]:
            manual -= 70.0 * dt
        if manual != 0.0:
            self._spin_yaw = (self._spin_yaw + manual) % 360.0
            self._bump_spin_pause()
        elif self._auto_spin_allowed():
            self._spin_yaw = (self._spin_yaw + _AUTO_SPIN_DEG * dt) % 360.0
        self._turntable.setH(self._spin_yaw)

        if self._car is not None and self._look.underglow_enabled:
            glow = self._car.getPythonTag("underglow_node")
            if glow is not None:
                pulse = 0.55 + 0.4 * (0.5 + 0.5 * math.sin(task.time * 2.6))
                glow.setColorScale(1, 1, 1, pulse)

        self._update_camera()
        if self._on_frame is not None:
            self._on_frame(dt)
        return task.cont
