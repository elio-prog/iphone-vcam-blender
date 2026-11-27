# SPDX-License-Identifier: GPL-3.0-or-later
"""core/recorder.py: raw take buffer -> per-frame camera matrices (no bpy)."""

import math

import numpy as np
import pytest

from iphone_vcam.core import quat as Q
from iphone_vcam.core import transform as T
from iphone_vcam.core.recorder import TakeData, TakeRecorder, bake_frames

RATE = 60.0


def dolly_take(seconds=10.0, fps=24.0, frame_start=1, t0=1000.0, scale=1.0, smooth=0.0, jitter=0.0, seed=0):
    """Phone walks 1 m forward (ARKit -Z) over `seconds`, sampled at 60 Hz."""
    rng = np.random.default_rng(seed)
    first_p = (0.0, 1.5, 0.0)
    anchor = T.origin_from_pose(T.arkit_pose_to_blender(first_p, Q.identity()))
    rec = TakeRecorder(anchor=anchor, scale=scale, smooth=smooth, fps=fps, frame_start=frame_start,
                       t0=t0, camera="Camera")
    n = int(seconds * RATE)
    for i in range(n + 1):
        t = i / RATE
        p = np.array([0.0, 1.5, -t / seconds]) + jitter * rng.normal(size=3)
        rec.add(t0 + t, p, Q.identity(), 24.0 + t)  # lens zooms 1 mm/s
    return rec.stop(t0 + seconds)


def test_ten_seconds_at_24fps_gives_240_keys_plus_minus_one():
    frames, mats, lens = bake_frames(dolly_take(10.0, fps=24.0))
    assert abs(len(frames) - 240) <= 1
    assert frames[0] == 1 and list(frames) == list(range(frames[0], frames[0] + len(frames)))
    assert mats.shape == (len(frames), 4, 4) and lens.shape == (len(frames),)


@pytest.mark.parametrize("fps", [24.0, 25.0, 30.0, 60.0, 23.976])
def test_frame_count_follows_scene_fps(fps):
    frames, _, _ = bake_frames(dolly_take(4.0, fps=fps))
    assert abs(len(frames) - 4.0 * fps) <= 1


def test_dolly_end_position_and_rebake_with_other_scale():
    take = dolly_take(5.0)
    _, mats, _ = bake_frames(take)
    np.testing.assert_allclose(mats[0][:3, 3], [0, 0, 0], atol=1e-9)
    np.testing.assert_allclose(mats[-1][:3, 3], [0, 1.0, 0], atol=1e-3)
    _, mats2, _ = bake_frames(take, scale=3.0)
    np.testing.assert_allclose(mats2[-1][:3, 3], [0, 3.0, 0], atol=3e-3)


def test_values_are_interpolated_at_frame_times():
    anchor = np.eye(4)
    rec = TakeRecorder(anchor=anchor, scale=1.0, smooth=0.0, fps=10.0, frame_start=0, t0=0.0)
    rec.add(0.0, (0, 0, 0), Q.identity(), 20.0)
    rec.add(1.0, (0, 0, -1), Q.from_axis_angle([0, 1, 0], math.radians(90)), 40.0)
    take = rec.stop(1.0)
    frames, mats, lens = bake_frames(take)
    assert list(frames) == list(range(0, 11))
    mid = mats[5]
    expected = T.relative_pose(anchor, T.arkit_pose_to_blender([0, 0, -0.5],
                                                               Q.from_axis_angle([0, 1, 0], math.radians(45))))
    np.testing.assert_allclose(mid, expected, atol=1e-9)
    assert lens[5] == pytest.approx(30.0)


def test_lens_is_keyed():
    _, _, lens = bake_frames(dolly_take(2.0, fps=24.0))
    assert lens[0] == pytest.approx(24.0)
    assert lens[-1] == pytest.approx(26.0, abs=0.05)


