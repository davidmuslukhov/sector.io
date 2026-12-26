"""Apply window settings before Panda3D reads its config on import."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from panda3d.core import loadPrcFileData


def _native_lib_dirs() -> list[Path]:
    """Candidate folders for Panda / OpenAL DLLs when Config.prc is not found."""
    exe_dir = Path(sys.executable).resolve().parent
    dirs = [
        exe_dir,
        exe_dir / "Library" / "bin",
        exe_dir.parent / "Library" / "bin",
    ]
    try:
        import panda3d

        dirs.append(Path(panda3d.__file__).resolve().parent)
    except Exception:
        pass
    unique: list[Path] = []
    seen: set[str] = set()
    for path in dirs:
        key = str(path).lower()
        if key in seen or not path.is_dir():
            continue
        seen.add(key)
        unique.append(path)
    return unique


def _prepare_native_libs() -> None:
    """Make conda / wheel audio DLLs visible before ShowBase opens the mixer."""
    for path in _native_lib_dirs():
        os.environ["PATH"] = str(path) + os.pathsep + os.environ.get("PATH", "")
        add_dll = getattr(os, "add_dll_directory", None)
        if add_dll is not None:
            try:
                add_dll(str(path))
            except OSError:
                pass


def configure() -> argparse.Namespace:
    """Apply window settings before Panda3D reads its config on import."""
    parser = argparse.ArgumentParser(description="Open the green base plate scene.")
    parser.add_argument(
        "--screenshot",
        metavar="PATH",
        help="Render one offscreen frame to this image and exit.",
    )
    args = parser.parse_args()
    # The conda package keeps Config.prc under Library/etc, which Panda
    # does not find on its own when python.exe is launched directly.
    loadPrcFileData("", "load-display pandagl")
    loadPrcFileData("", "aux-display p3tinydisplay")
    if args.screenshot:
        loadPrcFileData("", "window-type offscreen")
        loadPrcFileData("", "audio-library-name null")
    else:
        _prepare_native_libs()
        # Config.prc is skipped on a raw python.exe launch, so request OpenAL
        # explicitly instead of falling back to the silent null mixer.
        loadPrcFileData("", "audio-library-name p3openal_audio")
    loadPrcFileData("", "win-size 960 960")
    # Sync-to-vblank can make a heavy frame feel like half FPS.
    loadPrcFileData("", "sync-video 0")
    # MSAA off — large road plate; AA was a major GPU cost.
    loadPrcFileData("", "framebuffer-multisample 0")
    loadPrcFileData("", "multisamples 0")
    # Roads are untextured; anisotropy does nothing useful here.
    loadPrcFileData("", "texture-anisotropic-degree 1")
    # Parallel cull + draw when the driver supports it.
    loadPrcFileData("", "threading-model Cull/Draw")
    # Skip unused fixed-function extras.
    loadPrcFileData("", "show-frame-rate-meter 0")
    return args
