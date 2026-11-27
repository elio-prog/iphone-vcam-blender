# SPDX-License-Identifier: GPL-3.0-or-later
"""core/session.py: pose -> rig-space camera matrix (recenter, scale, smoothing, freeze)."""

import math

import numpy as np
import pytest

from iphone_vcam.core import quat as Q
from iphone_vcam.core import transform as T
from iphone_vcam.core.session import TrackingSession
from iphone_vcam.net.protocol import Pose

DT = 1 / 60


class Phone:
    """Builds successive poses for one session."""

    def __init__(self, sid="s1"):
        self.sid = sid
        self.seq = 0

    def pose(self, p=(0, 1.5, 0), q=(0, 0, 0, 1), trk="normal"):
        self.seq += 1
        return Pose(self.sid, self.seq, 0.0, tuple(map(float, p)), tuple(map(float, q)), trk)


def yaw_q(deg):
    return tuple(Q.from_axis_angle([0, 1, 0], math.radians(deg)))


def test_first_pose_anchors_without_moving_origin():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    up = s.update(Phone().pose(p=(3, 1.5, -2), q=yaw_q(40)), 0.0)
    assert up.move_origin is False
    np.testing.assert_allclose(up.rel, T.arkit_to_blender(np.eye(4)) @ np.eye(4), atol=1e-9)


@pytest.mark.parametrize("scale", [0.5, 1.0, 2.0])
def test_dolly_forward_scaled(scale):
    s = TrackingSession(scale=scale, smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(p=(0, 1.5, 0)), 0.0)
    up = s.update(ph.pose(p=(0, 1.5, -1)), 1.0)
    np.testing.assert_allclose(up.rel[:3, 3], [0, scale, 0], atol=1e-9)


def test_forward_is_relative_to_heading_at_anchor():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(q=yaw_q(90)), 0.0)                 # phone facing ARKit -X
    up = s.update(ph.pose(p=(-1, 1.5, 0), q=yaw_q(90)), 1.0)  # walk 1 m that way
    np.testing.assert_allclose(up.rel[:3, 3], [0, 1, 0], atol=1e-9)


def test_recenter_request_moves_origin_once():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(), 0.0)
    s.update(ph.pose(p=(1, 1.5, -1)), 1.0)
    s.request_recenter()
    up = s.update(ph.pose(p=(1, 1.5, -1)), 2.0)
    assert up.move_origin is True
    np.testing.assert_allclose(up.rel[:3, 3], [0, 0, 0], atol=1e-9)
    assert s.update(ph.pose(p=(1, 1.5, -1)), 3.0).move_origin is False


def test_scale_change_reanchors_to_avoid_jump():
    s = TrackingSession(scale=1.0, smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(), 0.0)
    s.update(ph.pose(p=(0, 1.5, -2)), 1.0)
    s.set_scale(10.0)
    up = s.update(ph.pose(p=(0, 1.5, -2)), 2.0)
    assert up.move_origin is True
    np.testing.assert_allclose(up.rel[:3, 3], [0, 0, 0], atol=1e-9)
    up = s.update(ph.pose(p=(0, 1.5, -2.1)), 3.0)
    np.testing.assert_allclose(up.rel[:3, 3], [0, 1.0, 0], atol=1e-9)


def test_same_scale_does_not_reanchor():
    s = TrackingSession(scale=1.0, smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(), 0.0)
    s.set_scale(1.0)
    assert s.update(ph.pose(), 1.0).move_origin is False


def test_invalid_scale_rejected():
    with pytest.raises(ValueError):
        TrackingSession().set_scale(0)


@pytest.mark.parametrize("trk", ["limited", "notAvailable"])
def test_bad_tracking_freezes(trk):
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    s.update(ph.pose(), 0.0)
    assert s.update(ph.pose(p=(0, 1.5, -1), trk=trk), 1.0) is None
    assert s.tracking == trk
    up = s.update(ph.pose(p=(0, 1.5, -1)), 2.0)
    assert s.tracking == "normal" and up is not None


def test_reconnect_same_sid_keeps_anchor_new_sid_resets():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone("s1")
    s.update(ph.pose(), 0.0)
    s.on_connect("s1")  # Wi-Fi drop, same app session: ARKit world unchanged
    up = s.update(ph.pose(p=(0, 1.5, -1)), 1.0)
    np.testing.assert_allclose(up.rel[:3, 3], [0, 1, 0], atol=1e-9)
    s.on_connect("s2")  # app restarted: new ARKit world
    up = s.update(Phone("s2").pose(p=(5, 1.5, 5)), 2.0)
    np.testing.assert_allclose(up.rel[:3, 3], [0, 0, 0], atol=1e-9)
    assert up.move_origin is False


