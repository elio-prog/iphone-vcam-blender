# SPDX-License-Identifier: GPL-3.0-or-later
"""Take recording math (no bpy).

During a take we only buffer raw, timestamped ARKit samples. Baking turns them
into one camera matrix (VCam_Origin space) and one focal length per scene frame.
The raw data is kept with the take, so it can be re-baked with another
smoothing or scale (non-destructive).
"""

import math
from dataclasses import dataclass

import numpy as np

from . import quat as Q
from . import transform as T
from .filters import PoseSmoother

TAKE_FORMAT_VERSION = 1


@dataclass
class TakeData:
    t: np.ndarray        # (N,) host time of each sample, seconds
    p: np.ndarray        # (N, 3) raw ARKit position
    q: np.ndarray        # (N, 4) raw ARKit quaternion, x y z w
    lens: np.ndarray     # (N,) focal length in mm at that sample
    anchor: np.ndarray   # (4, 4) recenter anchor in force during the take
    scale: float
    smooth: float
    fps: float
    frame_start: int     # scene frame at t0
    t0: float            # host time of the first frame
    t_end: float         # host time when recording stopped
    camera: str = ""

    def to_dict(self):
        """Flat ints / floats / strings / float lists: storable as Blender ID properties."""
        return {
            "version": TAKE_FORMAT_VERSION,
            "t": [float(v) for v in self.t],
            "p": [float(v) for v in self.p.ravel()],
            "q": [float(v) for v in self.q.ravel()],
            "lens": [float(v) for v in self.lens],
            "anchor": [float(v) for v in self.anchor.ravel()],
            "scale": float(self.scale),
            "smooth": float(self.smooth),
            "fps": float(self.fps),
            "frame_start": int(self.frame_start),
            "t0": float(self.t0),
            "t_end": float(self.t_end),
            "camera": str(self.camera),
        }

    @classmethod
    def from_dict(cls, d):
        if int(d.get("version", 0)) != TAKE_FORMAT_VERSION:
            raise ValueError(f"unsupported take format {d.get('version')!r}")
        n = len(d["t"])
        return cls(
            t=np.array(d["t"], dtype=float),
            p=np.array(d["p"], dtype=float).reshape(n, 3),
            q=np.array(d["q"], dtype=float).reshape(n, 4),
            lens=np.array(d["lens"], dtype=float),
            anchor=np.array(d["anchor"], dtype=float).reshape(4, 4),
            scale=float(d["scale"]),
            smooth=float(d["smooth"]),
            fps=float(d["fps"]),
            frame_start=int(d["frame_start"]),
            t0=float(d["t0"]),
            t_end=float(d["t_end"]),
            camera=str(d.get("camera", "")),
        )


class TakeRecorder:
    """Raw sample buffer for one take. Cheap to call 60 times per second."""

    def __init__(self, anchor, scale, smooth, fps, frame_start, t0, camera=""):
        self.anchor = np.array(anchor, dtype=float)
        self.scale = float(scale)
        self.smooth = float(smooth)
        self.fps = float(fps)
        self.frame_start = int(frame_start)
        self.t0 = float(t0)
        self.camera = camera
        self._t, self._p, self._q, self._lens = [], [], [], []

    def __len__(self):
        return len(self._t)

    def add(self, t, p, q, lens):
        self._t.append(float(t))
        self._p.append(tuple(map(float, p)))
        self._q.append(tuple(map(float, q)))
        self._lens.append(float(lens))

    def stop(self, t_end):
        n = len(self._t)
        return TakeData(
            t=np.array(self._t, dtype=float),
            p=np.array(self._p, dtype=float).reshape(n, 3),
            q=np.array(self._q, dtype=float).reshape(n, 4),
            lens=np.array(self._lens, dtype=float),
            anchor=self.anchor.copy(), scale=self.scale, smooth=self.smooth, fps=self.fps,
            frame_start=self.frame_start, t0=self.t0, t_end=float(t_end), camera=self.camera)


def _sorted_unique(take):
    order = np.argsort(take.t, kind="stable")
    t = take.t[order]
    keep = np.concatenate([[True], np.diff(t) > 0]) if len(t) else np.zeros(0, dtype=bool)
    idx = order[keep]
    return take.t[idx], take.p[idx], take.q[idx], take.lens[idx]


def bake_frames(take, scale=None, smooth=None):
    """Per-frame camera matrices in VCam_Origin space.

    Returns (frames int array, matrices (F, 4, 4), lens (F,)). `scale` / `smooth`
    override the values recorded with the take (re-bake).
    """
    scale = take.scale if scale is None else float(scale)
    smooth = take.smooth if smooth is None else float(smooth)
    if not scale > 0:
        raise ValueError("scale must be > 0")
    count = int(math.floor((take.t_end - take.t0) * take.fps + 1e-6)) + 1 if take.t_end >= take.t0 else 0
    t, p, q, lens = _sorted_unique(take)
    if len(t) == 0 or count <= 0:
        return np.zeros(0, dtype=int), np.zeros((0, 4, 4)), np.zeros(0)

    # 1. smoothing + conversion at sample times
    smoother = PoseSmoother(smooth)
    positions = np.empty((len(t), 3))
    rotations = np.empty((len(t), 4))
    for i in range(len(t)):
        ps, qs = smoother(p[i], q[i], t[i])
        rel = T.relative_pose(take.anchor, T.arkit_pose_to_blender(ps, qs), scale)
        positions[i] = rel[:3, 3]
        rotations[i] = Q.from_matrix(rel[:3, :3])
    # keep neighbouring quaternions in the same hemisphere for interpolation
    for i in range(1, len(rotations)):
        if np.dot(rotations[i], rotations[i - 1]) < 0:
            rotations[i] = -rotations[i]

    # 2. resample at frame times
    frames = np.arange(take.frame_start, take.frame_start + count)
    times = take.t0 + (frames - take.frame_start) / take.fps
    mats = np.empty((count, 4, 4))
    lens_out = np.interp(times, t, lens)
    idx = np.clip(np.searchsorted(t, times, side="right") - 1, 0, len(t) - 1)
    for k, (tau, i) in enumerate(zip(times, idx)):
        j = min(i + 1, len(t) - 1)
        span = t[j] - t[i]
        a = 0.0 if span <= 0 else min(max((tau - t[i]) / span, 0.0), 1.0)
        if tau <= t[0]:
            i = j = 0
            a = 0.0
        m = np.eye(4)
        m[:3, :3] = Q.to_matrix(Q.slerp(rotations[i], rotations[j], a))
        m[:3, 3] = positions[i] + a * (positions[j] - positions[i])
        mats[k] = m
    return frames, mats, lens_out
