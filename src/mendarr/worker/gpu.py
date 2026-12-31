"""GPU use for patchright Chromium (Camoucat draws on Xvfb, software GL either way; see NOTES 2026-12-31)."""

import functools
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

GpuMode = Literal["auto", "on", "off"]
CHROMIUM_GPU_ARGS: tuple[str, ...] = ("--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist")
RENDERER_JS = (
    "() => { const g = document.createElement('canvas').getContext('webgl'); if (!g) return '';"
    " const e = g.getExtension('WEBGL_debug_renderer_info');"
    " return String(g.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : g.RENDERER)); }"
)

_renderer = ""


@dataclass(frozen=True)
class GpuState:
    mode: str
    active: bool  # patchright gets CHROMIUM_GPU_ARGS
    device: str = ""  # first accessible render node, e.g. "/dev/dri/renderD128"; "" = none


@functools.cache
def detect(mode: str, dri_dir: str = "/dev/dri") -> GpuState:
    """Cached: devices don't change while the worker runs, and each warning is logged once."""
    if mode == "off":
        log.info("GPU: off (MENDARR_GPU=off)")
        return GpuState("off", False)
    try:
        nodes = sorted(Path(dri_dir).glob("renderD*"))
    except OSError:
        nodes = []
    device = next((str(p) for p in nodes if os.access(p, os.R_OK | os.W_OK)), "")
    if nodes and not device:
        try:
            gid = os.stat(nodes[0]).st_gid
        except OSError:
            pass  # the node vanished: same as no device
        else:
            log.warning('GPU: %s is not readable by this user: add group_add: ["%s"] to mendarr-browser', nodes[0], gid)
    active = mode == "on" or bool(device)
    if active and not device:
        log.warning("MENDARR_GPU=on but no accessible render node under /dev/dri: Chromium falls back to software WebGL")
    if active:
        log.info("GPU: %s: patchright uses ANGLE/Vulkan", device or "forced on")
    else:
        log.info("GPU: none: WebGL runs in software")
    return GpuState(mode, active, device)


def note_renderer(renderer: str) -> None:
    """Remember the WebGL renderer patchright reported at its last launch."""
    global _renderer
    _renderer = renderer.strip()[:200]


def renderer() -> str:
    """'' until patchright has launched once."""
    return _renderer
