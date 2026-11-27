# SPDX-License-Identifier: GPL-3.0-or-later
"""Preview jitter buffer (no bpy).

Wi-Fi delivers the 60 Hz poses in bursts (measured on device: gaps up to 190 ms).
"Newest wins" then makes the camera stall and jump. For the live preview only,
this buffer replays the poses at their ARKit capture time minus a small constant
delay, interpolating between the two poses that bracket that instant.

Deliberate exception to the project's "newest wins, no pose queue" rule:
this is a short time window used for interpolation, not a queue. Delay 0 gives
back plain newest-wins. Recording never goes through it (takes use capture times).
"""

import bisect

import numpy as np

from . import quat as Q
from ..net.protocol import Pose


class PlayoutBuffer:
    MAX_DELAY = 0.3  # s

    def __init__(self, delay=0.04, window=0.5):
        self._delay = 0.0
        self.delay = delay
        self.window = float(window)
        self._t = []      # capture times, strictly increasing
        self._poses = []
        self.late = 0     # samples where the target was newer than every pose (held)
        self.samples = 0

    @property
    def delay(self):
        return self._delay

    @delay.setter
    def delay(self, seconds):
        self._delay = min(max(float(seconds), 0.0), self.MAX_DELAY)

    def __len__(self):
        return len(self._t)

    def clear(self):
        self._t.clear()
        self._poses.clear()

    @staticmethod
    def capture_time(pose, arrival):
        """Host-clock capture time: the synced ARKit timestamp, else the arrival time."""
        return pose.ts if pose.ts > 0 else arrival

    def push(self, pose, arrival):
        t = self.capture_time(pose, arrival)
        if self._t and t <= self._t[-1]:
            return  # out of order or duplicate: already past it
        self._t.append(t)
        self._poses.append(pose)

    def sample(self, now):
        """Pose to show at `now` (host clock), or None if nothing was received yet."""
        if not self._t:
            return None
        self.samples += 1
        target = now - self._delay
        self._prune(target)
        t, poses = self._t, self._poses
        if target >= t[-1]:
            if self._delay > 0:
                self.late += 1
            return poses[-1]
        if target <= t[0]:
            return poses[0]
        i = bisect.bisect_right(t, target) - 1
        a, b = poses[i], poses[i + 1]
        if a.trk != "normal" or b.trk != "normal":
            return a if a.trk != "normal" else b
        alpha = (target - t[i]) / (t[i + 1] - t[i])
        p = np.asarray(a.p) + alpha * (np.asarray(b.p) - np.asarray(a.p))
        q = Q.slerp(a.q, b.q, alpha)
        return Pose(a.sid, a.seq, target, tuple(float(v) for v in p), tuple(float(v) for v in q), "normal")

    def _prune(self, target):
        """Forget poses older than the window, always keeping the bracket around `target`."""
        cut = bisect.bisect_left(self._t, target - self.window)
        cut = min(cut, max(0, bisect.bisect_right(self._t, target) - 1), len(self._t) - 1)
        if cut > 0:
            del self._t[:cut]
            del self._poses[:cut]
