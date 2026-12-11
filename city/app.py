"""ShowBase app: title screen then green base plate."""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path

from panda3d.core import (
    AmbientLight,
    BitMask32,
    DirectionalLight,
    Filename,
    Fog,
    TextNode,
    Vec3,
)
from direct.gui.DirectGui import DirectButton, DirectFrame, DirectLabel
from direct.gui.OnscreenText import OnscreenText
from direct.showbase.ShowBase import ShowBase

from city.airport import airport_footprint, airport_north_extent, build_airport
from city.car import make_player_car
from city.collision import CollisionWorld
from city.downtown import build_downtown
from city.enforcement import EnforcementManager, PlayerDriveState
from city.fare import (
    FarePayout,
    compute_payout,
    estimate_payout,
    format_seconds,
    leg_speed_bonus,
    par_time,
    path_length,
)
from city.gps import (
    DROPOFF_LINE_COLOR,
    FareZone,
    GuidanceVisuals,
    Navigator,
    PICKUP_LINE_COLOR,
    attach_highway_loop,
    find_path_astar,
    make_graph_from_centers,
)
from city.materials import building_material, highway_material, lawn_material, road_material
from city.mesh import box_instance, ring_sector_instance
from city.minimap import MiniMap
from city.npc_traffic import NpcTraffic
from city.residential import build_townhouses
from city.suburb import _OUTER_LOT_DEPTH, build_spur_housing
from city.timeofday import Atmosphere, TimeOfDay
from city.traffic_lights import build_traffic_lights
from city.trees import build_ambiance_trees
from city.university import build_university, university_radius
from city.weather import PrecipitationFX, WeatherCycle, apply_weather

# Outer ring highway; city grid sits inside its inner edge.
_HIGHWAY_WIDTH = 5.0
_HIGHWAY_CLEARANCE = 2.5  # plate edge → outer highway edge
_CITY_TO_HIGHWAY_GAP = 2.0  # lawn strip between city streets and highway
_HIGHWAY_CORNER_R = 22.0  # centerline radius for softened corners
_HIGHWAY_CORNER_SEGS = 10

# Even city grid: N×N lawn blocks separated by equal road spacing.
# Block size matches the previous 14×14 layout; plate grows with N.
_GRID_BLOCKS = 15
_ROAD_WIDTH = 2.4
_ARTERIAL_WIDTH = 4.0  # 8th N–S and E–W streets (wider, meet the highway)
_ARTERIAL_INDEX = 7  # 0-based; 8th road from each outer edge
_ARTERIAL_NORTH_EXTEND = 25.0  # extra N–S arterial length past the north highway
_ARTERIAL_SOUTH_EXTEND = 25.0  # extra N–S arterial length past the south highway
_ARTERIAL_EAST_EXTEND = 50.0  # extra E–W arterial length past the east highway
_ARTERIAL_WEST_EXTEND = 50.0  # extra E–W arterial length past the west highway
# Side streets branching off the E–W arterial spurs past the highway.
_SPUR_COLLECTOR_OFFSET = 14.0  # N/S distance from arterial to parallel roads
_SPUR_CROSS_SPACING = 12.0
_SPUR_HIGHWAY_GAP = 3.0  # lawn gap so spur horizontals never meet the highway
_SOUTH_LOOP_R = 14.0  # centerline radius of the tip loop
_SOUTH_LOOP_WIDTH = _ARTERIAL_WIDTH
_SOUTH_LOOP_SEGS = 24
_BLOCK_SIZE = 11.142857142857142
_GRID_SPAN = _GRID_BLOCKS * _BLOCK_SIZE + (_GRID_BLOCKS + 1) * _ROAD_WIDTH

# Place the highway outside the grid. Rounded corners bulge inward, so the
# centerline half-extent is driven by the diagonal inner-arc clearance (not
# just the axis gap); otherwise the arcs cut through the outer streets.
_CITY_OUTER = _GRID_SPAN * 0.5
_HIGHWAY_INNER_R = _HIGHWAY_CORNER_R - _HIGHWAY_WIDTH * 0.5
_HIGHWAY_HALF = max(
    _CITY_OUTER + _CITY_TO_HIGHWAY_GAP + _HIGHWAY_WIDTH * 0.5,
    _CITY_OUTER
    + _CITY_TO_HIGHWAY_GAP
    + _HIGHWAY_CORNER_R
    - _HIGHWAY_INNER_R / math.sqrt(2.0),
)
_HALF = _HIGHWAY_HALF + _HIGHWAY_CLEARANCE + _HIGHWAY_WIDTH * 0.5
_GRID_MARGIN = _HALF - _CITY_OUTER
# Plate grows east/west for the horizontal arterial spurs.
_BOUNDS_WEST = -(_HIGHWAY_HALF + _ARTERIAL_WEST_EXTEND + _HIGHWAY_CLEARANCE)
_BOUNDS_EAST = _HIGHWAY_HALF + _ARTERIAL_EAST_EXTEND + _HIGHWAY_CLEARANCE
# Plate grows south for the arterial spur, tip loop, and university campus.
_SOUTH_LOOP_OUTER = _SOUTH_LOOP_R + _SOUTH_LOOP_WIDTH * 0.5
_BOUNDS_SOUTH = -(
    _HIGHWAY_HALF
    + _ARTERIAL_SOUTH_EXTEND
    + university_radius(_SOUTH_LOOP_OUTER)
    + _HIGHWAY_CLEARANCE
)
# Plate grows north for the arterial spur and the airport beyond its tip.
_BOUNDS_NORTH = (
    _HIGHWAY_HALF
    + _ARTERIAL_NORTH_EXTEND
    + airport_north_extent()
    + _HIGHWAY_CLEARANCE
)
_GROUND_PAD = 8.0
_THICKNESS = 0.16
_ROAD_Z = 0.0
_ROAD_THICKNESS = 0.1
_CAMERA_FAR = 10000.0

# Arcade-style WASD drive feel.
_CAR_MAX_SPEED = 24.0
_CAR_ACCEL = 38.0
_CAR_BRAKE = 48.0
_CAR_COAST = 18.0
_CAR_TURN_RATE = 280.0
# Arrow keys steer at this fraction of A/D (gentle lane adjustments).
_CAR_ARROW_STEER_SCALE = 0.3
# Reach full turn authority by this speed (lower = snappier low-speed steering).
_CAR_TURN_FULL_SPEED = 6.0
_CAR_BOUNDS_PAD = 2.0
# Circle proxy for the sedan (half-width ~0.3); slightly larger so bumps feel solid.
_CAR_COLLIDE_RADIUS = 0.42
# Sub-step moves so fast travel cannot tunnel through thin trunks.
_CAR_COLLIDE_STEP = 0.35
# Off asphalt (lawn / forest / pads): half of on-road top speed.
_CAR_OFFROAD_SPEED_SCALE = 0.5
_ON_ROAD_PAD = 0.22

# Bird's-eye map view.
_MAP_HEIGHT = 280.0
_MAP_PAN_SPEED = 70.0
_MAP_BOUNDS_PAD = 8.0

# Road-graph GPS: snap radius + how far a new fare should be.
_GPS_ARRIVAL_RADIUS = 3.5
_GPS_MIN_DEST_DIST = 40.0
_FARE_ZONE_RADIUS = 5.0
_FARE_LEG_MIN_DIST = 45.0
_RECEIPT_SECONDS = 3.5
_HIGHSCORE_PATH = Path.home() / ".crazy_taxi_highscore"

# Shared window RGBs (must match downtown / residential / suburb).
_GLASS_LIT_RGB = (0.35, 0.42, 0.5)
_RESIDENTIAL_WINDOW_RGB = (0.2, 0.3, 0.38)
_SUBURB_WINDOW_RGB = (0.22, 0.32, 0.4)
_HEADLIGHT_EMIT_DAY = (0.35, 0.35, 0.28)
_HEADLIGHT_EMIT_NIGHT = (0.95, 0.95, 0.72)
_WINDOW_EMIT_NIGHT = (0.55, 0.42, 0.18)


