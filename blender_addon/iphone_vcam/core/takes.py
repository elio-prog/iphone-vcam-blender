# SPDX-License-Identifier: GPL-3.0-or-later
"""Takes as Blender Actions (bpy, main thread only).

One Action per take, named VCam_Take_001, ...:
- an OBJECT slot keys the camera's location + rotation at every scene frame,
- a CAMERA slot keys the focal length,
- the raw samples live on the Action as ID properties ("vcam_take"), so the take
  can be re-baked with another smoothing / scale.
Works with slotted Actions (Blender 4.4+) and legacy Actions (4.2-4.3).
"""

import re

import bpy
import numpy as np
from mathutils import Matrix

from .recorder import TakeData, bake_frames

TAKE_PREFIX = "VCam_Take_"
RAW_KEY = "vcam_take"
SLOT_OBJECT = "Camera"
SLOT_LENS = "Lens"


def to_np(m):
    return np.array([list(row) for row in m], dtype=float)


# --- Listing / naming ------------------------------------------------------------------

def is_take(action):
    return action is not None and RAW_KEY in action.keys()


def list_takes():
    return sorted((a for a in bpy.data.actions if is_take(a)), key=lambda a: a.name)


def next_take_name():
    numbers = [int(m.group(1)) for a in bpy.data.actions
               if (m := re.fullmatch(re.escape(TAKE_PREFIX) + r"(\d+)", a.name))]
    return f"{TAKE_PREFIX}{max(numbers, default=0) + 1:03d}"


def take_data(action):
    return TakeData.from_dict({k: (list(v) if hasattr(v, "__len__") and not isinstance(v, str) else v)
                               for k, v in action[RAW_KEY].items()})


# --- F-curve writing (slotted and legacy Actions) ------------------------------------

def _channelbag(action, id_type, slot_name):
    """F-curve container for one slot; returns (container, slot or None)."""
    if not hasattr(action, "slots"):  # Blender < 4.4: one flat list
        return action.fcurves, None
    slot = next((s for s in action.slots if s.target_id_type == id_type and s.name_display == slot_name), None)
    if slot is None:
        slot = action.slots.new(id_type=id_type, name=slot_name)
    layer = action.layers[0] if len(action.layers) else action.layers.new("Layer")
    strip = layer.strips[0] if len(layer.strips) else layer.strips.new(type="KEYFRAME")
    return strip.channelbag(slot, ensure=True).fcurves, slot


def _write_curve(fcurves, data_path, index, frames, values):
    old = fcurves.find(data_path, index=index)
    if old is not None:
        fcurves.remove(old)
    fc = fcurves.new(data_path, index=index)
    fc.keyframe_points.add(len(frames))
    co = np.empty(2 * len(frames))
    co[0::2] = frames
    co[1::2] = values
    fc.keyframe_points.foreach_set("co", co.tolist())
    fc.keyframe_points.foreach_set("interpolation", [bpy.types.Keyframe.bl_rna.properties["interpolation"]
                                                     .enum_items["LINEAR"].value] * len(frames))
    fc.update()
    return fc


def _assign(id_block, action, slot):
    if id_block.animation_data is None:
        id_block.animation_data_create()
    id_block.animation_data.action = action
    if slot is not None:
        id_block.animation_data.action_slot = slot


# --- Bake ----------------------------------------------------------------------------------

def rig_to_basis(cam, origin):
    """Matrix M such that camera.matrix_basis = M @ rel (rel = camera in VCam_Origin space)."""
    origin_world = to_np(origin.matrix_world)
    if cam.parent is None:
        return origin_world
    parent = to_np(cam.parent.matrix_world) @ to_np(cam.matrix_parent_inverse)
    return np.linalg.inv(parent) @ origin_world


