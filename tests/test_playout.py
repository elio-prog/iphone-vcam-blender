# SPDX-License-Identifier: GPL-3.0-or-later
"""core/playout.py: preview jitter buffer (poses replayed at capture time - delay)."""

import math

import numpy as np
import pytest

from iphone_vcam.core import quat as Q
from iphone_vcam.core.playout import PlayoutBuffer
from iphone_vcam.net.protocol import Pose


def pose(seq, ts, z=0.0, yaw_deg=0.0, trk="normal"):
    q = tuple(Q.from_axis_angle([0, 1, 0], math.radians(yaw_deg)))
    return Pose("s", seq, ts, (0.0, 1.5, z), q, trk)


def test_empty_returns_none():
    assert PlayoutBuffer(0.04).sample(10.0) is None


def test_interpolates_between_bracketing_poses():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(1, 1.000, z=0.0, yaw_deg=0), 1.000)
    buf.push(pose(2, 1.020, z=-0.2, yaw_deg=20), 1.020)
    out = buf.sample(1.050)  # target capture time 1.010: halfway
    assert out.p == pytest.approx((0.0, 1.5, -0.1))
    assert Q.angle_between(out.q, Q.from_axis_angle([0, 1, 0], math.radians(10))) < 1e-9
    assert out.ts == pytest.approx(1.010)
    assert out.seq == 1  # the older bracket: honest latency for the video
    assert buf.late == 0


def test_holds_newest_when_late_and_counts_it():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(1, 1.000, z=-1.0), 1.0)
    out = buf.sample(2.0)
    assert out.p[2] == -1.0 and out.seq == 1
    assert buf.late == 1


def test_clamps_before_oldest():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(5, 3.0, z=-0.5), 3.0)
    buf.push(pose(6, 3.1, z=-0.6), 3.1)
    assert buf.sample(3.0).p[2] == -0.5


def test_unsynced_timestamps_use_arrival_time():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(1, 0.0, z=0.0), 5.00)
    buf.push(pose(2, 0.0, z=-0.2), 5.02)
    assert buf.sample(5.05).p[2] == pytest.approx(-0.1)


def test_out_of_order_or_duplicate_capture_time_is_dropped():
    buf = PlayoutBuffer(delay=0.0)
    buf.push(pose(1, 1.0, z=0.0), 1.0)
    buf.push(pose(3, 1.2, z=-0.2), 1.2)
    buf.push(pose(2, 1.1, z=-9.0), 1.21)  # arrived late, older than the newest: ignored
    buf.push(pose(4, 1.2, z=-9.0), 1.22)  # same capture time: ignored
    assert len(buf) == 2


def test_limited_tracking_wins_in_interpolation():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(1, 1.00, z=0.0), 1.00)
    buf.push(pose(2, 1.02, z=-0.2, trk="limited"), 1.02)
    assert buf.sample(1.05).trk == "limited"


def test_old_samples_are_pruned():
    buf = PlayoutBuffer(delay=0.04, window=0.5)
    for i in range(600):
        buf.push(pose(i, i / 60), i / 60)
        buf.sample(i / 60)
    assert len(buf) < 60


def test_clear():
    buf = PlayoutBuffer(delay=0.04)
    buf.push(pose(1, 1.0), 1.0)
    buf.clear()
    assert buf.sample(2.0) is None and len(buf) == 0


def simulate(delay, burst=0.1, seconds=4.0, tick_hz=80.0):
    """Phone walks at 1 m/s, poses arrive in Wi-Fi bursts; returns camera z per tick."""
    captures = np.arange(0, seconds, 1 / 60)
    arrivals = np.ceil(captures / burst) * burst + 0.005  # released every `burst` s
    buf = PlayoutBuffer(delay=delay)
    zs, k = [], 0
    for now in np.arange(0.5, seconds, 1 / tick_hz):
        while k < len(captures) and arrivals[k] <= now:
            buf.push(pose(k, captures[k], z=-captures[k]), arrivals[k])
            k += 1
        zs.append(buf.sample(now).p[2])
    return np.array(zs)


def test_buffer_turns_bursty_arrivals_into_smooth_motion():
    raw = np.abs(np.diff(simulate(delay=0.0)))
    smooth = np.abs(np.diff(simulate(delay=0.12)))
    # newest-wins: the camera stalls then jumps ~0.1 m; buffered: steady 1/80 m per tick
    assert raw.max() > 0.08 and (raw < 1e-9).mean() > 0.5
    assert smooth.max() < 0.02 and (smooth < 1e-9).mean() < 0.05


def test_set_delay_is_clamped():
    buf = PlayoutBuffer()
    buf.delay = -1
    assert buf.delay == 0.0
    buf.delay = 5
    assert buf.delay == PlayoutBuffer.MAX_DELAY
