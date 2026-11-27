# SPDX-License-Identifier: GPL-3.0-or-later
"""ARKit -> Blender frame conversion, recenter and scale (docs/COORDINATES.md)."""

import math

import numpy as np
import pytest

from iphone_vcam.core import quat as Q
from iphone_vcam.core import transform as T

ATOL = 1e-9


def rot_x(a):
    return T.rotation_matrix([1, 0, 0], a)


def rot_y(a):
    return T.rotation_matrix([0, 1, 0], a)


def rot_z(a):
    return T.rotation_matrix([0, 0, 1], a)


def forward(m):
    """World direction a camera matrix looks at (local -Z)."""
    return -m[:3, 2]


def right(m):
    return m[:3, 0]


def up(m):
    return m[:3, 1]


# --- The 6 mandatory cases -------------------------------------------------

def test_1_identity_looks_plus_y_horizon_flat():
    m = T.arkit_to_blender(np.eye(4))
    np.testing.assert_allclose(forward(m), [0, 1, 0], atol=ATOL)
    np.testing.assert_allclose(right(m), [1, 0, 0], atol=ATOL)
    np.testing.assert_allclose(up(m), [0, 0, 1], atol=ATOL)
    np.testing.assert_allclose(m[:3, 3], [0, 0, 0], atol=ATOL)


@pytest.mark.parametrize("ar, bl", [
    ([0, 1, 0], [0, 0, 1]),    # 2. raise the phone -> +Z
    ([0, 0, -1], [0, 1, 0]),   # 3. walk forward    -> +Y
    ([1, 0, 0], [1, 0, 0]),    # 4. step right      -> +X
], ids=["2_up", "3_forward", "4_right"])
def test_2_3_4_translations(ar, bl):
    m = T.arkit_pose_to_blender(ar, [0, 0, 0, 1])
    np.testing.assert_allclose(m[:3, 3], bl, atol=ATOL)
    # orientation unchanged by a pure translation
    np.testing.assert_allclose(m[:3, :3], T.arkit_to_blender(np.eye(4))[:3, :3], atol=ATOL)


def test_5_yaw_about_y_becomes_yaw_about_z_same_direction():
    yaw = math.radians(90)
    q_ar = Q.from_axis_angle([0, 1, 0], yaw)          # turn left in ARKit
    m = T.arkit_pose_to_blender([0, 0, 0], q_ar)
    base = T.arkit_to_blender(np.eye(4))
    np.testing.assert_allclose(m[:3, :3], rot_z(yaw)[:3, :3] @ base[:3, :3], atol=ATOL)
    np.testing.assert_allclose(forward(m), [-1, 0, 0], atol=ATOL)  # turned left from +Y
    assert math.isclose(T.yaw_of(m), yaw, abs_tol=ATOL)


def test_6_quaternion_order_roundtrip_is_lossless():
    q_xyzw = (0.1, -0.2, 0.3, 0.9273618495495703)
    wxyz = T.xyzw_to_wxyz(q_xyzw)
    assert wxyz == (q_xyzw[3], q_xyzw[0], q_xyzw[1], q_xyzw[2])
    assert T.wxyz_to_xyzw(wxyz) == q_xyzw


@pytest.mark.parametrize("seed", range(20))
def test_6b_quaternion_matrix_roundtrip(seed):
    rng = np.random.default_rng(seed)
    q = Q.normalize(rng.normal(size=4))
    back = Q.from_matrix(Q.to_matrix(q))
    assert abs(abs(float(np.dot(q, back))) - 1.0) < ATOL  # same rotation (q ~ -q)
    p = rng.normal(size=3)
    p2, q2 = T.matrix_to_pose(T.pose_matrix(p, q))
    np.testing.assert_allclose(p2, p, atol=ATOL)
    assert abs(abs(float(np.dot(q, q2))) - 1.0) < ATOL


# --- Extra checks on the conversion ---------------------------------------

def test_conversion_matrix_is_rotation_x_90():
    np.testing.assert_allclose(T.C_ARKIT_TO_BLENDER, rot_x(math.radians(90)), atol=ATOL)
    np.testing.assert_allclose(T.C_ARKIT_TO_BLENDER[:3, :3] @ [2, 3, 5], [2, -5, 3], atol=ATOL)


