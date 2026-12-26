"""ShowBase app: title screen then green base plate."""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path

from panda3d.core import (
    AmbientLight,
    BitMask32,
    CardMaker,
    DirectionalLight,
    Filename,
    Fog,
    ModifierButtons,
    NodePath,
    PNMImage,
    TextNode,
    Texture,
    TransparencyAttrib,
    Vec3,
)
from direct.gui.DirectGui import DirectButton, DirectFrame, DirectLabel
from direct.gui.OnscreenText import OnscreenText
from direct.showbase.ShowBase import ShowBase

from city.audio import AudioSnapshot, GameAudio
from city.airport import (
    airport_footprint,
    airport_north_extent,
    build_airport,
    plane_near,
    resolve_against_plane,
)
from city.car import CAR_MESH_SCALE, make_player_car
from city.collision import CollisionWorld
from city.customization import GarageShowroom, load_car_look
from city.trails import TrailFX
from city.downtown import build_downtown
from city.crime import CrimeWatch, arrest_ready_for_cops, response_for_stars
from city.enforcement import EnforcementManager, PlayerDriveState
from city.foot_cops import FootCopManager
from city.fare import (
    FarePayout,
    SHIFT_SKIP_PENALTY,
    TaxiShift,
    compute_payout,
    estimate_payout,
    format_seconds,
    format_shift_clock,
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
    attach_outer_roads,
    find_path_astar,
    make_graph_from_centers,
)
from city.gun import WEAPON_SLOTS, GunState
from city.loot import LootManager
from city.materials import building_material, highway_material, lawn_material, road_material
from city.mesh import box_instance, ring_sector_instance
from city.minimap import MiniMap
from city.npc_traffic import NpcTraffic
from city.parked_cars import (
    ParkedCar,
    build_parked_cars,
    nearest_parked_car,
    resolve_against_parked,
)
from city.racing import (
    RaceManager,
    build_race_barriers,
    format_race_time,
    load_best_place,
    load_best_time,
)
from city.passenger import PassengerActor
from city.pedestrians import NpcPedestrians
from city.player import (
    make_player_pedestrian,
    reset_player_anim,
    set_parachute_visible,
    set_weapon_visible,
    update_player_anim,
)
from city.residential import build_townhouses
from city.suburb import _OUTER_LOT_DEPTH, build_spur_housing
from city.timeofday import Atmosphere, TimeOfDay
from city.traffic_lights import build_traffic_lights
from city.trees import build_ambiance_trees
from city.university import build_university, university_radius
from city.weather import PrecipitationFX, WeatherCycle, WeatherKind, apply_weather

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
# Uniform city scale (geometry under ``_world``). Chase distance stays in
# render units so the scaled scene reads ~1.5× larger on screen.
_WORLD_SCALE = 1.5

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
_CAR_COLLIDE_RADIUS = 0.42 * CAR_MESH_SCALE
# Sub-step moves so fast travel cannot tunnel through thin trunks.
_CAR_COLLIDE_STEP = 0.35 * CAR_MESH_SCALE
# Off asphalt (lawn / forest / pads): half of on-road top speed.
_CAR_OFFROAD_SPEED_SCALE = 0.5
_ON_ROAD_PAD = 0.22
# Step-out distance from a driven curb car (passenger side).
_CAR_EXIT_SIDE = 1.15 * CAR_MESH_SCALE

# Racing profile: snappier than taxi without rewriting Free Roam feel.
_RACE_MAX_SPEED = 26.5
_RACE_ACCEL = 46.0
_RACE_BRAKE = 52.0
_RACE_COAST = 16.0
_RACE_TURN_RATE = 310.0
_RACE_TURN_FULL_SPEED = 4.5
_RACE_BARRIER_HIT_DAMP = 0.55
_RACE_WORLD_HIT_DAMP = 0.35

# Free Roam on-foot feel.
_WALK_SPEED = 5.2
_SPRINT_SPEED = 9.0
_WALK_TURN_RATE = 240.0
_PED_COLLIDE_RADIUS = 0.22
_PED_BOUNDS_PAD = 1.2
_JUMP_SPEED = 7.2
_JUMP_GRAVITY = 22.0
# Unarmed RMB jab (seconds remaining counts down; hit lands mid-swing).
_PUNCH_DURATION = 0.36
_PUNCH_HIT_AT = 0.22
_PUNCH_REACH = 0.95
_PUNCH_HIT_RADIUS = 0.45
_PLAYER_MAX_HEALTH = 100.0
_HEALTH_REGEN_DELAY = 4.0
_HEALTH_REGEN_RATE = 8.0

# Free Roam airplane (arcade flight).
_PLANE_MAX_SPEED = 48.0
_PLANE_REVERSE_SPEED = 8.0
_PLANE_ACCEL = 12.0
_PLANE_BRAKE = 16.0
_PLANE_COAST = 3.5
_PLANE_TURN_RATE = 60.0
_PLANE_PITCH_RATE = 48.0
_PLANE_MAX_PITCH = 32.0
_PLANE_TAKEOFF_SPEED = 12.0
_PLANE_CLIMB_GAIN = 0.55
_PLANE_SINK = 11.0
_PLANE_COLLIDE_RADIUS = 2.4
_PLANE_BOUNDS_PAD = 4.0
_PLANE_MAX_ALTITUDE = 90.0
_PLANE_BAILOUT_ALT = 0.35

# Midair bailout parachute glide.
_PARA_DESCENT = 5.2
_PARA_GLIDE_SPEED = 8.5
_PARA_TURN_RATE = 140.0

# Chase / orbit camera (mouse drag yaw+pitch, wheel zoom).
_CHASE_PITCH_MIN = 6.0
_CHASE_PITCH_MAX = 78.0
_CHASE_DIST_MIN = 1.2
_CHASE_DIST_MAX = 22.0
_CHASE_CAR_DISTANCE = 3.4 * CAR_MESH_SCALE
_CHASE_CAR_PITCH = 24.0
_CHASE_PED_DISTANCE = 2.8
_CHASE_PED_PITCH = 28.0
_CHASE_PLANE_DISTANCE = 9.5
_CHASE_PLANE_PITCH = 20.0
_CHASE_PARA_DISTANCE = 7.0
_CHASE_PARA_PITCH = 42.0
_CHASE_PARA_PITCH_MIN = 8.0
_CHASE_PARA_PITCH_MAX = 85.0
_CHASE_PARA_DIST_MAX = 28.0
# Sniper scope: first-person zoom with mouse-look.
_SCOPE_FOV_DEFAULT = 12.0
_SCOPE_FOV_MIN = 7.0
_SCOPE_FOV_MAX = 20.0
_SCOPE_PITCH_MIN = -22.0
_SCOPE_PITCH_MAX = 28.0
_SCOPE_EYE_Z = 1.18
_SCOPE_EYE_FORWARD = 0.14

# Bird's-eye map view.
_MAP_HEIGHT = 280.0
_MAP_HEIGHT_MIN = 35.0
_MAP_HEIGHT_MAX = 520.0
_MAP_ZOOM_IN = 0.88
_MAP_ZOOM_OUT = 1.0 / 0.88
_MAP_PAN_SPEED = 85.0
_MAP_BOUNDS_PAD = 8.0
# How quickly map pan velocity eases toward the held WASD direction.
_MAP_PAN_SMOOTH = 14.0
# Show street trees again once zoomed in close enough to read blocks.
_MAP_TREES_HEIGHT = 120.0

# Road-graph GPS: snap radius + how far a new fare should be.
_GPS_ARRIVAL_RADIUS = 3.5
_GPS_MIN_DEST_DIST = 40.0
_FARE_ZONE_RADIUS = 5.0
_FARE_LEG_MIN_DIST = 45.0
_RECEIPT_SECONDS = 3.5
_HIGHSCORE_PATH = Path.home() / ".crazy_taxi_highscore"
_FREEROAM_HIGHSCORE_PATH = Path.home() / ".crazy_taxi_freeroam_highscore"
_FREEROAM_ROUTE_COLOR = (0.25, 0.85, 1.0)

# Shared window RGBs (must match downtown / residential / suburb).
_GLASS_LIT_RGB = (0.35, 0.42, 0.5)
_RESIDENTIAL_WINDOW_RGB = (0.2, 0.3, 0.38)
_SUBURB_WINDOW_RGB = (0.22, 0.32, 0.4)
_HEADLIGHT_EMIT_DAY = (0.35, 0.35, 0.28)
_HEADLIGHT_EMIT_NIGHT = (0.95, 0.95, 0.72)
_WINDOW_EMIT_NIGHT = (0.55, 0.42, 0.18)


def _make_scope_mask_texture(size: int = 256) -> Texture:
    """Black vignette with a circular transparent window for the sniper scope."""
    img = PNMImage(size, size, 4)
    cx = (size - 1) * 0.5
    radius = size * 0.38
    feather = 7.0
    for y in range(size):
        for x in range(size):
            dist = math.hypot(x - cx, y - cx)
            if dist <= radius:
                img.setXelA(x, y, 0.0, 0.0, 0.0, 0.0)
            elif dist < radius + feather:
                img.setXelA(x, y, 0.0, 0.0, 0.0, (dist - radius) / feather)
            else:
                img.setXelA(x, y, 0.0, 0.0, 0.0, 1.0)
    tex = Texture("sniper-scope-mask")
    tex.load(img)
    return tex


