# SPDX-License-Identifier: GPL-3.0-or-later
"""Offscreen render of the driven camera (bpy + gpu, main thread only).

Based on the official example "Rendering the 3D View into a Texture" (gpu.9.py).
The image uses the shading of a 3D viewport (Solid, Material Preview...): the
largest 3D viewport is used, so a dedicated viewport set the way you want the
iPhone to see the scene is recommended.
"""

import time

import bpy
import gpu
import numpy as np


def find_view3d(window_manager):
    """(space, region) of the largest 3D viewport in any window, or (None, None)."""
    best = None
    for win in window_manager.windows:
        for area in win.screen.areas:
            if area.type != "VIEW_3D":
                continue
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is None:
                continue
            size = area.width * area.height
            if best is None or size > best[0]:
                best = (size, area.spaces.active, region)
    return (best[1], best[2]) if best else (None, None)


class OffscreenRenderer:
    def __init__(self):
        self._offscreen = None
        self._size = None
        self.color_management = True
        self.overlays = False
        self.readback_method = None
        self.readback_ms = 0.0

    def free(self):
        if self._offscreen is not None:
            self._offscreen.free()
        self._offscreen = None
        self._size = None

    def _ensure(self, w, h):
        if self._size == (w, h):
            return
        self.free()
        try:
            self._offscreen = gpu.types.GPUOffScreen(w, h, format="RGBA8")  # 8-bit: 4x lighter readback
        except TypeError:
            self._offscreen = gpu.types.GPUOffScreen(w, h)
        self._size = (w, h)

    def _to_numpy(self, buffer, count):
        """gpu.types.Buffer -> flat numpy array, fastest method that works on this Blender."""
        methods = [self.readback_method] if self.readback_method else ["flat_frombuffer", "asarray", "to_list"]
        for method in methods:
            try:
                if method == "flat_frombuffer":
                    buffer.dimensions = count  # flatten so the memoryview is 1-D and contiguous
                    raw = np.frombuffer(buffer, dtype=np.uint8)
                    if raw.size == count * 4:  # float texture: 4 bytes per channel
                        raw = raw.view(np.float32)
                elif method == "asarray":
                    raw = np.asarray(buffer).ravel()
                else:
                    raw = np.array(buffer.to_list()).ravel()
                if raw.size != count:
                    raise ValueError(f"unexpected size {raw.size}")
                self.readback_method = method
                return raw if raw.dtype in (np.uint8, np.float32) else raw.astype(np.float32)
            except (TypeError, ValueError, BufferError, AttributeError):
                continue
        raise RuntimeError("cannot read the offscreen pixels")

    def render(self, scene, view_layer, camera, camera_world, w, h):
        """Render `camera` placed at `camera_world` (mathutils.Matrix). Returns (H, W, 4) uint8, top row first.

        None when no 3D viewport is open.
        """
        space, region = find_view3d(bpy.context.window_manager)
        if space is None:
            return None
        self._ensure(w, h)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        projection = camera.calc_matrix_camera(depsgraph, x=w, y=h)
        view = camera_world.inverted()
        # draw_view3d has no overlay switch: hide them just for this draw (grid, light icons...).
        overlay = space.overlay
        hide = not self.overlays and overlay.show_overlays
        if hide:
            overlay.show_overlays = False
        try:
            self._offscreen.draw_view3d(scene, view_layer, space, region, view, projection,
                                        do_color_management=self.color_management)
        finally:
            if hide:
                overlay.show_overlays = True
        t0 = time.perf_counter()
        buffer = self._offscreen.texture_color.read()
        raw = self._to_numpy(buffer, w * h * 4)
        if raw.dtype != np.uint8:  # float texture
            raw = (np.clip(raw, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
        self.readback_ms = (time.perf_counter() - t0) * 1000.0
        pixels = raw
        return pixels.reshape(h, w, 4)[::-1]  # OpenGL rows start at the bottom
