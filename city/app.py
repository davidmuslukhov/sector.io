"""ShowBase app: title screen then green base plate."""

from __future__ import annotations

import math
import sys

from panda3d.core import AmbientLight, DirectionalLight, Filename, TextNode
from direct.gui.DirectGui import DirectButton, DirectFrame, DirectLabel
from direct.gui.OnscreenText import OnscreenText
from direct.showbase.ShowBase import ShowBase

from city.car import make_player_car
from city.materials import lawn_material, road_material
from city.mesh import box_instance

# Medium plate centred on the origin (~5 miles / side at 42.2 u/mi).
_HALF = 105.5
_BOUNDS_WEST = -_HALF
_BOUNDS_EAST = _HALF
_BOUNDS_SOUTH = -_HALF
_BOUNDS_NORTH = _HALF
_GROUND_PAD = 8.0
_THICKNESS = 0.16
_ROAD_Z = 0.0
_ROAD_THICKNESS = 0.1
_CAMERA_FAR = 10000.0

# Even city grid: N×N lawn blocks separated by equal road spacing.
_GRID_BLOCKS = 14
_ROAD_WIDTH = 2.4
_GRID_MARGIN = 4.0

# Arcade-style WASD drive feel.
_CAR_MAX_SPEED = 32.0
_CAR_ACCEL = 38.0
_CAR_BRAKE = 48.0
_CAR_COAST = 18.0
_CAR_TURN_RATE = 130.0
_CAR_BOUNDS_PAD = 2.0


