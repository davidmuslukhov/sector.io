"""Minimal ShowBase scene that demos the road-graph GPS.

Run::

    python -m city.gps_demo

WASD drive the taxi. Press R to re-roll a fare. Drive into the green
PICKUP zone, then the orange DROPOFF zone. The ground line follows A*
road centerlines around the city blocks.
"""

from __future__ import annotations

import math
import random
import sys

from panda3d.core import (
    AmbientLight,
    DirectionalLight,
    Material,
    TextNode,
    Vec3,
    loadPrcFileData,
)
from direct.gui.OnscreenText import OnscreenText
from direct.showbase.ShowBase import ShowBase

from city.car import make_player_car
from city.gps import (
    DROPOFF_LINE_COLOR,
    FareZone,
    GuidanceVisuals,
    Navigator,
    PICKUP_LINE_COLOR,
    make_grid_graph,
)
from city.materials import lawn_material, road_material
from city.mesh import box_instance

# --- Mock city layout -------------------------------------------------------
_GRID_N = 5  # intersections per side → (N-1)×(N-1) blocks
_SPACING = 14.0  # meters between neighboring intersections
_ROAD_WIDTH = 2.6
_BLOCK = _SPACING - _ROAD_WIDTH
_PLATE = (_GRID_N - 1) * _SPACING + 18.0
_SURFACE_Z = 0.05
_ARRIVAL_RADIUS = 2.8
_ZONE_RADIUS = 4.0

_CAR_MAX_SPEED = 28.0
_CAR_ACCEL = 36.0
_CAR_BRAKE = 46.0
_CAR_COAST = 16.0
_CAR_TURN_RATE = 125.0


def _configure_window() -> None:
    loadPrcFileData("", "load-display pandagl")
    loadPrcFileData("", "win-size 1100 720")
    loadPrcFileData("", "window-title Crazy Taxi GPS Demo")
    loadPrcFileData("", "sync-video 0")
    loadPrcFileData("", "audio-library-name null")
    loadPrcFileData("", "show-frame-rate-meter 0")
    loadPrcFileData("", "framebuffer-multisample 0")