class CityApp(ShowBase):
    def __init__(self, screenshot: str | None = None) -> None:
        super().__init__()
        self.screenshot_path = screenshot
        self.disableMouse()
        # Keep WASD distinct while Shift is held (sprint); otherwise Panda
        # prefixes events as "shift-w" and movement stops.
        for thrower in self.buttonThrowers:
            thrower.node().setModifierButtons(ModifierButtons())
        self.render.setShaderAuto(False)
        # Chase cam = bit 0; minimap = bit 1 (see MiniMap). Lets us drop
        # woodland from the secondary pass without touching main-view quality.
        self.camNode.setCameraMask(BitMask32.bit(0))
        self._playing = False
        self._free_roam = False
        self._racing = False
        self._shift = TaxiShift()
        self._shift_bonus_flash = ""
        self._shift_bonus_timer = 0.0
        self._in_vehicle = False
        self._driven_parked: ParkedCar | None = None
        self._map_mode = False
        self._garage_mode = False
        self._keys = {
            "w": False,
            "a": False,
            "s": False,
            "d": False,
            "arrow_left": False,
            "arrow_right": False,
            "arrow_up": False,
            "arrow_down": False,
            "shift": False,
            "space": False,
        }
        self._car_speed = 0.0
        self._ped_vz = 0.0
        self._ped_air_z = 0.0
        self._ped_grounded = True
        self._jump_latched = False
        self._punch_t = 0.0
        self._scoped = False
        self._scope_fov = _SCOPE_FOV_DEFAULT
        self._scope_pitch = 0.0
        self._scope_saved_distance = _CHASE_PED_DISTANCE
        self._scope_saved_pitch = _CHASE_PED_PITCH
        self._scope_saved_yaw = 0.0
        self._minimap_hidden_for_scope = False
        self._health = _PLAYER_MAX_HEALTH
        self._health_hurt_t = 0.0
        self._pending_waste = False
        self._plane: NodePath | None = None
        self._in_plane = False
        self._plane_alt = 0.0
        self._plane_pitch = 0.0
        self._plane_vz = 0.0
        self._plane_spawn_pos = Vec3(0, 0, 0)
        self._plane_spawn_h = -90.0
        self._parachuting = False
        self._map_picking = False
        self._freeroam_routing = False
        self._map_x = 0.0
        self._map_y = 0.0
        self._map_vx = 0.0
        self._map_vy = 0.0
        self._map_height = _MAP_HEIGHT
        self._time_of_day = TimeOfDay(hour=10.0)
        self._weather = WeatherCycle()
        self._last_clock_text = ""
        self._last_weather_label = ""
        self._last_window_glow = -1.0
        self._last_headlight_boost = -1.0
        self._taxi_high_score = self._load_score_file(_HIGHSCORE_PATH)
        self._freeroam_high_score = self._load_score_file(_FREEROAM_HIGHSCORE_PATH)
        self._race_best_time = load_best_time()
        self._race_best_place = load_best_place()
        self._loot_footprints: list[tuple[float, float, float, float]] = []
        self._race_audio_phase = ""
        self._race_audio_countdown = ""
        self._race_audio_wrong_way = False
        self._race_audio_lap_split = ""
        self._race_audio_finished = False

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
        self._build_parked_cars()
        self._build_loot()
        self._build_traffic_lights()
        self._spawn_player_car()
        self._trails = TrailFX(self._world)
        self._spawn_player_pedestrian()
        self._setup_gps()
        self._spawn_npc_traffic()
        self._spawn_race_mode()
        self._spawn_pedestrians()
        self._spawn_enforcement()
        self._spawn_foot_cops()
        self._crime = CrimeWatch()
        self._build_lighting()
        self._garage = GarageShowroom(
            self,
            on_exit=self._exit_garage,
            on_frame=self._on_garage_frame,
        )
        self._world.setScale(_WORLD_SCALE)
        # Precip lives under ``_world`` so streaks scale with the city.
        self._precip = PrecipitationFX(self._world)
        self._gun = GunState(self._world, surface_z=self._road_surface_z)
        self._setup_camera()
        self._setup_minimap()
        self._setup_fps_counter()
        self._setup_clock_hud()
        self._raise_hud_above_scope()
        self._camera_shake = 0.0
        self._world.hide()
        self._audio = GameAudio(self, enabled=screenshot is None)
        self.taskMgr.add(self._audio_task, "game-audio")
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
        if hasattr(self, "_health_hud"):
            self._health_hud.hide()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_enforcement_flash"):
            self._enforcement_flash.hide()
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.hide()
        if hasattr(self, "_race_hud"):
            self._race_hud.hide()
        if hasattr(self, "_race_banner"):
            self._race_banner.hide()
        if hasattr(self, "_shift_hud"):
            self._shift_hud.hide()
        if hasattr(self, "_loot"):
            self._loot.hide()
        self._cancel_receipt(roll_next=False)
        self._hide_shift_results()
        self._title_root = DirectFrame(
            frameColor=(1.0, 1.0, 1.0, 1.0),
            frameSize=(-2.0, 2.0, -2.0, 2.0),
            parent=self.aspect2d,
        )
        DirectLabel(
            text="Crazy Taxi",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.52),
            scale=0.13,
            text_fg=(0.08, 0.08, 0.1, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectLabel(
            text=f"Taxi High Score  ${self._taxi_high_score:.0f}",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.34),
            scale=0.042,
            text_fg=(0.22, 0.22, 0.26, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectLabel(
            text=f"Free Roam High Score  ${self._freeroam_high_score:.0f}",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.27),
            scale=0.042,
            text_fg=(0.22, 0.22, 0.26, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        race_time = format_race_time(self._race_best_time)
        race_place = (
            f"P{self._race_best_place}" if self._race_best_place >= 1 else "—"
        )
        DirectLabel(
            text=f"Race Best Time  {race_time}",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.20),
            scale=0.042,
            text_fg=(0.22, 0.22, 0.26, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectLabel(
            text=f"Race Best Place  {race_place}",
            parent=self._title_root,
            pos=(0.0, 0.0, 0.13),
            scale=0.042,
            text_fg=(0.22, 0.22, 0.26, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
            relief=None,
        )
        DirectButton(
            text="Start Driving",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.02),
            scale=0.06,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.12, 0.72, 0.28, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._menu_click(self._start_driving),
        )
        DirectButton(
            text="Free Roam",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.15),
            scale=0.06,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.15, 0.45, 0.85, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._menu_click(self._start_free_roam),
        )
        DirectButton(
            text="Racing",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.28),
            scale=0.06,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.85, 0.25, 0.18, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._menu_click(self._start_racing),
        )
        DirectButton(
            text="Garage",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.41),
            scale=0.06,
            pad=(0.45, 0.28),
            text_fg=(1.0, 1.0, 1.0, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.62, 0.22, 0.78, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._menu_click(self._enter_garage),
        )
        DirectButton(
            text="Map View",
            parent=self._title_root,
            pos=(0.0, 0.0, -0.54),
            scale=0.06,
            pad=(0.45, 0.28),
            text_fg=(0.12, 0.1, 0.05, 1),
            text_align=TextNode.ACenter,
            frameColor=(0.95, 0.82, 0.12, 1),
            relief=1,
            borderWidth=(0.03, 0.03),
            command=self._menu_click(self._enter_map_mode),
        )
        self.accept("escape", sys.exit)
        if hasattr(self, "_audio"):
            self._audio.enter_mode("title")

    def _menu_click(self, action):
        def _go():
            if hasattr(self, "_audio"):
                self._audio.play("ui_click")
            action()

        return _go

    def _dismiss_title(self) -> None:
        title = getattr(self, "_title_root", None)
        if title is not None:
            title.destroy()
            self._title_root = None

    @staticmethod
    def _load_score_file(path: Path) -> float:
        try:
            return max(0.0, float(path.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            return 0.0

    @staticmethod
    def _save_score_file(path: Path, value: float) -> None:
        try:
            path.write_text(f"{value:.0f}\n", encoding="utf-8")
        except OSError:
            pass

    def _maybe_update_taxi_high_score(self) -> None:
        if self._cash <= self._taxi_high_score:
            return
        self._taxi_high_score = self._cash
        self._save_score_file(_HIGHSCORE_PATH, self._taxi_high_score)

    def _maybe_update_freeroam_high_score(self) -> None:
        if self._cash <= self._freeroam_high_score:
            return
        self._freeroam_high_score = self._cash
        self._save_score_file(_FREEROAM_HIGHSCORE_PATH, self._freeroam_high_score)

    def _start_driving(self) -> None:
        if self._playing or self._map_mode or self._garage_mode:
            return
        self._playing = True
        self._free_roam = False
        self._racing = False
        self._in_vehicle = True
        self._driven_parked = None
        self._cash = 0.0
        self._bonus_time = 0.0
        self._shift.reset()
        self._shift_bonus_flash = ""
        self._shift_bonus_timer = 0.0
        self._camera_shake = 0.0
        self._car_speed = 0.0
        mid = self._arterial_center
        self._player_car.setPos(mid, mid, self._road_surface_z)
        self._player_car.setH(0.0)
        self._player_car.show()
        self._player_ped.hide()
        self._clear_trails()
        if hasattr(self, "_loot"):
            self._loot.hide()
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.hide()
            self._foot_cops.clear()
        if hasattr(self, "_crime"):
            self._crime.reset()
        self._hide_shift_results()
        self._dismiss_title()
        self._world.show()
        self._apply_current_atmosphere(update_sky=True)
        self._clock_text.show()
        self._reset_chase_camera(on_foot=False)
        self._bind_controls()
        self._roll_new_fare()
        self._audio.enter_mode("taxi")
        self._audio.play("shift_start", volume=0.7)
        self._audio.play("horn", volume=0.55)
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.show()
            self._update_patrol_hud()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_shift_hud"):
            self._shift_hud.show()
            self._update_shift_hud()
        if hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text(
                f"R skip fare (-{SHIFT_SKIP_PENALTY:.0f}s) | Backspace menu"
            )
            self._prompt_hud.show()
        self._minimap.show()
        self._minimap.update(self._camera_target())
        self._update_camera()
        if not self.taskMgr.hasTaskNamed("time-of-day"):
            self.taskMgr.add(self._time_task, "time-of-day")

    def _driving_session(self) -> bool:
        return bool(self._playing and not self._free_roam and not self._racing)

    def _restart_shift(self) -> None:
        """Start a fresh Drive shift from the TIME UP screen."""
        if not (self._driving_session() and self._shift.over):
            return
        self._playing = False
        self._start_driving()

    def _exit_driving(self) -> None:
        if not self._driving_session():
            return
        self._maybe_update_taxi_high_score()
        self._playing = False
        self._in_vehicle = False
        self._car_speed = 0.0
        self._fare_phase = "idle"
        self._cancel_receipt(roll_next=False)
        self._hide_shift_results()
        if hasattr(self, "_gps"):
            self._gps.clear()
        if hasattr(self, "_gps_guidance"):
            self._gps_guidance.clear()
        if hasattr(self, "_pickup_zone"):
            self._pickup_zone.hide()
        if hasattr(self, "_dropoff_zone"):
            self._dropoff_zone.hide()
        if hasattr(self, "_passenger"):
            self._passenger.clear()
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.hide()
            self._foot_cops.clear()
        if hasattr(self, "_crime"):
            self._crime.reset()
        self._ignore_controls()
        if self.taskMgr.hasTaskNamed("drive-car"):
            self.taskMgr.remove("drive-car")
        if self.taskMgr.hasTaskNamed("drag-camera"):
            self.taskMgr.remove("drag-camera")
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.hide()
        if hasattr(self, "_score_hud"):
            self._score_hud.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        if hasattr(self, "_fare_hud"):
            self._fare_hud.hide()
        if hasattr(self, "_shift_hud"):
            self._shift_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.hide()
        if hasattr(self, "_health_hud"):
            self._health_hud.hide()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_enforcement_flash"):
            self._enforcement_flash.hide()
        self._minimap.hide()
        mid = self._arterial_center
        self._player_car.setPos(mid, mid, self._road_surface_z)
        self._player_car.setH(0.0)
        self._player_car.show()
        self._clear_trails()
        self._world.hide()
        self._audio.enter_mode("title")
        self._show_title_screen()

    def _start_free_roam(self) -> None:
        if self._playing or self._map_mode or self._garage_mode:
            return
        self._playing = True
        self._free_roam = True
        self._racing = False
        self._in_vehicle = False
        self._driven_parked = None
        self._in_plane = False
        self._parachuting = False
        self._car_speed = 0.0
        self._reset_plane_flight()
        set_parachute_visible(self._player_ped, False)
        self._holster_gun()
        self._gun.reset_session()
        self._cash = 0.0
        self._reset_player_health()
        self._bonus_time = 0.0
        self._camera_shake = 0.0
        self._fare_phase = "idle"
        self._cancel_receipt(roll_next=False)
        self._clear_freeroam_route()
        self._pickup_zone.hide()
        self._dropoff_zone.hide()
        self._passenger.clear()
        self._player_car.hide()
        self._clear_trails()
        mid = self._arterial_center
        self._player_ped.setPos(mid + 2.0, mid + 2.0, self._road_surface_z)
        self._player_ped.setH(0.0)
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._player_ped.show()
        if hasattr(self, "_loot"):
            self._loot.reset_session()
        if hasattr(self, "_crime"):
            self._crime.reset()
        if hasattr(self, "_enforcement"):
            self._enforcement.start_crime_patrol()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.set_parked_cars(self._parked_car_list)
            self._foot_cops.reset_session(
                self._player_ped.getX(), self._player_ped.getY()
            )
        self._dismiss_title()
        self._world.show()
        self._apply_current_atmosphere(update_sky=True)
        self._clock_text.show()
        self._reset_chase_camera(on_foot=True)
        self._bind_controls()
        self._update_score_hud()
        self._score_hud.show()
        if hasattr(self, "_gps_hud"):
            self._set_gps_hud_text("M map · click to set route")
            self._gps_hud.show()
        if hasattr(self, "_fare_hud"):
            self._fare_hud.hide()
        if hasattr(self, "_shift_hud"):
            self._shift_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.show()
            self._update_patrol_hud()
        if hasattr(self, "_health_hud"):
            self._health_hud.show()
            self._update_health_hud()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.show()
            self._update_prompt_hud()
        self._minimap.show()
        self._minimap.update(self._camera_target())
        self._update_camera()
        if not self.taskMgr.hasTaskNamed("time-of-day"):
            self.taskMgr.add(self._time_task, "time-of-day")
        self._audio.enter_mode("freeroam")

    def _exit_free_roam(self) -> None:
        if not (self._playing and self._free_roam):
            return
        if self._in_vehicle:
            if self._in_plane:
                self._exit_plane(force=True)
            else:
                self._exit_vehicle()
        self._playing = False
        self._free_roam = False
        self._in_vehicle = False
        self._driven_parked = None
        self._in_plane = False
        self._parachuting = False
        self._car_speed = 0.0
        self._reset_plane_flight()
        self._holster_gun()
        self._gun.reset_session()
        set_parachute_visible(self._player_ped, False)
        self._respawn_plane_at_airport()
        self._clear_freeroam_route()
        self._ignore_controls()
        if self.taskMgr.hasTaskNamed("drive-car"):
            self.taskMgr.remove("drive-car")
        if self.taskMgr.hasTaskNamed("drag-camera"):
            self.taskMgr.remove("drag-camera")
        if hasattr(self, "_loot"):
            self._loot.hide()
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.hide()
            self._foot_cops.clear()
        if hasattr(self, "_crime"):
            self._crime.reset()
        self._player_ped.hide()
        self._player_car.show()
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.hide()
        if hasattr(self, "_score_hud"):
            self._score_hud.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.hide()
        if hasattr(self, "_health_hud"):
            self._health_hud.hide()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_enforcement_flash"):
            self._enforcement_flash.hide()
        self._minimap.hide()
        self._world.hide()
        self._audio.enter_mode("title")
        self._show_title_screen()

    def _start_racing(self) -> None:
        if self._playing or self._map_mode or self._garage_mode:
            return
        if not hasattr(self, "_race"):
            return
        self._playing = True
        self._free_roam = False
        self._racing = True
        self._in_vehicle = True
        self._driven_parked = None
        self._car_speed = 0.0
        self._camera_shake = 0.0
        self._fare_phase = "idle"
        self._cancel_receipt(roll_next=False)
        self._pickup_zone.hide()
        self._dropoff_zone.hide()
        if hasattr(self, "_freeroam_dest_zone"):
            self._freeroam_dest_zone.hide()
        self._passenger.clear()
        if hasattr(self, "_gps"):
            self._gps.clear()
        if hasattr(self, "_gps_guidance"):
            self._gps_guidance.clear()
        self._player_car.show()
        self._player_ped.hide()
        self._clear_trails()
        if hasattr(self, "_loot"):
            self._loot.hide()
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.hide()
            self._foot_cops.clear()
        if hasattr(self, "_crime"):
            self._crime.reset()
        # Pause city traffic so the ring stays clear for the race pack.
        if hasattr(self, "_npc_traffic"):
            self._npc_traffic._root.hide()
        self._dismiss_title()
        self._world.show()
        self._apply_current_atmosphere(update_sky=True)
        self._clock_text.show()
        self._race.begin(self._player_car)
        self._race_audio_phase = "countdown"
        self._race_audio_countdown = ""
        self._race_audio_wrong_way = False
        self._race_audio_lap_split = ""
        self._race_audio_finished = False
        self._reset_chase_camera(on_foot=False)
        self._bind_controls()
        if hasattr(self, "_score_hud"):
            self._score_hud.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        if hasattr(self, "_fare_hud"):
            self._fare_hud.hide()
        if hasattr(self, "_shift_hud"):
            self._shift_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.hide()
        if hasattr(self, "_health_hud"):
            self._health_hud.hide()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text("R restart · Backspace menu")
            self._prompt_hud.show()
        if hasattr(self, "_race_hud"):
            self._race_hud.show()
        if hasattr(self, "_race_banner"):
            self._race_banner.show()
        self._minimap.show()
        self._minimap.update(self._camera_target())
        self._update_camera()
        if not self.taskMgr.hasTaskNamed("time-of-day"):
            self.taskMgr.add(self._time_task, "time-of-day")
        self._audio.enter_mode("racing")

    def _restart_race(self) -> None:
        if not (self._playing and self._racing):
            return
        self._car_speed = 0.0
        self._camera_shake = 0.0
        self._race.restart(self._player_car)
        self._clear_trails()
        self._reset_chase_camera(on_foot=False)
        self._audio.enter_mode("racing")
        if hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text("R restart · Backspace menu")

    def _exit_racing(self) -> None:
        if not (self._playing and self._racing):
            return
        self._playing = False
        self._racing = False
        self._in_vehicle = False
        self._car_speed = 0.0
        self._race.end()
        self._race_best_time = self._race.best_time
        self._race_best_place = self._race.best_place
        if hasattr(self, "_npc_traffic"):
            self._npc_traffic._root.show()
        self._ignore_controls()
        if self.taskMgr.hasTaskNamed("drive-car"):
            self.taskMgr.remove("drive-car")
        if self.taskMgr.hasTaskNamed("drag-camera"):
            self.taskMgr.remove("drag-camera")
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.hide()
        if hasattr(self, "_race_hud"):
            self._race_hud.hide()
        if hasattr(self, "_race_banner"):
            self._race_banner.hide()
        if hasattr(self, "_score_hud"):
            self._score_hud.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        self._minimap.hide()
        # Restore taxi to arterial spawn for other modes.
        mid = self._arterial_center
        self._player_car.setPos(mid, mid, self._road_surface_z)
        self._player_car.setH(0.0)
        self._player_car.show()
        self._clear_trails()
        self._world.hide()
        self._audio.enter_mode("title")
        self._show_title_screen()

    def _enter_map_mode(self) -> None:
        if self._playing or self._map_mode or self._garage_mode:
            return
        self._map_mode = True
        self._dismiss_title()
        self._apply_current_atmosphere(update_sky=True)
        self._world.show()
        self._map_x = 0.0
        self._map_y = 0.0
        self._map_vx = 0.0
        self._map_vy = 0.0
        self._map_height = _MAP_HEIGHT
        self._sync_map_trees()
        for key in self._keys:
            self._keys[key] = False
        self._bind_map_controls()
        if hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text("WASD pan · Wheel zoom · Backspace menu")
            self._prompt_hud.show()
        self._update_map_camera()
        self._audio.enter_mode("map")

    def _exit_map_mode(self) -> None:
        if not self._map_mode:
            return
        self._map_mode = False
        self._ignore_map_controls()
        if self.taskMgr.hasTaskNamed("map-pan"):
            self.taskMgr.remove("map-pan")
        for key in self._keys:
            self._keys[key] = False
        self._map_vx = 0.0
        self._map_vy = 0.0
        self._map_height = _MAP_HEIGHT
        if hasattr(self, "_prompt_hud"):
            self._prompt_hud.hide()
        if hasattr(self, "_trees"):
            self._trees.show()
            # Keep trees off the minimap camera (bit 1) like initial setup.
            self._trees.hide(BitMask32.bit(1))
        self._world.hide()
        self._audio.enter_mode("title")
        self._show_title_screen()

    def _enter_garage(self) -> None:
        if self._playing or self._map_mode or self._garage_mode:
            return
        if not hasattr(self, "_garage"):
            return
        self._garage_mode = True
        self._dismiss_title()
        self._world.hide()
        if hasattr(self, "_clock_text"):
            self._clock_text.hide()
        if hasattr(self, "_minimap"):
            self._minimap.hide()
        if hasattr(self, "_trails"):
            self._trails.set_parent(self._garage.showroom_root)
        self._garage.open(self._player_car, self._car_look)
        self._audio.enter_mode("garage")

    def _exit_garage(self, save: bool = True, next_mode: str | None = None) -> None:
        if not self._garage_mode:
            return
        self._car_look = self._garage.close(save=save)
        self._garage_mode = False
        if hasattr(self, "_trails"):
            self._trails.set_parent(self._world)
        # Snap back to the arterial spawn under the (hidden) city world.
        mid = self._arterial_center
        self._player_car.reparentTo(self._world)
        self._player_car.setPos(mid, mid, self._road_surface_z)
        self._player_car.setH(0.0)
        self._player_car.setScale(CAR_MESH_SCALE)
        self._player_car.show()
        if next_mode == "taxi":
            self._start_driving()
        elif next_mode == "race":
            self._start_racing()
        else:
            self._audio.enter_mode("title")
            self._show_title_screen()

    def _bind_map_controls(self) -> None:
        self.accept("escape", sys.exit)
        self.accept("backspace", self._exit_map_mode)
        self.accept("wheel_up", self._map_zoom, [_MAP_ZOOM_IN])
        self.accept("wheel_down", self._map_zoom, [_MAP_ZOOM_OUT])
        self.accept("=", self._map_zoom, [_MAP_ZOOM_IN])
        self.accept("+", self._map_zoom, [_MAP_ZOOM_IN])
        self.accept("-", self._map_zoom, [_MAP_ZOOM_OUT])
        self.accept("_", self._map_zoom, [_MAP_ZOOM_OUT])
        for key in self._keys:
            self.accept(key, self._set_key, [key, True])
            self.accept(f"{key}-up", self._set_key, [key, False])
        if not self.taskMgr.hasTaskNamed("map-pan"):
            self.taskMgr.add(self._map_task, "map-pan")

    def _ignore_map_controls(self) -> None:
        self.ignore("backspace")
        self.ignore("wheel_up")
        self.ignore("wheel_down")
        self.ignore("=")
        self.ignore("+")
        self.ignore("-")
        self.ignore("_")
        for key in self._keys:
            self.ignore(key)
            self.ignore(f"{key}-up")

    def _map_zoom(self, factor: float) -> None:
        if not self._map_mode:
            return
        self._map_height = min(
            _MAP_HEIGHT_MAX,
            max(_MAP_HEIGHT_MIN, self._map_height * factor),
        )
        self._sync_map_trees()
        self._update_map_camera()

    def _sync_map_trees(self) -> None:
        """Hide dense woodland when zoomed out; restore it up close."""
        if not hasattr(self, "_trees"):
            return
        if self._map_height <= _MAP_TREES_HEIGHT:
            self._trees.show()
            self._trees.hide(BitMask32.bit(1))
        else:
            self._trees.hide()

    def _map_task(self, task):
        if not self._map_mode:
            return task.cont

        dt = min(self.clock.getDt(), 0.05)
        want_x = 0.0
        want_y = 0.0
        # Screen-aligned pan: W/S north-south, A/D west-east.
        if self._keys["w"]:
            want_y += 1.0
        if self._keys["s"]:
            want_y -= 1.0
        if self._keys["a"]:
            want_x -= 1.0
        if self._keys["d"]:
            want_x += 1.0
        # Pan slower when zoomed in so one screen-width takes similar time.
        pan_speed = _MAP_PAN_SPEED * (self._map_height / _MAP_HEIGHT)
        if want_x != 0.0 or want_y != 0.0:
            length = math.hypot(want_x, want_y)
            want_x = want_x / length * pan_speed
            want_y = want_y / length * pan_speed

        # Ease velocity so frame spikes don't make A/D feel like stuttery turns.
        blend = 1.0 - math.exp(-_MAP_PAN_SMOOTH * dt)
        self._map_vx += (want_x - self._map_vx) * blend
        self._map_vy += (want_y - self._map_vy) * blend
        if abs(self._map_vx) < 0.05 and want_x == 0.0:
            self._map_vx = 0.0
        if abs(self._map_vy) < 0.05 and want_y == 0.0:
            self._map_vy = 0.0

        if self._map_vx != 0.0 or self._map_vy != 0.0:
            self._map_x = max(
                _BOUNDS_WEST + _MAP_BOUNDS_PAD,
                min(_BOUNDS_EAST - _MAP_BOUNDS_PAD, self._map_x + self._map_vx * dt),
            )
            self._map_y = max(
                _BOUNDS_SOUTH + _MAP_BOUNDS_PAD,
                min(_BOUNDS_NORTH - _MAP_BOUNDS_PAD, self._map_y + self._map_vy * dt),
            )
            # Kill residual velocity when pressed against a map edge.
            if self._map_x <= _BOUNDS_WEST + _MAP_BOUNDS_PAD and self._map_vx < 0.0:
                self._map_vx = 0.0
            elif self._map_x >= _BOUNDS_EAST - _MAP_BOUNDS_PAD and self._map_vx > 0.0:
                self._map_vx = 0.0
            if self._map_y <= _BOUNDS_SOUTH + _MAP_BOUNDS_PAD and self._map_vy < 0.0:
                self._map_vy = 0.0
            elif self._map_y >= _BOUNDS_NORTH - _MAP_BOUNDS_PAD and self._map_vy > 0.0:
                self._map_vy = 0.0
            self._update_map_camera()
        return task.cont

    def _update_map_camera(self) -> None:
        # Fixed north-up pitch — lookAt straight down is singular (up || view)
        # and makes the screen roll/flicker while panning with WASD.
        self.camera.setPos(self._world, self._map_x, self._map_y, self._map_height)
        self.camera.setHpr(self._world, 0.0, -90.0, 0.0)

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
            loot_sites=self._loot_footprints,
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
            loot_sites=self._loot_footprints,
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
            loot_sites=self._loot_footprints,
        )

    def _build_airport(self) -> None:
        """Airport campus on the northern tip of the vertical arterial."""
        tip_y = _HIGHWAY_HALF + _ARTERIAL_NORTH_EXTEND
        self._airport, self._plane = build_airport(
            self._world,
            self._arterial_center,
            tip_y,
            self._road_surface_z,
            colliders=self._colliders,
        )
        self._plane_spawn_pos = self._plane.getPos()
        self._plane_spawn_h = self._plane.getH()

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

    def _build_parked_cars(self) -> None:
        """A few static cars on mid-block curb lanes around the city."""
        self._parked_cars_root, self._parked_car_list = build_parked_cars(
            self._world,
            road_centers=self._road_centers,
            road_width=_ROAD_WIDTH,
            arterial_width=_ARTERIAL_WIDTH,
            arterial_index=_ARTERIAL_INDEX,
            downtown_blocks=8,
            surface_z=self._road_surface_z,
        )

    def _build_loot(self) -> None:
        """Green-outline loot targets for Free Roam (subset of houses/buildings)."""
        self._loot = LootManager.from_footprints(
            self._world,
            self._loot_footprints,
            surface_z=self._road_surface_z,
        )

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
        # Map View is a static overview — skip light cycling while browsing.
        if self._map_mode or self._garage_mode:
            return task.cont
        self._traffic_light_system.update(task.time)
        return task.cont

    def _spawn_player_car(self) -> None:
        """Player taxi on the arterial crossroads, sitting on the asphalt."""
        mid = self._arterial_center
        self._car_look = load_car_look()
        self._player_car = make_player_car(self._world, look=self._car_look)
        self._player_car.setPos(mid, mid, self._road_surface_z)
        # Face north along the arterial N–S road.
        self._player_car.setH(0.0)

    def _spawn_player_pedestrian(self) -> None:
        """On-foot avatar for Free Roam; hidden until that mode starts."""
        mid = self._arterial_center
        self._player_ped = make_player_pedestrian(self._world)
        self._player_ped.setPos(mid + 2.0, mid + 2.0, self._road_surface_z)
        self._player_ped.setH(0.0)
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._player_ped.hide()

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
        # Airport, university loop, and east/west spur neighborhoods.
        attach_outer_roads(
            self._gps_graph,
            highway_half=_HIGHWAY_HALF,
            highway_width=_HIGHWAY_WIDTH,
            arterial_x=self._arterial_center,
            arterial_y=self._arterial_center,
            north_extend=_ARTERIAL_NORTH_EXTEND,
            south_extend=_ARTERIAL_SOUTH_EXTEND,
            east_extend=_ARTERIAL_EAST_EXTEND,
            west_extend=_ARTERIAL_WEST_EXTEND,
            spur_highway_gap=_SPUR_HIGHWAY_GAP,
            collector_offset=_SPUR_COLLECTOR_OFFSET,
            cross_spacing=_SPUR_CROSS_SPACING,
            south_loop_r=_SOUTH_LOOP_R,
            south_loop_segs=_SOUTH_LOOP_SEGS,
            z=self._road_surface_z,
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
        self._freeroam_dest_zone = FareZone(
            self._world,
            kind="dropoff",
            radius=_FARE_ZONE_RADIUS * 0.85,
            color=_FREEROAM_ROUTE_COLOR,
        )
        self._passenger = PassengerActor(self._world)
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
        self._shift_hud = OnscreenText(
            text="SHIFT  2:00",
            parent=self.a2dTopCenter,
            pos=(0.0, -0.08),
            scale=0.062,
            fg=(0.08, 0.1, 0.12, 0.96),
            shadow=(1.0, 1.0, 1.0, 0.55),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._shift_hud_text = "SHIFT  2:00"
        self._shift_hud.hide()
        self._shift_results_root = None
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
        self._health_hud = OnscreenText(
            text="HP  ██████████  100",
            parent=self.a2dTopRight,
            pos=(-0.04, -0.30),
            scale=0.036,
            fg=(0.12, 0.42, 0.16, 0.96),
            shadow=(1.0, 1.0, 1.0, 0.5),
            align=TextNode.ARight,
            mayChange=True,
        )
        self._health_hud_text = "HP  ██████████  100"
        self._health_hud.hide()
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
        self._prompt_hud = OnscreenText(
            text="",
            parent=self.a2dBottomCenter,
            pos=(0.0, 0.08),
            scale=0.042,
            fg=(0.95, 0.95, 0.92, 0.98),
            shadow=(0.0, 0.0, 0.0, 0.55),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._prompt_hud_text = ""
        self._prompt_hud.hide()
        self._race_hud = OnscreenText(
            text="",
            parent=self.a2dTopLeft,
            pos=(0.06, -0.08),
            scale=0.045,
            fg=(0.08, 0.1, 0.12, 0.95),
            shadow=(1.0, 1.0, 1.0, 0.55),
            align=TextNode.ALeft,
            mayChange=True,
        )
        self._race_hud_text = ""
        self._race_hud.hide()
        self._race_banner = OnscreenText(
            text="",
            parent=self.aspect2d,
            pos=(0.0, 0.35),
            scale=0.12,
            fg=(1.0, 0.92, 0.2, 1.0),
            shadow=(0.0, 0.0, 0.0, 0.7),
            align=TextNode.ACenter,
            mayChange=True,
        )
        self._race_banner_text = ""
        self._race_banner.hide()
        # Screen-center crosshair while a Free Roam gun is drawn.
        self._crosshair = OnscreenText(
            text="+",
            parent=self.aspect2d,
            pos=(0.0, -0.02),
            scale=0.07,
            fg=(0.95, 0.95, 0.92, 0.9),
            shadow=(0.0, 0.0, 0.0, 0.55),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._crosshair.hide()
        self._setup_sniper_scope()
        self._receipt_root = None

    def _on_taxi_r(self) -> None:
        if not self._driving_session():
            return
        if self._shift.over:
            self._restart_shift()
            return
        self._skip_fare()

    def _skip_fare(self) -> None:
        """Abandon the current fare and pay the skip penalty."""
        if not self._driving_session() or self._shift.over:
            return
        ended = self._shift.apply_skip_penalty()
        self._audio.play("fare_skip", volume=0.7)
        self._shift_bonus_flash = f"-{SHIFT_SKIP_PENALTY:.0f}s"
        self._shift_bonus_timer = 1.4
        self._update_shift_hud()
        if ended:
            self._end_shift()
            return
        self._roll_new_fare()

    def _tick_shift(self, dt: float) -> None:
        if self._shift_bonus_timer > 0.0:
            self._shift_bonus_timer = max(0.0, self._shift_bonus_timer - dt)
            if self._shift_bonus_timer <= 0.0:
                self._shift_bonus_flash = ""
        if self._shift.over:
            return
        if self._shift.tick(dt):
            self._end_shift()

    def _end_shift(self) -> None:
        """Stop the fare loop and show the TIME UP results board."""
        if not self._driving_session():
            return
        self._shift.over = True
        self._shift.remaining = 0.0
        self._fare_phase = "idle"
        self._cancel_receipt(roll_next=False)
        if hasattr(self, "_gps"):
            self._gps.clear()
        if hasattr(self, "_gps_guidance"):
            self._gps_guidance.clear()
        if hasattr(self, "_pickup_zone"):
            self._pickup_zone.hide()
        if hasattr(self, "_dropoff_zone"):
            self._dropoff_zone.hide()
        if hasattr(self, "_passenger"):
            self._passenger.clear()
        if hasattr(self, "_enforcement"):
            self._enforcement.reset()
        if hasattr(self, "_pursuit_hud"):
            self._pursuit_hud.hide()
        if hasattr(self, "_patrol_hud"):
            self._patrol_hud.hide()
        if hasattr(self, "_gps_hud"):
            self._gps_hud.hide()
        if hasattr(self, "_fare_hud"):
            self._fare_hud.hide()
        self._update_shift_hud()
        self._show_shift_results()
        self._audio.play("time_up", volume=0.8)
        if hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text("R new shift | Backspace menu")
            self._prompt_hud.show()

    def _update_shift_hud(self) -> None:
        if not hasattr(self, "_shift_hud"):
            return
        clock = format_shift_clock(self._shift.remaining)
        if self._shift.over:
            text = "TIME UP"
            color = (0.82, 0.16, 0.12, 0.98)
        else:
            text = f"SHIFT  {clock}"
            if self._shift_bonus_flash:
                text = f"{text}   {self._shift_bonus_flash}"
            if self._shift.low_time:
                color = (0.82, 0.28, 0.08, 0.98)
            else:
                color = (0.08, 0.1, 0.12, 0.96)
        if text != self._shift_hud_text:
            self._shift_hud_text = text
            self._shift_hud.setText(text)
        self._shift_hud.setFg(color)

    def _show_shift_results(self) -> None:
        self._hide_shift_results()
        previous_high = self._taxi_high_score
        self._maybe_update_taxi_high_score()
        high = self._taxi_high_score
        new_best = self._cash > previous_high and self._cash > 0.0
        bonus = (
            f"Bonus time               +{self._shift.bonus_earned:.0f}s\n"
            if self._shift.bonus_earned > 0.05
            else ""
        )
        best_line = "NEW HIGH SCORE" if new_best else f"High Score  ${high:.0f}"
        self._shift_results_root = DirectFrame(
            frameColor=(0.08, 0.09, 0.1, 0.9),
            frameSize=(-0.58, 0.58, -0.42, 0.42),
            pos=(0.0, 0.0, 0.1),
            parent=self.aspect2d,
        )
        DirectLabel(
            text="TIME UP",
            parent=self._shift_results_root,
            pos=(0.0, 0.0, 0.28),
            scale=0.09,
            text_fg=(1.0, 0.92, 0.35, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
        )
        body = (
            f"Fares                    {self._shift.fares}\n"
            f"{bonus}"
            f"TOTAL                    ${self._cash:.0f}\n"
            f"---------------------\n"
            f"{best_line}\n"
            f"R new shift  |  Backspace menu"
        )
        DirectLabel(
            text=body,
            parent=self._shift_results_root,
            pos=(0.0, 0.0, -0.02),
            scale=0.042,
            text_fg=(0.95, 0.96, 0.98, 1),
            text_align=TextNode.ACenter,
            frameColor=(0, 0, 0, 0),
        )

    def _hide_shift_results(self) -> None:
        root = getattr(self, "_shift_results_root", None)
        if root is not None:
            root.destroy()
            self._shift_results_root = None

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
        if self._shift.over:
            return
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
        self._passenger.spawn_waiting(pickup)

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
        self._gps_status = f"PICKUP  ·  {hops} turns  ·  R skip fare"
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
        self._passenger.begin_board(self._player_car)
        self._audio.play("fare_pickup", volume=0.75)
        self._gps_guidance.set_line_color(DROPOFF_LINE_COLOR)
        car_pos = self._player_car.getPos()
        path = self._gps.set_destination(car_pos, self._fare_dropoff)
        # Refresh dropoff par from the actual boarded route when it differs.
        boarded_dist = path_length(path)
        if boarded_dist > 1.0:
            self._dropoff_dist = boarded_dist
            self._dropoff_par = par_time(boarded_dist)
        hops = max(0, len(path) - 1)
        self._gps_status = f"DROPOFF  ·  {hops} turns  ·  R skip fare"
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
        self._shift.record_fare()
        if payout.bonus_time > 0.0:
            self._shift.add_bonus(payout.bonus_time)
            self._shift_bonus_flash = f"+{payout.bonus_time:.0f}s"
            self._shift_bonus_timer = 1.6
        self._maybe_update_taxi_high_score()
        self._update_shift_hud()
        self._fare_phase = "idle"
        self._gps.clear()
        self._gps_guidance.clear()
        self._pickup_zone.hide()
        self._dropoff_zone.hide()
        self._passenger.begin_alight(self._player_car, self._fare_dropoff)
        self._gps_status = f"{payout.rank}  ·  +${payout.total:.0f}"
        self._update_gps_hud()
        self._update_score_hud()
        self._update_fare_hud()
        self._show_receipt(payout)
        self._audio.play("fare_complete", volume=0.85)
        self._fare_receipt_pending = True
        if self.taskMgr.hasTaskNamed("fare-receipt"):
            self.taskMgr.remove("fare-receipt")
        self.taskMgr.doMethodLater(
            _RECEIPT_SECONDS, self._after_receipt, "fare-receipt"
        )

    def _after_receipt(self, task):
        self._hide_receipt()
        self._fare_receipt_pending = False
        if self._playing and not self._shift.over:
            self._roll_new_fare()
        return task.done

    def _cancel_receipt(self, *, roll_next: bool) -> None:
        if self.taskMgr.hasTaskNamed("fare-receipt"):
            self.taskMgr.remove("fare-receipt")
        self._hide_receipt()
        was_pending = self._fare_receipt_pending
        self._fare_receipt_pending = False
        if hasattr(self, "_passenger"):
            # Drop orphan hop-out / thanks when a new fare is forced early.
            if not roll_next:
                self._passenger.clear()
        if roll_next and was_pending and self._playing and not self._shift.over:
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

    def _reset_player_health(self) -> None:
        self._health = _PLAYER_MAX_HEALTH
        self._health_hurt_t = 0.0
        self._update_health_hud()

    def _update_health_hud(self) -> None:
        if not hasattr(self, "_health_hud"):
            return
        frac = max(0.0, min(1.0, self._health / _PLAYER_MAX_HEALTH))
        filled = max(0, min(10, int(round(frac * 10))))
        bar = "█" * filled + "░" * (10 - filled)
        text = f"HP  {bar}  {self._health:.0f}"
        if text != self._health_hud_text:
            self._health_hud_text = text
            self._health_hud.setText(text)
        if frac > 0.55:
            self._health_hud.setFg((0.12, 0.42, 0.16, 0.96))
        elif frac > 0.28:
            self._health_hud.setFg((0.55, 0.38, 0.08, 0.96))
        else:
            self._health_hud.setFg((0.72, 0.12, 0.1, 0.96))

    def _apply_player_damage(self, amount: float) -> None:
        if not (self._playing and self._free_roam) or amount <= 0.0:
            return
        if self._health <= 0.0:
            return
        self._health = max(0.0, self._health - amount)
        self._health_hurt_t = _HEALTH_REGEN_DELAY
        self._camera_shake = max(self._camera_shake, min(0.45, 0.12 + amount * 0.012))
        self._audio.play("hurt", volume=0.7)
        self._update_health_hud()
        if self._health <= 0.0:
            self._pending_waste = True

    def _tick_player_health(self, dt: float) -> None:
        if not (self._playing and self._free_roam) or dt <= 0.0:
            return
        if self._health_hurt_t > 0.0:
            self._health_hurt_t = max(0.0, self._health_hurt_t - dt)
            return
        if self._health < _PLAYER_MAX_HEALTH:
            self._health = min(
                _PLAYER_MAX_HEALTH, self._health + _HEALTH_REGEN_RATE * dt
            )
            self._update_health_hud()

    def _update_fare_hud(self) -> None:
        phase = getattr(self, "_fare_phase", "idle")
        if phase == "pickup":
            self._set_fare_hud_text(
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
            self._set_fare_hud_text(
                f"Pickup  {format_seconds(self._pickup_elapsed)}"
                f"   +${self._pickup_bonus_locked:.0f}\n"
                f"Dropoff Time  {format_seconds(self._dropoff_elapsed)}"
                f"  /  par {format_seconds(self._dropoff_par)}\n"
                f"Est. payout  ~${est.total:.0f}  ({est.rank})"
            )
            return
        self._set_fare_hud_text("")

    def _update_gps_hud(self) -> None:
        phase = getattr(self, "_fare_phase", "idle")
        if phase == "idle":
            self._set_gps_hud_text(getattr(self, "_gps_status", ""))
            return

        label = "PICKUP" if phase == "pickup" else "DROPOFF"
        # Turn count tracks the live route as the player moves.
        left = len(self._gps.remaining_waypoints)
        hops = max(0, left - 1)
        self._gps_status = f"{label}  ·  {hops} turns  ·  R skip fare"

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
            colliders=self._colliders,
        )
        if not self.taskMgr.hasTaskNamed("npc-traffic"):
            self.taskMgr.add(self._npc_traffic_task, "npc-traffic")

    def _spawn_race_mode(self) -> None:
        """Race-only barriers, NPC pack, and finish stripe (hidden until Racing)."""
        self._race_barriers = build_race_barriers(
            highway_half=_HIGHWAY_HALF,
            highway_width=_HIGHWAY_WIDTH,
            corner_r=_HIGHWAY_CORNER_R,
            corner_segs=_HIGHWAY_CORNER_SEGS,
            arterial_x=self._arterial_center,
            arterial_y=self._arterial_center,
        )
        self._race = RaceManager(
            self._world,
            self._gps_graph,
            highway_half=_HIGHWAY_HALF,
            highway_width=_HIGHWAY_WIDTH,
            corner_r=_HIGHWAY_CORNER_R,
            corner_segs=_HIGHWAY_CORNER_SEGS,
            arterial_x=self._arterial_center,
            arterial_y=self._arterial_center,
            surface_z=self._road_surface_z,
            barriers=self._race_barriers,
        )

    def _npc_traffic_task(self, task):
        # Only while driving — Map View used to keep this live and felt laggy.
        if not self._playing:
            return task.cont
        # Racing pauses the city fleet; race NPCs tick from _drive_task.
        if self._racing:
            return task.cont
        dt = min(self.clock.getDt(), 0.05)
        player_x = player_y = None
        player_speed = 0.0
        player_heading = None
        player_radius = 0.0
        hazards: list = []
        if self._playing:
            plane = self._plane
            plane_airborne = bool(
                self._in_plane and self._plane_alt > 0.05
            )
            # Flying plane is not a ground obstacle — don't make NPCs brake
            # for its shadow on the street.
            if self._in_plane and plane is not None and not plane_airborne:
                player_x = plane.getX()
                player_y = plane.getY()
                player_speed = self._car_speed
                player_heading = plane.getH()
                player_radius = _PLANE_COLLIDE_RADIUS
            elif not (self._in_plane and plane_airborne):
                target = self._camera_target()
                player_x = target.getX()
                player_y = target.getY()
                if self._in_vehicle:
                    player_speed = self._car_speed
                    player_heading = target.getH()
                    player_radius = _CAR_COLLIDE_RADIUS
            # Parked / abandoned plane still blocks ground traffic.
            if (
                plane is not None
                and not plane.isEmpty()
                and not self._in_plane
                and self._plane_alt <= 0.05
            ):
                hazards.append(
                    (
                        plane.getX(),
                        plane.getY(),
                        0.0,
                        plane.getH(),
                        _PLANE_COLLIDE_RADIUS,
                    )
                )
        self._npc_traffic.update(
            dt,
            player_x=player_x,
            player_y=player_y,
            player_speed=player_speed,
            player_heading=player_heading,
            player_radius=player_radius,
            hazards=hazards or None,
        )
        return task.cont

    def _spawn_pedestrians(self) -> None:
        """Populate sidewalks with strolling NPC pedestrians."""
        self._npc_pedestrians = NpcPedestrians(
            self._world,
            self._gps_graph,
            count=28,
            surface_z=self._road_surface_z,
        )
        if not self.taskMgr.hasTaskNamed("npc-pedestrians"):
            self.taskMgr.add(self._npc_pedestrians_task, "npc-pedestrians")

    def _npc_pedestrians_task(self, task):
        if not self._playing:
            return task.cont
        # Racing pauses sidewalk traffic so ped bumps don't break race rhythm.
        if self._racing:
            return task.cont
        dt = min(self.clock.getDt(), 0.05)
        self._npc_pedestrians.update(dt)
        return task.cont

    def _spawn_enforcement(self) -> None:
        """Speed-trap / traffic-enforcement cruisers on the road graph."""
        self._enforcement = EnforcementManager(
            self._world,
            self._gps_graph,
            surface_z=self._road_surface_z,
            traffic_lights=self._traffic_light_system,
            arterial_index=_ARTERIAL_INDEX,
            colliders=self._colliders,
        )

    def _spawn_foot_cops(self) -> None:
        """Sidewalk police for Free Roam crime response."""
        self._foot_cops = FootCopManager(
            self._world,
            self._gps_graph,
            count=3,
            max_count=8,
            surface_z=self._road_surface_z,
            colliders=self._colliders,
            bounds=(
                _BOUNDS_WEST + _PED_BOUNDS_PAD,
                _BOUNDS_EAST - _PED_BOUNDS_PAD,
                _BOUNDS_SOUTH + _PED_BOUNDS_PAD,
                _BOUNDS_NORTH - _PED_BOUNDS_PAD,
            ),
        )
        if hasattr(self, "_parked_car_list"):
            self._foot_cops.set_parked_cars(self._parked_car_list)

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
        if self._free_roam and hasattr(self, "_crime"):
            if self._crime.wanted:
                stars = self._crime.star_hud_text()
                if self._crime.searching:
                    stars = f"{stars}  SEARCHING"
                self._set_patrol_hud_text(stars)
                return
            if self._crime.radio_pending:
                self._set_patrol_hud_text("POLICE ALERTED")
                return
        self._set_patrol_hud_text(
            self._enforcement.patrol_level_text(self._cash)
        )

    def _update_pursuit_hud(self) -> None:
        if self._free_roam and hasattr(self, "_crime"):
            progress = self._crime.arrest_fill
            if progress is None:
                self._pursuit_hud.hide()
                self._set_pursuit_hud_text("")
                return
            filled = max(0, min(12, int(round(progress * 12))))
            bar = "█" * filled + "░" * (12 - filled)
            self._set_pursuit_hud_text(f"ARREST INCOMING...\n[{bar}]")
            self._pursuit_hud.show()
            return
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
                    self._maybe_update_taxi_high_score()
            if event.message:
                self._flash_enforcement(event.message)
            if event.shake > 0.0:
                self._camera_shake = max(self._camera_shake, event.shake)
            if event.kind == "ticket":
                self._audio.play("ticket", volume=0.8)
            elif event.kind == "escape":
                self._audio.play("escape", volume=0.75)
            elif event.kind == "warning":
                self._audio.play("warning", volume=0.7)

    def _all_cop_positions(self) -> list[tuple[float, float]]:
        positions: list[tuple[float, float]] = []
        if hasattr(self, "_enforcement"):
            positions.extend(self._enforcement.cop_positions())
        if hasattr(self, "_foot_cops"):
            positions.extend(self._foot_cops.cop_positions())
        return positions

    def _free_roam_pose(self) -> tuple[float, float, float, float, bool, bool]:
        """Return ``(x, y, speed, heading, in_vehicle, airborne)`` for crime ticks."""
        airborne = bool(
            self._parachuting
            or (self._in_plane and getattr(self, "_plane_alt", 0.0) > 0.35)
        )
        if self._parachuting or (self._free_roam and not self._in_vehicle):
            moving = bool(self._keys.get("w") or self._keys.get("s"))
            sprinting = bool(self._keys.get("shift")) and moving
            if self._parachuting:
                speed = 8.5
            elif moving:
                speed = _SPRINT_SPEED if sprinting else _WALK_SPEED
            else:
                speed = 0.0
            ped = self._player_ped
            return ped.getX(), ped.getY(), speed, ped.getH(), False, airborne
        vehicle = self._active_vehicle()
        in_vehicle = bool(self._in_vehicle)
        return (
            vehicle.getX(),
            vehicle.getY(),
            self._car_speed,
            vehicle.getH(),
            in_vehicle,
            airborne,
        )

    def _report_free_roam_crime(self, kind: str, x: float, y: float) -> None:
        if not (self._playing and self._free_roam and hasattr(self, "_crime")):
            return
        events = self._crime.report_crime(kind, x, y, self._all_cop_positions())
        self._handle_crime_events(events)

    def _handle_crime_events(self, events) -> None:
        busted = False
        for event in events:
            if event.message and event.kind != "arrest":
                self._flash_enforcement(event.message)
            if event.shake > 0.0:
                self._camera_shake = max(self._camera_shake, event.shake)
            if event.kind == "arrest":
                busted = True
            elif event.kind == "warning":
                self._audio.play("warning", volume=0.7)
            elif event.kind == "heat":
                self._audio.play("wanted", volume=0.8)
            elif event.kind == "radio":
                self._audio.play("radio", volume=0.75)
            elif event.kind == "escape":
                self._audio.play("escape", volume=0.75)
        if busted:
            self._bust_player()

    def _bust_player(self) -> None:
        """BUSTED: keep the high score, wipe run cash, respawn on foot."""
        self._fail_free_roam("BUSTED")

    def _waste_player(self) -> None:
        """WASTED: same cash wipe / respawn as a bust."""
        self._fail_free_roam("WASTED")

    def _fail_free_roam(self, message: str) -> None:
        """Wipe the run and put the player back on foot at the Free Roam spawn."""
        self._maybe_update_freeroam_high_score()
        self._cash = 0.0
        self._update_score_hud()
        if self._in_vehicle:
            if self._in_plane:
                self._exit_plane(force=True)
                self._respawn_plane_at_airport()
            elif self._driven_parked is not None:
                self._driven_parked.sync_from_node()
                self._driven_parked = None
                self._in_vehicle = False
                self._car_speed = 0.0
        self._parachuting = False
        set_parachute_visible(self._player_ped, False)
        self._holster_gun()
        if hasattr(self, "_gun"):
            self._gun.clear_bullets()
        if hasattr(self, "_foot_cops"):
            self._foot_cops.clear_bullets()
        mid = self._arterial_center
        self._player_ped.setPos(mid + 2.0, mid + 2.0, self._road_surface_z)
        self._player_ped.setH(0.0)
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._player_ped.show()
        self._reset_chase_camera(on_foot=True)
        if hasattr(self, "_crime"):
            self._crime.reset()
        if hasattr(self, "_enforcement"):
            self._enforcement._crime_wanted = False
        self._pending_waste = False
        self._reset_player_health()
        self._flash_enforcement(message, duration=2.2)
        self._audio.play("busted" if message == "BUSTED" else "wasted", volume=0.9)

    def _tick_free_roam_crime(self, dt: float) -> None:
        if not hasattr(self, "_crime"):
            return
        px, py, speed, heading, in_vehicle, airborne = self._free_roam_pose()
        wanted = self._crime.wanted
        stars = self._crime.stars if wanted else 0
        chase_n, foot_n, _interval = response_for_stars(stars)
        chase_x = self._crime.chase_x if wanted else px
        chase_y = self._crime.chase_y if wanted else py
        if hasattr(self, "_enforcement"):
            player_state = PlayerDriveState(
                x=px,
                y=py,
                speed=speed,
                heading=heading,
                hit_solid=False,
                on_arterial=self._is_on_arterial(px, py),
            )
            self._enforcement.update_crime(
                dt,
                player_state,
                wanted=wanted,
                chase_x=chase_x,
                chase_y=chase_y,
                wanted_level=stars,
            )
        if hasattr(self, "_foot_cops"):
            if in_vehicle and self._in_plane:
                hit_radius = _PLANE_COLLIDE_RADIUS
            elif in_vehicle:
                hit_radius = _CAR_COLLIDE_RADIUS
            else:
                hit_radius = _PED_COLLIDE_RADIUS
            shot_damage = self._foot_cops.update(
                dt,
                wanted=wanted,
                chase_x=chase_x,
                chase_y=chase_y,
                player_x=px,
                player_y=py,
                chase_count=foot_n,
                wanted_level=stars,
                in_vehicle=in_vehicle,
                airborne=airborne,
                player_radius=hit_radius,
            )
            if self._foot_cops.fired:
                self._audio.play("cop_shot", volume=0.55)
            if shot_damage > 0.0:
                self._apply_player_damage(shot_damage)
        foot_pos = (
            self._foot_cops.cop_positions() if hasattr(self, "_foot_cops") else []
        )
        cruiser_pos = (
            self._enforcement.cop_positions() if hasattr(self, "_enforcement") else []
        )
        arrest_ready = bool(
            wanted
            and arrest_ready_for_cops(
                player_x=px,
                player_y=py,
                player_speed=speed,
                in_vehicle=in_vehicle,
                airborne=airborne,
                foot_cops=foot_pos,
                cruisers=cruiser_pos,
            )
        )
        events = self._crime.update(
            dt,
            px,
            py,
            foot_pos + cruiser_pos,
            arrest_ready=arrest_ready,
        )
        if events:
            self._handle_crime_events(events)
        self._tick_player_health(dt)
        self._update_patrol_hud()
        self._update_pursuit_hud()
        self._update_health_hud()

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

    def _audio_mode(self) -> str:
        if self._garage_mode:
            return "garage"
        if self._map_mode:
            return "map"
        if self._playing and self._racing:
            return "racing"
        if self._playing and self._free_roam:
            return "freeroam"
        if self._playing:
            return "taxi"
        return "title"

    def _audio_snapshot(self) -> AudioSnapshot:
        mode = self._audio_mode()
        kind, intensity = self._weather.precip_intensity()
        rain = intensity if kind is WeatherKind.RAIN else 0.0
        snow = intensity if kind is WeatherKind.SNOW else 0.0
        hour = self._time_of_day.hour
        night = 1.0 if hour >= 19.5 or hour < 5.5 else 0.0
        siren = False
        if mode == "freeroam" and hasattr(self, "_crime"):
            siren = bool(self._crime.wanted)
        elif mode == "taxi" and hasattr(self, "_enforcement"):
            siren = bool(self._enforcement.pursuing_nodes())
        walking = False
        sprinting = False
        grounded = True
        max_speed = _CAR_MAX_SPEED
        if mode == "racing":
            max_speed = _RACE_MAX_SPEED
        elif self._in_plane:
            max_speed = _PLANE_MAX_SPEED
        if mode == "freeroam" and not self._in_vehicle and not self._parachuting:
            moving = bool(self._keys.get("w") or self._keys.get("s"))
            walking = moving
            sprinting = bool(self._keys.get("shift")) and bool(self._keys.get("w"))
            grounded = bool(self._ped_grounded)
        throttle = bool(self._keys.get("w"))
        reloading = bool(
            mode == "freeroam"
            and hasattr(self, "_gun")
            and self._gun.equipped
            and self._gun.reloading
        )
        return AudioSnapshot(
            mode=mode,
            speed=self._car_speed,
            max_speed=max_speed,
            throttle=throttle,
            in_vehicle=bool(self._in_vehicle and mode in {"taxi", "freeroam", "racing"}),
            in_plane=bool(self._in_plane),
            parachuting=bool(self._parachuting),
            walking=walking,
            sprinting=sprinting,
            grounded=grounded if not self._parachuting else False,
            rain=rain,
            snow=snow,
            night=night,
            siren=siren,
            hit_solid=bool(getattr(self, "_last_hit_solid", False)),
            reloading=reloading,
            race_phase=self._race_audio_phase if mode == "racing" else "",
            race_countdown=self._race_audio_countdown if mode == "racing" else "",
            race_wrong_way=self._race_audio_wrong_way if mode == "racing" else False,
            race_lap_split=self._race_audio_lap_split if mode == "racing" else "",
            race_finished=self._race_audio_finished if mode == "racing" else False,
            shift_low=bool(mode == "taxi" and self._shift.low_time),
        )

    def _audio_task(self, task):
        dt = min(self.clock.getDt(), 0.05)
        if hasattr(self, "_audio"):
            self._audio.update(dt, self._audio_snapshot())
        return task.cont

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
        if self._playing:
            self._precip.update(dt, self._camera_target().getPos(self._world))
        return task.cont

    def _apply_atmosphere(self, atm: Atmosphere, *, update_sky: bool) -> None:
        self._ambient_light.setColor((*atm.ambient, 1))
        self._sun_light.setColor((*atm.sun, 1))
        self._sun_np.setHpr(*atm.sun_hpr)
        self._fog.setColor(*atm.fog_color)
        # World scale stretches render-space distances; thicken fog to match.
        self._fog.setExpDensity(atm.fog_density * _WORLD_SCALE)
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
        self._default_hfov = float(self.camLens.getFov()[0])
        self._scope_restore_hfov = self._default_hfov
        # Orbit chase: distance + pitch + yaw offset (drag / wheel).
        self._chase_distance = _CHASE_CAR_DISTANCE
        self._chase_pitch = _CHASE_CAR_PITCH
        self._chase_look_ahead = 2.0
        self._chase_yaw_offset = 0.0
        self.min_distance = _CHASE_DIST_MIN
        self.max_distance = _CHASE_DIST_MAX
        self.dragging = False
        self._drag_moved = False
        self._press_x = 0.0
        self._press_y = 0.0
        self.last_x = 0.0
        self.last_y = 0.0
        self._click_drag_threshold = 0.02

    def _reset_chase_camera(
        self,
        *,
        on_foot: bool = False,
        plane: bool = False,
        parachute: bool = False,
        yaw: float | None = None,
    ) -> None:
        """Restore mode-appropriate orbit defaults (keeps no sticky car framing)."""
        if parachute:
            self._chase_distance = _CHASE_PARA_DISTANCE
            self._chase_pitch = _CHASE_PARA_PITCH
            # Absolute world yaw while parachuting (free-look, not body-locked).
            self._chase_yaw_offset = 0.0 if yaw is None else float(yaw)
            self.max_distance = _CHASE_PARA_DIST_MAX
            return
        self.max_distance = _CHASE_DIST_MAX
        if on_foot:
            self._chase_distance = _CHASE_PED_DISTANCE
            self._chase_pitch = _CHASE_PED_PITCH
        elif plane:
            self._chase_distance = _CHASE_PLANE_DISTANCE
            self._chase_pitch = _CHASE_PLANE_PITCH
        else:
            self._chase_distance = _CHASE_CAR_DISTANCE
            self._chase_pitch = _CHASE_CAR_PITCH
        self._chase_yaw_offset = 0.0

    def _setup_minimap(self) -> None:
        """Corner top-down view that follows the taxi while driving."""
        span_x = _BOUNDS_EAST - _BOUNDS_WEST
        span_y = _BOUNDS_NORTH - _BOUNDS_SOUTH
        self._minimap = MiniMap(
            self,
            # Film size is in render units; match the scaled city extent.
            view_size=72.0 * _WORLD_SCALE,
            full_view_size=(max(span_x, span_y) + 24.0) * _WORLD_SCALE,
            full_center=(
                (_BOUNDS_WEST + _BOUNDS_EAST) * 0.5 * _WORLD_SCALE,
                (_BOUNDS_SOUTH + _BOUNDS_NORTH) * 0.5 * _WORLD_SCALE,
            ),
            height=140.0 * _WORLD_SCALE,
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
        if self._free_roam:
            self.accept("e", self._on_interact)
            self.accept("E", self._on_interact)
            self.accept("q", self._toggle_gun)
            self.accept("Q", self._toggle_gun)
            self.accept("z", self._toggle_scope)
            self.accept("Z", self._toggle_scope)
            for slot in WEAPON_SLOTS:
                self.accept(slot, self._select_gun_slot, [slot])
            self.accept("mouse3", self._on_rmb)
            self.accept("backspace", self._exit_free_roam)
        elif self._racing:
            self.accept("r", self._restart_race)
            self.accept("R", self._restart_race)
            self.accept("backspace", self._exit_racing)
        else:
            self.accept("r", self._on_taxi_r)
            self.accept("R", self._on_taxi_r)
            self.accept("backspace", self._exit_driving)
            self.accept("escape", self._exit_driving)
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

    def _ignore_controls(self) -> None:
        self.ignore("escape")
        for key in self._keys:
            self.ignore(key)
            self.ignore(f"{key}-up")
        self.ignore("r")
        self.ignore("R")
        self.ignore("e")
        self.ignore("E")
        self.ignore("q")
        self.ignore("Q")
        self.ignore("z")
        self.ignore("Z")
        for slot in WEAPON_SLOTS:
            self.ignore(slot)
        self.ignore("mouse3")
        self.ignore("backspace")
        self.ignore("m")
        self.ignore("M")
        self.ignore("wheel_up")
        self.ignore("wheel_down")
        self.ignore("mouse1")
        self.ignore("mouse1-up")

    def _toggle_full_minimap(self) -> None:
        if not self._playing:
            return
        if self._scoped:
            return
        self._minimap.toggle_full()
        self._minimap.update(self._camera_target())

    def _set_key(self, key: str, down: bool) -> None:
        self._keys[key] = down

    def _camera_target(self):
        """Node the chase cam / minimap follow (ped, plane, stolen car, or taxi)."""
        if self._parachuting or (self._free_roam and not self._in_vehicle):
            return self._player_ped
        if self._in_plane and self._plane is not None:
            return self._plane
        if self._driven_parked is not None:
            return self._driven_parked.node
        return self._player_car

    def _wanted_cop_minimap_nodes(self):
        """Cops actively searching while Free Roam wanted; empty otherwise."""
        if not (
            self._playing
            and self._free_roam
            and hasattr(self, "_crime")
            and self._crime.wanted
        ):
            return []
        nodes = []
        if hasattr(self, "_enforcement"):
            nodes.extend(self._enforcement.pursuing_nodes())
        if hasattr(self, "_foot_cops"):
            nodes.extend(self._foot_cops.pursuing_nodes())
        return nodes

    def _active_vehicle(self):
        if self._in_plane and self._plane is not None:
            return self._plane
        if self._driven_parked is not None:
            return self._driven_parked.node
        return self._player_car

    def _collide_free_roam_cops(
        self,
        x: float,
        y: float,
        radius: float,
        *,
        speed: float,
        heading_deg: float,
    ) -> tuple[float, float, bool]:
        """Push the Free Roam player out of police cruisers and apply ram damage."""
        if not (self._playing and self._free_roam and hasattr(self, "_enforcement")):
            return x, y, False
        nx, ny, damage, hit = self._enforcement.collide_player(
            x,
            y,
            radius,
            speed=speed,
            heading_deg=heading_deg,
        )
        if damage > 0.0:
            self._apply_player_damage(damage)
        return nx, ny, hit

    def _on_interact(self) -> None:
        if not (self._playing and self._free_roam):
            return
        if self._parachuting:
            return
        if self._in_vehicle:
            self._exit_vehicle()
            return
        px = self._player_ped.getX()
        py = self._player_ped.getY()
        if self._plane is not None and plane_near(self._plane, px, py):
            self._enter_plane()
            return
        car = nearest_parked_car(self._parked_car_list, px, py)
        if car is not None:
            self._enter_vehicle(car)
            self._report_free_roam_crime("carjack", px, py)
            return
        payout = self._loot.try_loot(px, py)
        if payout is None:
            return
        self._audio.play("loot", volume=0.8)
        self._cash += payout
        self._update_score_hud()
        self._maybe_update_freeroam_high_score()
        self._set_prompt_hud_text(f"+${payout:.0f}")
        self._enforcement_flash_timer = 1.2
        self._report_free_roam_crime("loot", px, py)

    def _sync_weapon_visual(self) -> None:
        """Show the selected gun, or hide every gun when holstered."""
        if hasattr(self, "_player_ped") and hasattr(self, "_gun"):
            weapon = self._gun.weapon_id if self._gun.equipped else None
            set_weapon_visible(self._player_ped, weapon)
        self._update_crosshair()

    def _holster_gun(self) -> None:
        """Force-unequip the Free Roam gun (vehicle enter / session end)."""
        if hasattr(self, "_gun"):
            self._gun.equipped = False
        self._set_scoped(False)
        self._sync_weapon_visual()

    def _toggle_gun(self) -> None:
        """Q: equip / unequip the selected gun while Free Roam on foot."""
        if not (self._playing and self._free_roam):
            return
        if self._in_vehicle or self._parachuting:
            return
        self._gun.equipped = not self._gun.equipped
        self._audio.play("ui_click", volume=0.55)
        if self._gun.equipped:
            self._punch_t = 0.0
        self._sync_weapon_visual()
        self._sync_sniper_scope()
        if self._gun.equipped and self._gun.has_scope:
            self._set_scoped(True)
        self._update_prompt_hud()

    def _select_gun_slot(self, slot: str) -> None:
        """1–0: draw that gun. Empty slots stay reserved for later weapons."""
        if not (self._playing and self._free_roam):
            return
        if self._in_vehicle or self._parachuting:
            return
        weapon = WEAPON_SLOTS.get(slot)
        if weapon is None:
            return
        if not self._gun.select(weapon):
            return
        self._gun.equipped = True
        self._audio.play("ui_click", volume=0.55)
        self._punch_t = 0.0
        self._sync_weapon_visual()
        self._sync_sniper_scope()
        if self._gun.has_scope:
            self._set_scoped(True)
        self._update_prompt_hud()

    def _update_crosshair(self) -> None:
        """Show a center reticle only while a gun is equipped on foot."""
        if not hasattr(self, "_crosshair"):
            return
        show = (
            self._playing
            and self._free_roam
            and not self._in_vehicle
            and not self._parachuting
            and getattr(self, "_gun", None) is not None
            and self._gun.equipped
            and not self._scoped
        )
        if show:
            self._crosshair.show()
        else:
            self._crosshair.hide()

    def _setup_sniper_scope(self) -> None:
        """Fullscreen circular mask + reticle shown while looking through the sniper."""
        # Cards must live directly on aspect2d; a nested NodePath does not draw in 2D.
        self._scope_nodes: list[NodePath] = []

        def _scope_card(
            name: str,
            frame: tuple[float, float, float, float],
            *,
            color: tuple[float, float, float, float],
            y: float,
        ) -> NodePath:
            maker = CardMaker(name)
            maker.setFrame(*frame)
            node = self.aspect2d.attachNewNode(maker.generate())
            node.setColor(*color)
            node.setTransparency(TransparencyAttrib.MAlpha)
            node.setDepthTest(False)
            node.setDepthWrite(False)
            node.setY(y)
            node.setBin("fixed", 50)
            node.hide()
            self._scope_nodes.append(node)
            return node

        mask_np = _scope_card(
            "sniper-scope-mask",
            (-1.15, 1.15, -1.15, 1.15),
            color=(1.0, 1.0, 1.0, 1.0),
            y=0.2,
        )
        mask_np.setTexture(_make_scope_mask_texture(), 1)

        reticle = (0.05, 0.05, 0.06, 0.92)
        gap = 0.035
        arm = 0.38
        thick = 0.0045
        for i, frame in enumerate(
            (
                (-arm, -gap, -thick, thick),
                (gap, arm, -thick, thick),
                (-thick, thick, -arm, -gap),
                (-thick, thick, gap, arm),
            )
        ):
            _scope_card(f"sniper-reticle-{i}", frame, color=reticle, y=0.0)
        for i, offset in enumerate((-0.18, -0.09, 0.09, 0.18)):
            _scope_card(
                f"sniper-mildot-{i}",
                (-0.012, 0.012, offset - 0.004, offset + 0.004),
                color=reticle,
                y=0.0,
            )

    def _set_scope_overlay_visible(self, visible: bool) -> None:
        if not hasattr(self, "_scope_nodes"):
            return
        for node in self._scope_nodes:
            if visible:
                node.show()
            else:
                node.hide()
        if visible:
            self._raise_hud_above_scope()

    def _raise_hud_above_scope(self) -> None:
        """Keep gameplay HUD readable on top of the sniper vignette."""
        for name in (
            "_prompt_hud",
            "_score_hud",
            "_gps_hud",
            "_patrol_hud",
            "_health_hud",
            "_pursuit_hud",
            "_enforcement_flash",
            "_clock_text",
            "_weather_text",
            "_fps_text",
            "_crosshair",
        ):
            hud = getattr(self, name, None)
            if hud is None:
                continue
            hud.setBin("fixed", 90)

    def _can_use_scope(self) -> bool:
        return bool(
            self._playing
            and self._free_roam
            and not self._in_vehicle
            and not self._parachuting
            and getattr(self, "_gun", None) is not None
            and self._gun.equipped
            and self._gun.has_scope
        )

    def _sync_sniper_scope(self) -> None:
        """Drop the scope when the sniper is no longer drawn on foot."""
        if not self._can_use_scope():
            self._set_scoped(False)

    def _toggle_scope(self) -> None:
        """Z: look through / leave the sniper scope."""
        if not self._can_use_scope():
            return
        self._set_scoped(not self._scoped)
        self._update_prompt_hud()

    def _set_scoped(self, scoped: bool) -> None:
        """Enter or leave first-person sniper zoom."""
        scoped = bool(scoped) and self._can_use_scope()
        if scoped == self._scoped:
            if scoped:
                self._set_scope_overlay_visible(True)
            return
        if scoped:
            self._scope_saved_distance = self._chase_distance
            self._scope_saved_pitch = self._chase_pitch
            self._scope_saved_yaw = self._chase_yaw_offset
            self._scope_pitch = 0.0
            self._scope_fov = _SCOPE_FOV_DEFAULT
            self._chase_yaw_offset = 0.0
            self._scoped = True
            if hasattr(self, "camLens"):
                # Remember the live horizontal FOV; window resizes change it.
                self._scope_restore_hfov = float(self.camLens.getFov()[0])
                # Single-arg setFov keeps the current aspect ratio.
                self.camLens.setFov(self._scope_fov)
            if hasattr(self, "_player_ped"):
                self._player_ped.hide()
            if hasattr(self, "_minimap") and self._minimap.visible:
                self._minimap.hide()
                self._minimap_hidden_for_scope = True
            self._set_scope_overlay_visible(True)
        else:
            self._scoped = False
            if hasattr(self, "camLens"):
                # Restore horizontal FOV only so a wide window stays wide.
                restore = getattr(self, "_scope_restore_hfov", None)
                if restore is None:
                    restore = getattr(self, "_default_hfov", 40.0)
                self.camLens.setFov(float(restore))
            self._set_scope_overlay_visible(False)
            if (
                self._playing
                and self._free_roam
                and not self._in_vehicle
                and not self._parachuting
                and hasattr(self, "_player_ped")
            ):
                self._player_ped.show()
            if self._minimap_hidden_for_scope and hasattr(self, "_minimap"):
                if self._playing and self._free_roam:
                    self._minimap.show()
                self._minimap_hidden_for_scope = False
            self._chase_distance = self._scope_saved_distance
            self._chase_pitch = self._scope_saved_pitch
            self._chase_yaw_offset = self._scope_saved_yaw
        self._update_crosshair()
        if self._playing:
            self._update_camera()

    def _on_rmb(self) -> None:
        """RMB: fire when armed, otherwise throw a punch (on foot only)."""
        if not (self._playing and self._free_roam):
            return
        if self._in_vehicle or self._parachuting:
            return
        if self._gun.equipped:
            ped = self._player_ped
            heading = ped.getH()
            if self._scoped:
                heading += self._chase_yaw_offset
            if self._gun.try_fire(ped.getX(), ped.getY(), heading):
                self._camera_shake = max(self._camera_shake, self._gun.fire_shake)
                weapon = self._gun.weapon_id
                if weapon == "shotgun":
                    self._audio.play("gun_shotgun", volume=0.9)
                elif weapon == "sniper":
                    self._audio.play("gun_sniper", volume=0.9)
                else:
                    self._audio.play("gun_pistol", volume=0.85)
                self._update_prompt_hud()
            elif self._gun.ammo <= 0 or self._gun.reloading:
                self._audio.play("gun_empty", volume=0.55)
            return
        self._try_punch()

    def _try_punch(self) -> None:
        """Start an unarmed jab if one is not already playing."""
        if self._punch_t > 0.0 or self._gun.equipped:
            return
        self._punch_t = _PUNCH_DURATION
        self._audio.play("punch", volume=0.55)

    def _apply_punch_hit(self) -> None:
        """Melee check in front of the player; knocks pedestrians and cops down."""
        ped = self._player_ped
        heading = math.radians(ped.getH())
        fx = -math.sin(heading)
        fy = math.cos(heading)
        hx = ped.getX() + fx * _PUNCH_REACH
        hy = ped.getY() + fy * _PUNCH_REACH
        shake = 0.0
        if hasattr(self, "_npc_pedestrians"):
            shake = max(
                shake,
                self._npc_pedestrians.hit_by_melee(
                    hx,
                    hy,
                    _PUNCH_HIT_RADIUS,
                    heading_deg=ped.getH(),
                ),
            )
        if hasattr(self, "_foot_cops"):
            shake = max(
                shake,
                self._foot_cops.hit_by_melee(
                    hx,
                    hy,
                    _PUNCH_HIT_RADIUS,
                    heading_deg=ped.getH(),
                ),
            )
        if shake > 0.0:
            self._camera_shake = max(self._camera_shake, shake)
            self._audio.play("hit", volume=0.7)
            self._report_free_roam_crime("assault", ped.getX(), ped.getY())

    def _enter_vehicle(self, car: ParkedCar) -> None:
        self._holster_gun()
        self._driven_parked = car
        self._in_vehicle = True
        self._audio.play("door", volume=0.7)
        self._in_plane = False
        self._car_speed = 0.0
        self._player_ped.hide()
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._reset_chase_camera(on_foot=False)
        self._update_prompt_hud()

    def _enter_plane(self) -> None:
        if self._plane is None:
            return
        self._holster_gun()
        self._in_vehicle = True
        self._in_plane = True
        self._driven_parked = None
        self._car_speed = 0.0
        self._plane_alt = max(0.0, self._plane.getZ() - self._road_surface_z)
        self._plane_pitch = self._plane.getP()
        self._plane_vz = 0.0
        self._player_ped.hide()
        self._audio.play("door", volume=0.7)
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._reset_chase_camera(on_foot=False, plane=True)
        self._update_prompt_hud()

    def _exit_vehicle(self) -> None:
        if self._in_plane:
            self._exit_plane()
            return
        car = self._driven_parked
        if car is None:
            self._in_vehicle = False
            return
        car.sync_from_node()
        heading = math.radians(car.node.getH())
        # Step out to the passenger side (+local X).
        side = 1.0
        ox = math.cos(heading) * side * _CAR_EXIT_SIDE
        oy = math.sin(heading) * side * _CAR_EXIT_SIDE
        px = car.node.getX() + ox
        py = car.node.getY() + oy
        px, py, _ = self._colliders.resolve_circle(px, py, _PED_COLLIDE_RADIUS)
        self._player_ped.setPos(px, py, self._road_surface_z)
        self._player_ped.setH(car.node.getH())
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._player_ped.show()
        self._driven_parked = None
        self._in_vehicle = False
        self._car_speed = 0.0
        self._audio.play("door", volume=0.65)
        self._reset_chase_camera(on_foot=True)
        self._update_prompt_hud()

    def _exit_plane(self, *, force: bool = False) -> None:
        plane = self._plane
        if plane is None:
            self._in_vehicle = False
            self._in_plane = False
            return
        # Midair bailout → parachute (unless leaving Free Roam entirely).
        if not force and self._plane_alt > _PLANE_BAILOUT_ALT:
            self._bailout_with_parachute()
            return
        if force and self._plane_alt > 0.0:
            self._plane_alt = 0.0
            self._plane_vz = 0.0
            self._plane_pitch = 0.0
            plane.setP(0.0)
            plane.setR(0.0)
            plane.setZ(self._road_surface_z)
        heading = math.radians(plane.getH())
        side = 1.0
        ox = math.cos(heading) * side * 3.2
        oy = math.sin(heading) * side * 3.2
        px = plane.getX() + ox
        py = plane.getY() + oy
        px, py, _ = self._colliders.resolve_circle(px, py, _PED_COLLIDE_RADIUS)
        px, py, _ = resolve_against_plane(px, py, _PED_COLLIDE_RADIUS, plane)
        self._player_ped.setPos(px, py, self._road_surface_z)
        self._player_ped.setH(plane.getH())
        reset_player_anim(self._player_ped, surface_z=self._road_surface_z)
        self._reset_ped_jump()
        self._player_ped.show()
        self._in_plane = False
        self._in_vehicle = False
        self._parachuting = False
        self._car_speed = 0.0
        self._plane_alt = 0.0
        self._plane_pitch = 0.0
        self._plane_vz = 0.0
        plane.setP(0.0)
        plane.setR(0.0)
        plane.setZ(self._road_surface_z)
        if not force:
            self._audio.play("door", volume=0.65)
        self._reset_chase_camera(on_foot=True)
        self._update_prompt_hud()

    def _bailout_with_parachute(self) -> None:
        """Leave the plane midair, deploy chute, and reset the aircraft."""
        plane = self._plane
        if plane is None:
            return
        self._holster_gun()
        px = plane.getX()
        py = plane.getY()
        pz = max(plane.getZ(), self._road_surface_z + 1.0)
        heading = plane.getH()
        self._in_plane = False
        self._in_vehicle = False
        self._car_speed = 0.0
        self._plane_alt = 0.0
        self._plane_pitch = 0.0
        self._plane_vz = 0.0
        self._parachuting = True
        self._ped_grounded = False
        self._audio.play("chute", volume=0.75)
        self._ped_air_z = pz - self._road_surface_z
        self._ped_vz = -_PARA_DESCENT * 0.35
        self._jump_latched = True
        self._player_ped.setPos(px, py, pz)
        self._player_ped.setH(heading)
        self._player_ped.show()
        set_parachute_visible(self._player_ped, True)
        self._respawn_plane_at_airport()
        # Free-look orbit: yaw is world-absolute so A/D steering won't spin the cam.
        self._reset_chase_camera(parachute=True, yaw=heading)
        self._set_prompt_hud_text("WASD glide · drag look")
        self._enforcement_flash_timer = 1.4

    def _respawn_plane_at_airport(self) -> None:
        """Despawn the active plane and restore it on the runway."""
        plane = self._plane
        if plane is None or plane.isEmpty():
            return
        plane.hide()
        plane.setPos(self._plane_spawn_pos)
        plane.setH(self._plane_spawn_h)
        plane.setP(0.0)
        plane.setR(0.0)
        plane.setZ(self._road_surface_z)
        plane.show()

    def _reset_ped_jump(self) -> None:
        self._ped_vz = 0.0
        self._ped_air_z = 0.0
        self._jump_latched = False
        self._punch_t = 0.0

    def _reset_plane_flight(self) -> None:
        self._plane_alt = 0.0
        self._plane_pitch = 0.0
        self._plane_vz = 0.0
        if self._plane is not None and not self._plane.isEmpty():
            # Keep runway spawn pose if we aren't mid-session flying.
            if not self._in_plane:
                self._plane.setP(0.0)
                self._plane.setR(0.0)
                self._plane.setZ(self._road_surface_z)

    def _set_prompt_hud_text(self, text: str) -> None:
        if text == self._prompt_hud_text:
            return
        self._prompt_hud_text = text
        self._prompt_hud.setText(text)

    def _update_prompt_hud(self) -> None:
        if not (self._playing and self._free_roam):
            self._set_prompt_hud_text("")
            return
        if self._parachuting:
            self._set_prompt_hud_text("WASD glide · drag to look")
            return
        if self._in_plane:
            if self._plane_alt > _PLANE_BAILOUT_ALT:
                self._set_prompt_hud_text("E  Bail out · Space/Shift pitch")
            else:
                self._set_prompt_hud_text("E  Exit Plane")
            return
        if self._in_vehicle:
            self._set_prompt_hud_text("E  Exit Vehicle")
            return
        px = self._player_ped.getX()
        py = self._player_ped.getY()
        if self._plane is not None and plane_near(self._plane, px, py):
            self._set_prompt_hud_text("E  Enter Plane")
            return
        if nearest_parked_car(self._parked_car_list, px, py) is not None:
            self._set_prompt_hud_text("E  Enter Vehicle")
            return
        if self._loot.nearest_active(px, py) is not None:
            self._set_prompt_hud_text("E  Loot Building")
            return
        if self._gun.equipped:
            ammo = f"{self._gun.weapon_name} {self._gun.ammo}/{self._gun.mag_size}"
            if self._gun.reloading:
                extra = " · Z Scope" if self._gun.has_scope and not self._scoped else ""
                self._set_prompt_hud_text(
                    f"Reloading… · {self._gun.weapon_name}{extra} · Q Holster"
                )
            elif self._scoped:
                self._set_prompt_hud_text(
                    f"RMB Fire · Z Unscope · Wheel Zoom · Q Holster · {ammo}"
                )
            elif self._gun.has_scope:
                self._set_prompt_hud_text(
                    f"RMB Fire · Z Scope · Q Holster · {ammo}"
                )
            else:
                self._set_prompt_hud_text(
                    f"RMB Fire · Q Holster · {ammo}"
                )
            return
        self._set_prompt_hud_text(
            "1 Pistol  2 Shotgun  3 Sniper  Q Equip  RMB Punch"
        )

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
        if self._free_roam and self._parachuting:
            self._parachute_tick(dt)
        elif self._free_roam and not self._in_vehicle:
            self._walk_tick(dt)
        elif self._free_roam and self._in_plane:
            self._plane_tick(dt)
        else:
            self._vehicle_tick(dt)

        if self._pending_waste:
            self._pending_waste = False
            self._waste_player()

        if self._racing:
            self._tick_race(dt)
        elif self._free_roam:
            if hasattr(self, "_gun"):
                shake = self._gun.update(
                    dt,
                    getattr(self, "_npc_pedestrians", None),
                    getattr(self, "_foot_cops", None),
                )
                if shake > 0.0:
                    self._camera_shake = max(self._camera_shake, shake)
                if self._gun.hit_pedestrian or self._gun.hit_cop:
                    ped = self._player_ped
                    self._audio.play("hit", volume=0.7)
                    self._report_free_roam_crime("assault", ped.getX(), ped.getY())
                if self._camera_shake > 0.0:
                    self._camera_shake = max(0.0, self._camera_shake - dt)
            self._loot.update(dt)
            self._tick_free_roam_crime(dt)
            if self._pending_waste:
                self._pending_waste = False
                self._waste_player()
            self._update_freeroam_route(dt)
            if self._enforcement_flash_timer > 0.0:
                self._enforcement_flash_timer -= dt
                if self._enforcement_flash_timer <= 0.0:
                    self._update_prompt_hud()
            else:
                self._update_prompt_hud()
        else:
            # Settle a drop-off first so a last-second LIGHTNING bonus can
            # keep the shift alive before the clock expires.
            if not self._shift.over:
                # Traffic enforcement: scale patrols with earnings, pursue violations.
                vehicle = self._active_vehicle()
                if hasattr(self, "_enforcement"):
                    player_state = PlayerDriveState(
                        x=vehicle.getX(),
                        y=vehicle.getY(),
                        speed=self._car_speed,
                        heading=vehicle.getH(),
                        hit_solid=getattr(self, "_last_hit_solid", False),
                        on_arterial=self._is_on_arterial(vehicle.getX(), vehicle.getY()),
                    )
                    events = self._enforcement.update(dt, player_state, self._cash)
                    if events:
                        self._handle_enforcement_events(events)
                    self._update_patrol_hud()
                    self._update_pursuit_hud()
                self._gps.update(self._player_car.getPos())
                self._tick_fare_timers(dt)
                self._update_fare_zones()
                if hasattr(self, "_passenger"):
                    self._passenger.update(dt, self._player_car)
                self._gps_guidance.update(self._player_car, self._gps, dt=dt)
                self._update_gps_hud()
                self._update_fare_hud()
            if self._enforcement_flash_timer > 0.0:
                self._enforcement_flash_timer -= dt
                if self._enforcement_flash_timer <= 0.0:
                    self._enforcement_flash.hide()
            if self._camera_shake > 0.0:
                self._camera_shake = max(0.0, self._camera_shake - dt)
            self._tick_shift(dt)
            self._update_shift_hud()

        self._minimap.update(
            self._camera_target(),
            cop_nodes=self._wanted_cop_minimap_nodes(),
        )
        self._update_trail_fx(dt)
        self._update_camera()
        return task.cont

    def _clear_trails(self) -> None:
        if hasattr(self, "_trails"):
            self._trails.clear()

    def _on_garage_frame(self, dt: float) -> None:
        if not hasattr(self, "_trails") or not self._garage_mode:
            return
        look = self._garage.look
        self._trails.update(
            self._player_car,
            dt=dt,
            speed=10.0,
            style=look.trail_style,
            color=look.trail,
            length=look.trail_length,
            preview=True,
        )

    def _update_trail_fx(self, dt: float) -> None:
        if not hasattr(self, "_trails"):
            return
        driving_taxi = (
            self._playing
            and self._in_vehicle
            and not self._in_plane
            and self._driven_parked is None
            and not self._player_car.isHidden()
        )
        if not driving_taxi:
            self._trails.clear()
            return
        look = self._car_look
        self._trails.update(
            self._player_car,
            dt=dt,
            speed=self._car_speed,
            style=look.trail_style,
            color=look.trail,
            length=look.trail_length,
        )

    def _tick_race(self, dt: float) -> None:
        vehicle = self._player_car
        hud = self._race.update(
            dt,
            player_x=vehicle.getX(),
            player_y=vehicle.getY(),
            player_speed=self._car_speed,
        )
        self._race_best_time = self._race.best_time
        self._race_best_place = self._race.best_place
        status = (
            f"Lap {hud.lap}/{hud.total_laps}   "
            f"P{hud.place}/{hud.field_size}   "
            f"{format_race_time(hud.elapsed)}"
        )
        if hud.gap_ahead is None:
            if hud.phase == "racing" and not hud.finished:
                status += "\n---"
        else:
            status += f"\n{hud.gap_ahead:+.1f}s"
        if status != self._race_hud_text:
            self._race_hud_text = status
            self._race_hud.setText(status)

        self._race_audio_phase = hud.phase
        self._race_audio_countdown = hud.countdown_label
        self._race_audio_wrong_way = bool(hud.wrong_way and hud.phase == "racing")
        self._race_audio_lap_split = hud.lap_split_label
        self._race_audio_finished = bool(hud.finished)
        banner = hud.countdown_label
        if hud.wrong_way and hud.phase == "racing":
            banner = "WRONG WAY"
        elif not banner and hud.lap_split_label:
            banner = hud.lap_split_label
        if hud.finished and banner.startswith("FINISHED") and hud.finish_pb_delta is not None:
            delta = hud.finish_pb_delta
            sign = "+" if delta >= 0.0 else "-"
            banner = f"{banner}  (PB {sign}{format_race_time(abs(delta))})"
        if banner != self._race_banner_text:
            self._race_banner_text = banner
            self._race_banner.setText(banner)
        if banner:
            self._race_banner.show()
        else:
            self._race_banner.hide()

        if hud.prompt and hasattr(self, "_prompt_hud"):
            self._set_prompt_hud_text(hud.prompt)

        if self._camera_shake > 0.0:
            self._camera_shake = max(0.0, self._camera_shake - dt)

    def _parachute_tick(self, dt: float) -> None:
        """Steer a deployed chute with WASD until touchdown (ground or roof)."""
        ped = self._player_ped
        steer = 0.0
        if self._keys["a"]:
            steer += 1.0
        if self._keys["d"]:
            steer -= 1.0
        if steer != 0.0:
            ped.setH(ped.getH() + steer * _PARA_TURN_RATE * dt)

        move = 0.0
        if self._keys["w"]:
            move += 1.0
        if self._keys["s"]:
            move -= 0.55
        heading = math.radians(ped.getH())
        speed = _PARA_GLIDE_SPEED * move
        dx = -math.sin(heading) * speed * dt
        dy = math.cos(heading) * speed * dt
        x = ped.getX() + dx
        y = ped.getY() + dy
        x_lo = _BOUNDS_WEST + _PED_BOUNDS_PAD
        x_hi = _BOUNDS_EAST - _PED_BOUNDS_PAD
        y_lo = _BOUNDS_SOUTH + _PED_BOUNDS_PAD
        y_hi = _BOUNDS_NORTH - _PED_BOUNDS_PAD
        # Clear roofs at/below current altitude so the glide can settle on them.
        x, y, _ = self._colliders.resolve_circle(
            x, y, _PED_COLLIDE_RADIUS, clear_above=self._ped_air_z
        )
        x, y, _ = resolve_against_parked(
            x, y, _PED_COLLIDE_RADIUS, self._parked_car_list
        )
        # Ignore the runway plane while gliding — it already respawned.
        x = max(x_lo, min(x_hi, x))
        y = max(y_lo, min(y_hi, y))
        ped.setX(x)
        ped.setY(y)

        support = self._colliders.roof_at(x, y)
        # Steady descent with a little flare when holding S near the surface.
        descent = _PARA_DESCENT
        if self._keys["s"] and self._ped_air_z - support < 6.0:
            descent *= 0.55
        elif self._keys["w"]:
            descent *= 1.08
        self._ped_air_z = max(support, self._ped_air_z - descent * dt)
        z = self._road_surface_z + self._ped_air_z
        if self._ped_air_z <= support + 0.05:
            self._parachuting = False
            self._ped_grounded = True
            self._audio.play("land", volume=0.6)
            self._ped_air_z = support
            self._ped_vz = 0.0
            self._jump_latched = bool(self._keys.get("space"))
            set_parachute_visible(ped, False)
            reset_player_anim(ped, surface_z=z)
            ped.setPos(x, y, z)
            self._reset_chase_camera(on_foot=True)
            self._enforcement_flash_timer = 0.8
            self._update_prompt_hud()
            return

        update_player_anim(
            ped,
            dt,
            moving=move != 0.0,
            sprinting=False,
            airborne=False,
            parachuting=True,
            surface_z=z,
        )

    def _walk_tick(self, dt: float) -> None:
        ped = self._player_ped
        if self._parachuting:
            return
        steer = 0.0
        if self._keys["a"]:
            steer += 1.0
        if self._keys["d"]:
            steer -= 1.0
        # Arrows: same gentle fraction as taxi lane adjustments.
        if self._keys["arrow_left"]:
            steer += _CAR_ARROW_STEER_SCALE
        if self._keys["arrow_right"]:
            steer -= _CAR_ARROW_STEER_SCALE
        steer = max(-1.0, min(1.0, steer))
        if steer != 0.0:
            ped.setH(ped.getH() + steer * _WALK_TURN_RATE * dt)

        move = 0.0
        if self._keys["w"]:
            move += 1.0
        if self._keys["s"]:
            move -= 1.0

        support = self._colliders.roof_at(ped.getX(), ped.getY())
        grounded = self._ped_air_z <= support + 1e-4 and self._ped_vz <= 0.0
        if grounded:
            self._ped_air_z = support
        want_jump = bool(self._keys.get("space"))
        if grounded and want_jump and not self._jump_latched:
            self._ped_vz = _JUMP_SPEED
            self._ped_air_z = max(self._ped_air_z, support + 1e-3)
            self._jump_latched = True
            grounded = False
        if not want_jump:
            self._jump_latched = False

        if not grounded:
            self._ped_vz -= _JUMP_GRAVITY * dt
            self._ped_air_z += self._ped_vz * dt
            support = self._colliders.roof_at(ped.getX(), ped.getY())
            if self._ped_air_z <= support and self._ped_vz <= 0.0:
                self._ped_air_z = support
                self._ped_vz = 0.0
                grounded = True

        sprinting = bool(self._keys.get("shift")) and move > 0.0 and grounded
        moving = move != 0.0
        if moving:
            heading = math.radians(ped.getH())
            speed = (_SPRINT_SPEED if sprinting else _WALK_SPEED) * move
            # Keep a bit of air control while jumping.
            if not grounded:
                speed *= 0.85
            dx = -math.sin(heading) * speed * dt
            dy = math.cos(heading) * speed * dt
            x = ped.getX() + dx
            y = ped.getY() + dy
            x_lo = _BOUNDS_WEST + _PED_BOUNDS_PAD
            x_hi = _BOUNDS_EAST - _PED_BOUNDS_PAD
            y_lo = _BOUNDS_SOUTH + _PED_BOUNDS_PAD
            y_hi = _BOUNDS_NORTH - _PED_BOUNDS_PAD
            x, y, _ = self._colliders.resolve_circle(
                x, y, _PED_COLLIDE_RADIUS, clear_above=self._ped_air_z
            )
            x, y, _ = resolve_against_parked(
                x, y, _PED_COLLIDE_RADIUS, self._parked_car_list
            )
            x, y, _ = resolve_against_plane(
                x,
                y,
                _PED_COLLIDE_RADIUS,
                self._plane,
                ignore=self._plane_alt > 0.05,
            )
            nx, ny = self._npc_traffic.soft_push_player(x, y, _PED_COLLIDE_RADIUS)
            x, y = nx, ny
            nx, ny = self._npc_pedestrians.soft_push_player(x, y, _PED_COLLIDE_RADIUS)
            x, y = nx, ny
            if hasattr(self, "_foot_cops"):
                nx, ny = self._foot_cops.soft_push_player(x, y, _PED_COLLIDE_RADIUS)
                x, y = nx, ny
            x, y, _ = self._collide_free_roam_cops(
                x,
                y,
                _PED_COLLIDE_RADIUS,
                speed=_SPRINT_SPEED if sprinting else _WALK_SPEED,
                heading_deg=ped.getH(),
            )
            x = max(x_lo, min(x_hi, x))
            y = max(y_lo, min(y_hi, y))
            ped.setX(x)
            ped.setY(y)
            # Stepped off a roof ledge → start falling next frame.
            support = self._colliders.roof_at(x, y)
            if grounded and self._ped_air_z > support + 1e-4:
                grounded = False
                self._ped_vz = min(self._ped_vz, 0.0)

        self._ped_grounded = bool(grounded)

        if self._punch_t > 0.0:
            prev = self._punch_t
            self._punch_t = max(0.0, self._punch_t - dt)
            if prev > _PUNCH_HIT_AT >= self._punch_t:
                self._apply_punch_hit()

        update_player_anim(
            ped,
            dt,
            moving=moving and grounded,
            sprinting=sprinting,
            airborne=not grounded,
            surface_z=self._road_surface_z + self._ped_air_z,
            armed=self._gun.equipped,
            two_handed=self._gun.equipped and self._gun.two_handed,
            punch_t=self._punch_t,
            punch_duration=_PUNCH_DURATION,
        )

    def _vehicle_tick(self, dt: float) -> None:
        vehicle = self._active_vehicle()
        # Freeze the taxi on the grid until the race countdown ends.
        if self._racing and hasattr(self, "_race") and not self._race.input_allowed:
            self._car_speed = 0.0
            self._last_hit_solid = False
            return

        racing = bool(self._racing)
        max_speed = _RACE_MAX_SPEED if racing else _CAR_MAX_SPEED
        accel = _RACE_ACCEL if racing else _CAR_ACCEL
        brake = _RACE_BRAKE if racing else _CAR_BRAKE
        coast = _RACE_COAST if racing else _CAR_COAST
        turn_rate = _RACE_TURN_RATE if racing else _CAR_TURN_RATE
        turn_full = _RACE_TURN_FULL_SPEED if racing else _CAR_TURN_FULL_SPEED

        on_road = self._is_on_road(vehicle.getX(), vehicle.getY())
        speed_cap = max_speed if on_road else max_speed * _CAR_OFFROAD_SPEED_SCALE
        reverse_cap = speed_cap * 0.45

        throttle = 0.0
        if self._keys["w"]:
            throttle += 1.0
        if self._keys["s"]:
            throttle -= 1.0

        if throttle > 0.0:
            self._car_speed = min(
                speed_cap, self._car_speed + accel * throttle * dt
            )
        elif throttle < 0.0:
            self._car_speed = max(
                -reverse_cap,
                self._car_speed + brake * throttle * dt,
            )
        elif self._car_speed > 0.0:
            self._car_speed = max(0.0, self._car_speed - coast * dt)
        elif self._car_speed < 0.0:
            self._car_speed = min(0.0, self._car_speed + coast * dt)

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
            speed_factor = min(1.0, abs(self._car_speed) / turn_full)
            turn = steer * turn_rate * speed_factor * dt
            if self._car_speed < 0.0:
                turn = -turn
            vehicle.setH(vehicle.getH() + turn)

        heading = math.radians(vehicle.getH())
        # Local +Y is forward on the car mesh.
        dx = -math.sin(heading) * self._car_speed * dt
        dy = math.cos(heading) * self._car_speed * dt
        x = vehicle.getX()
        y = vehicle.getY()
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
        hit_world = False
        hit_barrier = False
        ignore = self._driven_parked
        for _ in range(steps):
            x += step_dx
            y += step_dy
            x, y, hit = self._colliders.resolve_circle(x, y, radius)
            if hit:
                hit_world = True
                step_dx = 0.0
                step_dy = 0.0
            if racing and hasattr(self, "_race_barriers"):
                x, y, race_hit = self._race_barriers.resolve_circle(x, y, radius)
                if race_hit:
                    hit_barrier = True
                    step_dx = 0.0
                    step_dy = 0.0
            if not racing:
                x, y, parked_hit = resolve_against_parked(
                    x, y, radius, self._parked_car_list, ignore=ignore
                )
                if parked_hit:
                    hit_world = True
                    step_dx = 0.0
                    step_dy = 0.0
                x, y, plane_hit = resolve_against_plane(
                    x,
                    y,
                    radius,
                    self._plane,
                    ignore=self._in_plane or self._plane_alt > 0.05,
                )
                if plane_hit:
                    hit_world = True
                    step_dx = 0.0
                    step_dy = 0.0

        if x < x_lo or x > x_hi or y < y_lo or y > y_hi:
            hit_world = True
        x = max(x_lo, min(x_hi, x))
        y = max(y_lo, min(y_hi, y))
        # Soft bump off NPC traffic (they stay on their centerline path).
        contact_hit = False
        if racing and hasattr(self, "_race"):
            nx, ny, speed_scale = self._race.soft_push_player(
                x,
                y,
                radius,
                speed=self._car_speed,
                heading_deg=vehicle.getH(),
            )
            if abs(nx - x) > 1e-5 or abs(ny - y) > 1e-5 or speed_scale < 0.999:
                contact_hit = True
                x, y = nx, ny
                x = max(x_lo, min(x_hi, x))
                y = max(y_lo, min(y_hi, y))
                self._car_speed *= speed_scale
        else:
            nx, ny = self._npc_traffic.soft_push_player(x, y, radius)
            if abs(nx - x) > 1e-5 or abs(ny - y) > 1e-5:
                contact_hit = True
                x, y = nx, ny
                x = max(x_lo, min(x_hi, x))
                y = max(y_lo, min(y_hi, y))
            x, y, cop_hit = self._collide_free_roam_cops(
                x,
                y,
                radius,
                speed=self._car_speed,
                heading_deg=vehicle.getH(),
            )
            if cop_hit:
                contact_hit = True
                x = max(x_lo, min(x_hi, x))
                y = max(y_lo, min(y_hi, y))
        hit_solid = hit_world or hit_barrier or contact_hit
        if hit_world:
            self._car_speed *= _RACE_WORLD_HIT_DAMP if racing else 0.35
        elif hit_barrier and racing:
            self._car_speed *= _RACE_BARRIER_HIT_DAMP
        elif hit_barrier or (contact_hit and not racing):
            self._car_speed *= 0.35
        self._last_hit_solid = hit_solid
        vehicle.setPos(x, y, self._road_surface_z)
        # Pedestrians don't block the car — they get knocked down instead.
        # Skip during racing so sidewalk clutter cannot interrupt the pack.
        if not racing and hasattr(self, "_npc_pedestrians"):
            shake = self._npc_pedestrians.hit_by_vehicle(
                x,
                y,
                radius,
                speed=self._car_speed,
                heading_deg=vehicle.getH(),
            )
            if shake > 0.0:
                self._camera_shake = max(self._camera_shake, shake)
                if self._free_roam:
                    self._report_free_roam_crime("hitrun", x, y)
        if not racing and self._free_roam and hasattr(self, "_foot_cops"):
            cop_shake = self._foot_cops.hit_by_vehicle(
                x,
                y,
                radius,
                speed=self._car_speed,
                heading_deg=vehicle.getH(),
            )
            if cop_shake > 0.0:
                self._camera_shake = max(self._camera_shake, cop_shake)
                self._report_free_roam_crime("assault", x, y)
        if self._driven_parked is not None:
            self._driven_parked.sync_from_node()

    def _plane_tick(self, dt: float) -> None:
        """Arcade taxi / takeoff / flight for the airport plane."""
        plane = self._plane
        if plane is None:
            return

        taxiing = self._plane_alt <= 0.05

        throttle = 0.0
        if self._keys["w"]:
            throttle += 1.0
        if self._keys["s"]:
            throttle -= 1.0

        if throttle > 0.0:
            self._car_speed = min(
                _PLANE_MAX_SPEED, self._car_speed + _PLANE_ACCEL * throttle * dt
            )
        elif throttle < 0.0:
            if taxiing:
                # Ground taxi: S reverses; while rolling forward it also brakes.
                self._car_speed = max(
                    -_PLANE_REVERSE_SPEED,
                    self._car_speed + _PLANE_BRAKE * throttle * dt,
                )
            else:
                # In the air, S only bleeds forward airspeed.
                self._car_speed = max(
                    0.0, self._car_speed + _PLANE_BRAKE * throttle * dt
                )
        elif self._car_speed > 0.0:
            self._car_speed = max(0.0, self._car_speed - _PLANE_COAST * dt)
        elif self._car_speed < 0.0:
            self._car_speed = min(0.0, self._car_speed + _PLANE_COAST * dt)

        # Pitch: Space / Up = nose up, Shift / Down = nose down.
        pitch_input = 0.0
        if self._keys.get("space") or self._keys.get("arrow_up"):
            pitch_input += 1.0
        if self._keys.get("shift") or self._keys.get("arrow_down"):
            pitch_input -= 1.0
        if pitch_input != 0.0:
            self._plane_pitch = max(
                -_PLANE_MAX_PITCH,
                min(
                    _PLANE_MAX_PITCH,
                    self._plane_pitch + pitch_input * _PLANE_PITCH_RATE * dt,
                ),
            )
        elif taxiing:
            # Settle flat while taxiing.
            self._plane_pitch *= max(0.0, 1.0 - 6.0 * dt)

        can_takeoff = (
            self._car_speed >= _PLANE_TAKEOFF_SPEED and self._plane_pitch > 3.0
        )
        airborne = self._plane_alt > 0.05 or can_takeoff

        steer = 0.0
        if self._keys["a"]:
            steer += 1.0
        if self._keys["d"]:
            steer -= 1.0
        if self._keys["arrow_left"]:
            steer += 1.0
        if self._keys["arrow_right"]:
            steer -= 1.0
        if steer != 0.0 and abs(self._car_speed) > 0.4:
            speed_factor = min(1.0, abs(self._car_speed) / 10.0)
            # Tighter turning in the air.
            turn_scale = 1.15 if airborne else 0.75
            turn = steer * _PLANE_TURN_RATE * speed_factor * turn_scale * dt
            if self._car_speed < 0.0:
                turn = -turn
            plane.setH(plane.getH() + turn)

        # Arcade vertical: climb/dive from pitch once moving fast enough.
        pitch_rad = math.radians(self._plane_pitch)
        if airborne:
            if can_takeoff and self._plane_alt < 0.2:
                self._plane_alt = 0.25
            climb = math.sin(pitch_rad) * self._car_speed * _PLANE_CLIMB_GAIN
            # Stall sink when too slow in the air.
            if self._car_speed < _PLANE_TAKEOFF_SPEED * 0.85:
                climb -= _PLANE_SINK * (
                    1.0 - self._car_speed / max(1e-3, _PLANE_TAKEOFF_SPEED)
                )
            elif self._plane_pitch < 1.0:
                climb -= _PLANE_SINK * 0.25
            self._plane_vz = climb
            self._plane_alt += self._plane_vz * dt
            if self._plane_alt > _PLANE_MAX_ALTITUDE:
                self._plane_alt = _PLANE_MAX_ALTITUDE
                self._plane_vz = min(0.0, self._plane_vz)
            if self._plane_alt <= 0.0:
                impact = self._plane_vz
                self._plane_alt = 0.0
                self._plane_vz = 0.0
                self._plane_pitch = min(self._plane_pitch, 0.0)
                if impact < -6.0:
                    self._car_speed *= 0.5
                airborne = False
        else:
            self._plane_vz = 0.0
            self._plane_alt = 0.0

        heading = math.radians(plane.getH())
        # Climbing eats a little ground speed; diving adds a touch.
        ground_speed = self._car_speed * math.cos(pitch_rad)
        dx = -math.sin(heading) * ground_speed * dt
        dy = math.cos(heading) * ground_speed * dt
        x = plane.getX() + dx
        y = plane.getY() + dy
        x_lo = _BOUNDS_WEST + _PLANE_BOUNDS_PAD
        x_hi = _BOUNDS_EAST - _PLANE_BOUNDS_PAD
        y_lo = _BOUNDS_SOUTH + _PLANE_BOUNDS_PAD
        y_hi = _BOUNDS_NORTH + 40.0  # runway sits past the north bound pad

        if not airborne:
            # Taxi: collide with city solids like a wide car.
            travel = math.hypot(dx, dy)
            steps = 1 if travel <= 1e-8 else max(1, math.ceil(travel / _CAR_COLLIDE_STEP))
            step_dx = dx / steps
            step_dy = dy / steps
            px, py = plane.getX(), plane.getY()
            hit_solid = False
            for _ in range(steps):
                px += step_dx
                py += step_dy
                px, py, hit = self._colliders.resolve_circle(
                    px, py, _PLANE_COLLIDE_RADIUS
                )
                if hit:
                    hit_solid = True
                    step_dx = 0.0
                    step_dy = 0.0
                px, py, parked_hit = resolve_against_parked(
                    px, py, _PLANE_COLLIDE_RADIUS, self._parked_car_list
                )
                if parked_hit:
                    hit_solid = True
                    step_dx = 0.0
                    step_dy = 0.0
            x, y = px, py
            # Yield / bump against NPC traffic while taxiing.
            nx, ny = self._npc_traffic.soft_push_player(
                x,
                y,
                _PLANE_COLLIDE_RADIUS,
                npc_radius=_CAR_COLLIDE_RADIUS,
            )
            if abs(nx - x) > 1e-5 or abs(ny - y) > 1e-5:
                hit_solid = True
                x, y = nx, ny
            x, y, cop_hit = self._collide_free_roam_cops(
                x,
                y,
                _PLANE_COLLIDE_RADIUS,
                speed=self._car_speed,
                heading_deg=plane.getH(),
            )
            if cop_hit:
                hit_solid = True
            if hit_solid:
                self._car_speed *= 0.4

        x = max(x_lo, min(x_hi, x))
        y = max(y_lo, min(y_hi, y))
        plane.setPos(x, y, self._road_surface_z + self._plane_alt)
        if not airborne:
            shake = self._npc_pedestrians.hit_by_vehicle(
                x,
                y,
                _PLANE_COLLIDE_RADIUS,
                speed=self._car_speed,
                heading_deg=plane.getH(),
            )
            if shake > 0.0:
                self._camera_shake = max(self._camera_shake, shake)
                self._report_free_roam_crime("hitrun", x, y)
            if hasattr(self, "_foot_cops"):
                cop_shake = self._foot_cops.hit_by_vehicle(
                    x,
                    y,
                    _PLANE_COLLIDE_RADIUS,
                    speed=self._car_speed,
                    heading_deg=plane.getH(),
                )
                if cop_shake > 0.0:
                    self._camera_shake = max(self._camera_shake, cop_shake)
                    self._report_free_roam_crime("assault", x, y)
        plane.setP(self._plane_pitch)
        # Mild bank from yaw input while airborne.
        bank = 0.0
        if airborne and steer != 0.0:
            bank = steer * -18.0
        plane.setR(bank)
        self._update_prompt_hud()

    def _update_camera(self) -> None:
        if self._scoped and self._can_use_scope():
            self._update_scope_camera()
            return
        target = self._camera_target()
        pos = target.getPos(self.render)
        # Parachute: yaw is world-absolute free-look. Otherwise chase behind body.
        if self._parachuting:
            heading = math.radians(self._chase_yaw_offset)
        else:
            heading = math.radians(target.getH() + self._chase_yaw_offset)
        pitch = math.radians(self._chase_pitch)
        # Chase distance stays in render units so the scaled city fills the frame.
        dist = self._chase_distance
        horiz = dist * math.cos(pitch)
        if self._parachuting:
            look_z = 1.1 * _WORLD_SCALE
        elif self._free_roam and not self._in_vehicle:
            look_z = 0.95 * _WORLD_SCALE
        elif self._in_plane:
            look_z = 1.4 * _WORLD_SCALE
        else:
            look_z = 0.45 * _WORLD_SCALE
        cx = pos.x + math.sin(heading) * horiz
        cy = pos.y - math.cos(heading) * horiz
        cz = pos.z + look_z + dist * math.sin(pitch)
        shake = getattr(self, "_camera_shake", 0.0)
        if shake > 0.0:
            # Brief punch when a ticket lands (or a trap triggers).
            amp = shake * 0.35
            cx += (random.random() - 0.5) * amp
            cy += (random.random() - 0.5) * amp
            cz += (random.random() - 0.5) * amp * 0.5
        self.camera.setPos(cx, cy, cz)
        look_ahead = self._chase_look_ahead * max(0.25, math.cos(pitch))
        if self._parachuting:
            # Look at the jumper, not ahead of their facing — free-look orbit.
            look_ahead *= 0.15
        look_x = pos.x - math.sin(heading) * look_ahead
        look_y = pos.y + math.cos(heading) * look_ahead
        self.camera.lookAt(look_x, look_y, pos.z + look_z)

    def _update_scope_camera(self) -> None:
        """First-person look down the sniper, zoomed by the scope FOV."""
        ped = self._player_ped
        pos = ped.getPos(self.render)
        heading = math.radians(ped.getH() + self._chase_yaw_offset)
        pitch = math.radians(self._scope_pitch)
        fwd = _SCOPE_EYE_FORWARD * _WORLD_SCALE
        cx = pos.x - math.sin(heading) * fwd
        cy = pos.y + math.cos(heading) * fwd
        cz = pos.z + _SCOPE_EYE_Z * _WORLD_SCALE
        shake = getattr(self, "_camera_shake", 0.0)
        if shake > 0.0:
            amp = shake * 0.22
            cx += (random.random() - 0.5) * amp
            cy += (random.random() - 0.5) * amp
            cz += (random.random() - 0.5) * amp * 0.4
        self.camera.setPos(cx, cy, cz)
        look_dist = 28.0
        look_x = cx - math.sin(heading) * look_dist * math.cos(pitch)
        look_y = cy + math.cos(heading) * look_dist * math.cos(pitch)
        look_z = cz + look_dist * math.sin(pitch)
        self.camera.lookAt(look_x, look_y, look_z)

    def _zoom(self, factor: float) -> None:
        if not self._playing:
            return
        if self._scoped:
            self._scope_fov = min(
                _SCOPE_FOV_MAX,
                max(_SCOPE_FOV_MIN, self._scope_fov * factor),
            )
            self.camLens.setFov(self._scope_fov)
            return
        # Don't pull the chase cam while the cursor is on the Free Roam map.
        if (
            self._free_roam
            and hasattr(self, "_minimap")
            and self._minimap.visible
            and self._minimap.contains_mouse()
        ):
            return
        max_dist = (
            _CHASE_PARA_DIST_MAX if self._parachuting else self.max_distance
        )
        self._chase_distance = min(
            max_dist,
            max(self.min_distance, self._chase_distance * factor),
        )
        self._update_camera()

    def _start_drag(self) -> None:
        if not self._playing or not self.mouseWatcherNode.hasMouse():
            return
        self.dragging = True
        self._drag_moved = False
        self._map_picking = bool(
            self._free_roam
            and not self._parachuting
            and hasattr(self, "_minimap")
            and self._minimap.visible
            and self._minimap.contains_mouse()
        )
        self.last_x = self.mouseWatcherNode.getMouseX()
        self.last_y = self.mouseWatcherNode.getMouseY()
        self._press_x = self.last_x
        self._press_y = self.last_y

    def _end_drag(self) -> None:
        if self._map_picking and not self._drag_moved:
            self._freeroam_map_click()
        self.dragging = False
        self._map_picking = False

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
            # Clicks on the Free Roam minimap set GPS routes; don't orbit the cam.
            if self._drag_moved and not self._map_picking:
                dx = x - self.last_x
                dy = y - self.last_y
                if self._scoped:
                    # Slower look while magnified; mouse-up looks up.
                    self._chase_yaw_offset -= dx * 55.0
                    self._scope_pitch = max(
                        _SCOPE_PITCH_MIN,
                        min(_SCOPE_PITCH_MAX, self._scope_pitch + dy * 32.0),
                    )
                else:
                    self._chase_yaw_offset -= dx * 120.0
                    pitch_min = (
                        _CHASE_PARA_PITCH_MIN if self._parachuting else _CHASE_PITCH_MIN
                    )
                    pitch_max = (
                        _CHASE_PARA_PITCH_MAX if self._parachuting else _CHASE_PITCH_MAX
                    )
                    self._chase_pitch = max(
                        pitch_min,
                        min(pitch_max, self._chase_pitch + dy * 55.0),
                    )
                self._update_camera()
            self.last_x = x
            self.last_y = y
        return task.cont

    def _clear_freeroam_route(self) -> None:
        self._freeroam_routing = False
        if hasattr(self, "_gps"):
            self._gps.clear()
        if hasattr(self, "_gps_guidance"):
            self._gps_guidance.clear()
        if hasattr(self, "_freeroam_dest_zone"):
            self._freeroam_dest_zone.hide()

    def _freeroam_map_click(self) -> None:
        """Plan a road route from the player to the clicked minimap point."""
        if not (self._playing and self._free_roam):
            return
        hit = self._minimap.mouse_to_world_xy()
        if hit is None:
            return
        rx, ry = hit
        # Minimap cam is in render space; GPS graph uses unscaled world locals.
        lx = rx / _WORLD_SCALE
        ly = ry / _WORLD_SCALE
        dest = Vec3(lx, ly, self._road_surface_z)
        origin = self._camera_target().getPos()
        self._gps_guidance.set_line_color(_FREEROAM_ROUTE_COLOR)
        path = self._gps.set_destination(origin, dest)
        if not path:
            self._set_gps_hud_text("No route to that spot")
            self._gps_hud.show()
            self._freeroam_dest_zone.hide()
            self._freeroam_routing = False
            return
        snapped = self._gps.destination
        if snapped is not None:
            self._freeroam_dest_zone.set_pos(snapped)
        hops = max(0, len(self._gps.remaining_waypoints) - 1)
        self._freeroam_routing = True
        self._set_gps_hud_text(f"ROUTE  ·  {hops} turns  ·  click map to change")
        self._gps_hud.show()
        # Keep the big map open so you can confirm the path, then close later with M.

    def _update_freeroam_route(self, dt: float) -> None:
        if not self._freeroam_routing:
            return
        target = self._camera_target()
        self._gps.update(target.getPos())
        self._gps_guidance.update(target, self._gps, dt=dt)
        if self._gps.active:
            hops = max(0, len(self._gps.remaining_waypoints) - 1)
            self._set_gps_hud_text(f"ROUTE  ·  {hops} turns  ·  click map to change")
            return
        if self._gps.arrived:
            self._set_gps_hud_text("ARRIVED")
            self._gps_hud.show()
            self._freeroam_dest_zone.hide()
            self._gps_guidance.clear()
            self._freeroam_routing = False
            self._enforcement_flash_timer = 1.6
            return
        # Route cleared externally.
        self._freeroam_routing = False

    def capture(self) -> None:
        for _ in range(3):
            self.graphicsEngine.renderFrame()
        path = Filename.fromOsSpecific(self.screenshot_path)
        if not self.win.saveScreenshot(path):
            raise SystemExit(f"Could not write {self.screenshot_path}")
        print(f"Wrote {self.screenshot_path}")