class CityApp(ShowBase):
    def __init__(self, screenshot: str | None = None) -> None:
        super().__init__()
        self.screenshot_path = screenshot
        self.disableMouse()
        self.render.setShaderAuto(False)
        self._playing = False
        self._keys = {"w": False, "a": False, "s": False, "d": False}
        self._car_speed = 0.0

        self._world = self.render.attachNewNode("world")
        self._build_ground()
        self._build_road_grid()
        self._spawn_player_car()
        self._build_lighting()
        self._setup_camera()
        self._setup_fps_counter()
        self._world.hide()

        if screenshot:
            self._start_driving()
        else:
            self._show_title_screen()

    def _show_title_screen(self) -> None:
        self.setBackgroundColor(1.0, 1.0, 1.0, 1)
        self._title_root = DirectFrame(
            frameColor=(1.0, 1.0, 1.0, 1.0),
            frameSize=(-2.0, 2.0, -2.0, 2.0),
            parent=self.aspect2d,
        )
        DirectLabel(
            text="Crazy Taxi",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.28),
            scale=0.16,
            text_fg=(0.08, 0.08, 0.1, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectButton(
            text="Start Driving",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.12),
            scale=0.075,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.12, 0.72, 0.28, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._start_driving,
        )
        self.accept("escape", sys.exit)

    def _start_driving(self) -> None:
        if self._playing:
            return
        self._playing = True
        title = getattr(self, "_title_root", None)
        if title is not None:
            title.destroy()
            self._title_root = None
        self.setBackgroundColor(0.7, 0.78, 0.88, 1)
        self._world.show()
        self._bind_controls()
        self._update_camera()

    def _build_ground(self) -> None:
        ground_top = _ROAD_Z - _ROAD_THICKNESS * 0.5
        ground_center_z = ground_top - _THICKNESS * 0.5
        self._ground = box_instance(
            self._world,
            (_BOUNDS_EAST - _BOUNDS_WEST) + _GROUND_PAD,
            (_BOUNDS_NORTH - _BOUNDS_SOUTH) + _GROUND_PAD,
            _THICKNESS,
        )
        self._ground.setPos(
            (_BOUNDS_WEST + _BOUNDS_EAST) / 2,
            (_BOUNDS_SOUTH + _BOUNDS_NORTH) / 2,
            ground_center_z,
        )
        self._ground.setMaterial(lawn_material(), 1)
        self._ground_z = ground_top

    def _build_road_grid(self) -> None:
        """Axis-aligned street grid with evenly spaced blocks."""
        n = _GRID_BLOCKS
        road_w = _ROAD_WIDTH
        # Outer road edges sit inside the plate by a small margin.
        span = (_BOUNDS_EAST - _BOUNDS_WEST) - 2.0 * _GRID_MARGIN
        # span = n * block + (n + 1) * road_w  → equal lawn blocks between roads.
        block = (span - (n + 1) * road_w) / n
        if block <= 0.0:
            raise ValueError("Road grid does not fit the plate; reduce width or blocks")

        step = block + road_w
        first_center = -span * 0.5 + road_w * 0.5
        centers = [first_center + i * step for i in range(n + 1)]
        road_len = span
        road_mat = road_material()
        # Sit just above the lawn so asphalt wins depth without z-fighting.
        z = self._ground_z + _ROAD_THICKNESS * 0.5 + 0.01

        self._road_centers = centers
        self._road_surface_z = z + _ROAD_THICKNESS * 0.5
        self._roads = self._world.attachNewNode("roads")
        for x in centers:
            strip = box_instance(self._roads, road_w, road_len, _ROAD_THICKNESS)
            strip.setPos(x, 0.0, z)
            strip.setMaterial(road_mat, 1)
        for y in centers:
            strip = box_instance(self._roads, road_len, road_w, _ROAD_THICKNESS)
            strip.setPos(0.0, y, z)
            strip.setMaterial(road_mat, 1)

    def _spawn_player_car(self) -> None:
        """Yellow player car on the centre crossroads, sitting on the asphalt."""
        # With an even block count the middle road is exactly at the origin.
        mid = self._road_centers[len(self._road_centers) // 2]
        self._player_car = make_player_car(self._world)
        self._player_car.setPos(mid, mid, self._road_surface_z)
        # Face north along the centre N–S road.
        self._player_car.setH(0.0)

    def _build_lighting(self) -> None:
        ambient = AmbientLight("ambient")
        ambient.setColor((0.45, 0.48, 0.5, 1))
        ambient_np = self.render.attachNewNode(ambient)
        self.render.setLight(ambient_np)

        sun = DirectionalLight("sun")
        sun.setColor((0.95, 0.92, 0.85, 1))
        sun_np = self.render.attachNewNode(sun)
        sun_np.setHpr(45, -55, 0)
        self.render.setLight(sun_np)

    def _setup_camera(self) -> None:
        self.camLens.setFar(_CAMERA_FAR)
        self.camLens.setNear(0.05)
        # Chase camera tuned for the sedan scale.
        self._chase_back = 3.2
        self._chase_height = 1.45
        self._chase_look_ahead = 2.0
        self._chase_yaw_offset = 0.0
        self.min_distance = 1.5
        self.max_distance = 12.0
        self.dragging = False
        self._drag_moved = False
        self._press_x = 0.0
        self._press_y = 0.0
        self.last_x = 0.0
        self.last_y = 0.0
        self._click_drag_threshold = 0.02

    def _setup_fps_counter(self) -> None:
        self._fps_text = OnscreenText(
            text="0 FPS",
            parent=self.a2dBottomRight,
            pos=(-0.04, 0.05),
            scale=0.045,
            fg=(0.15, 0.15, 0.18, 0.85),
            shadow=(1.0, 1.0, 1.0, 0.55),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._fps_accum = 0.0
        self._fps_frames = 0
        self.taskMgr.add(self._fps_task, "fps-counter")

    def _fps_task(self, task):
        dt = self.clock.getDt()
        self._fps_accum += dt
        self._fps_frames += 1
        if self._fps_accum >= 0.25:
            fps = self._fps_frames / self._fps_accum
            self._fps_text.setText(f"{fps:.0f} FPS")
            self._fps_accum = 0.0
            self._fps_frames = 0
        return task.cont

    def _bind_controls(self) -> None:
        self.accept("escape", sys.exit)
        for key in self._keys:
            self.accept(key, self._set_key, [key, True])
            self.accept(f"{key}-up", self._set_key, [key, False])
        self.accept("wheel_up", self._zoom, [0.94])
        self.accept("wheel_down", self._zoom, [1.0 / 0.94])
        self.accept("mouse1", self._start_drag)
        self.accept("mouse1-up", self._end_drag)
        if not self.taskMgr.hasTaskNamed("drive-car"):
            self.taskMgr.add(self._drive_task, "drive-car")
        if not self.taskMgr.hasTaskNamed("drag-camera"):
            self.taskMgr.add(self._drag_task, "drag-camera")

    def _set_key(self, key: str, down: bool) -> None:
        self._keys[key] = down

    def _drive_task(self, task):
        if not self._playing:
            return task.cont

        dt = min(self.clock.getDt(), 0.05)
        throttle = 0.0
        if self._keys["w"]:
            throttle += 1.0
        if self._keys["s"]:
            throttle -= 1.0

        if throttle > 0.0:
            self._car_speed = min(
                _CAR_MAX_SPEED, self._car_speed + _CAR_ACCEL * throttle * dt
            )
        elif throttle < 0.0:
            self._car_speed = max(
                -_CAR_MAX_SPEED * 0.45,
                self._car_speed + _CAR_BRAKE * throttle * dt,
            )
        elif self._car_speed > 0.0:
            self._car_speed = max(0.0, self._car_speed - _CAR_COAST * dt)
        elif self._car_speed < 0.0:
            self._car_speed = min(0.0, self._car_speed + _CAR_COAST * dt)

        steer = 0.0
        if self._keys["a"]:
            steer += 1.0
        if self._keys["d"]:
            steer -= 1.0
        if steer != 0.0 and abs(self._car_speed) > 0.2:
            # Turn harder at low speed; reverse flips steer direction.
            speed_factor = min(1.0, abs(self._car_speed) / 8.0)
            turn = steer * _CAR_TURN_RATE * speed_factor * dt
            if self._car_speed < 0.0:
                turn = -turn
            self._player_car.setH(self._player_car.getH() + turn)

        heading = math.radians(self._player_car.getH())
        # Local +Y is forward on the car mesh.
        dx = -math.sin(heading) * self._car_speed * dt
        dy = math.cos(heading) * self._car_speed * dt
        x = self._player_car.getX() + dx
        y = self._player_car.getY() + dy
        lo = -_HALF + _CAR_BOUNDS_PAD
        hi = _HALF - _CAR_BOUNDS_PAD
        if x < lo or x > hi or y < lo or y > hi:
            self._car_speed *= 0.35
        x = max(lo, min(hi, x))
        y = max(lo, min(hi, y))
        self._player_car.setPos(x, y, self._road_surface_z)
        self._update_camera()
        return task.cont

    def _update_camera(self) -> None:
        car = self._player_car
        heading = math.radians(car.getH() + self._chase_yaw_offset)
        back = self._chase_back
        height = self._chase_height
        cx = car.getX() + math.sin(heading) * back
        cy = car.getY() - math.cos(heading) * back
        cz = car.getZ() + height
        self.camera.setPos(cx, cy, cz)
        look_x = car.getX() - math.sin(heading) * self._chase_look_ahead
        look_y = car.getY() + math.cos(heading) * self._chase_look_ahead
        self.camera.lookAt(look_x, look_y, car.getZ() + 0.45)

    def _zoom(self, factor: float) -> None:
        if not self._playing:
            return
        self._chase_back = min(
            self.max_distance, max(self.min_distance, self._chase_back * factor)
        )
        self._chase_height = min(4.0, max(0.6, self._chase_height * factor))
        self._update_camera()

    def _start_drag(self) -> None:
        if not self._playing or not self.mouseWatcherNode.hasMouse():
            return
        self.dragging = True
        self._drag_moved = False
        self.last_x = self.mouseWatcherNode.getMouseX()
        self.last_y = self.mouseWatcherNode.getMouseY()
        self._press_x = self.last_x
        self._press_y = self.last_y

    def _end_drag(self) -> None:
        self.dragging = False

    def _drag_task(self, task):
        if not self._playing:
            return task.cont
        if self.dragging and self.mouseWatcherNode.hasMouse():
            x = self.mouseWatcherNode.getMouseX()
            y = self.mouseWatcherNode.getMouseY()
            if (
                abs(x - self._press_x) > self._click_drag_threshold
                or abs(y - self._press_y) > self._click_drag_threshold
            ):
                self._drag_moved = True
            if self._drag_moved:
                dx = x - self.last_x
                dy = y - self.last_y
                self._chase_yaw_offset -= dx * 120.0
                self._chase_height = max(0.6, min(4.0, self._chase_height + dy * 1.5))
                self._update_camera()
            self.last_x = x
            self.last_y = y
        return task.cont

    def capture(self) -> None:
        for _ in range(3):
            self.graphicsEngine.renderFrame()
        path = Filename.fromOsSpecific(self.screenshot_path)
        if not self.win.saveScreenshot(path):
            raise SystemExit(f"Could not write {self.screenshot_path}")
        print(f"Wrote {self.screenshot_path}")