class GpsDemo(ShowBase):
    """Driveable mock grid that shows road-following GPS guidance."""

    def __init__(self) -> None:
        _configure_window()
        super().__init__()
        self.disableMouse()
        self.setBackgroundColor(0.55, 0.72, 0.88, 1)

        self._keys = {"w": False, "a": False, "s": False, "d": False}
        self._car_speed = 0.0

        self._world = self.render.attachNewNode("world")
        self._build_ground()
        self._build_roads_and_blocks()
        self._build_graph()
        self._spawn_car()
        self._build_gps()
        self._build_lighting()
        self._setup_camera()
        self._setup_hud()
        self._bind_controls()

        self._roll_new_fare()
        self.taskMgr.add(self._update_task, "gps-demo-update")

    # -- scenery -------------------------------------------------------------

    def _build_ground(self) -> None:
        ground = box_instance(self._world, _PLATE, _PLATE, 0.12)
        ground.setPos(0.0, 0.0, -0.06)
        ground.setMaterial(lawn_material(), 1)

    def _build_roads_and_blocks(self) -> None:
        """Draw the street grid and solid building pads in each block."""
        half = (_GRID_N - 1) * _SPACING * 0.5
        centers = [-half + i * _SPACING for i in range(_GRID_N)]
        self._centers = centers
        span = (_GRID_N - 1) * _SPACING + _ROAD_WIDTH
        road_mat = road_material()
        z = _SURFACE_Z

        roads = self._world.attachNewNode("roads")
        for x in centers:
            strip = box_instance(roads, _ROAD_WIDTH, span, 0.08)
            strip.setPos(x, 0.0, z)
            strip.setMaterial(road_mat, 1)
        for y in centers:
            strip = box_instance(roads, span, _ROAD_WIDTH, 0.08)
            strip.setPos(0.0, y, z)
            strip.setMaterial(road_mat, 1)

        # Opaque "buildings" so a diagonal shortcut would clearly be wrong.
        blocks = self._world.attachNewNode("blocks")
        rng = random.Random(7)
        for iy in range(_GRID_N - 1):
            for ix in range(_GRID_N - 1):
                cx = (centers[ix] + centers[ix + 1]) * 0.5
                cy = (centers[iy] + centers[iy + 1]) * 0.5
                h = 2.5 + rng.random() * 5.5
                pad = box_instance(blocks, _BLOCK * 0.82, _BLOCK * 0.82, h)
                pad.setPos(cx, cy, h * 0.5)
                shade = 0.35 + 0.45 * rng.random()
                mat = Material()
                mat.setAmbient((shade * 0.35, shade * 0.38, shade * 0.42, 1))
                mat.setDiffuse((shade * 0.7, shade * 0.72, shade * 0.78, 1))
                mat.setSpecular((0.2, 0.2, 0.22, 1))
                mat.setShininess(18.0)
                pad.setMaterial(mat, 1)

    def _build_graph(self) -> None:
        self._graph = make_grid_graph(
            _GRID_N, _GRID_N, _SPACING, z=_SURFACE_Z + 0.05
        )
        # Tiny markers at intersections (debug / readability).
        dots = self._world.attachNewNode("intersections")
        dot_mat = Material()
        dot_mat.setDiffuse((0.95, 0.85, 0.2, 1))
        dot_mat.setAmbient((0.4, 0.35, 0.1, 1))
        dot_mat.setEmission((0.35, 0.3, 0.05, 1))
        for pos in self._graph.nodes.values():
            dot = box_instance(dots, 0.45, 0.45, 0.12)
            dot.setPos(pos.x, pos.y, _SURFACE_Z + 0.08)
            dot.setMaterial(dot_mat, 1)

    def _spawn_car(self) -> None:
        # Start at the center intersection, facing +Y (north).
        mid = self._centers[_GRID_N // 2]
        self._car = make_player_car(self._world)
        self._car.setPos(mid, mid, _SURFACE_Z + 0.04)
        self._car.setH(0.0)

    def _build_gps(self) -> None:
        self._navigator = Navigator(self._graph, arrival_radius=_ARRIVAL_RADIUS)
        self._guidance = GuidanceVisuals(self._world, line_color=PICKUP_LINE_COLOR)
        self._pickup_zone = FareZone(self._world, kind="pickup", radius=_ZONE_RADIUS)
        self._dropoff_zone = FareZone(self._world, kind="dropoff", radius=_ZONE_RADIUS)
        self._fare_phase = "idle"

    def _build_lighting(self) -> None:
        ambient = AmbientLight("ambient")
        ambient.setColor((0.42, 0.45, 0.48, 1))
        self.render.setLight(self.render.attachNewNode(ambient))

        sun = DirectionalLight("sun")
        sun.setColor((0.95, 0.92, 0.85, 1))
        sun_np = self.render.attachNewNode(sun)
        sun_np.setHpr(40, -50, 0)
        self.render.setLight(sun_np)

    def _setup_camera(self) -> None:
        self.camLens.setNear(0.05)
        self.camLens.setFar(2000.0)
        self._chase_back = 9.0
        self._chase_height = 5.5
        self._chase_look_ahead = 4.0

    def _setup_hud(self) -> None:
        self._hud = OnscreenText(
            text="",
            parent=self.a2dTopLeft,
            pos=(0.06, -0.08),
            scale=0.045,
            fg=(0.08, 0.1, 0.12, 0.95),
            shadow=(1, 1, 1, 0.55),
            align=TextNode.ALeft,
            mayChange=True,
        )
        OnscreenText(
            text="WASD drive · R new fare · Esc quit",
            parent=self.a2dBottomLeft,
            pos=(0.06, 0.06),
            scale=0.038,
            fg=(0.1, 0.12, 0.14, 0.85),
            shadow=(1, 1, 1, 0.45),
            align=TextNode.ALeft,
        )

    def _bind_controls(self) -> None:
        self.accept("escape", sys.exit)
        self.accept("r", self._roll_new_fare)
        self.accept("R", self._roll_new_fare)
        for key in self._keys:
            self.accept(key, self._set_key, [key, True])
            self.accept(f"{key}-up", self._set_key, [key, False])

    def _set_key(self, key: str, down: bool) -> None:
        self._keys[key] = down

    # -- fare pickup / drop-off ----------------------------------------------

    def _roll_new_fare(self) -> None:
        """Spawn pickup + drop-off zones and route to the pickup."""
        car_pos = self._car.getPos()
        here = self._graph.nearest_node(car_pos)
        candidates = [nid for nid in self._graph.nodes if nid != here]
        weights = [
            (self._graph.nodes[nid] - car_pos).length() ** 2 for nid in candidates
        ]
        pickup_id = random.choices(candidates, weights=weights, k=1)[0]
        pickup = Vec3(self._graph.nodes[pickup_id])

        drop_candidates = [nid for nid in candidates if nid != pickup_id]
        drop_weights = [
            (self._graph.nodes[nid] - pickup).length() ** 2 for nid in drop_candidates
        ]
        drop_id = random.choices(drop_candidates, weights=drop_weights, k=1)[0]
        dropoff = Vec3(self._graph.nodes[drop_id])

        self._fare_dropoff = dropoff
        self._fare_phase = "pickup"
        self._pickup_zone.set_pos(pickup)
        self._dropoff_zone.set_pos(dropoff)
        self._dropoff_zone.hide()

        self._guidance.set_line_color(PICKUP_LINE_COLOR)
        path = self._navigator.set_destination(car_pos, pickup)
        hops = max(0, len(path) - 1)
        self._status = f"PICKUP  ·  {hops} hops  ·  R new fare"

    def _update_fare(self) -> None:
        car_pos = self._car.getPos()
        if self._fare_phase == "pickup" and self._pickup_zone.contains(car_pos):
            self._fare_phase = "dropoff"
            self._pickup_zone.hide()
            self._dropoff_zone.show()
            self._guidance.set_line_color(DROPOFF_LINE_COLOR)
            path = self._navigator.set_destination(car_pos, self._fare_dropoff)
            hops = max(0, len(path) - 1)
            self._status = f"DROPOFF  ·  {hops} hops  ·  R new fare"
        elif self._fare_phase == "dropoff" and self._dropoff_zone.contains(car_pos):
            self._status = "Fare complete!"
            self._roll_new_fare()

    # -- frame loop ----------------------------------------------------------

    def _update_task(self, task):
        dt = min(self.clock.getDt(), 0.05)
        self._drive(dt)
        self._navigator.update(self._car.getPos())
        self._update_fare()
        self._guidance.update(self._car, self._navigator, dt=dt)
        self._update_camera()
        self._update_hud()
        return task.cont

    def _drive(self, dt: float) -> None:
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
            speed_factor = min(1.0, abs(self._car_speed) / 8.0)
            turn = steer * _CAR_TURN_RATE * speed_factor * dt
            if self._car_speed < 0.0:
                turn = -turn
            self._car.setH(self._car.getH() + turn)

        heading = math.radians(self._car.getH())
        dx = -math.sin(heading) * self._car_speed * dt
        dy = math.cos(heading) * self._car_speed * dt
        limit = _PLATE * 0.5 - 2.0
        x = max(-limit, min(limit, self._car.getX() + dx))
        y = max(-limit, min(limit, self._car.getY() + dy))
        self._car.setPos(x, y, _SURFACE_Z + 0.04)

    def _update_camera(self) -> None:
        car = self._car
        heading = math.radians(car.getH())
        cx = car.getX() + math.sin(heading) * self._chase_back
        cy = car.getY() - math.cos(heading) * self._chase_back
        self.camera.setPos(cx, cy, car.getZ() + self._chase_height)
        look_x = car.getX() - math.sin(heading) * self._chase_look_ahead
        look_y = car.getY() + math.cos(heading) * self._chase_look_ahead
        self.camera.lookAt(look_x, look_y, car.getZ() + 0.6)

    def _update_hud(self) -> None:
        phase = getattr(self, "_fare_phase", "idle")
        nxt = self._navigator.next_waypoint
        if phase == "pickup" and self._navigator.arrived:
            status = f"{getattr(self, '_status', '')}\nEnter the green PICKUP zone"
        elif phase == "dropoff" and self._navigator.arrived:
            status = f"{getattr(self, '_status', '')}\nEnter the orange DROPOFF zone"
        elif nxt is None:
            status = getattr(self, "_status", "No route")
        else:
            remaining = len(self._navigator.remaining_waypoints)
            label = "PICKUP" if phase == "pickup" else "DROPOFF"
            status = (
                f"{getattr(self, '_status', '')}\n"
                f"{label} next: ({nxt.x:.1f}, {nxt.y:.1f})  ·  {remaining} left"
            )
        self._hud.setText(status)


def main() -> None:
    GpsDemo().run()


if __name__ == "__main__":
    main()