def write_take(action, cam, origin, data, scale=None, smooth=None):
    """(Re)write the F-curves of `action` from raw take data. Returns the number of frames."""
    frames, rels, lens = bake_frames(data, scale=scale, smooth=smooth)
    if len(frames) == 0:
        return 0
    basis_of = rig_to_basis(cam, origin)
    mode = cam.rotation_mode
    locs = np.empty((len(frames), 3))
    rots = np.empty((len(frames), 4 if mode == "QUATERNION" else 3))
    prev_euler = None
    prev_quat = None
    for k, rel in enumerate(rels):
        m = Matrix((basis_of @ rel).tolist())
        loc, rot, _scale = m.decompose()
        locs[k] = loc
        if mode == "QUATERNION":
            if prev_quat is not None and rot.dot(prev_quat) < 0:
                rot.negate()
            rots[k] = rot
            prev_quat = rot
        elif mode == "AXIS_ANGLE":
            raise RuntimeError("axis-angle cameras are not supported: use an Euler or quaternion rotation mode")
        else:
            # Euler compatibility: never jump by +-180 deg between frames.
            e = rot.to_euler(mode, prev_euler) if prev_euler is not None else rot.to_euler(mode)
            rots[k] = e
            prev_euler = e

    obj_curves, obj_slot = _channelbag(action, "OBJECT", SLOT_OBJECT)
    rot_path = "rotation_quaternion" if mode == "QUATERNION" else "rotation_euler"
    for other in ("rotation_quaternion", "rotation_euler"):
        if other != rot_path:
            for i in range(4):
                old = obj_curves.find(other, index=i)
                if old is not None:
                    obj_curves.remove(old)
    for i in range(3):
        _write_curve(obj_curves, "location", i, frames, locs[:, i])
    for i in range(rots.shape[1]):
        _write_curve(obj_curves, rot_path, i, frames, rots[:, i])

    lens_curves, lens_slot = _channelbag(action, "CAMERA", SLOT_LENS)
    if lens_slot is None:  # legacy Actions cannot hold object + camera data curves together
        lens_action = bpy.data.actions.get(action.name + "_Lens") or bpy.data.actions.new(action.name + "_Lens")
        lens_action.use_fake_user = True
        lens_curves = lens_action.fcurves
    _write_curve(lens_curves, "lens", 0, frames, lens)
    action["vcam_frames"] = [int(frames[0]), int(frames[-1])]
    return len(frames)


def create_take(cam, origin, data, name=None):
    """New Action for a finished take. Not assigned: the camera stays live."""
    if name is None or bpy.data.actions.get(name) is not None:
        name = next_take_name()
    action = bpy.data.actions.new(name)
    action.use_fake_user = True  # never lost on save, even when not assigned
    try:
        action[RAW_KEY] = data.to_dict()
        write_take(action, cam, origin, data)
    except Exception:
        bpy.data.actions.remove(action)  # no half-written take
        raise
    return action


def rebake(action, cam, origin, smooth=None, scale=None):
    """Recompute a take's curves from its raw samples with new settings."""
    data = take_data(action)
    if smooth is not None:
        data.smooth = float(smooth)
    if scale is not None:
        data.scale = float(scale)
    n = write_take(action, cam, origin, data)
    raw = action[RAW_KEY]
    raw["smooth"] = data.smooth
    raw["scale"] = data.scale
    return n


def assign_take(action, cam):
    """Play a take on the camera (review). Live tracking pauses for that camera."""
    if hasattr(action, "slots"):
        obj_slot = next((s for s in action.slots if s.target_id_type == "OBJECT"), None)
        lens_slot = next((s for s in action.slots if s.target_id_type == "CAMERA"), None)
        _assign(cam, action, obj_slot)
        if lens_slot is not None:
            _assign(cam.data, action, lens_slot)
    else:
        _assign(cam, action, None)
        lens_action = bpy.data.actions.get(action.name + "_Lens")
        if lens_action is not None:
            _assign(cam.data, lens_action, None)


def clear_animation(cam):
    """Detach any Action from the camera (object + lens) so it can be driven live."""
    for id_block in (cam, cam.data):
        if id_block.animation_data is not None:
            id_block.animation_data.action = None


def has_animation(cam):
    return any(b.animation_data is not None and b.animation_data.action is not None for b in (cam, cam.data))