def test_smoothing_reduces_jitter():
    rng = np.random.default_rng(0)

    def jitter_std(smooth):
        s = TrackingSession(smooth=smooth)
        s.on_connect("s1")
        ph = Phone()
        ys = []
        for i in range(300):
            p = (0.0, 1.5, 0.0) + 0.003 * rng.normal(size=3)
            ys.append(s.update(ph.pose(p=p), i * DT).rel[:3, 3])
        return np.std(np.array(ys[60:]))

    assert jitter_std(0.5) < 0.5 * jitter_std(0.0)


# --- Tracking glitch guard (ARKit divergence / relocalisation jumps) -------------

def feed(s, ph, positions, t0=0.0, dt=DT):
    """Send poses at the given ARKit positions; returns the list of updates."""
    return [s.update(ph.pose(p=p), t0 + i * dt) for i, p in enumerate(positions)]


def test_teleport_freezes_then_reanchors_without_jump():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    ups = feed(s, ph, [(0, 1.5, -0.01 * i) for i in range(10)])
    before = ups[-1].rel.copy()
    far = (600.0, -800.0, 640.0)  # ARKit diverged: > 1 km away in one frame
    ups = feed(s, ph, [far] * (TrackingSession.SETTLE_POSES - 1), t0=10 * DT)
    assert all(u is None for u in ups)
    assert s.frozen_reason == "glitch" and s.glitches == 1
    assert s.last_jump_m > 1000
    up = s.update(ph.pose(p=far), 40 * DT)  # stable long enough: re-anchor
    assert up is not None and up.move_origin is True and up.reanchored_after_glitch
    np.testing.assert_allclose(up.rel[:3, 3], [0, 0, 0], atol=1e-9)
    up = s.update(ph.pose(p=(600.0, -800.0, 639.0)), 2.0)  # then 1 m forward (1.3 s later) works again
    np.testing.assert_allclose(up.rel[:3, 3], [0, 1, 0], atol=1e-9)
    assert s.frozen_reason is None
    del before


def test_continuous_divergence_stays_frozen():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    feed(s, ph, [(0, 1.5, 0)] * 5)
    drifting = [(0, 1.5, -100.0 * i * DT * 60) for i in range(1, 60)]  # 100 m per frame
    assert all(u is None for u in feed(s, ph, drifting, t0=5 * DT))


def test_fast_but_real_motion_is_not_a_glitch():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    ups = feed(s, ph, [(0, 1.5, -5.0 * i * DT) for i in range(60)])  # 5 m/s run
    assert all(u is not None for u in ups) and s.glitches == 0


def test_bursty_network_is_not_a_glitch():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    # 6 poses arrive within 1 ms, then nothing for 100 ms (iOS Wi-Fi power save)
    t = 0.0
    for burst in range(10):
        for k in range(6):
            i = burst * 6 + k
            assert s.update(ph.pose(p=(0, 1.5, -1.5 * i * DT)), t + 0.0002 * k) is not None
        t += 0.1
    assert s.glitches == 0


def test_jump_after_tracking_loss_is_caught():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    ph = Phone()
    feed(s, ph, [(0, 1.5, 0)] * 5)
    for i in range(120):  # 2 s of limited tracking
        s.update(ph.pose(p=(0, 1.5, 0), trk="limited"), (5 + i) * DT)
    assert s.update(ph.pose(p=(40.0, 1.5, 0)), 130 * DT) is None  # relocalised 40 m away
    assert s.frozen_reason == "glitch"


def test_absurd_position_is_rejected_even_first():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    assert s.update(Phone().pose(p=(1e6, 0, 0)), 0.0) is None
    assert s.frozen_reason == "glitch"


def test_pitch_and_roll_are_kept():
    s = TrackingSession(smooth=0.0)
    s.on_connect("s1")
    q = Q.multiply(Q.from_axis_angle([0, 1, 0], math.radians(30)), Q.from_axis_angle([1, 0, 0], math.radians(20)))
    up = s.update(Phone().pose(q=tuple(q)), 0.0)
    view = -up.rel[:3, 2]
    assert math.isclose(math.degrees(math.asin(view[2])), 20.0, abs_tol=1e-6)  # still looking 20 deg up
    assert math.isclose(T.yaw_of(up.rel), 0.0, abs_tol=1e-9)                   # yaw absorbed by the anchor
