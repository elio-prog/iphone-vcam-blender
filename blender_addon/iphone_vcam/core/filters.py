# SPDX-License-Identifier: GPL-3.0-or-later
"""Pose smoothing for the live preview (no bpy).

- Position: One-Euro filter (Casiez, Roussel, Vogel, CHI 2012): smooth when still,
  responsive when moving.
- Rotation: exponential slerp toward the target (never filter Euler angles).

Recording keeps the raw samples; this smoothing only affects what is shown.
"""

import math

import numpy as np

from . import quat as Q


def _alpha(cutoff_hz, dt):
    """Low-pass blend factor for a given cutoff frequency and time step."""
    tau = 1.0 / (2.0 * math.pi * cutoff_hz)
    return 1.0 / (1.0 + tau / dt)


class OneEuroFilter:
    """One-Euro filter on a vector (e.g. a 3D position).

    min_cutoff: cutoff (Hz) when still; lower = smoother but laggier.
    beta: how much the cutoff rises with speed (Hz per unit/s); higher = less lag in motion.
    d_cutoff: cutoff (Hz) used to smooth the speed estimate.
    """

    def __init__(self, min_cutoff=1.0, beta=0.0, d_cutoff=1.0):
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self.reset()

    def reset(self):
        self._x = None
        self._dx = None
        self._t = None

    def __call__(self, x, t):
        x = np.array(x, dtype=float)
        if self._x is None:
            self._x, self._dx, self._t = x, np.zeros_like(x), float(t)
            return x.copy()
        dt = float(t) - self._t
        if dt <= 0.0:  # duplicate or out-of-order timestamp: keep the last output
            return self._x.copy()
        dx = (x - self._x) / dt
        a_d = _alpha(self.d_cutoff, dt)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * float(np.linalg.norm(dx_hat))
        a = _alpha(cutoff, dt)
        x_hat = a * x + (1.0 - a) * self._x
        self._x, self._dx, self._t = x_hat, dx_hat, float(t)
        return x_hat.copy()


class RotationSmoother:
    """Exponential slerp toward the latest target. time_constant in seconds (0 = off)."""

    def __init__(self, time_constant=0.05):
        self.time_constant = float(time_constant)
        self.reset()

    def reset(self):
        self._q = None
        self._t = None

    def __call__(self, q, t):
        q = Q.normalize(q)
        if self._q is None or self.time_constant <= 0.0:
            self._q, self._t = q, float(t)
            return q.copy()
        dt = float(t) - self._t
        if dt <= 0.0:
            return self._q.copy()
        k = 1.0 - math.exp(-dt / self.time_constant)
        self._q = Q.normalize(Q.slerp(self._q, q, k))
        self._t = float(t)
        return self._q.copy()


def params_from_smooth(smooth):
    """Map the phone's "smooth" slider (0..1) to filter parameters.

    0 -> no smoothing, 0.5 -> ~3 Hz, 1 -> ~0.3 Hz cutoff at rest.
    """
    s = min(max(float(smooth), 0.0), 1.0)
    min_cutoff = 10.0 ** (1.5 - 2.0 * s)
    return {
        "enabled": s > 0.0,
        "min_cutoff": min_cutoff,
        "beta": 0.7,
        "d_cutoff": 1.0,
        "rot_time_constant": 1.0 / (2.0 * math.pi * min_cutoff) if s > 0.0 else 0.0,
    }


class PoseSmoother:
    """Position (One-Euro) + rotation (slerp) smoothing driven by one 0..1 slider."""

    def __init__(self, smooth=0.15):
        self._pos = OneEuroFilter()
        self._rot = RotationSmoother()
        self.set_smooth(smooth)

    def set_smooth(self, smooth):
        """Change strength live; filter state is kept so the camera does not jump."""
        prm = params_from_smooth(smooth)
        self.smooth = min(max(float(smooth), 0.0), 1.0)
        self._enabled = prm["enabled"]
        self._pos.min_cutoff = prm["min_cutoff"]
        self._pos.beta = prm["beta"]
        self._pos.d_cutoff = prm["d_cutoff"]
        self._rot.time_constant = prm["rot_time_constant"]

    def reset(self):
        self._pos.reset()
        self._rot.reset()

    def __call__(self, p, q, t):
        """Return smoothed (position array, unit quaternion x,y,z,w)."""
        p_out = self._pos(p, t)
        q_out = self._rot(q, t)
        if not self._enabled:  # keep the filters primed, but show raw values
            return np.array(p, dtype=float), Q.normalize(q)
        return p_out, q_out
