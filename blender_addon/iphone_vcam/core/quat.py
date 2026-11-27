# SPDX-License-Identifier: GPL-3.0-or-later
"""Quaternion helpers (numpy only, no bpy).

All quaternions here are numpy arrays in **(x, y, z, w)** order, the wire order.
`mathutils.Quaternion` uses (w, x, y, z): convert with
`transform.xyzw_to_wxyz` / `transform.wxyz_to_xyzw`.
"""

import math

import numpy as np

_EPS = 1e-12


def identity():
    return np.array([0.0, 0.0, 0.0, 1.0])


def normalize(q):
    """Unit quaternion. Raises ValueError for a (near) zero quaternion."""
    q = np.asarray(q, dtype=float)
    n = float(np.linalg.norm(q))
    if not math.isfinite(n) or n < _EPS:
        raise ValueError("cannot normalize a zero or non-finite quaternion")
    return q / n


def from_axis_angle(axis, angle):
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    s = math.sin(angle / 2.0)
    return np.array([axis[0] * s, axis[1] * s, axis[2] * s, math.cos(angle / 2.0)])


def multiply(a, b):
    """Hamilton product a * b (apply b first, then a)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.array([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ])


def conjugate(q):
    return np.array([-q[0], -q[1], -q[2], q[3]])


def angle_between(a, b):
    """Rotation angle (radians, 0..pi) between two unit quaternions."""
    d = abs(float(np.dot(normalize(a), normalize(b))))
    return 2.0 * math.acos(min(1.0, d))


def slerp(a, b, t):
    """Spherical interpolation from a (t=0) to b (t=1), always along the short path."""
    a = normalize(a)
    b = normalize(b)
    d = float(np.dot(a, b))
    if d < 0.0:  # q and -q are the same rotation: pick the closer one
        b = -b
        d = -d
    if d > 0.9995:  # nearly identical: lerp is accurate and avoids dividing by ~0
        return normalize(a + t * (b - a))
    theta = math.acos(d)
    s = math.sin(theta)
    return (math.sin((1.0 - t) * theta) / s) * a + (math.sin(t * theta) / s) * b


def to_matrix(q):
    """3x3 rotation matrix of a quaternion (normalised first)."""
    x, y, z, w = normalize(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def from_matrix(m):
    """Unit quaternion (x, y, z, w) with w >= 0 from a 3x3 rotation matrix."""
    m = np.asarray(m, dtype=float)[:3, :3]
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = [(m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s, 0.25 * s]
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        q = [0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s, (m[2, 1] - m[1, 2]) / s]
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        q = [(m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s, (m[0, 2] - m[2, 0]) / s]
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        q = [(m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s, (m[1, 0] - m[0, 1]) / s]
    q = normalize(q)
    return -q if q[3] < 0 else q