def test_pitch_up_in_arkit_tilts_blender_camera_up():
    q_ar = Q.from_axis_angle([1, 0, 0], math.radians(30))  # tilt up (camera looks toward +Y_ar)
    m = T.arkit_pose_to_blender([0, 0, 0], q_ar)
    f = forward(m)
    assert f[2] > 0.49 and f[1] > 0.86


def test_result_is_rigid():
    rng = np.random.default_rng(1)
    m = T.arkit_pose_to_blender(rng.normal(size=3), rng.normal(size=4))
    r = m[:3, :3]
    np.testing.assert_allclose(r @ r.T, np.eye(3), atol=ATOL)
    assert math.isclose(np.linalg.det(r), 1.0, abs_tol=ATOL)
    np.testing.assert_allclose(m[3], [0, 0, 0, 1], atol=ATOL)


def test_unnormalised_quaternion_is_normalised():
    a = T.arkit_pose_to_blender([0, 0, 0], [0, 0.5, 0, 0.5])
    b = T.arkit_pose_to_blender([0, 0, 0], Q.from_axis_angle([0, 1, 0], math.radians(90)))
    np.testing.assert_allclose(a, b, atol=ATOL)


# --- Yaw, recenter and scale ----------------------------------------------

def camera_bl(yaw_deg, pitch_deg=0.0, roll_deg=0.0, t=(0, 0, 0)):
    """Blender camera matrix: heading yaw (0 = +Y), pitch (+ = up), roll about view axis."""
    m = rot_z(math.radians(yaw_deg)) @ rot_x(math.radians(90 + pitch_deg)) @ rot_z(math.radians(roll_deg))
    m[:3, 3] = t
    return m


@pytest.mark.parametrize("yaw", [0, 30, 90, 179, -45, -120])
def test_yaw_of(yaw):
    assert math.isclose(T.yaw_of(camera_bl(yaw, pitch_deg=25, roll_deg=-10)), math.radians(yaw), abs_tol=1e-9)


@pytest.mark.parametrize("pitch", [-90, 90])
def test_yaw_of_looking_straight_down_or_up(pitch):
    assert math.isclose(T.yaw_of(camera_bl(40, pitch_deg=pitch)), math.radians(40), abs_tol=1e-6)


def test_origin_keeps_translation_and_yaw_only():
    cam = camera_bl(30, pitch_deg=-20, roll_deg=5, t=(1, 2, 1.5))
    o = T.origin_from_pose(cam)
    np.testing.assert_allclose(o[:3, 3], [1, 2, 1.5], atol=ATOL)
    np.testing.assert_allclose(o[:3, :3], rot_z(math.radians(30))[:3, :3], atol=ATOL)


def test_recenter_keeps_pitch_and_roll_and_zeroes_position_and_yaw():
    cam = camera_bl(30, pitch_deg=-20, roll_deg=5, t=(1, 2, 1.5))
    o = T.origin_from_pose(cam)
    rel = T.relative_pose(o, cam, scale=1.0)
    np.testing.assert_allclose(rel, camera_bl(0, pitch_deg=-20, roll_deg=5), atol=ATOL)


def test_recenter_has_no_visual_jump():
    """VCam_Origin placed at O, camera at rel: world pose equals the raw pose."""
    cam = camera_bl(-70, pitch_deg=10, roll_deg=-3, t=(-2, 0.5, 1.7))
    o = T.origin_from_pose(cam)
    np.testing.assert_allclose(o @ T.relative_pose(o, cam, scale=1.0), cam, atol=ATOL)


@pytest.mark.parametrize("scale", [0.1, 1.0, 10.0])
def test_scale_applies_to_translation_only(scale):
    start = camera_bl(90, t=(3, 3, 1.5))           # looking along -X
    o = T.origin_from_pose(start)
    moved = camera_bl(90, pitch_deg=15, t=(2, 3, 1.5))  # 1 m forward (world -X), tilted
    rel = T.relative_pose(o, moved, scale=scale)
    # In rig space "forward" is +Y.
    np.testing.assert_allclose(rel[:3, 3], [0, scale * 1.0, 0], atol=ATOL)
    np.testing.assert_allclose(rel[:3, :3], camera_bl(0, pitch_deg=15)[:3, :3], atol=ATOL)


def test_relative_pose_rejects_non_positive_scale():
    with pytest.raises(ValueError):
        T.relative_pose(np.eye(4), np.eye(4), scale=0.0)