class CityApp(ShowBase):
    def __init__(self, screenshot: str | None = None) -> None:
        super().__init__()
        self.screenshot_path = screenshot
        self.disableMouse()
        self.render.setShaderAuto(False)
        # Chase cam = bit 0; minimap = bit 1 (see MiniMap). Lets us drop
        # woodland from the secondary pass without touching main-view quality.
        self.camNode.setCameraMask(BitMask32.bit(0))
        self._playing = False
        self._map_mode = False
        self._keys = {
            "w": False,
            "a": False,
            "s": False,
            "d": False,
            "arrow_left": False,
            "arrow_right": False,
        }
        self._car_speed = 0.0
        self._map_x = 0.0
        self._map_y = 0.0
        self._time_of_day = TimeOfDay(hour=10.0)
        self._weather = WeatherCycle()
        self._last_clock_text = ""
        self._last_weather_label = ""
        self._last_window_glow = -1.0
        self._last_headlight_boost = -1.0
        self._high_score = self._load_high_score()

        self._world = self.render.attachNewNode("world")
        self._colliders = CollisionWorld(cell_size=8.0)
        self._build_ground()
        self._build_road_grid()
        self._build_arterial_spurs()
        self._build_spur_housing()
        self._build_south_loop()
        self._build_university()
        self._build_downtown()
        self._build_townhouses()
        self._build_highway_loop()
        self._build_airport()
        self._build_trees()
        self._build_traffic_lights()
        self._spawn_player_car()
        self._setup_gps()
        self._spawn_npc_traffic()
        self._spawn_enforcement()
        self._build_lighting()
        self._precip = PrecipitationFX(self.render)
        self._setup_camera()
        self._setup_minimap()
        self._setup_fps_counter()
        self._setup_clock_hud()
        self._camera_shake = 0.0
        self._world.hide()
        if screenshot:
            self._start_driving()
        else:
            self._show_title_screen()

    def _show_title_screen(self) -> None:
        self.setBackgroundColor(1.0, 1.0, 1.0, 1)
        if hasattr(self, "_precip"):
            self._precip.set_mode(None, 0.0)
        if hasattr(self, "_clock_text"):
            self._clock_text.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        if hasattr(self, "_score_hud"):
            self._score_hud.hide()
        if hasattr(self, "_fare_hud"):
            self._fare_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.hide()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_enforcement_flash"):
            self._enforcement_flash.hide()
        self._cancel_receipt(roll_next=False)
        self._title_root = DirectFrame(
            frameColor=(1.0, 1.0, 1.0, 1.0),
            frameSize=(-2.0, 2.0, -2.0, 2.0),
            parent=self.aspect2d,
        )
        DirectLabel(
            text="Crazy Taxi",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.32),
            scale=0.16,
            text_fg=(0.08, 0.08, 0.1, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectLabel(
            text=f"High Score  ${self._high_score:.0f}",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.10),
            scale=0.065,
            text_fg=(0.22, 0.22, 0.26, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectButton(
            text="Start Driving",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.14),
            scale=0.075,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.12, 0.72, 0.28, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._start_driving,
        )
        DirectButton(
            text="Map View",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.32),
            scale=0.075,
            pad=(0.45, 0.28),
            text_fg=(0.12, 0.1, 0.05, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.95, 0.82, 0.12, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._enter_map_mode,
        )
        self.accept("escape", sys.exit)

    def _dismiss_title(self) -> None:
        title = getattr(self, "_title_root", None)
        if title is not None:
            title.destroy()
            self._title_root = None

    @staticmethod
    def _load_high_score() -> float:
        try:
            return max(0.0, float(_HIGHSCORE_PATH.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            return 0.0

    def _save_high_score(self) -> None:
        try:
            _HIGHSCORE_PATH.write_text(f"{self._high_score:.0f}\n", encoding="utf-8")
        except OSError:
            pass

    def _maybe_update_high_score(self) -> None:
        if self._cash <= self._high_score:
            return
        self._high_score = self._cash
        self._save_high_score()

    def _start_driving(self) -> None:
        if self._playing or self._map_mode:
            return
        self._playing = True
        self._cash = 0.0
        self._bonus_time = 0.0
        self._camera_shake = 0.0
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        self._dismiss_title()
        self._world.show()
        self._apply_current_atmosphere(update_sky=True)
        self._clock_text.show()
        self._bind_controls()
        self._roll_new_fare()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.show()
            self._update_patrol_hud()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        self._minimap.show()
        self._minimap.update(self._player_car)
        self._update_camera()
        if not self.taskMgr.hasTaskNamed("time-of-day"):
            self.taskMgr.add(self._time_task, "time-of-day")

    def _enter_map_mode(self) -> None:
        if self._playing or self._map_mode:
            return
        self._map_mode = True
        self._dismiss_title()
        self._apply_current_atmosphere(update_sky=True)
        self._world.show()
        self._map_x = 0.0
        self._map_y = 0.0
        for key in self._keys:
            self._keys[key] = False
        self._bind_map_controls()
        self._update_map_camera()

    def _exit_map_mode(self) -> None:
        if not self._map_mode:
            return
        self._map_mode = False
        self._ignore_map_controls()
        if self.taskMgr.hasTaskNamed("map-pan"):
            self.taskMgr.remove("map-pan")
        for key in self._keys:
            self._keys[key] = False
        self._world.hide()
        self._show_title_screen()

    def _bind_map_controls(self) -> None:
        self.accept("escape", sys.exit)
        self.accept("backspace", self._exit_map_mode)
        for key in self._keys:
            self.accept(key, self._set_key, [key, True])
            self.accept(f"{key}-up", self._set_key, [key, False])
        if not self.taskMgr.hasTaskNamed("map-pan"):
            self.taskMgr.add(self._map_task, "map-pan")

    def _ignore_map_controls(self) -> None:
        self.ignore("backspace")
        for key in self._keys:
            self.ignore(key)
            self.ignore(f"{key}-up")

    def _map_task(self, task):
        if not self._map_mode:
            return task.cont

        dt = min(self.clock.getDt(), 0.05)
        dx = 0.0
        dy = 0.0
        # Screen-aligned pan: W/S north-south, A/D west-east.
        if self._keys["w"]:
            dy += 1.0
        if self._keys["s"]:
            dy -= 1.0
        if self._keys["a"]:
            dx -= 1.0
        if self._keys["d"]:
            dx += 1.0
        if dx != 0.0 or dy != 0.0:
            length = math.hypot(dx, dy)
            dx = dx / length * _MAP_PAN_SPEED * dt
            dy = dy / length * _MAP_PAN_SPEED * dt
            self._map_x = max(
                _BOUNDS_WEST + _MAP_BOUNDS_PAD,
                min(_BOUNDS_EAST - _MAP_BOUNDS_PAD, self._map_x + dx),
            )
            self._map_y = max(
                _BOUNDS_SOUTH + _MAP_BOUNDS_PAD,
                min(_BOUNDS_NORTH - _MAP_BOUNDS_PAD, self._map_y + dy),
            )
            self._update_map_camera()
        return task.cont

    def _update_map_camera(self) -> None:
        self.camera.setPos(self._map_x, self._map_y, _MAP_HEIGHT)
        self.camera.lookAt(self._map_x, self._map_y, 0.0)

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
        """Axis-aligned street grid with evenly spaced blocks.

        The 8th N–S and E–W streets are wider arterials that run out to the
        highway ring so the city connects to the outer loop.
        """
        n = _GRID_BLOCKS
        road_w = _ROAD_WIDTH
        arterial_w = _ARTERIAL_WIDTH
        arterial_i = _ARTERIAL_INDEX
        block = _BLOCK_SIZE
        span = _GRID_SPAN
        step = block + road_w
        first_center = -span * 0.5 + road_w * 0.5
        centers = [first_center + i * step for i in range(n + 1)]
        # Local streets stop at the grid edge; arterials reach the highway and
        # continue past it on all four sides.
        road_len = span
        arterial_len = 2.0 * _HIGHWAY_HALF
        ns_arterial_len = (
            arterial_len + _ARTERIAL_NORTH_EXTEND + _ARTERIAL_SOUTH_EXTEND
        )
        ns_arterial_y = (_ARTERIAL_NORTH_EXTEND - _ARTERIAL_SOUTH_EXTEND) * 0.5
        ew_arterial_len = (
            arterial_len + _ARTERIAL_EAST_EXTEND + _ARTERIAL_WEST_EXTEND
        )
        ew_arterial_x = (_ARTERIAL_EAST_EXTEND - _ARTERIAL_WEST_EXTEND) * 0.5
        road_mat = road_material()
        # Sit just above the lawn so asphalt wins depth without z-fighting.
        z = self._ground_z + _ROAD_THICKNESS * 0.5 + 0.01

        self._road_centers = centers
        self._arterial_center = centers[arterial_i]
        self._road_surface_z = z + _ROAD_THICKNESS * 0.5
        self._roads = self._world.attachNewNode("roads")
        for i, x in enumerate(centers):
            if i == arterial_i:
                strip = box_instance(
                    self._roads, arterial_w, ns_arterial_len, _ROAD_THICKNESS
                )
                strip.setPos(x, ns_arterial_y, z)
            else:
                strip = box_instance(self._roads, road_w, road_len, _ROAD_THICKNESS)
                strip.setPos(x, 0.0, z)
            strip.setMaterial(road_mat, 1)
        for i, y in enumerate(centers):
            if i == arterial_i:
                strip = box_instance(
                    self._roads, ew_arterial_len, arterial_w, _ROAD_THICKNESS
                )
                strip.setPos(ew_arterial_x, y, z)
            else:
                strip = box_instance(self._roads, road_len, road_w, _ROAD_THICKNESS)
                strip.setPos(0.0, y, z)
            strip.setMaterial(road_mat, 1)
        self._roads.flattenStrong()

    def _build_arterial_spurs(self) -> None:
        """Ladder of side streets off the east and west arterial extensions.

        Horizontal collectors stop short of the highway so only the main
        arterial crosses the ring.
        """
        road_w = _ROAD_WIDTH
        road_mat = road_material()
        z = self._ground_z + _ROAD_THICKNESS * 0.5 + 0.01
        y0 = self._arterial_center
        collector_len = 2.0 * _SPUR_COLLECTOR_OFFSET + road_w
        # Outer curb of the highway ring, then a lawn gap.
        hwy_outer = _HIGHWAY_HALF + _HIGHWAY_WIDTH * 0.5
        self._spur_roads = self._world.attachNewNode("spur-roads")

        for sign, extend in (
            (1.0, _ARTERIAL_EAST_EXTEND),
            (-1.0, _ARTERIAL_WEST_EXTEND),
        ):
            tip = _HIGHWAY_HALF + extend
            start = hwy_outer + _SPUR_HIGHWAY_GAP
            spur_len = tip - start
            if spur_len <= road_w:
                continue
            spur_mid_x = sign * (start + tip) * 0.5

            # Parallel collectors north and south — inset from the highway.
            for y_off in (_SPUR_COLLECTOR_OFFSET, -_SPUR_COLLECTOR_OFFSET):
                strip = box_instance(
                    self._spur_roads, spur_len, road_w, _ROAD_THICKNESS
                )
                strip.setPos(spur_mid_x, y0 + y_off, z)
                strip.setMaterial(road_mat, 1)

            # Cross streets along the spur; stop short of the tip so the
            # end cap below is the only vertical on the far side.
            offset = start + _SPUR_CROSS_SPACING * 0.5
            while offset < tip - _SPUR_CROSS_SPACING:
                x = sign * offset
                cross = box_instance(
                    self._spur_roads, road_w, collector_len, _ROAD_THICKNESS
                )
                cross.setPos(x, y0, z)
                cross.setMaterial(road_mat, 1)
                offset += _SPUR_CROSS_SPACING

            # Single vertical at the far end of each spur.
            tip_bar = box_instance(
                self._spur_roads, road_w, collector_len, _ROAD_THICKNESS
            )
            tip_bar.setPos(sign * tip, y0, z)
            tip_bar.setMaterial(road_mat, 1)
        self._spur_roads.flattenStrong()

    def _build_spur_housing(self) -> None:
        """Detached houses in the east/west spur street parcels."""
        self._spur_housing = build_spur_housing(
            self._world,
            arterial_y=self._arterial_center,
            arterial_half_w=_ARTERIAL_WIDTH * 0.5,
            road_width=_ROAD_WIDTH,
            highway_half=_HIGHWAY_HALF,
            highway_width=_HIGHWAY_WIDTH,
            highway_gap=_SPUR_HIGHWAY_GAP,
            collector_offset=_SPUR_COLLECTOR_OFFSET,
            cross_spacing=_SPUR_CROSS_SPACING,
            east_extend=_ARTERIAL_EAST_EXTEND,
            west_extend=_ARTERIAL_WEST_EXTEND,
            surface_z=self._road_surface_z,
            colliders=self._colliders,
        )

    def _build_south_loop(self) -> None:
        """Circular road loop hanging off the southern tip of the N–S arterial."""
        tip_y = -(_HIGHWAY_HALF + _ARTERIAL_SOUTH_EXTEND)
        # Loop center sits south of the tip so the ring meets the arterial end-on.
        self._south_loop_x = self._arterial_center
        self._south_loop_y = tip_y - _SOUTH_LOOP_R
        inner_r = _SOUTH_LOOP_R - _SOUTH_LOOP_WIDTH * 0.5
        outer_r = _SOUTH_LOOP_OUTER
        z = self._ground_z + _ROAD_THICKNESS * 0.5 + 0.011

        self._south_loop = self._world.attachNewNode("south-loop")
        ring = ring_sector_instance(
            self._south_loop,
            inner_r,
            outer_r,
            0.0,
            math.pi * 2.0,
            _ROAD_THICKNESS,
            segments=_SOUTH_LOOP_SEGS,
        )
        ring.setPos(self._south_loop_x, self._south_loop_y, z)
        ring.setMaterial(road_material(), 1)
        self._south_loop.flattenStrong()

    def _build_university(self) -> None:
        """Campus around the southern loop: quad inside, halls outside the road."""
        inner_r = _SOUTH_LOOP_R - _SOUTH_LOOP_WIDTH * 0.5
        self._university = build_university(
            self._world,
            self._south_loop_x,
            self._south_loop_y,
            loop_inner_r=inner_r,
            loop_outer_r=_SOUTH_LOOP_OUTER,
            surface_z=self._road_surface_z,
            arterial_half_w=_ARTERIAL_WIDTH * 0.5,
            colliders=self._colliders,
        )

    def _build_highway_loop(self) -> None:
        """Ring around the city: straight legs with gently rounded corners."""
        hwy_w = _HIGHWAY_WIDTH
        half = _HIGHWAY_HALF
        corner_r = min(_HIGHWAY_CORNER_R, half * 0.45)
        straight = 2.0 * (half - corner_r)
        if straight <= 0.0:
            raise ValueError("Highway corner radius leaves no straight run")
        z = self._ground_z + _ROAD_THICKNESS * 0.5 + 0.012
        mat = highway_material()
        inner_r = corner_r - hwy_w * 0.5
        outer_r = corner_r + hwy_w * 0.5

        self._highway = self._world.attachNewNode("highway")
        # Straight N–S and E–W legs stop where the corner arcs begin.
        for x in (-half, half):
            strip = box_instance(self._highway, hwy_w, straight, _ROAD_THICKNESS)
            strip.setPos(x, 0.0, z)
            strip.setMaterial(mat, 1)
        for y in (-half, half):
            strip = box_instance(self._highway, straight, hwy_w, _ROAD_THICKNESS)
            strip.setPos(0.0, y, z)
            strip.setMaterial(mat, 1)

        # Quarter-circle arcs at each corner (centerline radius = corner_r).
        corners = (
            (half - corner_r, half - corner_r, 0.0, math.pi * 0.5),  # NE
            (-(half - corner_r), half - corner_r, math.pi * 0.5, math.pi),  # NW
            (-(half - corner_r), -(half - corner_r), math.pi, math.pi * 1.5),  # SW
            (half - corner_r, -(half - corner_r), math.pi * 1.5, math.pi * 2.0),  # SE
        )
        for cx, cy, a0, a1 in corners:
            arc = ring_sector_instance(
                self._highway,
                inner_r,
                outer_r,
                a0,
                a1,
                _ROAD_THICKNESS,
                segments=_HIGHWAY_CORNER_SEGS,
            )
            arc.setPos(cx, cy, z)
            arc.setMaterial(mat, 1)
        self._highway.flattenStrong()

    def _build_downtown(self) -> None:
        """Highrise cluster on the centred 8×8 lawn blocks."""
        self._downtown = build_downtown(
            self._world,
            self._road_centers,
            road_width=_ROAD_WIDTH,
            arterial_width=_ARTERIAL_WIDTH,
            arterial_index=_ARTERIAL_INDEX,
            surface_z=self._road_surface_z,
            blocks=8,
            colliders=self._colliders,
        )

    def _build_townhouses(self) -> None:
        """Low-rise townhouse rows on every block outside downtown."""
        self._townhouses = build_townhouses(
            self._world,
            self._road_centers,
            road_width=_ROAD_WIDTH,
            arterial_width=_ARTERIAL_WIDTH,
            arterial_index=_ARTERIAL_INDEX,
            surface_z=self._road_surface_z,
            downtown_blocks=8,
            colliders=self._colliders,
        )

    def _build_airport(self) -> None:
        """Airport campus on the northern tip of the vertical arterial."""
        tip_y = _HIGHWAY_HALF + _ARTERIAL_NORTH_EXTEND
        self._airport = build_airport(
            self._world,
            self._arterial_center,
            tip_y,
            self._road_surface_z,
            colliders=self._colliders,
        )

    def _build_trees(self) -> None:
        """Street trees plus forest on undeveloped plate land."""
        hwy_outer = _HIGHWAY_HALF + _HIGHWAY_WIDTH * 0.5
        spur_start = hwy_outer + _SPUR_HIGHWAY_GAP
        inner_r = _SOUTH_LOOP_R - _SOUTH_LOOP_WIDTH * 0.5
        tip_y = _HIGHWAY_HALF + _ARTERIAL_NORTH_EXTEND
        self._trees = build_ambiance_trees(
            self._world,
            road_centers=self._road_centers,
            road_width=_ROAD_WIDTH,
            arterial_width=_ARTERIAL_WIDTH,
            arterial_index=_ARTERIAL_INDEX,
            downtown_blocks=8,
            city_outer=_CITY_OUTER,
            highway_half=_HIGHWAY_HALF,
            highway_width=_HIGHWAY_WIDTH,
            highway_corner_r=_HIGHWAY_CORNER_R,
            arterial_y=self._arterial_center,
            arterial_x=self._arterial_center,
            south_loop_x=self._south_loop_x,
            south_loop_y=self._south_loop_y,
            loop_inner_r=inner_r,
            loop_outer_r=_SOUTH_LOOP_OUTER,
            campus_radius=university_radius(_SOUTH_LOOP_OUTER),
            spur_start_east=spur_start,
            spur_tip_east=_HIGHWAY_HALF + _ARTERIAL_EAST_EXTEND,
            spur_start_west=spur_start,
            spur_tip_west=_HIGHWAY_HALF + _ARTERIAL_WEST_EXTEND,
            collector_offset=_SPUR_COLLECTOR_OFFSET,
            outer_lot_depth=_OUTER_LOT_DEPTH,
            airport_pad=airport_footprint(self._arterial_center, tip_y),
            bounds=(_BOUNDS_WEST, _BOUNDS_EAST, _BOUNDS_SOUTH, _BOUNDS_NORTH),
            ns_road_y0=-(_HIGHWAY_HALF + _ARTERIAL_SOUTH_EXTEND),
            ns_road_y1=_HIGHWAY_HALF + _ARTERIAL_NORTH_EXTEND,
            ew_road_x0=-(_HIGHWAY_HALF + _ARTERIAL_WEST_EXTEND),
            ew_road_x1=_HIGHWAY_HALF + _ARTERIAL_EAST_EXTEND,
            surface_z=self._road_surface_z,
            colliders=self._colliders,
        )
        # Minimap skips woodland — same look in the chase camera, cheaper 2nd pass.
        self._trees.hide(BitMask32.bit(1))

    def _build_traffic_lights(self) -> None:
        """Working signals at the arterial cross and highway junctions."""
        self._traffic_lights, self._traffic_light_system = build_traffic_lights(
            self._world,
            arterial_x=self._arterial_center,
            arterial_y=self._arterial_center,
            arterial_half_w=_ARTERIAL_WIDTH * 0.5,
            highway_half=_HIGHWAY_HALF,
            highway_half_w=_HIGHWAY_WIDTH * 0.5,
            surface_z=self._road_surface_z,
        )
        if not self.taskMgr.hasTaskNamed("traffic-lights"):
            self.taskMgr.add(self._traffic_lights_task, "traffic-lights")

    def _traffic_lights_task(self, task):
        self._traffic_light_system.update(task.time)
        return task.cont

    def _spawn_player_car(self) -> None:
        """Yellow player car on the arterial crossroads, sitting on the asphalt."""
        mid = self._arterial_center
        self._player_car = make_player_car(self._world)
        self._player_car.setPos(mid, mid, self._road_surface_z)
        # Face north along the arterial N–S road.
        self._player_car.setH(0.0)

    def _setup_gps(self) -> None:
        """Build the city road graph and pickup / drop-off fare zones."""
        self._gps_graph = make_graph_from_centers(
            self._road_centers, z=self._road_surface_z
        )
        # Outer ring + arterial junctions so routes can use the highway loop.
        attach_highway_loop(
            self._gps_graph,
            highway_half=_HIGHWAY_HALF,
            corner_r=_HIGHWAY_CORNER_R,
            arterial_x=self._arterial_center,
            arterial_y=self._arterial_center,
            grid_centers=self._road_centers,
            arterial_index=_ARTERIAL_INDEX,
            z=self._road_surface_z,
            corner_segs=_HIGHWAY_CORNER_SEGS,
        )
        self._gps = Navigator(self._gps_graph, arrival_radius=_GPS_ARRIVAL_RADIUS)
        self._gps_guidance = GuidanceVisuals(
            self._world,
            line_thickness=4.5,
            line_z_lift=0.18,
            line_color=PICKUP_LINE_COLOR,
        )
        self._pickup_zone = FareZone(
            self._world, kind="pickup", radius=_FARE_ZONE_RADIUS
        )
        self._dropoff_zone = FareZone(
            self._world, kind="dropoff", radius=_FARE_ZONE_RADIUS
        )
        # "pickup" → drive to passenger · "dropoff" → deliver · "idle" → done
        self._fare_phase = "idle"
        self._cash = 0.0
        self._bonus_time = 0.0
        self._pickup_elapsed = 0.0
        self._dropoff_elapsed = 0.0
        self._pickup_par = 0.0
        self._dropoff_par = 0.0
        self._pickup_dist = 0.0
        self._dropoff_dist = 0.0
        self._pickup_bonus_locked = 0.0
        self._fare_receipt_pending = False
        self._gps_hud = OnscreenText(
            text="",
            parent=self.a2dTopLeft,
            pos=(0.06, -0.08),
            scale=0.042,
            fg=(0.08, 0.1, 0.12, 0.95),
            shadow=(1.0, 1.0, 1.0, 0.55),
            align=TextNode.ALeft,
            mayChange=True,
        )
        self._gps_hud_text = ""
        self._gps_hud.hide()
        self._score_hud = OnscreenText(
            text="Score  $0",
            parent=self.a2dTopRight,
            pos=(-0.04, -0.14),
            scale=0.055,
            fg=(0.05, 0.18, 0.08, 0.98),
            shadow=(1.0, 1.0, 1.0, 0.55),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._score_hud_text = "Score  $0"
        self._score_hud.hide()
        self._fare_hud = OnscreenText(
            text="",
            parent=self.a2dTopLeft,
            pos=(0.06, -0.28),
            scale=0.038,
            fg=(0.06, 0.12, 0.08, 0.95),
            shadow=(1.0, 1.0, 1.0, 0.5),
            align=TextNode.ALeft,
            mayChange=True,
        )
        self._fare_hud_text = ""
        self._fare_hud.hide()
        self._patrol_hud = OnscreenText(
            text="PATROL LEVEL: ☆☆☆☆",
            parent=self.a2dTopRight,
            pos=(-0.04, -0.22),
            scale=0.038,
            fg=(0.18, 0.22, 0.35, 0.95),
            shadow=(1.0, 1.0, 1.0, 0.5),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._patrol_hud_text = "PATROL LEVEL: ☆☆☆☆"
        self._patrol_hud.hide()
        self._pursuit_hud = OnscreenText(
            text="",
            parent=self.a2dBottomCenter,
            pos=(0.0, 0.14),
            scale=0.045,
            fg=(0.95, 0.2, 0.15, 0.98),
            shadow=(0.0, 0.0, 0.0, 0.55),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._pursuit_hud_text = ""
        self._pursuit_hud.hide()
        self._enforcement_flash = OnscreenText(
            text="",
            parent=self.aspect2d,
            pos=(0.0, 0.55),
            scale=0.07,
            fg=(1.0, 0.92, 0.25, 1.0),
            shadow=(0.0, 0.0, 0.0, 0.65),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._enforcement_flash_text = ""
        self._enforcement_flash_timer = 0.0
        self._enforcement_flash.hide()
        self._receipt_root = None

    def _pick_far_node(
        self,
        origin: Vec3,
        *,
        min_dist: float,
        exclude: set[str] | None = None,
    ) -> tuple[str, Vec3]:
        """Weighted random intersection at least ``min_dist`` from ``origin``."""
        exclude = exclude or set()
        here = self._gps_graph.nearest_node(origin)
        exclude = exclude | {here}
        candidates: list[tuple[str, float]] = []
        for nid, pos in self._gps_graph.nodes.items():
            if nid in exclude:
                continue
            dist = (pos - origin).length()
            if dist >= min_dist:
                candidates.append((nid, dist))
        if not candidates:
            candidates = [
                (nid, (pos - origin).length())
                for nid, pos in self._gps_graph.nodes.items()
                if nid not in exclude
            ]
        weights = [d * d for _, d in candidates]
        nid = random.choices([c[0] for c in candidates], weights=weights, k=1)[0]
        return nid, Vec3(self._gps_graph.nodes[nid])

    def _roll_new_fare(self) -> None:
        """Spawn a pickup zone and a drop-off zone; GPS guides to the pickup."""
        self._cancel_receipt(roll_next=False)
        car_pos = self._player_car.getPos()
        pickup_id, pickup = self._pick_far_node(car_pos, min_dist=_GPS_MIN_DEST_DIST)
        drop_id, dropoff = self._pick_far_node(
            pickup,
            min_dist=_FARE_LEG_MIN_DIST,
            exclude={pickup_id},
        )

        self._fare_pickup = pickup
        self._fare_dropoff = dropoff
        self._fare_phase = "pickup"

        self._pickup_zone.set_pos(pickup)
        self._dropoff_zone.set_pos(dropoff)
        self._dropoff_zone.hide()  # revealed after the passenger boards

        self._gps_guidance.set_line_color(PICKUP_LINE_COLOR)
        path = self._gps.set_destination(car_pos, pickup)
        self._pickup_dist = path_length(path)
        drop_nodes = find_path_astar(self._gps_graph, pickup_id, drop_id)
        drop_pts = [Vec3(self._gps_graph.nodes[nid]) for nid in drop_nodes]
        self._dropoff_dist = path_length(drop_pts)
        self._pickup_par = par_time(self._pickup_dist)
        self._dropoff_par = par_time(self._dropoff_dist)
        self._pickup_elapsed = 0.0
        self._dropoff_elapsed = 0.0
        self._pickup_bonus_locked = 0.0

        hops = max(0, len(path) - 1)
        self._gps_status = f"PICKUP  ·  {hops} turns  ·  R new fare"
        self._gps_hud.show()
        self._score_hud.show()
        self._fare_hud.show()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.show()
            self._update_patrol_hud()
        self._update_gps_hud()
        self._update_score_hud()
        self._update_fare_hud()

    def _begin_dropoff_leg(self) -> None:
        """Passenger boarded — freeze pickup timer and start the dropoff clock."""
        self._fare_phase = "dropoff"
        self._pickup_bonus_locked = leg_speed_bonus(
            self._pickup_elapsed, self._pickup_par
        )
        self._dropoff_elapsed = 0.0
        self._pickup_zone.hide()
        self._dropoff_zone.show()
        self._gps_guidance.set_line_color(DROPOFF_LINE_COLOR)
        car_pos = self._player_car.getPos()
        path = self._gps.set_destination(car_pos, self._fare_dropoff)
        # Refresh dropoff par from the actual boarded route when it differs.
        boarded_dist = path_length(path)
        if boarded_dist > 1.0:
            self._dropoff_dist = boarded_dist
            self._dropoff_par = par_time(boarded_dist)
        hops = max(0, len(path) - 1)
        self._gps_status = f"DROPOFF  ·  {hops} turns  ·  R new fare"
        self._update_gps_hud()
        self._update_fare_hud()

    def _complete_fare(self) -> None:
        """Passenger delivered — settle payout, show receipt, then roll next job."""
        payout = compute_payout(
            dropoff_distance=self._dropoff_dist,
            pickup_elapsed=self._pickup_elapsed,
            pickup_par=self._pickup_par,
            dropoff_elapsed=self._dropoff_elapsed,
            dropoff_par=self._dropoff_par,
        )
        self._cash += payout.total
        self._bonus_time += payout.bonus_time
        self._maybe_update_high_score()
        self._fare_phase = "idle"
        self._gps.clear()
        self._gps_guidance.clear()
        self._pickup_zone.hide()
        self._dropoff_zone.hide()
        self._gps_status = f"{payout.rank}  ·  +${payout.total:.0f}"
        self._update_gps_hud()
        self._update_score_hud()
        self._update_fare_hud()
        self._show_receipt(payout)
        self._fare_receipt_pending = True
        if self.taskMgr.hasTaskNamed("fare-receipt"):
            self.taskMgr.remove("fare-receipt")
        self.taskMgr.doMethodLater(
            _RECEIPT_SECONDS, self._after_receipt, "fare-receipt"
        )

    def _after_receipt(self, task):
        self._hide_receipt()
        self._fare_receipt_pending = False
        if self._playing:
            self._roll_new_fare()
        return task.done

    def _cancel_receipt(self, *, roll_next: bool) -> None:
        if self.taskMgr.hasTaskNamed("fare-receipt"):
            self.taskMgr.remove("fare-receipt")
        self._hide_receipt()
        was_pending = self._fare_receipt_pending
        self._fare_receipt_pending = False
        if roll_next and was_pending and self._playing:
            self._roll_new_fare()

    def _show_receipt(self, payout: FarePayout) -> None:
        self._hide_receipt()
        self._receipt_root = DirectFrame(
            frameColor=(0.08, 0.09, 0.1, 0.88),
            frameSize=(-0.55, 0.55, -0.38, 0.38),
            pos=(0.0, 0.0, 0.12),
            parent=self.aspect2d,
        )
        DirectLabel(
            text=payout.rank,
            parent=self._receipt_root,
            pos=(0.0, 0.0, 0.26),
            scale=0.08,
            text_fg=(1.0, 0.92, 0.35, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
        )
        body = (
            f"Pickup  {format_seconds(payout.pickup_elapsed)}"
            f" / {format_seconds(payout.pickup_par)}"
            f"   +${payout.pickup_bonus:.0f}\n"
            f"Dropoff {format_seconds(payout.dropoff_elapsed)}"
            f" / {format_seconds(payout.dropoff_par)}"
            f"   +${payout.dropoff_bonus:.0f}\n"
            f"Base fare                ${payout.base_fare:.0f}\n"
            f"Tier ×{payout.multiplier:.2f}"
            f"            +{payout.bonus_time:.0f}s bonus\n"
            f"─────────────────────\n"
            f"TOTAL                    ${payout.total:.0f}"
        )
        DirectLabel(
            text=body,
            parent=self._receipt_root,
            pos=(0.0, 0.0, 0.02),
            scale=0.042,
            text_fg=(0.95, 0.96, 0.98, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
        )

    def _hide_receipt(self) -> None:
        root = getattr(self, "_receipt_root", None)
        if root is not None:
            root.destroy()
            self._receipt_root = None

    def _update_fare_zones(self) -> None:
        """Detect entering the active zone and advance the fare state machine."""
        if self._fare_receipt_pending:
            return
        car_pos = self._player_car.getPos()
        if self._fare_phase == "pickup" and self._pickup_zone.contains(car_pos):
            self._begin_dropoff_leg()
        elif self._fare_phase == "dropoff" and self._dropoff_zone.contains(car_pos):
            self._complete_fare()

    def _tick_fare_timers(self, dt: float) -> None:
        if self._fare_phase == "pickup":
            self._pickup_elapsed += dt
        elif self._fare_phase == "dropoff":
            self._dropoff_elapsed += dt

    def _set_gps_hud_text(self, text: str) -> None:
        if text == self._gps_hud_text:
            return
        self._gps_hud_text = text
        self._gps_hud.setText(text)

    def _set_score_hud_text(self, text: str) -> None:
        if text == self._score_hud_text:
            return
        self._score_hud_text = text
        self._score_hud.setText(text)

    def _set_fare_hud_text(self, text: str) -> None:
        if text == self._fare_hud_text:
            return
        self._fare_hud_text = text
        self._fare_hud.setText(text)

    def _update_score_hud(self) -> None:
        self._set_score_hud_text(f"Score  ${self._cash:.0f}")

    def _update_fare_hud(self) -> None:
        phase = getattr(self, "_fare_phase", "idle")
        bank_line = ""
        if self._bonus_time > 0.05:
            bank_line = f"+{self._bonus_time:.0f}s bank"
        if phase == "pickup":
            prefix = f"{bank_line}\n" if bank_line else ""
            self._set_fare_hud_text(
                f"{prefix}"
                f"Pickup Time  {format_seconds(self._pickup_elapsed)}"
                f"  /  par {format_seconds(self._pickup_par)}"
            )
            return
        if phase == "dropoff":
            est = estimate_payout(
                dropoff_distance=self._dropoff_dist,
                pickup_elapsed=self._pickup_elapsed,
                pickup_par=self._pickup_par,
                dropoff_elapsed=self._dropoff_elapsed,
                dropoff_par=self._dropoff_par,
            )
            prefix = f"{bank_line}\n" if bank_line else ""
            self._set_fare_hud_text(
                f"{prefix}"
                f"Pickup  {format_seconds(self._pickup_elapsed)}"
                f"   +${self._pickup_bonus_locked:.0f}\n"
                f"Dropoff Time  {format_seconds(self._dropoff_elapsed)}"
                f"  /  par {format_seconds(self._dropoff_par)}\n"
                f"Est. payout  ~${est.total:.0f}  ({est.rank})"
            )
            return
        self._set_fare_hud_text(bank_line)

    def _update_gps_hud(self) -> None:
        phase = getattr(self, "_fare_phase", "idle")
        if phase == "idle":
            self._set_gps_hud_text(getattr(self, "_gps_status", ""))
            return

        label = "PICKUP" if phase == "pickup" else "DROPOFF"
        # Turn count tracks the live route as the player moves.
        left = len(self._gps.remaining_waypoints)
        hops = max(0, left - 1)
        self._gps_status = f"{label}  ·  {hops} turns  ·  R new fare"

        if self._gps.arrived and phase == "pickup":
            # Sitting on the route end but not yet inside the pad — nudge HUD.
            self._set_gps_hud_text(
                f"{self._gps_status}\nDrive into the green PICKUP zone"
            )
            return
        if self._gps.arrived and phase == "dropoff":
            self._set_gps_hud_text(
                f"{self._gps_status}\nDrive into the orange DROPOFF zone"
            )
            return
        nxt = self._gps.next_waypoint
        if nxt is None:
            self._set_gps_hud_text(self._gps_status)
            return
        self._set_gps_hud_text(
            f"{self._gps_status}\n"
            f"{label} next: ({nxt.x:.0f}, {nxt.y:.0f})  ·  {left} left"
        )
    def _build_lighting(self) -> None:
        ambient = AmbientLight("ambient")
        ambient.setColor((0.45, 0.48, 0.5, 1))
        ambient_np = self.render.attachNewNode(ambient)
        self.render.setLight(ambient_np)
        self._ambient_light = ambient

        sun = DirectionalLight("sun")
        sun.setColor((0.95, 0.92, 0.85, 1))
        sun_np = self.render.attachNewNode(sun)
        sun_np.setHpr(45, -55, 0)
        self.render.setLight(sun_np)
        self._sun_light = sun
        self._sun_np = sun_np

        fog = Fog("atmosphere")
        fog.setColor(0.72, 0.78, 0.86)
        fog.setExpDensity(0.00008)
        self.render.setFog(fog)
        self._fog = fog

        # Shared building materials lit by night window glow.
        self._night_window_mats = (
            building_material(_GLASS_LIT_RGB),
            building_material(_RESIDENTIAL_WINDOW_RGB),
            building_material(_SUBURB_WINDOW_RGB),
        )
        self._headlight_mat = self._player_car.getPythonTag("headlight_material")
        self._npc_headlight_mat = self._npc_traffic.headlight_material

    def _spawn_npc_traffic(self) -> None:
        """Populate the road graph with cruising NPC cars."""
        self._npc_traffic = NpcTraffic(
            self._world,
            self._gps_graph,
            count=14,
            surface_z=self._road_surface_z,
            traffic_lights=self._traffic_light_system,
            arterial_index=_ARTERIAL_INDEX,
        )
        if not self.taskMgr.hasTaskNamed("npc-traffic"):
            self.taskMgr.add(self._npc_traffic_task, "npc-traffic")

    def _npc_traffic_task(self, task):
        if not (self._playing or self._map_mode):
            return task.cont
        dt = min(self.clock.getDt(), 0.05)
        player_x = player_y = None
        player_speed = 0.0
        if self._playing and hasattr(self, "_player_car"):
            player_x = self._player_car.getX()
            player_y = self._player_car.getY()
            player_speed = self._car_speed
        self._npc_traffic.update(
            dt,
            player_x=player_x,
            player_y=player_y,
            player_speed=player_speed,
        )
        return task.cont

    def _spawn_enforcement(self) -> None:
        """Speed-trap / traffic-enforcement cruisers on the road graph."""
        self._enforcement = EnforcementManager(
            self._world,
            self._gps_graph,
            surface_z=self._road_surface_z,
            traffic_lights=self._traffic_light_system,
            arterial_index=_ARTERIAL_INDEX,
        )

    def _is_on_arterial(self, x: float, y: float) -> bool:
        """True when the taxi is near the arterial or highway asphalt."""
        half_a = _ARTERIAL_WIDTH * 0.5 + _ON_ROAD_PAD
        art = self._arterial_center
        if abs(x - art) <= half_a or abs(y - art) <= half_a:
            return True
        return self._highway_centerline_dist(x, y) <= _HIGHWAY_WIDTH * 0.5 + _ON_ROAD_PAD

    def _set_patrol_hud_text(self, text: str) -> None:
        if text == self._patrol_hud_text:
            return
        self._patrol_hud_text = text
        self._patrol_hud.setText(text)

    def _set_pursuit_hud_text(self, text: str) -> None:
        if text == self._pursuit_hud_text:
            return
        self._pursuit_hud_text = text
        self._pursuit_hud.setText(text)

    def _update_patrol_hud(self) -> None:
        if not hasattr(self, "_enforcement"):
            return
        self._set_patrol_hud_text(
            self._enforcement.patrol_level_text(self._cash)
        )

    def _update_pursuit_hud(self) -> None:
        if not hasattr(self, "_enforcement"):
            return
        progress = self._enforcement.pursuit_progress
        if progress is None:
            self._pursuit_hud.hide()
            self._set_pursuit_hud_text("")
            return
        filled = max(0, min(12, int(round(progress * 12))))
        bar = "█" * filled + "░" * (12 - filled)
        self._set_pursuit_hud_text(f"TICKET INCOMING...\n[{bar}]")
        self._pursuit_hud.show()

    def _flash_enforcement(self, message: str, duration: float = 1.6) -> None:
        self._enforcement_flash_text = message
        self._enforcement_flash.setText(message)
        self._enforcement_flash_timer = duration
        self._enforcement_flash.show()

    def _handle_enforcement_events(self, events) -> None:
        for event in events:
            if event.cash_delta:
                self._cash = max(0.0, self._cash + event.cash_delta)
                self._update_score_hud()
                if event.cash_delta > 0.0:
                    self._maybe_update_high_score()
            if event.message:
                self._flash_enforcement(event.message)
            if event.shake > 0.0:
                self._camera_shake = max(self._camera_shake, event.shake)

    def _setup_clock_hud(self) -> None:
        self._clock_text = OnscreenText(
            text="10:00",
            parent=self.a2dTopRight,
            pos=(-0.04, -0.06),
            scale=0.05,
            fg=(0.08, 0.1, 0.12, 0.92),
            shadow=(1.0, 1.0, 1.0, 0.45),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._clock_text.hide()
        self._last_clock_text = "10:00"
        self._last_weather_label = self._weather.label()
        self._refresh_clock_hud()

    def _refresh_clock_hud(self) -> None:
        self._clock_text.setText(
            f"{self._last_clock_text}  ·  {self._last_weather_label}"
        )

    def _current_atmosphere(self) -> Atmosphere:
        return apply_weather(self._time_of_day.sample(), self._weather.look())

    def _apply_current_atmosphere(self, *, update_sky: bool) -> None:
        self._apply_atmosphere(self._current_atmosphere(), update_sky=update_sky)
        self._sync_precipitation()

    def _sync_precipitation(self) -> None:
        kind, intensity = self._weather.precip_intensity()
        if not self._playing:
            self._precip.set_mode(None, 0.0)
            return
        self._precip.set_mode(kind, intensity)

    def _time_task(self, task):
        if not self._playing:
            return task.cont
        dt = min(self.clock.getDt(), 0.05)
        self._time_of_day.advance(dt)
        self._weather.advance(dt)
        self._apply_current_atmosphere(update_sky=True)
        clock = self._time_of_day.clock_text()
        weather = self._weather.label()
        if clock != self._last_clock_text or weather != self._last_weather_label:
            self._last_clock_text = clock
            self._last_weather_label = weather
            self._refresh_clock_hud()
        if hasattr(self, "_player_car"):
            self._precip.update(dt, self._player_car.getPos())
        return task.cont

    def _apply_atmosphere(self, atm: Atmosphere, *, update_sky: bool) -> None:
        self._ambient_light.setColor((*atm.ambient, 1))
        self._sun_light.setColor((*atm.sun, 1))
        self._sun_np.setHpr(*atm.sun_hpr)
        self._fog.setColor(*atm.fog_color)
        self._fog.setExpDensity(atm.fog_density)
        if update_sky:
            self.setBackgroundColor(*atm.sky, 1)
        self._apply_night_glow(atm.window_glow, atm.headlight_boost)

    def _apply_night_glow(self, window_glow: float, headlight_boost: float) -> None:
        if abs(window_glow - self._last_window_glow) > 0.01:
            self._last_window_glow = window_glow
            er = _WINDOW_EMIT_NIGHT[0] * window_glow
            eg = _WINDOW_EMIT_NIGHT[1] * window_glow
            eb = _WINDOW_EMIT_NIGHT[2] * window_glow
            for mat in self._night_window_mats:
                mat.setEmission((er, eg, eb, 1))
        if abs(headlight_boost - self._last_headlight_boost) > 0.01:
            self._last_headlight_boost = headlight_boost
            t = headlight_boost
            r = _HEADLIGHT_EMIT_DAY[0] + (_HEADLIGHT_EMIT_NIGHT[0] - _HEADLIGHT_EMIT_DAY[0]) * t
            g = _HEADLIGHT_EMIT_DAY[1] + (_HEADLIGHT_EMIT_NIGHT[1] - _HEADLIGHT_EMIT_DAY[1]) * t
            b = _HEADLIGHT_EMIT_DAY[2] + (_HEADLIGHT_EMIT_NIGHT[2] - _HEADLIGHT_EMIT_DAY[2]) * t
            emit = (r, g, b, 1)
            if self._headlight_mat is not None:
                self._headlight_mat.setEmission(emit)
            if self._npc_headlight_mat is not None:
                self._npc_headlight_mat.setEmission(emit)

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

    def _setup_minimap(self) -> None:
        """Corner top-down view that follows the taxi while driving."""
        span_x = _BOUNDS_EAST - _BOUNDS_WEST
        span_y = _BOUNDS_NORTH - _BOUNDS_SOUTH
        self._minimap = MiniMap(
            self,
            full_view_size=max(span_x, span_y) + 24.0,
            full_center=(
                (_BOUNDS_WEST + _BOUNDS_EAST) * 0.5,
                (_BOUNDS_SOUTH + _BOUNDS_NORTH) * 0.5,
            ),
        )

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
        self.accept("r", self._roll_new_fare)
        self.accept("R", self._roll_new_fare)
        self.accept("m", self._toggle_full_minimap)
        self.accept("M", self._toggle_full_minimap)
        self.accept("wheel_up", self._zoom, [0.94])
        self.accept("wheel_down", self._zoom, [1.0 / 0.94])
        self.accept("mouse1", self._start_drag)
        self.accept("mouse1-up", self._end_drag)
        if not self.taskMgr.hasTaskNamed("drive-car"):
            self.taskMgr.add(self._drive_task, "drive-car")
        if not self.taskMgr.hasTaskNamed("drag-camera"):
            self.taskMgr.add(self._drag_task, "drag-camera")

    def _toggle_full_minimap(self) -> None:
        if not self._playing:
            return
        self._minimap.toggle_full()
        self._minimap.update(self._player_car)

    def _set_key(self, key: str, down: bool) -> None:
        self._keys[key] = down

    def _highway_centerline_dist(self, x: float, y: float) -> float:
        """Distance to the rounded-rect highway centerline."""
        half = _HIGHWAY_HALF
        cr = min(_HIGHWAY_CORNER_R, half * 0.45)
        straight = half - cr
        ax, ay = abs(x), abs(y)
        if ax <= straight and ay <= straight:
            return min(half - ay, half - ax)
        if ax <= straight:
            return abs(ay - half)
        if ay <= straight:
            return abs(ax - half)
        return abs(math.hypot(ax - straight, ay - straight) - cr)

    def _is_on_road(self, x: float, y: float) -> bool:
        """True when ``(x, y)`` sits on city / arterial / highway / spur asphalt."""
        pad = _ON_ROAD_PAD
        half_r = _ROAD_WIDTH * 0.5 + pad
        half_a = _ARTERIAL_WIDTH * 0.5 + pad
        half_h = _HIGHWAY_WIDTH * 0.5 + pad
        centers = self._road_centers
        art_i = _ARTERIAL_INDEX
        span_half = _GRID_SPAN * 0.5
        art_y0 = -(_HIGHWAY_HALF + _ARTERIAL_SOUTH_EXTEND)
        art_y1 = _HIGHWAY_HALF + _ARTERIAL_NORTH_EXTEND
        art_x0 = -(_HIGHWAY_HALF + _ARTERIAL_WEST_EXTEND)
        art_x1 = _HIGHWAY_HALF + _ARTERIAL_EAST_EXTEND

        for i, cx in enumerate(centers):
            hw = half_a if i == art_i else half_r
            if abs(x - cx) > hw:
                continue
            if i == art_i:
                if art_y0 <= y <= art_y1:
                    return True
            elif -span_half <= y <= span_half:
                return True

        for i, cy in enumerate(centers):
            hw = half_a if i == art_i else half_r
            if abs(y - cy) > hw:
                continue
            if i == art_i:
                if art_x0 <= x <= art_x1:
                    return True
            elif -span_half <= x <= span_half:
                return True

        if self._highway_centerline_dist(x, y) <= half_h:
            return True

        # Southern campus loop road.
        loop_r = math.hypot(x - self._south_loop_x, y - self._south_loop_y)
        if abs(loop_r - _SOUTH_LOOP_R) <= _SOUTH_LOOP_WIDTH * 0.5 + pad:
            return True

        # East / west spur collectors and cross streets.
        hwy_outer = _HIGHWAY_HALF + _HIGHWAY_WIDTH * 0.5
        y0 = self._arterial_center
        collector_half = _SPUR_COLLECTOR_OFFSET + half_r
        for sign, extend in (
            (1.0, _ARTERIAL_EAST_EXTEND),
            (-1.0, _ARTERIAL_WEST_EXTEND),
        ):
            tip = _HIGHWAY_HALF + extend
            start = hwy_outer + _SPUR_HIGHWAY_GAP
            if tip <= start:
                continue
            on_side = x >= start if sign > 0.0 else x <= -start
            within_tip = x <= tip if sign > 0.0 else x >= -tip
            if not (on_side and within_tip):
                continue
            for y_off in (_SPUR_COLLECTOR_OFFSET, -_SPUR_COLLECTOR_OFFSET):
                if abs(y - (y0 + y_off)) <= half_r:
                    return True
            if abs(y - y0) <= collector_half:
                # Cross streets + tip bar share the spur ladder's X slots.
                offset = start + _SPUR_CROSS_SPACING * 0.5
                while offset < tip - _SPUR_CROSS_SPACING:
                    if abs(abs(x) - offset) <= half_r:
                        return True
                    offset += _SPUR_CROSS_SPACING
                if abs(abs(x) - tip) <= half_r:
                    return True

        return False

    def _drive_task(self, task):
        if not self._playing:
            return task.cont

        dt = min(self.clock.getDt(), 0.05)
        on_road = self._is_on_road(self._player_car.getX(), self._player_car.getY())
        speed_cap = _CAR_MAX_SPEED if on_road else _CAR_MAX_SPEED * _CAR_OFFROAD_SPEED_SCALE
        reverse_cap = speed_cap * 0.45

        throttle = 0.0
        if self._keys["w"]:
            throttle += 1.0
        if self._keys["s"]:
            throttle -= 1.0

        if throttle > 0.0:
            self._car_speed = min(
                speed_cap, self._car_speed + _CAR_ACCEL * throttle * dt
            )
        elif throttle < 0.0:
            self._car_speed = max(
                -reverse_cap,
                self._car_speed + _CAR_BRAKE * throttle * dt,
            )
        elif self._car_speed > 0.0:
            self._car_speed = max(0.0, self._car_speed - _CAR_COAST * dt)
        elif self._car_speed < 0.0:
            self._car_speed = min(0.0, self._car_speed + _CAR_COAST * dt)

        # Drop immediately to the off-road cap when leaving asphalt at speed.
        if self._car_speed > speed_cap:
            self._car_speed = speed_cap
        elif self._car_speed < -reverse_cap:
            self._car_speed = -reverse_cap

        steer = 0.0
        if self._keys["a"]:
            steer += 1.0
        if self._keys["d"]:
            steer -= 1.0
        if self._keys["arrow_left"]:
            steer += _CAR_ARROW_STEER_SCALE
        if self._keys["arrow_right"]:
            steer -= _CAR_ARROW_STEER_SCALE
        steer = max(-1.0, min(1.0, steer))
        if steer != 0.0 and abs(self._car_speed) > 0.08:
            # Full turn authority comes on quickly; reverse flips steer direction.
            speed_factor = min(1.0, abs(self._car_speed) / _CAR_TURN_FULL_SPEED)
            turn = steer * _CAR_TURN_RATE * speed_factor * dt
            if self._car_speed < 0.0:
                turn = -turn
            self._player_car.setH(self._player_car.getH() + turn)

        heading = math.radians(self._player_car.getH())
        # Local +Y is forward on the car mesh.
        dx = -math.sin(heading) * self._car_speed * dt
        dy = math.cos(heading) * self._car_speed * dt
        x = self._player_car.getX()
        y = self._player_car.getY()
        x_lo = _BOUNDS_WEST + _CAR_BOUNDS_PAD
        x_hi = _BOUNDS_EAST - _CAR_BOUNDS_PAD
        y_lo = _BOUNDS_SOUTH + _CAR_BOUNDS_PAD
        y_hi = _BOUNDS_NORTH - _CAR_BOUNDS_PAD

        # Sub-step so high speed cannot tunnel through tree trunks.
        travel = math.hypot(dx, dy)
        steps = 1 if travel <= 1e-8 else max(1, math.ceil(travel / _CAR_COLLIDE_STEP))
        step_dx = dx / steps
        step_dy = dy / steps
        radius = _CAR_COLLIDE_RADIUS
        hit_solid = False
        for _ in range(steps):
            x += step_dx
            y += step_dy
            x, y, hit = self._colliders.resolve_circle(x, y, radius)
            if hit:
                hit_solid = True
                # Kill residual motion into the obstacle for this frame.
                step_dx = 0.0
                step_dy = 0.0

        if x < x_lo or x > x_hi or y < y_lo or y > y_hi:
            hit_solid = True
        x = max(x_lo, min(x_hi, x))
        y = max(y_lo, min(y_hi, y))
        # Soft bump off NPC traffic (they stay on their centerline path).
        nx, ny = self._npc_traffic.soft_push_player(x, y, radius)
        if abs(nx - x) > 1e-5 or abs(ny - y) > 1e-5:
            hit_solid = True
            x, y = nx, ny
            x = max(x_lo, min(x_hi, x))
            y = max(y_lo, min(y_hi, y))
        if hit_solid:
            self._car_speed *= 0.35
        self._player_car.setPos(x, y, self._road_surface_z)

        # Traffic enforcement: scale patrols with earnings, pursue violations.
        if hasattr(self, "_enforcement"):
            player_state = PlayerDriveState(
                x=x,
                y=y,
                speed=self._car_speed,
                heading=self._player_car.getH(),
                hit_solid=hit_solid,
                on_arterial=self._is_on_arterial(x, y),
            )
            events = self._enforcement.update(dt, player_state, self._cash)
            if events:
                self._handle_enforcement_events(events)
            self._update_patrol_hud()
            self._update_pursuit_hud()
        if self._enforcement_flash_timer > 0.0:
            self._enforcement_flash_timer -= dt
            if self._enforcement_flash_timer <= 0.0:
                self._enforcement_flash.hide()
        if self._camera_shake > 0.0:
            self._camera_shake = max(0.0, self._camera_shake - dt)

        self._gps.update(self._player_car.getPos())
        self._tick_fare_timers(dt)
        self._update_fare_zones()
        self._gps_guidance.update(self._player_car, self._gps, dt=dt)
        self._update_gps_hud()
        self._update_fare_hud()
        self._minimap.update(self._player_car)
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
        shake = getattr(self, "_camera_shake", 0.0)
        if shake > 0.0:
            # Brief punch when a ticket lands (or a trap triggers).
            amp = shake * 0.35
            cx += (random.random() - 0.5) * amp
            cy += (random.random() - 0.5) * amp
            cz += (random.random() - 0.5) * amp * 0.5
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
