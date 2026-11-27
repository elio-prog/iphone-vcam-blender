# SPDX-License-Identifier: GPL-3.0-or-later
"""Tracking session logic (no bpy): raw pose -> camera matrix in VCam_Origin space.

The main-thread runtime feeds poses in and applies the result to Blender objects.
"""

from dataclasses import dataclass

import numpy as np

from . import transform as T
from .filters import PoseSmoother


@dataclass
class Update:
    rel: np.ndarray       # 4x4 camera matrix relative to VCam_Origin
    move_origin: bool     # True: move VCam_Origin to the camera's current position + yaw first
    reanchored_after_glitch: bool = False


class TrackingSession:
    """Anchor (recenter), scale and smoothing for one phone.

    - First pose of a new ARKit session anchors there: the camera jumps to
      VCam_Origin (where the user placed the "set").
    - An explicit recenter (or a scale change) re-anchors AND asks to move
      VCam_Origin under the camera, so nothing jumps.
    """

    # Tracking glitch guard: ARKit can diverge (hundreds of metres in a second) or
    # relocalise far away while still reporting "normal". Such jumps freeze the camera;
    # once poses are consistent again for SETTLE_POSES, we re-anchor without a jump.
    MAX_SPEED = 12.0         # m/s, raw phone motion (a sprint)
    MIN_JUMP = 0.5           # m: smaller steps are never treated as glitches
    MAX_GAP = 0.25           # s: longer silences do not raise the allowed jump
    MAX_RANGE = 10000.0      # m from the ARKit origin: beyond is nonsense
    SETTLE_POSES = 15        # consistent poses (~0.25 s) before resuming

    def __init__(self, scale=1.0, smooth=0.15):
        self._smoother = PoseSmoother(smooth)
        self.scale = 1.0
        self.set_scale(scale)
        self._anchor = None
        self._sid = None
        self._pending_recenter = False
        self.tracking = "notAvailable"
        self.frozen_reason = None   # None | "tracking" | "glitch"
        self.glitches = 0
        self.last_jump_m = 0.0
        self._prev_p = None
        self._prev_t = None
        self._settle = 0
        self._resume = False

    @property
    def anchor(self):
        """Current recenter anchor (4x4) or None before the first pose."""
        return None if self._anchor is None else self._anchor.copy()

    @property
    def smooth(self):
        return self._smoother.smooth

    def set_smooth(self, smooth):
        self._smoother.set_smooth(smooth)

    def set_scale(self, scale):
        scale = float(scale)
        if not scale > 0:
            raise ValueError("scale must be > 0")
        if scale != self.scale and getattr(self, "_anchor", None) is not None:
            self._pending_recenter = True  # re-anchor so the camera does not jump
        self.scale = scale

    def request_recenter(self):
        self._pending_recenter = True

    def on_connect(self, sid):
        """A phone (re)connected. Same sid = same ARKit world: keep the anchor."""
        if sid != self._sid:
            self._anchor = None
            self._pending_recenter = False
        self._sid = sid
        self._smoother.reset()
        self._prev_p = self._prev_t = None
        self._settle = 0
        self._resume = False
        self.frozen_reason = None
        self.tracking = "notAvailable"

    def on_disconnect(self):
        self.tracking = "notAvailable"

    def check_raw(self, p, t):
        """Feed one raw "normal" pose (capture time t) to the jump guard.

        True while the camera must stay frozen. The runtime calls it for every pose
        received, before the preview buffer, so jumps are caught on real values.
        """
        if self._is_glitch(p, t):
            return True
        if self._settle > 0:
            self._settle -= 1
            if self._settle > 0:
                return True
            self._resume = True  # ARKit is consistent again
        return False

    def update(self, pose, t, raw=True):
        """Process one pose at time t (s). None = camera stays frozen.

        raw=False: `pose` may be interpolated; the jump guard was already fed by check_raw().
        """
        self.tracking = pose.trk
        if pose.trk != "normal":
            self.frozen_reason = self.frozen_reason or "tracking"
            return None
        if raw:
            if self.check_raw(pose.p, t):
                return None
        elif self.frozen_reason == "glitch" and not self._resume:
            return None
        reanchor = False
        if self._resume:
            # Continue from where the camera froze.
            self._resume = False
            self._smoother.reset()
            if self._anchor is not None:
                self._pending_recenter = True
            reanchor = True
        self.frozen_reason = None
        p, q = self._smoother(pose.p, pose.q, t)
        m_bl = T.arkit_pose_to_blender(p, q)
        move_origin = False
        if self._anchor is None or self._pending_recenter:
            move_origin = self._anchor is not None
            self._anchor = T.origin_from_pose(m_bl)
            self._pending_recenter = False
        return Update(T.relative_pose(self._anchor, m_bl, self.scale), move_origin, reanchor)

    def _is_glitch(self, p, t):
        """True if `p` is an impossible jump from the previous good pose (and starts settling)."""
        p = np.asarray(p, dtype=float)
        prev_p, prev_t = self._prev_p, self._prev_t
        self._prev_p, self._prev_t = p, t
        if float(np.max(np.abs(p))) > self.MAX_RANGE:
            jump = float(np.linalg.norm(p - prev_p)) if prev_p is not None else float(np.linalg.norm(p))
        elif prev_p is None:
            return False
        else:
            jump = float(np.linalg.norm(p - prev_p))
            gap = min(max(t - prev_t, 0.0), self.MAX_GAP)
            if jump <= max(self.MIN_JUMP, self.MAX_SPEED * gap):
                return False
        self.glitches += 1 if self._settle == 0 else 0
        self.last_jump_m = jump
        self._settle = self.SETTLE_POSES - 1  # this pose counts as the first consistent one
        self.frozen_reason = "glitch"
        return True
