# SPDX-License-Identifier: GPL-3.0-or-later
"""The one and only ARKit -> Blender frame conversion, plus recenter and scale.

Pure numpy (no bpy, no mathutils) so it runs under pytest and inside Blender.
Matrices are 4x4 numpy arrays, camera -> world. Turning one into a
`mathutils.Matrix` is `Matrix(m.tolist())`: no axis change there.
See docs/COORDINATES.md.
"""

import math

import numpy as np

from . import quat as Q


def rotation_matrix(axis, angle):
    """4x4 rotation of `angle` radians about `axis`."""
    m = np.eye(4)
    m[:3, :3] = Q.to_matrix(Q.from_axis_angle(axis, angle))
    return m


# ARKit world (Y-up) -> Blender world (Z-up): +90 deg about X, (x, y, z) -> (x, -z, y).
C_ARKIT_TO_BLENDER = np.array([
    [1.0, 0.0, 0.0, 0.0],
    [0.0, 0.0, -1.0, 0.0],
    [0.0, 1.0, 0.0, 0.0],
    [0.0, 0.0, 0.0, 1.0],
])

# Interface orientation correction. v0: app locked to landscapeRight -> identity.
R_UI = np.eye(4)


# --- Quaternion order (wire is x,y,z,w; mathutils is w,x,y,z) --------------

def xyzw_to_wxyz(q):
    x, y, z, w = q
    return (w, x, y, z)


def wxyz_to_xyzw(q):
    w, x, y, z = q
    return (x, y, z, w)


# --- Pose <-> matrix --------------------------------------------------------

def pose_matrix(p, q_xyzw):
    """4x4 matrix from a position and an (x, y, z, w) quaternion."""
    m = np.eye(4)
    m[:3, :3] = Q.to_matrix(q_xyzw)
    m[:3, 3] = np.asarray(p, dtype=float)
    return m


def matrix_to_pose(m):
    """(position array, (x, y, z, w) quaternion array with w >= 0) from a 4x4 matrix."""
    m = np.asarray(m, dtype=float)
    return m[:3, 3].copy(), Q.from_matrix(m[:3, :3])


# --- The conversion ---------------------------------------------------------

def arkit_to_blender(m_arkit):
    """ARKit camera->world matrix -> Blender camera->world matrix."""
    return C_ARKIT_TO_BLENDER @ np.asarray(m_arkit, dtype=float) @ R_UI


def arkit_pose_to_blender(p, q_xyzw):
    """Convenience: raw wire pose (ARKit frame) -> Blender 4x4 matrix."""
    return arkit_to_blender(pose_matrix(p, q_xyzw))


# --- Recenter and scale -----------------------------------------------------

_DEGENERATE = 1e-6


def yaw_of(m):
    """Heading of a Blender camera matrix, radians.

    0 when looking along +Y, positive counter-clockwise seen from above.
    Looking straight down/up, the camera's up vector gives the heading.
    """
    m = np.asarray(m, dtype=float)
    f = -m[:3, 2]  # view direction (local -Z)
    if math.hypot(f[0], f[1]) < _DEGENERATE:
        u = m[:3, 1]  # camera up: points "forward" when looking down, "backward" when looking up
        f = u if f[2] < 0 else -u
    return math.atan2(-f[0], f[1])


def origin_from_pose(m_blender):
    """Rig origin O for a recenter: the pose reduced to translation + yaw."""
    o = rotation_matrix([0, 0, 1], yaw_of(m_blender))
    o[:3, 3] = np.asarray(m_blender, dtype=float)[:3, 3]
    return o


def relative_pose(origin, m_blender, scale=1.0):
    """Camera matrix in rig space: O^-1 @ pose, translation multiplied by `scale`."""
    if not scale > 0:
        raise ValueError("scale must be > 0")
    rel = np.linalg.inv(np.asarray(origin, dtype=float)) @ np.asarray(m_blender, dtype=float)
    rel[:3, 3] *= scale
    return rel
