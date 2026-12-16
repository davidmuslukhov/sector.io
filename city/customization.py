"""Player-car look presets, persistence, and the Garage showroom."""

from __future__ import annotations

import colorsys
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from direct.gui.DirectGui import DirectButton, DirectFrame, DirectLabel
from panda3d.core import (
    AmbientLight,
    DirectionalLight,
    Material,
    NodePath,
    TextNode,
)

from city.mesh import box_instance

if TYPE_CHECKING:
    from direct.showbase.ShowBase import ShowBase

_LOOK_PATH = Path.home() / ".crazy_taxi_car_look"

DEFAULT_BODY = (0.95, 0.82, 0.12)
DEFAULT_STRIPE = (0.92, 0.93, 0.95)
DEFAULT_UNDERGLOW = (0.35, 0.75, 1.0)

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

RIM_PRESETS: list[tuple[str, tuple[float, float, float], tuple[float, float, float], float]] = [
    # name, diffuse, specular, shininess
    ("Chrome", (0.55, 0.55, 0.58), (0.45, 0.45, 0.48), 48.0),
    ("Gunmetal", (0.22, 0.23, 0.26), (0.28, 0.28, 0.3), 36.0),
    ("Gold", (0.78, 0.62, 0.22), (0.55, 0.45, 0.2), 55.0),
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

    def copy(self) -> CarLook:
        return CarLook(
            body=tuple(self.body),  # type: ignore[arg-type]
            stripe_enabled=self.stripe_enabled,
            stripe=tuple(self.stripe),  # type: ignore[arg-type]
            roof_lamp=self.roof_lamp,
            rim=self.rim,
            underglow_enabled=self.underglow_enabled,
            underglow=tuple(self.underglow),  # type: ignore[arg-type]
        )


def default_car_look() -> CarLook:
    return CarLook()


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _rgb_tuple(value: object, fallback: tuple[float, float, float]) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return fallback
    try:
        return (_clamp01(value[0]), _clamp01(value[1]), _clamp01(value[2]))
    except (TypeError, ValueError):
        return fallback


def load_car_look(path: Path = _LOOK_PATH) -> CarLook:
    """Load a saved look from the home directory, or return defaults."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return default_car_look()
    if not isinstance(raw, dict):
        return default_car_look()

    rim = raw.get("rim", "Chrome")
    if not isinstance(rim, str) or rim not in {name for name, *_ in RIM_PRESETS}:
        rim = "Chrome"

    return CarLook(
        body=_rgb_tuple(raw.get("body"), DEFAULT_BODY),
        stripe_enabled=bool(raw.get("stripe_enabled", False)),
        stripe=_rgb_tuple(raw.get("stripe"), DEFAULT_STRIPE),
        roof_lamp=bool(raw.get("roof_lamp", True)),
        rim=rim,
        underglow_enabled=bool(raw.get("underglow_enabled", False)),
        underglow=_rgb_tuple(raw.get("underglow"), DEFAULT_UNDERGLOW),
    )


def save_car_look(look: CarLook, path: Path = _LOOK_PATH) -> None:
    try:
        path.write_text(json.dumps(asdict(look), indent=2) + "\n", encoding="utf-8")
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
    # Fallback chrome.
    _set_rim_finish(material, "Chrome")


def _set_underglow(material: Material, rgb: tuple[float, float, float]) -> None:
    r, g, b = rgb
    material.setAmbient((r * 0.2, g * 0.2, b * 0.2, 1))
    material.setDiffuse((r * 0.55, g * 0.55, b * 0.55, 1))
    material.setSpecular((0, 0, 0, 1))
    material.setShininess(1)
    material.setEmission((r * 0.85, g * 0.85, b * 0.85, 1))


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


class GarageShowroom:
    """Lit turntable + DirectGUI tuner overlay for the player car."""

    def __init__(
        self,
        app: ShowBase,
        *,
        on_exit: Callable[[], None] | None = None,
    ) -> None:
        self._app = app
        self._on_exit = on_exit
        self._look = default_car_look()
        self._category = "Paint"
        self._open = False
        self._spin_yaw = 0.0
        self._manual_spin = 0.0
        self._car: NodePath | None = None
        self._car_home_parent: NodePath | None = None
        self._car_home_pos = (0.0, 0.0, 0.0)
        self._car_home_h = 0.0
        self._saved_bg: tuple[float, float, float, float] | None = None
        self._fog_was_on = False
        self._ui: DirectFrame | None = None
        self._swatch_frame: DirectFrame | None = None
        self._status_label: DirectLabel | None = None
        self._category_buttons: dict[str, DirectButton] = {}
        self._keys = {"a": False, "d": False, "arrow_left": False, "arrow_right": False}

        self._root = app.render.attachNewNode("garage-showroom")
        self._root.hide()

        # Dark floor / stage (boxes — cylinders are authored along +X for wheels).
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
        ring_mat = Material()
        ring_mat.setAmbient((0.15, 0.08, 0.2, 1))
        ring_mat.setDiffuse((0.55, 0.25, 0.7, 1))
        ring_mat.setSpecular((0.4, 0.25, 0.5, 1))
        ring_mat.setEmission((0.12, 0.04, 0.18, 1))
        ring_mat.setShininess(40)
        ring.setMaterial(ring_mat, 1)

        # Soft backdrop wall behind the car.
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

        # Isolate from city sun/ambient; only showroom lights hit the stage.
        self._root.setLightOff(1)

        ambient = AmbientLight("garage-ambient")
        ambient.setColor((0.32, 0.32, 0.38, 1))
        self._ambient_np = self._root.attachNewNode(ambient)
        self._root.setLight(self._ambient_np)

        key = DirectionalLight("garage-key")
        key.setColor((1.1, 1.02, 0.92, 1))
        self._key_np = self._root.attachNewNode(key)
        self._key_np.setHpr(35, -48, 0)
        self._root.setLight(self._key_np)

        rim = DirectionalLight("garage-rim")
        rim.setColor((0.4, 0.3, 0.65, 1))
        self._rim_np = self._root.attachNewNode(rim)
        self._rim_np.setHpr(-140, -25, 0)
        self._root.setLight(self._rim_np)

        fill = DirectionalLight("garage-fill")
        fill.setColor((0.28, 0.38, 0.48, 1))
        self._fill_np = self._root.attachNewNode(fill)
        self._fill_np.setHpr(-50, -20, 0)
        self._root.setLight(self._fill_np)

    @property
    def look(self) -> CarLook:
        return self._look

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self, car: NodePath, look: CarLook) -> None:
        if self._open:
            return
        self._open = True
        self._look = look.copy()
        self._category = "Paint"
        self._spin_yaw = 0.0
        self._manual_spin = 0.0
        self._car = car
        self._car_home_parent = car.getParent()
        self._car_home_pos = car.getPos()
        self._car_home_h = car.getH()

        car.wrtReparentTo(self._turntable)
        car.setPos(0.0, 0.0, 0.0)
        car.setH(0.0)
        car.show()

        # Boost headlights so paint reads clearly under showroom lights.
        headlight = car.getPythonTag("headlight_material")
        if headlight is not None:
            headlight.setEmission((0.95, 0.95, 0.72, 1))

        apply_car_look(car, self._look)

        bg = self._app.getBackgroundColor()
        self._saved_bg = (float(bg[0]), float(bg[1]), float(bg[2]), float(bg[3]))
        self._app.setBackgroundColor(0.05, 0.05, 0.07, 1)
        # City haze washes out the showroom; restore when leaving.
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
        look = self._look.copy()
        if not self._open:
            return look

        if save:
            save_car_look(look)

        if self._car is not None:
            # Steady underglow in-game (no breathe alpha).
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
        self._open = False
        return look

    def _bind_controls(self) -> None:
        self._app.accept("backspace", self._request_exit)
        self._app.accept("escape", self._request_exit)
        for key in self._keys:
            self._app.accept(key, self._set_key, [key, True])
            self._app.accept(f"{key}-up", self._set_key, [key, False])

    def _ignore_controls(self) -> None:
        self._app.ignore("backspace")
        self._app.ignore("escape")
        for key in self._keys:
            self._app.ignore(key)
            self._app.ignore(f"{key}-up")
            self._keys[key] = False

    def _set_key(self, key: str, value: bool) -> None:
        self._keys[key] = value

    def _request_exit(self) -> None:
        if self._on_exit is not None:
            self._on_exit()

    def _build_ui(self) -> None:
        self._destroy_ui()
        # Root is invisible — only top/bottom bars so the 3D car stays clear.
        self._ui = DirectFrame(
            frameColor=(0, 0, 0, 0),
            frameSize=(-1.35, 1.35, -0.95, 0.95),
            parent=self._app.aspect2d,
            relief=None,
        )
        DirectFrame(
            parent=self._ui,
            frameColor=(0.04, 0.04, 0.07, 0.88),
            frameSize=(-1.35, 1.35, 0.48, 0.95),
            relief=None,
        )
        DirectFrame(
            parent=self._ui,
            frameColor=(0.04, 0.04, 0.07, 0.9),
            frameSize=(-1.35, 1.35, -0.95, -0.08),
            relief=None,
        )
        DirectLabel(
            text="GARAGE",
            parent=self._ui,
            pos=(0.0, 0.0, 0.82),
            scale=0.1,
            text_fg=(0.95, 0.9, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectLabel(
            text="A / D spin  -  Backspace save & exit",
            parent=self._ui,
            pos=(0.0, 0.0, -0.88),
            scale=0.038,
            text_fg=(0.7, 0.68, 0.78, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        self._status_label = DirectLabel(
            text="",
            parent=self._ui,
            pos=(0.0, 0.0, 0.68),
            scale=0.042,
            text_fg=(0.85, 0.82, 0.95, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )

        self._category_buttons = {}
        categories = ("Paint", "Stripe", "Details")
        for i, name in enumerate(categories):
            x = -0.42 + i * 0.42
            btn = DirectButton(
                text=name,
                parent=self._ui,
                pos=(x, 0.0, 0.55),
                scale=0.045,
                pad=(0.55, 0.28),
                text_fg=(1, 1, 1, 1),
                text_align=TextNode.ACenter,
                frameColor=(0.28, 0.18, 0.4, 1),
                relief=1,
                borderWidth=(0.04, 0.04),
                command=self._set_category,
                extraArgs=[name],
            )
            self._category_buttons[name] = btn

        self._swatch_frame = None
        self._rebuild_category_panel()

    def _destroy_ui(self) -> None:
        if self._ui is not None:
            self._ui.destroy()
            self._ui = None
        self._swatch_frame = None
        self._status_label = None
        self._category_buttons = {}

    def _set_category(self, name: str) -> None:
        self._category = name
        self._schedule_rebuild()

    def _schedule_rebuild(self) -> None:
        """Rebuild after the current DirectGUI click finishes."""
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
                btn["frameColor"] = (0.62, 0.28, 0.85, 1)
                btn["borderWidth"] = (0.06, 0.06)
            else:
                btn["frameColor"] = (0.28, 0.18, 0.4, 1)
                btn["borderWidth"] = (0.04, 0.04)

    def _reset_swatch_frame(self) -> DirectFrame | None:
        if self._ui is None:
            return None
        if self._swatch_frame is not None:
            self._swatch_frame.destroy()
            self._swatch_frame = None
        self._swatch_frame = DirectFrame(
            parent=self._ui,
            frameColor=(0, 0, 0, 0),
            frameSize=(-1.2, 1.2, -0.55, 0.25),
            pos=(0.0, 0.0, -0.42),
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
        else:
            self._build_details_panel(frame)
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
        text_fg: tuple[float, float, float, float] | None = None,
    ) -> DirectButton:
        # Dark paints need light labels.
        luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        fg = text_fg or ((0.05, 0.05, 0.08, 1) if luminance > 0.45 else (1, 1, 1, 1))
        return DirectButton(
            text=text,
            parent=parent,
            pos=pos,
            scale=0.038,
            pad=(0.55, 0.42),
            text_fg=fg,
            text_align=TextNode.ACenter,
            frameColor=(*rgb, 1),
            relief=1,
            borderWidth=(0.08, 0.08) if selected else (0.035, 0.035),
            command=command,
            extraArgs=extra_args or [],
        )

    def _build_paint_panel(self, frame: DirectFrame) -> None:
        for i, (name, rgb) in enumerate(BODY_PRESETS):
            row, col = divmod(i, 5)
            x = -0.85 + col * 0.42
            z = 0.12 - row * 0.2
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
        DirectButton(
            text="< Hue",
            parent=frame,
            pos=(-0.35, 0.0, -0.36),
            scale=0.04,
            pad=(0.4, 0.26),
            text_fg=(1, 1, 1, 1),
            frameColor=(0.35, 0.22, 0.5, 1),
            relief=1,
            borderWidth=(0.04, 0.04),
            command=self._nudge_hue,
            extraArgs=[-1.0 / 24.0],
        )
        DirectButton(
            text="Hue >",
            parent=frame,
            pos=(0.35, 0.0, -0.36),
            scale=0.04,
            pad=(0.4, 0.26),
            text_fg=(1, 1, 1, 1),
            frameColor=(0.35, 0.22, 0.5, 1),
            relief=1,
            borderWidth=(0.04, 0.04),
            command=self._nudge_hue,
            extraArgs=[1.0 / 24.0],
        )

    def _build_stripe_panel(self, frame: DirectFrame) -> None:
        DirectButton(
            text="Stripe ON" if self._look.stripe_enabled else "Stripe OFF",
            parent=frame,
            pos=(0.0, 0.0, 0.14),
            scale=0.045,
            pad=(0.55, 0.28),
            text_fg=(1, 1, 1, 1),
            frameColor=(0.2, 0.7, 0.35, 1) if self._look.stripe_enabled else (0.35, 0.2, 0.25, 1),
            relief=1,
            borderWidth=(0.04, 0.04),
            command=self._toggle_stripe,
        )
        for i, (name, rgb) in enumerate(STRIPE_PRESETS):
            row, col = divmod(i, 3)
            x = -0.55 + col * 0.55
            z = -0.08 - row * 0.2
            selected = (
                self._look.stripe_enabled
                and all(abs(a - b) < 0.02 for a, b in zip(self._look.stripe, rgb))
            )
            self._make_swatch(
                frame,
                text=name,
                rgb=rgb,
                pos=(x, 0.0, z),
                selected=selected,
                command=self._pick_stripe,
                extra_args=[rgb],
            )

    def _build_details_panel(self, frame: DirectFrame) -> None:
        DirectButton(
            text="Roof Lamp ON" if self._look.roof_lamp else "Roof Lamp OFF",
            parent=frame,
            pos=(-0.55, 0.0, 0.14),
            scale=0.04,
            pad=(0.45, 0.26),
            text_fg=(0.1, 0.1, 0.08, 1) if self._look.roof_lamp else (1, 1, 1, 1),
            frameColor=(0.98, 0.9, 0.35, 1) if self._look.roof_lamp else (0.3, 0.25, 0.2, 1),
            relief=1,
            borderWidth=(0.04, 0.04),
            command=self._toggle_roof_lamp,
        )
        DirectButton(
            text="Underglow ON" if self._look.underglow_enabled else "Underglow OFF",
            parent=frame,
            pos=(0.55, 0.0, 0.14),
            scale=0.04,
            pad=(0.45, 0.26),
            text_fg=(1, 1, 1, 1),
            frameColor=(0.25, 0.55, 0.95, 1) if self._look.underglow_enabled else (0.25, 0.25, 0.35, 1),
            relief=1,
            borderWidth=(0.04, 0.04),
            command=self._toggle_underglow,
        )

        DirectLabel(
            text="Rims",
            parent=frame,
            pos=(0.0, 0.0, -0.02),
            scale=0.036,
            text_fg=(0.8, 0.78, 0.9, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        for i, (name, diffuse, _spec, _shine) in enumerate(RIM_PRESETS):
            x = -0.55 + i * 0.55
            selected = self._look.rim == name
            self._make_swatch(
                frame,
                text=name,
                rgb=diffuse,
                pos=(x, 0.0, -0.18),
                selected=selected,
                command=self._pick_rim,
                extra_args=[name],
            )

        DirectLabel(
            text="Underglow Color",
            parent=frame,
            pos=(0.0, 0.0, -0.34),
            scale=0.034,
            text_fg=(0.8, 0.78, 0.9, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        for i, (name, rgb) in enumerate(UNDERGLOW_PRESETS):
            x = -0.9 + i * 0.36
            selected = (
                self._look.underglow_enabled
                and all(abs(a - b) < 0.02 for a, b in zip(self._look.underglow, rgb))
            )
            short = name.split()[0]
            self._make_swatch(
                frame,
                text=short,
                rgb=rgb,
                pos=(x, 0.0, -0.48),
                selected=selected,
                command=self._pick_underglow,
                extra_args=[rgb],
            )

    def _refresh_status(self) -> None:
        if self._status_label is None:
            return
        body = body_preset_name(self._look.body)
        stripe = (
            _nearest_preset_name(self._look.stripe, STRIPE_PRESETS)
            if self._look.stripe_enabled
            else "Off"
        )
        glow = (
            _nearest_preset_name(self._look.underglow, UNDERGLOW_PRESETS)
            if self._look.underglow_enabled
            else "Off"
        )
        lamp = "On" if self._look.roof_lamp else "Off"
        self._status_label["text"] = (
            f"{body}  |  Stripe {stripe}  |  Lamp {lamp}  |  "
            f"{self._look.rim} rims  |  Glow {glow}"
        )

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

    def _update_camera(self) -> None:
        # Three-quarter showroom angle looking at the turntable.
        self._app.camera.setPos(self._root, 3.4, -4.6, 2.15)
        self._app.camera.lookAt(self._root, 0.0, 0.1, 0.55)

    def _tick(self, task):
        if not self._open:
            return task.done
        dt = min(self._app.clock.getDt(), 0.05)
        self._spin_yaw = (self._spin_yaw + 25.0 * dt) % 360.0
        manual = 0.0
        if self._keys["a"] or self._keys["arrow_left"]:
            manual += 70.0 * dt
        if self._keys["d"] or self._keys["arrow_right"]:
            manual -= 70.0 * dt
        self._manual_spin += manual
        self._turntable.setH(self._spin_yaw + self._manual_spin)

        # Breathing underglow while previewing.
        if self._car is not None and self._look.underglow_enabled:
            glow = self._car.getPythonTag("underglow_node")
            if glow is not None:
                pulse = 0.55 + 0.4 * (0.5 + 0.5 * math.sin(task.time * 2.6))
                glow.setColorScale(1, 1, 1, pulse)

        self._update_camera()
        return task.cont
