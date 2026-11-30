"""GTA-style rotating minimap, full-screen pause map (M), and A* GPS routing.

Renders a lightweight BitMask32.bit(2) map layer (roads / parks / runways / GPS)
into orthographic render-to-texture buffers. HUD blips live on aspect2d.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from direct.gui.OnscreenText import OnscreenText
from panda3d.core import (
    BitMask32,
    CardMaker,
    Geom,
    GeomNode,
    GeomTriangles,
    GeomVertexData,
    GeomVertexFormat,
    GeomVertexWriter,
    NodePath,
    OrthographicLens,
    TextNode,
    TransparencyAttrib,
    Vec4,
)

from city.geo import (
    GRANT_PARK_VOID,
    HUMBOLDT_PARK_VOID,
    GARFIELD_PARK_VOID,
    JACKSON_PARK_VOID,
    LINCOLN_PARK_VOID,
    PARK_VOIDS,
    WASHINGTON_PARK_VOID,
)
from city.materials import rgba_material
from city.mesh import make_flat_deck_batch
from city.road_graph import TrafficLanesGraph

if TYPE_CHECKING:
    from city.app import CityApp

# ---------------------------------------------------------------------------
# Camera / HUD constants
# ---------------------------------------------------------------------------
MAP_BIT = BitMask32.bit(2)
MAIN_BIT = BitMask32.bit(0)

MINIMAP_RES = 256
PAUSE_MAP_RES = 768

# aspect2d placement (bottom-left circular radar)
MINIMAP_POS = (-1.14, 0.0, -0.74)
MINIMAP_HALF = 0.21
BEZEL_PAD = 0.018

LENS_NEAR = 2.0
LENS_FAR = 200.0
CAM_HEIGHT = 120.0

LENS_ZOOM_IN = 24.0
LENS_ZOOM_OUT = 48.0
ZOOM_SPEED_LO = 4.0   # world units / s — city crawl
ZOOM_SPEED_HI = 28.0  # expressway pace

# Radar colours
BG_ASPHALT = (0.11, 0.12, 0.15, 1.0)
ROAD_MAJOR = (0.58, 0.61, 0.66, 1.0)
ROAD_MINOR = (0.26, 0.28, 0.32, 1.0)
PARK_GREEN = (0.18, 0.42, 0.28, 1.0)
RUNWAY_DARK = (0.16, 0.17, 0.19, 1.0)
GPS_RGBA = (0.85, 0.20, 0.95, 0.95)
WAYPOINT_RGBA = (0.88, 0.22, 0.95, 1.0)
BEZEL_RGBA = (0.05, 0.07, 0.10, 0.92)
BORDER_RGBA = (0.72, 0.74, 0.78, 0.95)

POLICE_BLIP_R = 0.012
POLICE_RANGE = 85.0  # ~2 miles
POLICE_FLASH_HZ = 4.0  # 0.25 s cycle

GPS_WIDTH = 0.24
GPS_Z = 0.045
OFF_ROUTE_DIST = 4.0
ARRIVE_DIST = 2.5
RECALC_THROTTLE = 0.5

# Pause-map world extents (spec)
PAUSE_X0, PAUSE_X1 = -760.0, 20.0
PAUSE_Y0, PAUSE_Y1 = -760.0, 680.0
PAUSE_CX = 0.5 * (PAUSE_X0 + PAUSE_X1)
PAUSE_CY = 0.5 * (PAUSE_Y0 + PAUSE_Y1)
PAUSE_W = PAUSE_X1 - PAUSE_X0
PAUSE_H = PAUSE_Y1 - PAUSE_Y0

# Pause overlay: 80% of aspect2d height
PAUSE_FRAME_H = 1.60
PAUSE_FRAME_W = PAUSE_FRAME_H * (PAUSE_W / PAUSE_H)

LANDMARK_LABELS: tuple[tuple[str, float, float], ...] = (
    ("THE LOOP", 0.0, 0.0),
    ("O'HARE", -535.0, 322.0),
    ("MIDWAY", -274.3, -311.2),
    ("LINCOLN PARK", -5.0, 180.0),
    ("EVANSTON", -20.0, 520.0),
    ("OAK PARK", -320.0, 40.0),
    ("HYDE PARK", 30.0, -280.0),
)

# Civic parks shown on the radar (muted emerald pads)
_RADAR_PARKS = (
    GRANT_PARK_VOID,
    LINCOLN_PARK_VOID,
    HUMBOLDT_PARK_VOID,
    GARFIELD_PARK_VOID,
    WASHINGTON_PARK_VOID,
    JACKSON_PARK_VOID,
)

# Midway + O'Hare runway centreline segments (from chicago_airports)
_RUNWAY_SEGS: tuple[tuple[float, float, float, float, float], ...] = (
    (-292.0, -329.0, -256.5, -293.5, 1.1),
    (-293.0, -323.0, -262.0, -292.0, 0.85),
    (-292.0, -293.5, -256.5, -329.0, 1.1),
    (-286.0, -292.0, -256.5, -321.5, 0.85),
    (-582.0, 372.0, -518.0, 372.0, 1.25),
    (-588.0, 358.0, -495.0, 358.0, 1.25),
    (-575.0, 346.0, -502.0, 346.0, 1.25),
    (-590.0, 312.0, -488.0, 312.0, 1.25),
    (-588.0, 296.0, -496.0, 296.0, 1.25),
    (-582.0, 280.0, -510.0, 280.0, 1.25),
    (-535.0, 318.0, -498.0, 355.0, 1.1),
    (-522.0, 276.0, -485.0, 312.0, 1.1),
)


def _make_disc(
    radius: float,
    *,
    segments: int = 48,
    name: str = "disc",
) -> GeomNode:
    """Textured unit disc in the XZ plane (aspect2d / CardMaker convention)."""
    fmt = GeomVertexFormat.getV3t2()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    texcoord = GeomVertexWriter(vdata, "texcoord")
    tris = GeomTriangles(Geom.UHStatic)

    vertex.addData3(0.0, 0.0, 0.0)
    texcoord.addData2(0.5, 0.5)
    for i in range(segments):
        a = (2.0 * math.pi * i) / segments
        c, s = math.cos(a), math.sin(a)
        vertex.addData3(radius * c, 0.0, radius * s)
        texcoord.addData2(0.5 + 0.5 * c, 0.5 + 0.5 * s)
    for i in range(segments):
        tris.addVertices(0, 1 + i, 1 + ((i + 1) % segments))
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def _make_ring(
    inner: float,
    outer: float,
    *,
    segments: int = 64,
    name: str = "ring",
) -> GeomNode:
    """Annulus in the XZ plane."""
    fmt = GeomVertexFormat.getV3()
    vdata = GeomVertexData(name, fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    tris = GeomTriangles(Geom.UHStatic)
    for i in range(segments):
        a0 = (2.0 * math.pi * i) / segments
        a1 = (2.0 * math.pi * (i + 1)) / segments
        c0, s0 = math.cos(a0), math.sin(a0)
        c1, s1 = math.cos(a1), math.sin(a1)
        base = vertex.getWriteRow()
        vertex.addData3(inner * c0, 0.0, inner * s0)
        vertex.addData3(outer * c0, 0.0, outer * s0)
        vertex.addData3(outer * c1, 0.0, outer * s1)
        vertex.addData3(inner * c1, 0.0, inner * s1)
        tris.addVertices(base, base + 1, base + 2)
        tris.addVertices(base, base + 2, base + 3)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode(name)
    node.addGeom(geom)
    return node


def _make_chevron(size: float = 0.028) -> GeomNode:
    """White player arrow pointing +Z (up on aspect2d)."""
    fmt = GeomVertexFormat.getV3()
    vdata = GeomVertexData("player-chevron", fmt, Geom.UHStatic)
    vertex = GeomVertexWriter(vdata, "vertex")
    # Tip up, base left/right.
    vertex.addData3(0.0, 0.0, size)
    vertex.addData3(-size * 0.55, 0.0, -size * 0.55)
    vertex.addData3(size * 0.55, 0.0, -size * 0.55)
    tris = GeomTriangles(Geom.UHStatic)
    tris.addVertices(0, 1, 2)
    tris.closePrimitive()
    geom = Geom(vdata)
    geom.addPrimitive(tris)
    node = GeomNode("player-chevron")
    node.addGeom(geom)
    return node


def _make_cross(size: float = 0.018, thick: float = 0.004) -> NodePath:
    root = NodePath("waypoint-cross")
    cm = CardMaker("arm-h")
    cm.setFrame(-size, size, -thick, thick)
    h = root.attachNewNode(cm.generate())
    cm2 = CardMaker("arm-v")
    cm2.setFrame(-thick, thick, -size, size)
    v = root.attachNewNode(cm2.generate())
    for np in (h, v):
        np.setColor(*WAYPOINT_RGBA)
        np.setTransparency(TransparencyAttrib.MAlpha)
    return root


class MinimapSystem:
    """Rotating circular minimap + M-key pause map + A* GPS ribbon."""

    def __init__(self, app: CityApp, arterials: list[dict]) -> None:
        self.app = app
        self.arterials = arterials
        self.paused = False
        self._lens_width = LENS_ZOOM_IN
        self._waypoint: tuple[float, float] | None = None
        self._route_nodes: list[int] = []
        self._route_pts: list[tuple[float, float]] = []
        self._recalc_cd = 0.0
        self._arrive_flash_t = 0.0
        self._police_flash_t = 0.0

        self.graph: TrafficLanesGraph | None = getattr(
            app, "_traffic_lanes_graph", None
        )
        police = getattr(app, "_police", None)
        if self.graph is None and police is not None:
            self.graph = getattr(police, "graph", None)

        # Main cam defaults to ~all bits; clear MAP_BIT so radar geometry
        # (show-only on bit 2) never composites into the 3D view.
        cam_node = app.camNode
        cam_node.setCameraMask(cam_node.getCameraMask() & ~MAP_BIT)

        self._build_map_layer()
        self._setup_minimap_rtt()
        self._setup_pause_rtt()
        self._setup_minimap_hud()
        self._setup_pause_hud()
        self._bind_keys()
        app.taskMgr.add(self._update_task, "minimap-update", sort=45)

        # Show radar only in car mode (Enter).
        self._hud_root.hide()
        self._pause_root.hide()

    # ------------------------------------------------------------------ scene
    def _mask_map_only(self, np: NodePath) -> None:
        """Visible only to minimap / pause-map cameras (MAP_BIT)."""
        np.hide(BitMask32.allOn())
        np.show(MAP_BIT)

    @staticmethod
    def _paint_map_geom(np: NodePath, rgba: tuple[float, float, float, float]) -> None:
        """Flat cartography colour under lightOff (materials alone stay white)."""
        np.setColor(*rgba)
        np.setMaterial(rgba_material(rgba), 1)

    def _build_map_layer(self) -> None:
        root = self.app.render.attachNewNode("radar_map_layer")
        root.setLightOff(1)
        self._mask_map_only(root)
        self.map_root = root

        # Asphalt backdrop covering the Chicagoland plate.
        pad = root.attachNewNode(
            make_flat_deck_batch(
                [
                    (
                        PAUSE_CX,
                        PAUSE_Y0,
                        PAUSE_CX,
                        PAUSE_Y1,
                        PAUSE_W,
                        -0.02,
                    )
                ],
                0.02,
                name="radar_asphalt",
                top_only=True,
            )
        )
        self._paint_map_geom(pad, BG_ASPHALT)

        # Park pads
        park_segs: list[tuple[float, float, float, float, float, float]] = []
        for x0, y0, x1, y1 in _RADAR_PARKS:
            cx = 0.5 * (x0 + x1)
            park_segs.append((cx, y0, cx, y1, abs(x1 - x0), 0.01))
        # Also include remaining PARK_VOIDS not already listed.
        for void in PARK_VOIDS:
            if void in _RADAR_PARKS:
                continue
            x0, y0, x1, y1 = void
            cx = 0.5 * (x0 + x1)
            park_segs.append((cx, y0, cx, y1, abs(x1 - x0), 0.01))
        if park_segs:
            parks = root.attachNewNode(
                make_flat_deck_batch(
                    park_segs, 0.02, name="radar_parks", top_only=True
                )
            )
            self._paint_map_geom(parks, PARK_GREEN)

        # Runways
        rwy = [
            (ax, ay, bx, by, w, 0.02) for ax, ay, bx, by, w in _RUNWAY_SEGS
        ]
        if rwy:
            runways = root.attachNewNode(
                make_flat_deck_batch(rwy, 0.02, name="radar_runways", top_only=True)
            )
            self._paint_map_geom(runways, RUNWAY_DARK)

        # Road ribbons by layer
        major_segs: list[tuple[float, float, float, float, float, float]] = []
        minor_segs: list[tuple[float, float, float, float, float, float]] = []
        for arterial in self.arterials:
            layer = str(arterial.get("layer", "arterial"))
            if layer not in ("arterial", "collector", "expressway"):
                continue
            pts = list(arterial.get("points") or ())
            if len(pts) < 2:
                continue
            if layer == "expressway":
                width = 0.55
                bucket = major_segs
            elif layer == "arterial":
                width = 0.38
                bucket = major_segs
            else:
                width = 0.22
                bucket = minor_segs
            for i in range(len(pts) - 1):
                bucket.append(
                    (
                        float(pts[i][0]),
                        float(pts[i][1]),
                        float(pts[i + 1][0]),
                        float(pts[i + 1][1]),
                        width,
                        0.03,
                    )
                )
        if minor_segs:
            # Batched in chunks to keep Geom size sane.
            chunk = 4000
            for i in range(0, len(minor_segs), chunk):
                node = root.attachNewNode(
                    make_flat_deck_batch(
                        minor_segs[i : i + chunk],
                        0.02,
                        name=f"radar_minor_{i}",
                        top_only=True,
                    )
                )
                self._paint_map_geom(node, ROAD_MINOR)
        if major_segs:
            chunk = 4000
            for i in range(0, len(major_segs), chunk):
                node = root.attachNewNode(
                    make_flat_deck_batch(
                        major_segs[i : i + chunk],
                        0.02,
                        name=f"radar_major_{i}",
                        top_only=True,
                    )
                )
                self._paint_map_geom(node, ROAD_MAJOR)

        # Flatten static map children only — keep GPS root dynamic.
        for child in list(root.getChildren()):
            child.flattenStrong()
        self._gps_root = root.attachNewNode("gps_route_node")
        self._mask_map_only(self._gps_root)

    # ------------------------------------------------------------------ RTT
    def _setup_minimap_rtt(self) -> None:
        buf = self.app.win.makeTextureBuffer("minimap-rtt", MINIMAP_RES, MINIMAP_RES)
        buf.setSort(-100)
        buf.setClearColor(Vec4(*BG_ASPHALT))
        self._minimap_tex = buf.getTexture()
        lens = OrthographicLens()
        lens.setFilmSize(LENS_ZOOM_IN, LENS_ZOOM_IN)
        lens.setNearFar(LENS_NEAR, LENS_FAR)
        cam = self.app.makeCamera(
            buf,
            lens=lens,
            scene=self.app.render,
            camName="minimap_cam",
            mask=MAP_BIT,
            clearColor=Vec4(*BG_ASPHALT),
        )
        cam.reparentTo(self.app.render)
        cam.node().setCameraMask(MAP_BIT)
        self.minimap_cam = cam
        self._minimap_lens = lens
        self._minimap_buf = buf

    def _setup_pause_rtt(self) -> None:
        # Non-square film: map plate is taller than wide — square buffer letterboxes.
        buf = self.app.win.makeTextureBuffer("pause-map-rtt", PAUSE_MAP_RES, PAUSE_MAP_RES)
        buf.setSort(-99)
        buf.setClearColor(Vec4(*BG_ASPHALT))
        self._pause_tex = buf.getTexture()
        # Film matches the larger plate axis so the full map fits.
        film = max(PAUSE_W, PAUSE_H) * 1.02
        lens = OrthographicLens()
        lens.setFilmSize(film, film)
        lens.setNearFar(LENS_NEAR, LENS_FAR)
        cam = self.app.makeCamera(
            buf,
            lens=lens,
            scene=self.app.render,
            camName="pause_map_cam",
            mask=MAP_BIT,
            clearColor=Vec4(*BG_ASPHALT),
        )
        cam.reparentTo(self.app.render)
        cam.node().setCameraMask(MAP_BIT)
        # North-up fixed: looking straight down, H so +Y (north) is up on texture.
        cam.setPos(PAUSE_CX, PAUSE_CY, CAM_HEIGHT)
        cam.setHpr(0.0, -90.0, 0.0)
        self.pause_cam = cam
        self._pause_lens = lens
        self._pause_buf = buf
        self._pause_film = film
        # Disable pause buffer until the map is open (saves GPU).
        buf.setActive(False)

    # ------------------------------------------------------------------ HUD
    def _setup_minimap_hud(self) -> None:
        a2d = self.app.aspect2d
        self._hud_root = a2d.attachNewNode("minimap-hud")
        self._hud_root.setPos(*MINIMAP_POS)
        self._hud_root.setBin("fixed", 55)

        # Outer dark bezel (slightly larger disc)
        bezel = self._hud_root.attachNewNode(
            _make_disc(MINIMAP_HALF + BEZEL_PAD, name="minimap-bezel")
        )
        bezel.setColor(*BEZEL_RGBA)
        bezel.setTransparency(TransparencyAttrib.MAlpha)
        bezel.setBin("fixed", 55)

        # Map disc with RTT
        disc = self._hud_root.attachNewNode(
            _make_disc(MINIMAP_HALF, name="minimap-disc")
        )
        disc.setTexture(self._minimap_tex, 1)
        disc.setTransparency(TransparencyAttrib.MAlpha)
        disc.setBin("fixed", 56)
        self._minimap_disc = disc

        # Silver border ring
        ring = self._hud_root.attachNewNode(
            _make_ring(MINIMAP_HALF - 0.004, MINIMAP_HALF + 0.006, name="minimap-ring")
        )
        ring.setColor(*BORDER_RGBA)
        ring.setTransparency(TransparencyAttrib.MAlpha)
        ring.setBin("fixed", 57)

        # North pip (orbits as map rotates). Holder NodePath so we can
        # move it with 3-arg setPos; OnscreenText.setPos is 2D-only and
        # breaks when mayChange=False (TextNode is generate()'d away).
        self._north_pip_root = self._hud_root.attachNewNode("north-pip")
        self._north_pip_root.setPos(0.0, 0.0, MINIMAP_HALF + 0.012)
        self._north_pip = OnscreenText(
            text="N",
            parent=self._north_pip_root,
            pos=(0.0, 0.0),
            scale=0.032,
            fg=(0.92, 0.94, 0.96, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._north_pip.setBin("fixed", 58)

        # Player chevron (fixed center, always up)
        chev = self._hud_root.attachNewNode(_make_chevron())
        chev.setColor(1.0, 1.0, 1.0, 1.0)
        chev.setBin("fixed", 60)
        self._player_blip = chev

        # Blip pools
        self._police_blips: list[NodePath] = []
        for i in range(8):
            cm = CardMaker(f"cop-blip-{i}")
            r = POLICE_BLIP_R
            cm.setFrame(-r, r, -r, r)
            blip = self._hud_root.attachNewNode(cm.generate())
            blip.setTransparency(TransparencyAttrib.MAlpha)
            blip.setBin("fixed", 59)
            blip.hide()
            self._police_blips.append(blip)

        self._wp_blip = _make_cross()
        self._wp_blip.reparentTo(self._hud_root)
        self._wp_blip.setBin("fixed", 59)
        self._wp_blip.hide()

        # Rim pointer when waypoint is off-radar
        cm = CardMaker("wp-pointer")
        cm.setFrame(-0.008, 0.008, 0.0, 0.022)
        self._wp_pointer = self._hud_root.attachNewNode(cm.generate())
        self._wp_pointer.setColor(*WAYPOINT_RGBA)
        self._wp_pointer.setTransparency(TransparencyAttrib.MAlpha)
        self._wp_pointer.setBin("fixed", 59)
        self._wp_pointer.hide()

        self._arrive_text = OnscreenText(
            text="GPS DESTINATION REACHED",
            parent=a2d,
            pos=(0.0, 0.35),
            scale=0.055,
            fg=(0.95, 0.85, 1.0, 1),
            shadow=(0.0, 0.0, 0.0, 0.85),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._arrive_text.setBin("fixed", 70)
        self._arrive_text.hide()

    def _setup_pause_hud(self) -> None:
        a2d = self.app.aspect2d
        self._pause_root = a2d.attachNewNode("pause-map-hud")
        self._pause_root.setBin("fixed", 65)

        # Dim overlay
        cm = CardMaker("pause-dim")
        cm.setFrame(-2.0, 2.0, -2.0, 2.0)
        dim = self._pause_root.attachNewNode(cm.generate())
        dim.setColor(0.02, 0.03, 0.05, 0.72)
        dim.setTransparency(TransparencyAttrib.MAlpha)
        dim.setBin("fixed", 65)

        half_w = PAUSE_FRAME_W * 0.5
        half_h = PAUSE_FRAME_H * 0.5

        # Bezel
        cm_b = CardMaker("pause-bezel")
        pad = 0.02
        cm_b.setFrame(-half_w - pad, half_w + pad, -half_h - pad, half_h + pad)
        bezel = self._pause_root.attachNewNode(cm_b.generate())
        bezel.setColor(*BEZEL_RGBA)
        bezel.setTransparency(TransparencyAttrib.MAlpha)
        bezel.setBin("fixed", 66)

        cm_m = CardMaker("pause-map-card")
        cm_m.setFrame(-half_w, half_w, -half_h, half_h)
        self._pause_card = self._pause_root.attachNewNode(cm_m.generate())
        self._pause_card.setTexture(self._pause_tex, 1)
        self._pause_card.setBin("fixed", 67)
        # UV letterbox: map plate is taller — crop horizontal margins of square tex.
        # Film is square on max(W,H); plate is taller so width is letterboxed.
        # Texture U from (1 - W/film)/2 ... 
        # CardMaker UVs are 0..1 full texture; accept letterboxing visually.
        self._pause_half_w = half_w
        self._pause_half_h = half_h

        # Landmark labels (aspect2d overlays on the pause card)
        self._pause_labels: list[OnscreenText] = []
        for title, wx, wy in LANDMARK_LABELS:
            u, v = self._world_to_pause_uv(wx, wy)
            # Only label if roughly on the plate.
            if abs(u) > half_w * 0.98 or abs(v) > half_h * 0.98:
                continue
            lab = OnscreenText(
                text=title,
                parent=self._pause_root,
                pos=(u, v),
                scale=0.032,
                fg=(0.92, 0.94, 0.98, 0.92),
                shadow=(0.0, 0.0, 0.0, 0.75),
                align=TextNode.ACenter,
                mayChange=False,
            )
            lab.setBin("fixed", 68)
            self._pause_labels.append(lab)

        self._pause_hint = OnscreenText(
            text="LMB set GPS  |  RMB / C clear  |  M close",
            parent=self._pause_root,
            pos=(0.0, -half_h - 0.06),
            scale=0.038,
            fg=(0.85, 0.88, 0.92, 1),
            shadow=(0.0, 0.0, 0.0, 0.8),
            align=TextNode.ACenter,
            mayChange=False,
        )
        self._pause_hint.setBin("fixed", 68)

        # Pause-map player + waypoint markers
        chev = self._pause_root.attachNewNode(_make_chevron(0.022))
        chev.setColor(1.0, 1.0, 1.0, 1.0)
        chev.setBin("fixed", 69)
        self._pause_player = chev

        self._pause_wp = _make_cross(0.016, 0.0035)
        self._pause_wp.reparentTo(self._pause_root)
        self._pause_wp.setBin("fixed", 69)
        self._pause_wp.hide()

    def _world_to_pause_uv(self, wx: float, wy: float) -> tuple[float, float]:
        """Map world XY → pause-card local XZ (aspect2d card space)."""
        # Square film centred on plate; card shows full film (letterboxed plate).
        film = self._pause_film
        u = (wx - PAUSE_CX) / film * PAUSE_FRAME_W
        v = (wy - PAUSE_CY) / film * PAUSE_FRAME_H
        return u, v

    def _pause_click_to_world(self, mx: float, my: float) -> tuple[float, float] | None:
        """aspect2d mouse (x,z) → world XY if inside the pause map card."""
        # mouseWatcher gives coords in the render2d / aspect2d space.
        u = mx
        v = my
        if abs(u) > self._pause_half_w or abs(v) > self._pause_half_h:
            return None
        film = self._pause_film
        wx = PAUSE_CX + (u / PAUSE_FRAME_W) * film
        wy = PAUSE_CY + (v / PAUSE_FRAME_H) * film
        return wx, wy

    # ------------------------------------------------------------------ input
    def _bind_keys(self) -> None:
        self.app.accept("m", self.toggle_pause_map)
        self.app.accept("M", self.toggle_pause_map)
        # C / RMB clear only while pause map is open (handled in handlers).
        self.app.accept("mouse3", self._on_right_click)
        # Pause-map LMB is handled inside app._start_drag via try_pause_map_click.

    def show_hud(self) -> None:
        self._hud_root.show()

    def hide_hud(self) -> None:
        self._hud_root.hide()
        if self.paused:
            self.toggle_pause_map()

    def toggle_pause_map(self) -> None:
        if not getattr(self.app, "_car_mode", False) and not self.paused:
            # Allow opening only in car mode; closing always ok.
            return
        self.paused = not self.paused
        self.app._sim_paused = self.paused
        if self.paused:
            self._pause_buf.setActive(True)
            self._pause_root.show()
            self._refresh_pause_markers()
        else:
            self._pause_buf.setActive(False)
            self._pause_root.hide()

    def try_pause_map_click(self) -> bool:
        """LMB on pause map → set GPS. Returns True if the click was consumed."""
        if not self.paused:
            return False
        if not self.app.mouseWatcherNode.hasMouse():
            return False
        mx = self.app.mouseWatcherNode.getMouseX()
        my = self.app.mouseWatcherNode.getMouseY()
        pt = self.app.aspect2d.getRelativePoint(self.app.render2d, (mx, 0, my))
        hit = self._pause_click_to_world(pt[0], pt[2])
        if hit is None:
            return True  # consumed (clicked dimmer / bezel, not world)
        self.set_waypoint(hit[0], hit[1])
        return True

    def _on_right_click(self) -> None:
        if self.paused:
            self.clear_waypoint()

    def clear_waypoint_key(self) -> bool:
        """C-key clear while pause map is open (called from app)."""
        if self.paused:
            self.clear_waypoint()
            return True
        return False

    # ------------------------------------------------------------------ GPS
    def set_waypoint(self, x: float, y: float) -> None:
        graph = self.graph
        if graph is None:
            self._waypoint = (x, y)
            self._rebuild_gps_mesh([])
            return
        nid = graph.nearest_node(x, y, max_dist=60.0)
        if nid is None:
            return
        node = graph.nodes[nid]
        self._waypoint = (node.x, node.y)
        self._compute_route()
        self._refresh_pause_markers()

    def clear_waypoint(self) -> None:
        self._waypoint = None
        self._route_nodes = []
        self._route_pts = []
        self._rebuild_gps_mesh([])
        self._wp_blip.hide()
        self._wp_pointer.hide()
        self._pause_wp.hide()

    def _compute_route(self) -> None:
        graph = self.graph
        player = getattr(self.app, "_player_car", None)
        if graph is None or player is None or self._waypoint is None:
            return
        px, py = player._car_pos[0], player._car_pos[1]
        start = graph.nearest_node(px, py, max_dist=60.0)
        goal = graph.nearest_node(
            self._waypoint[0], self._waypoint[1], max_dist=60.0
        )
        if start is None or goal is None:
            return
        path = graph.astar(start, goal)
        if not path:
            self._route_nodes = []
            self._route_pts = []
            self._rebuild_gps_mesh([])
            return
        self._route_nodes = path
        self._route_pts = [(graph.nodes[i].x, graph.nodes[i].y) for i in path]
        # Prepend player position for a continuous ribbon.
        pts = [(px, py)] + self._route_pts
        self._rebuild_gps_mesh(pts)

    def _rebuild_gps_mesh(self, pts: list[tuple[float, float]]) -> None:
        self._gps_root.getChildren().detach()
        if len(pts) < 2:
            return
        segs: list[tuple[float, float, float, float, float, float]] = []
        for i in range(len(pts) - 1):
            segs.append(
                (
                    pts[i][0],
                    pts[i][1],
                    pts[i + 1][0],
                    pts[i + 1][1],
                    GPS_WIDTH,
                    GPS_Z,
                )
            )
        node = self._gps_root.attachNewNode(
            make_flat_deck_batch(segs, 0.02, name="gps_ribbon", top_only=True)
        )
        node.setMaterial(rgba_material(GPS_RGBA), 1)
        node.setTransparency(TransparencyAttrib.MAlpha)
        node.setColor(*GPS_RGBA)
        node.setLightOff(1)
        self._mask_map_only(node)

    def _trim_route(self, px: float, py: float) -> None:
        if len(self._route_pts) < 2:
            return
        # Drop passed waypoints behind the player.
        while len(self._route_pts) >= 2:
            ax, ay = self._route_pts[0]
            bx, by = self._route_pts[1]
            abx, aby = bx - ax, by - ay
            apx, apy = px - ax, py - ay
            ab2 = abx * abx + aby * aby
            if ab2 < 1e-8:
                self._route_pts.pop(0)
                if self._route_nodes:
                    self._route_nodes.pop(0)
                continue
            t = (apx * abx + apy * aby) / ab2
            if t < 0.85:
                break
            self._route_pts.pop(0)
            if self._route_nodes:
                self._route_nodes.pop(0)
        pts = [(px, py)] + self._route_pts
        self._rebuild_gps_mesh(pts)

    def _dist_to_route(self, px: float, py: float) -> float:
        best = 1e9
        pts = self._route_pts
        if len(pts) < 2:
            if pts:
                return math.hypot(pts[0][0] - px, pts[0][1] - py)
            return best
        for i in range(len(pts) - 1):
            ax, ay = pts[i]
            bx, by = pts[i + 1]
            abx, aby = bx - ax, by - ay
            ab2 = abx * abx + aby * aby or 1.0
            t = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / ab2))
            qx, qy = ax + abx * t, ay + aby * t
            d = math.hypot(px - qx, py - qy)
            if d < best:
                best = d
        return best

    # ------------------------------------------------------------------ update
    def _update_task(self, task):
        dt = self.app.clock.getDt()
        player = getattr(self.app, "_player_car", None)
        car_mode = getattr(self.app, "_car_mode", False)

        if car_mode and not self._hud_root.isHidden():
            pass
        elif car_mode:
            self._hud_root.show()
        else:
            if not self._hud_root.isHidden():
                self._hud_root.hide()
            if self.paused:
                self.toggle_pause_map()
            return task.cont

        if player is None:
            return task.cont

        px, py = player._car_pos[0], player._car_pos[1]
        heading = float(player._car_heading)
        speed = abs(float(player._car_speed))

        # Speed zoom (smoothed)
        t = (speed - ZOOM_SPEED_LO) / max(1e-3, ZOOM_SPEED_HI - ZOOM_SPEED_LO)
        t = max(0.0, min(1.0, t))
        target = LENS_ZOOM_IN + t * (LENS_ZOOM_OUT - LENS_ZOOM_IN)
        self._lens_width += (target - self._lens_width) * min(1.0, 3.0 * dt)
        self._minimap_lens.setFilmSize(self._lens_width, self._lens_width)

        # Heading-up camera: pitch -90 looks down; H aligns player forward to +screen-Y.
        # Player heading 0 = +X, 90 = +Y. Camera H=0 with pitch=-90 has +Y toward top.
        self.minimap_cam.setPos(px, py, CAM_HEIGHT)
        self.minimap_cam.setHpr(heading - 90.0, -90.0, 0.0)

        # North pip orbits so geographic north stays correct on the rim.
        n_ang = math.radians(90.0 - (heading - 90.0))
        nr = MINIMAP_HALF + 0.012
        self._north_pip_root.setPos(nr * math.cos(n_ang), 0.0, nr * math.sin(n_ang))

        self._update_blips(px, py, heading)
        self._update_gps(px, py, dt)
        if self.paused:
            self._refresh_pause_markers()

        if self._arrive_flash_t > 0.0:
            self._arrive_flash_t -= dt
            if self._arrive_flash_t <= 0.0:
                self._arrive_text.hide()

        return task.cont

    def _world_to_minimap(
        self, px: float, py: float, heading: float, wx: float, wy: float
    ) -> tuple[float, float, float]:
        """World → minimap local (x, z, dist). Heading-up frame."""
        dx = wx - px
        dy = wy - py
        # Rotate by -(heading-90) so player forward → +local Z (up).
        rad = math.radians(-(heading - 90.0))
        c, s = math.cos(rad), math.sin(rad)
        lx = dx * c - dy * s
        ly = dx * s + dy * c
        # Ortho film → aspect2d disc
        scale = (MINIMAP_HALF * 2.0) / max(self._lens_width, 1e-3)
        return lx * scale, ly * scale, math.hypot(dx, dy)

    def _update_blips(self, px: float, py: float, heading: float) -> None:
        police = getattr(self.app, "_police", None)
        wanted = 0
        if police is not None:
            wanted = int(getattr(police.wanted, "wanted_stars", 0))

        self._police_flash_t += self.app.clock.getDt()
        flash_red = (int(self._police_flash_t * POLICE_FLASH_HZ) % 2) == 0

        used = 0
        if wanted >= 1 and police is not None:
            for cruiser in police.cruisers:
                if not cruiser.active or used >= len(self._police_blips):
                    continue
                dist = math.hypot(cruiser.pos[0] - px, cruiser.pos[1] - py)
                if dist > POLICE_RANGE:
                    continue
                bx, bz, _d = self._world_to_minimap(
                    px, py, heading, cruiser.pos[0], cruiser.pos[1]
                )
                r = math.hypot(bx, bz)
                rim = MINIMAP_HALF - POLICE_BLIP_R
                if r > rim and r > 1e-6:
                    bx *= rim / r
                    bz *= rim / r
                blip = self._police_blips[used]
                blip.setPos(bx, 0.0, bz)
                if flash_red:
                    blip.setColor(0.95, 0.12, 0.12, 1.0)
                else:
                    blip.setColor(0.15, 0.35, 1.0, 1.0)
                blip.show()
                used += 1
        for i in range(used, len(self._police_blips)):
            self._police_blips[i].hide()

        # Waypoint
        if self._waypoint is None:
            self._wp_blip.hide()
            self._wp_pointer.hide()
            return
        wx, wy = self._waypoint
        bx, bz, _d = self._world_to_minimap(px, py, heading, wx, wy)
        r = math.hypot(bx, bz)
        rim = MINIMAP_HALF - 0.02
        if r > rim and r > 1e-6:
            sx, sz = bx * rim / r, bz * rim / r
            self._wp_blip.setPos(sx, 0.0, sz)
            self._wp_blip.show()
            ang = math.degrees(math.atan2(bx, bz))
            self._wp_pointer.setPos(sx, 0.0, sz)
            self._wp_pointer.setR(-ang)
            self._wp_pointer.show()
        else:
            self._wp_blip.setPos(bx, 0.0, bz)
            self._wp_blip.show()
            self._wp_pointer.hide()

    def _update_gps(self, px: float, py: float, dt: float) -> None:
        if self._waypoint is None:
            return
        wx, wy = self._waypoint
        if math.hypot(wx - px, wy - py) <= ARRIVE_DIST:
            self.clear_waypoint()
            self._arrive_flash_t = 2.2
            self._arrive_text.show()
            return

        self._recalc_cd = max(0.0, self._recalc_cd - dt)
        if self._route_pts:
            self._trim_route(px, py)
            if self._dist_to_route(px, py) > OFF_ROUTE_DIST and self._recalc_cd <= 0.0:
                self._compute_route()
                self._recalc_cd = RECALC_THROTTLE
        elif self._recalc_cd <= 0.0:
            self._compute_route()
            self._recalc_cd = RECALC_THROTTLE

    def _refresh_pause_markers(self) -> None:
        player = getattr(self.app, "_player_car", None)
        if player is None:
            return
        px, py = player._car_pos[0], player._car_pos[1]
        u, v = self._world_to_pause_uv(px, py)
        self._pause_player.setPos(u, 0.0, v)
        # Rotate chevron by player heading (north-up map: heading 90 = up).
        self._pause_player.setR(-(player._car_heading - 90.0))
        if self._waypoint is not None:
            wu, wv = self._world_to_pause_uv(*self._waypoint)
            self._pause_wp.setPos(wu, 0.0, wv)
            self._pause_wp.show()
        else:
            self._pause_wp.hide()