def test_times_before_first_and_after_last_sample_are_clamped():
    rec = TakeRecorder(anchor=np.eye(4), scale=1.0, smooth=0.0, fps=10.0, frame_start=0, t0=0.0)
    rec.add(0.35, (1, 2, 3), Q.identity(), 50.0)
    rec.add(0.55, (1, 2, 3), Q.identity(), 50.0)
    frames, mats, _ = bake_frames(rec.stop(1.0))
    assert len(frames) == 11
    for m in mats:
        np.testing.assert_allclose(m[:3, 3], T.arkit_pose_to_blender((1, 2, 3), Q.identity())[:3, 3], atol=1e-9)


def test_rebake_smoothing_reduces_jitter_and_zero_is_raw():
    take = dolly_take(5.0, jitter=0.004, seed=1)
    _, raw, _ = bake_frames(take, smooth=0.0)
    _, smooth, _ = bake_frames(take, smooth=0.6)

    def roughness(mats):
        xs = np.array([m[:3, 3] for m in mats])
        return np.abs(np.diff(xs, n=2, axis=0)).mean()

    assert roughness(smooth) < 0.5 * roughness(raw)
    _, default, _ = bake_frames(take)  # take was recorded with smooth=0
    np.testing.assert_allclose(default, raw)


def test_rotation_is_continuous_through_full_turn():
    rec = TakeRecorder(anchor=np.eye(4), scale=1.0, smooth=0.0, fps=24.0, frame_start=1, t0=0.0)
    for i in range(241):
        t = i / 60
        rec.add(t, (0, 0, 0), Q.from_axis_angle([0, 1, 0], 2 * math.pi * t / 4.0), 35.0)
    _, mats, _ = bake_frames(rec.stop(4.0))
    for a, b in zip(mats, mats[1:]):
        step = Q.angle_between(Q.from_matrix(a[:3, :3]), Q.from_matrix(b[:3, :3]))
        assert math.degrees(step) < 5  # 360 deg / 96 frames = 3.75 deg per frame


def test_dict_roundtrip_is_lossless():
    take = dolly_take(1.0, jitter=0.001)
    again = TakeData.from_dict(take.to_dict())
    for name in ("t", "p", "q", "lens", "anchor"):
        np.testing.assert_array_equal(getattr(again, name), getattr(take, name))
    for name in ("scale", "smooth", "fps", "frame_start", "t0", "t_end", "camera"):
        assert getattr(again, name) == getattr(take, name)


def test_dict_is_flat_numbers_for_blender_id_properties():
    d = dolly_take(0.5).to_dict()
    for key, value in d.items():
        assert isinstance(value, (int, float, str, list)), key
        if isinstance(value, list):
            assert all(isinstance(v, float) for v in value), key


def test_empty_take_bakes_nothing():
    rec = TakeRecorder(anchor=np.eye(4), scale=1.0, smooth=0.0, fps=24.0, frame_start=1, t0=0.0)
    frames, mats, lens = bake_frames(rec.stop(2.0))
    assert len(frames) == 0 and mats.shape == (0, 4, 4) and lens.shape == (0,)


def test_out_of_order_and_duplicate_samples_are_tolerated():
    rec = TakeRecorder(anchor=np.eye(4), scale=1.0, smooth=0.0, fps=10.0, frame_start=0, t0=0.0)
    for t, z in [(0.0, 0.0), (0.5, -0.5), (0.5, -0.5), (0.25, -0.25), (1.0, -1.0)]:
        rec.add(t, (0, 0, z), Q.identity(), 35.0)
    _, mats, _ = bake_frames(rec.stop(1.0))
    ys = [m[1, 3] for m in mats]
    assert all(b >= a - 1e-12 for a, b in zip(ys, ys[1:]))
    assert ys[-1] == pytest.approx(1.0)


def test_invalid_rebake_scale():
    with pytest.raises(ValueError):
        bake_frames(dolly_take(1.0), scale=0.0)
