# SPDX-License-Identifier: GPL-3.0-or-later
"""One-Euro position filter, slerp rotation smoother, smooth slider mapping."""

import math

import numpy as np
import pytest

from iphone_vcam.core import filters as F
from iphone_vcam.core import quat as Q

RATE = 60.0
DT = 1.0 / RATE


def run(filt, xs):
    return np.array([filt(x, i * DT) for i, x in enumerate(xs)])


# --- One-Euro ---------------------------------------------------------------

def test_one_euro_first_sample_passes_through():
    f = F.OneEuroFilter(min_cutoff=1.0, beta=0.5)
    np.testing.assert_allclose(f([1, 2, 3], 0.0), [1, 2, 3])


def test_one_euro_constant_input_stays_constant():
    f = F.OneEuroFilter(min_cutoff=0.5, beta=1.0)
    out = run(f, [np.array([0.3, 1.2, -4.0])] * 120)
    np.testing.assert_allclose(out[-1], [0.3, 1.2, -4.0], atol=1e-12)


def test_one_euro_reduces_jitter_at_rest():
    rng = np.random.default_rng(0)
    noisy = 0.002 * rng.normal(size=(600, 3))  # 2 mm jitter, phone held still
    out = run(F.OneEuroFilter(min_cutoff=1.0, beta=0.5), noisy)
    assert out[60:].std(axis=0).max() < 0.25 * noisy[60:].std(axis=0).min()


def test_one_euro_beta_reduces_lag_when_moving():
    xs = [np.array([i * DT * 1.0, 0, 0]) for i in range(120)]  # 1 m/s dolly
    lag_slow = xs[-1][0] - run(F.OneEuroFilter(min_cutoff=0.5, beta=0.0), xs)[-1][0]
    lag_fast = xs[-1][0] - run(F.OneEuroFilter(min_cutoff=0.5, beta=2.0), xs)[-1][0]
    assert lag_slow > 0 and lag_fast < 0.3 * lag_slow


def test_one_euro_non_increasing_time_returns_previous():
    f = F.OneEuroFilter(min_cutoff=1.0, beta=0.0)
    a = f([0, 0, 0], 1.0)
    b = f([1, 1, 1], 1.0)   # same timestamp
    c = f([1, 1, 1], 0.5)   # time went backwards
    np.testing.assert_allclose(a, b)
    np.testing.assert_allclose(a, c)


def test_one_euro_reset():
    f = F.OneEuroFilter(min_cutoff=0.1, beta=0.0)
    f([0, 0, 0], 0.0)
    f([5, 5, 5], DT)
    f.reset()
    np.testing.assert_allclose(f([9, 9, 9], 2 * DT), [9, 9, 9])


def test_one_euro_output_is_a_copy():
    f = F.OneEuroFilter()
    x = np.array([1.0, 2.0, 3.0])
    y = f(x, 0.0)
    y[0] = 99
    assert f([1.0, 2.0, 3.0], DT)[0] == pytest.approx(1.0)


# --- Slerp and rotation smoothing ------------------------------------------

def test_slerp_endpoints_and_midpoint():
    a = Q.identity()
    b = Q.from_axis_angle([0, 0, 1], math.radians(90))
    np.testing.assert_allclose(Q.slerp(a, b, 0.0), a, atol=1e-12)
    np.testing.assert_allclose(Q.slerp(a, b, 1.0), b, atol=1e-12)
    np.testing.assert_allclose(Q.slerp(a, b, 0.5), Q.from_axis_angle([0, 0, 1], math.radians(45)), atol=1e-12)


def test_slerp_takes_short_path_across_hemispheres():
    a = Q.from_axis_angle([0, 1, 0], math.radians(10))
    b = -Q.from_axis_angle([0, 1, 0], math.radians(20))  # same rotation as +20 deg, other hemisphere
    mid = Q.slerp(a, b, 0.5)
    assert math.degrees(Q.angle_between(mid, Q.from_axis_angle([0, 1, 0], math.radians(15)))) < 1e-6


def test_slerp_nearly_identical_is_stable():
    a = Q.identity()
    b = Q.from_axis_angle([1, 0, 0], 1e-12)
    out = Q.slerp(a, b, 0.5)
    assert np.all(np.isfinite(out)) and math.isclose(np.linalg.norm(out), 1.0)


def test_rotation_smoother_converges_and_stays_unit():
    target = Q.from_axis_angle([0, 0, 1], math.radians(60))
    rs = F.RotationSmoother(time_constant=0.05)
    rs(Q.identity(), 0.0)
    out = None
    for i in range(1, 60):
        out = rs(target, i * DT)
        assert math.isclose(np.linalg.norm(out), 1.0, abs_tol=1e-12)
    assert math.degrees(Q.angle_between(out, target)) < 0.1


def test_rotation_smoother_lags_behind_a_jump():
    rs = F.RotationSmoother(time_constant=0.1)
    rs(Q.identity(), 0.0)
    target = Q.from_axis_angle([0, 0, 1], math.radians(90))
    first = rs(target, DT)
    angle = math.degrees(Q.angle_between(first, Q.identity()))
    assert 0 < angle < 30


def test_rotation_smoother_zero_time_constant_is_passthrough():
    rs = F.RotationSmoother(time_constant=0.0)
    rs(Q.identity(), 0.0)
    target = Q.from_axis_angle([1, 0, 0], 1.0)
    np.testing.assert_allclose(rs(target, DT), target, atol=1e-12)


# --- Pose smoother driven by the "smooth" slider ----------------------------

def test_smooth_zero_is_passthrough():
    ps = F.PoseSmoother(smooth=0.0)
    rng = np.random.default_rng(3)
    for i in range(10):
        p, q = rng.normal(size=3), Q.normalize(rng.normal(size=4))
        p2, q2 = ps(p, q, i * DT)
        np.testing.assert_allclose(p2, p)
        assert abs(abs(np.dot(q2, q)) - 1) < 1e-12


def test_more_smooth_means_more_smoothing():
    rng = np.random.default_rng(4)
    noisy = 0.003 * rng.normal(size=(300, 3))
    stds = []
    for s in (0.1, 0.5, 0.9):
        ps = F.PoseSmoother(smooth=s)
        out = np.array([ps(p, Q.identity(), i * DT)[0] for i, p in enumerate(noisy)])
        stds.append(out[60:].std())
    assert stds[0] > stds[1] > stds[2]


@pytest.mark.parametrize("s", [-0.5, 1.5])
def test_smooth_is_clamped(s):
    params = F.params_from_smooth(s)
    clamped = F.params_from_smooth(min(max(s, 0.0), 1.0))
    assert params == clamped


def test_set_smooth_takes_effect_without_jump():
    ps = F.PoseSmoother(smooth=0.5)
    ps([1, 1, 1], Q.identity(), 0.0)
    ps.set_smooth(0.9)
    p, _ = ps([1, 1, 1], Q.identity(), DT)
    np.testing.assert_allclose(p, [1, 1, 1], atol=1e-12)
