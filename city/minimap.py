"""Corner orthographic minimap via a secondary DisplayRegion camera.

Renders a north-up top-down slice of the live scene around a follow target
(usually the player car). Call ``update`` each frame while driving. Press
``M`` (via ``toggle_full``) for a near-fullscreen whole-city map.
"""

from __future__ import annotations

from panda3d.core import (
    BitMask32,
    Camera,
    NodePath,
    OrthographicLens,
    Vec4,
)
from direct.gui.DirectGui import DirectFrame
from direct.showbase.ShowBase import ShowBase

from city.mesh import box_instance

# Corner inset map (window UVs: left, right, bottom, top).
_CORNER_REGION = (0.74, 0.98, 0.04, 0.28)
# Near-fullscreen overlay with a thin margin.
_FULL_REGION = (0.04, 0.96, 0.04, 0.96)


class MiniMap:
    """Bottom-right world minimap with a framed DisplayRegion."""

    def __init__(
        self,
        base: ShowBase,
        *,
        region: tuple[float, float, float, float] = _CORNER_REGION,
        # World units visible on the long side of the ortho film (corner mode).
        view_size: float = 72.0,
        # Whole-city film size used while expanded (long side, world units).
        full_view_size: float = 360.0,
        # World XY the full map stays locked on (usually city centre).
        full_center: tuple[float, float] = (0.0, 0.0),
        height: float = 140.0,
        clear_color: tuple[float, float, float, float] = (0.55, 0.68, 0.58, 1.0),
        border_rgba: tuple[float, float, float, float] = (0.08, 0.1, 0.12, 0.9),
    ) -> None:
        self._base = base
        self._corner_view_size = view_size
        self._full_view_size = full_view_size
        self._full_center = full_center
        self._view_size = view_size
        self._height = height
        self._clear_color = clear_color
        self._border_rgba = border_rgba
        self._visible = False
        self._full = False

        self._corner_region = region
        self._full_region = _FULL_REGION
        self._region = region

        lens = OrthographicLens()
        self._lens = lens
        self._apply_lens(region, view_size)

        cam_node = Camera("minimap-cam")
        cam_node.setLens(lens)
        # Bit 1 only: main chase cam uses bit 0 so heavy detail (trees) can
        # hide from the minimap without affecting the driving view.
        cam_node.setCameraMask(BitMask32.bit(1))
        self._cam = base.render.attachNewNode(cam_node)
        self._cam.setPos(0.0, 0.0, height)
        self._cam.setHpr(0.0, -90.0, 0.0)

        left, right, bottom, top = region
        self._dr = base.win.makeDisplayRegion(left, right, bottom, top)
        # Draw above the 2D GUI so the live view sits inside the border frame.
        self._dr.setSort(25)
        self._dr.setClearColor(Vec4(*clear_color))
        self._dr.setClearColorActive(True)
        self._dr.setClearDepthActive(True)
        self._dr.setCamera(self._cam)
        self._dr.setActive(False)

        # Aspect2d frame that hugs the DisplayRegion (with a thin border).
        self._frame = self._make_frame(region, border_rgba)
        self._frame.hide()

        # Bright player arrow — only drawn by the minimap camera.
        self._pip = self._make_pip()
        self._pip.hide()
        # Wanted-only cop blips, also minimap-camera exclusive.
        self._cop_pips: list[NodePath] = []
        self._cop_pip_root = self._base.render.attachNewNode("minimap-cop-pips")
        self._cop_pip_root.hide(BitMask32.bit(0))

    def _apply_lens(
        self,
        region: tuple[float, float, float, float],
        view_size: float,
    ) -> None:
        left, right, bottom, top = region
        aspect = (right - left) / max(1e-6, top - bottom)
        # Match film aspect to the DisplayRegion so the view isn't stretched.
        if aspect >= 1.0:
            self._lens.setFilmSize(view_size * aspect, view_size)
        else:
            self._lens.setFilmSize(view_size, view_size / aspect)
        self._lens.setNearFar(1.0, self._height + 50.0)

    def _make_frame(
        self,
        region: tuple[float, float, float, float],
        border_rgba: tuple[float, float, float, float],
    ) -> DirectFrame:
        left, right, bottom, top = region
        # Convert window UVs → aspect2d coords (−1..1, aspect-corrected X).
        aspect = self._base.getAspectRatio()
        x0 = (left * 2.0 - 1.0) * aspect
        x1 = (right * 2.0 - 1.0) * aspect
        z0 = bottom * 2.0 - 1.0
        z1 = top * 2.0 - 1.0
        pad = 0.012
        return DirectFrame(
            parent=self._base.aspect2d,
            frameColor=border_rgba,
            frameSize=(x0 - pad, x1 + pad, z0 - pad, z1 + pad),
            relief=None,
            state="disabled",
        )

    def _remake_frame(self, region: tuple[float, float, float, float]) -> None:
        was_hidden = self._frame.isHidden() if self._frame is not None else True
        if self._frame is not None:
            self._frame.destroy()
        self._frame = self._make_frame(region, self._border_rgba)
        if was_hidden or not self._visible:
            self._frame.hide()

    def _make_pip(self) -> NodePath:
        """Directional marker above the taxi; hidden from the chase camera."""
        root = NodePath("minimap-pip")
        body = box_instance(root, 1.1, 2.2, 0.35)
        body.setColor(1.0, 0.18, 0.12, 1.0)
        nose = box_instance(root, 0.55, 0.85, 0.35)
        nose.setPos(0.0, 1.35, 0.0)
        nose.setColor(1.0, 0.85, 0.2, 1.0)
        root.setLightOff(1)
        root.setBin("fixed", 60)
        root.setDepthTest(False)
        root.setDepthWrite(False)
        # Main cam uses bit 0 only; clearing it hides this from the chase view.
        root.hide(BitMask32.bit(0))
        return root

    def _make_cop_pip(self) -> NodePath:
        """Red/blue diamond marking a cop who is searching for the player."""
        root = self._cop_pip_root.attachNewNode("minimap-cop-pip")
        body = box_instance(root, 1.7, 1.7, 0.4)
        body.setH(45.0)
        body.setColor(0.15, 0.35, 1.0, 1.0)
        core = box_instance(root, 0.7, 0.7, 0.42)
        core.setH(45.0)
        core.setColor(1.0, 0.18, 0.16, 1.0)
        root.setLightOff(1)
        root.setBin("fixed", 61)
        root.setDepthTest(False)
        root.setDepthWrite(False)
        root.hide(BitMask32.bit(0))
        return root

    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def full(self) -> bool:
        return self._full

    def show(self) -> None:
        if self._visible:
            return
        self._visible = True
        self._dr.setActive(True)
        self._frame.show()
        self._pip.show()

    def hide(self) -> None:
        if not self._visible:
            return
        self._visible = False
        if self._full:
            self.set_full(False)
        self._dr.setActive(False)
        self._frame.hide()
        self._pip.hide()
        if not self._pip.getParent().isEmpty():
            self._pip.detachNode()
        self._hide_cop_pips()

    def set_full(self, full: bool) -> None:
        """Expand to a near-fullscreen whole-city map, or restore the corner inset."""
        full = bool(full)
        if full == self._full:
            return
        self._full = full
        if full:
            region = self._full_region
            view_size = self._full_view_size
            # Full map sits above chase HUD chrome.
            self._dr.setSort(40)
        else:
            region = self._corner_region
            view_size = self._corner_view_size
            self._dr.setSort(25)

        self._region = region
        self._view_size = view_size
        left, right, bottom, top = region
        self._dr.setDimensions(left, right, bottom, top)
        self._apply_lens(region, view_size)
        self._remake_frame(region)
        if self._visible:
            self._frame.show()
            if full:
                cx, cy = self._full_center
                self._cam.setPos(cx, cy, self._height)

    def toggle_full(self) -> None:
        self.set_full(not self._full)

    def mouse_window_uv(self) -> tuple[float, float] | None:
        """Mouse position as window UVs (0–1, origin bottom-left), or None."""
        if not self._visible or not self._base.mouseWatcherNode.hasMouse():
            return None
        win = self._base.win
        pointer = win.getPointer(0)
        w = max(1, win.getXSize())
        h = max(1, win.getYSize())
        u = pointer.getX() / w
        # Win32 pointer Y is from the top; display-region V is from the bottom.
        v = 1.0 - pointer.getY() / h
        return u, v

    def contains_mouse(self) -> bool:
        """True when the cursor is inside the active minimap DisplayRegion."""
        uv = self.mouse_window_uv()
        if uv is None:
            return False
        u, v = uv
        left, right, bottom, top = self._region
        return left <= u <= right and bottom <= v <= top

    def mouse_to_world_xy(self) -> tuple[float, float] | None:
        """Map cursor → world XY in the minimap camera's parent space.

        The minimap cam is top-down ortho (HPR 0, −90, 0), so film X/Y map
        directly onto parent X/Y around the camera position.
        """
        uv = self.mouse_window_uv()
        if uv is None:
            return None
        u, v = uv
        left, right, bottom, top = self._region
        if not (left <= u <= right and bottom <= v <= top):
            return None
        nx = (u - left) / max(1e-6, right - left) * 2.0 - 1.0
        ny = (v - bottom) / max(1e-6, top - bottom) * 2.0 - 1.0
        film = self._lens.getFilmSize()
        half_w = film.getX() * 0.5
        half_h = film.getY() * 0.5
        cam = self._cam
        return cam.getX() + nx * half_w, cam.getY() + ny * half_h

    def update(
        self,
        target: NodePath,
        *,
        cop_nodes: list[NodePath] | None = None,
    ) -> None:
        """Center the ortho view on ``target`` (corner) or the city (full)."""
        if not self._visible:
            return
        if self._full:
            cx, cy = self._full_center
            self._cam.setPos(cx, cy, self._height)
        else:
            pos = target.getPos(self._base.render)
            self._cam.setPos(pos.x, pos.y, self._height)

        if self._pip.getParent() != target:
            self._pip.reparentTo(target)
            # Sit just above the car roof; local +Y matches the sedan's forward.
            self._pip.setPos(0.0, 0.0, 1.6)
            self._pip.setHpr(0.0, 0.0, 0.0)
        # Keep the marker readable on the zoomed-out city map.
        pip_scale = 6.0 if self._full else 1.0
        self._pip.setScale(pip_scale)
        # Corner inset is small, so searching-cop blips stay chunky there.
        cop_scale = 7.2 if self._full else 4.8
        self._sync_cop_pips(cop_nodes or [], cop_scale)

    def _hide_cop_pips(self) -> None:
        for pip in self._cop_pips:
            if not pip.isEmpty():
                pip.hide()
                pip.hide(BitMask32.bit(0))

    def _sync_cop_pips(self, cop_nodes: list[NodePath], pip_scale: float) -> None:
        live = [node for node in cop_nodes if node is not None and not node.isEmpty()]
        while len(self._cop_pips) < len(live):
            self._cop_pips.append(self._make_cop_pip())
        clock = getattr(self._base, "clock", None)
        now = clock.getFrameTime() if clock is not None else 0.0
        flash_on = int(now * 6.0) % 2 == 0
        for i, pip in enumerate(self._cop_pips):
            if i >= len(live):
                pip.hide()
                pip.hide(BitMask32.bit(0))
                continue
            node = live[i]
            pos = node.getPos(self._base.render)
            pip.setPos(pos.x, pos.y, pos.z + 3.2)
            pip.setScale(pip_scale)
            # Alternate the diamond so searching cops read as police lights.
            if flash_on:
                pip.setColorScale(1.0, 1.0, 1.0, 1.0)
            else:
                pip.setColorScale(0.55, 0.7, 1.35, 1.0)
            pip.show()
            pip.hide(BitMask32.bit(0))

    def destroy(self) -> None:
        self.hide()
        if self._dr is not None:
            self._base.win.removeDisplayRegion(self._dr)
            self._dr = None
        if not self._cam.isEmpty():
            self._cam.removeNode()
        if self._frame is not None:
            self._frame.destroy()
            self._frame = None
        if not self._pip.isEmpty():
            self._pip.removeNode()
        for pip in self._cop_pips:
            if not pip.isEmpty():
                pip.removeNode()
        self._cop_pips.clear()
        if not self._cop_pip_root.isEmpty():
            self._cop_pip_root.removeNode()
