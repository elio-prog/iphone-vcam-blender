# Coordinate frames

The **only** place that converts axes is `blender_addon/iphone_vcam/core/transform.py`.
Its behaviour is pinned by `tests/test_transform.py` (pure Python, numpy) and
cross-checked against Blender's `mathutils` by `tests/blender/test_addon_headless.py`.

## Frames

| | World | Camera local |
|---|---|---|
| **ARKit** | right-handed, **Y-up**, metres | landscape, home button / notch on the **right** (`landscapeRight`): +X right, +Y up, looks along **−Z** |
| **Blender** | right-handed, **Z-up**, metres | camera object: +X right, +Y up, looks along **−Z** |

The camera local frames are identical; only the world changes.
`ARFrame.camera.transform` is a camera → world matrix.

**How to hold the phone.** Apple defines the ARKit camera +X axis "along the long
axis of the device, from the front-facing camera toward the Home button", i.e.
toward the **bottom edge**. So "landscapeRight" (`UIInterfaceOrientation.landscapeRight`)
means: **bottom edge (Home button / charging port) on the right, front camera /
Dynamic Island on the left**, back camera facing the scene. The app is locked to
this orientation, so the UI is only upright when held this way. To confirm on a
device: raise the phone → Blender camera goes up; turn left → it pans left.

## Conversion

```
C    = rotation of +90° about X            # ARKit world (Y-up) -> Blender world (Z-up)
                                           # (x, y, z) -> (x, -z, y)
R_UI = identity                            # v0: app locked to landscapeRight

M_blender = C @ M_arkit @ R_UI
```

**v0 decision: the iOS app is locked to landscapeRight**, so `R_UI` is the identity.
If portrait is ever needed: `R_UI = Rotation(±90°, Z)`, sign to validate on device.

Quaternions travel as **(x, y, z, w)** on the wire. `mathutils.Quaternion` takes
**(w, x, y, z)**. Use `transform.xyzw_to_wxyz()` / `wxyz_to_xyzw()`; never reorder by hand.

Internally the add-on uses numpy 4×4 matrices; turning one into a
`mathutils.Matrix` is just `Matrix(m.tolist())`, no axis change.

## Mandatory test cases (`tests/test_transform.py`)

1. ARKit identity pose → Blender camera looking **+Y**, horizon flat (camera +X = world +X, camera up = world +Z).
2. ARKit translation **+Y** (raise the phone) → Blender **+Z**.
3. ARKit translation **−Z** (walk forward) → Blender **+Y**.
4. ARKit translation **+X** → Blender **+X**.
5. ARKit yaw of 90° about +Y → rotation of 90° about +Z in Blender, same direction (turning left).
6. Quaternion round trip (x,y,z,w) ↔ (w,x,y,z) is lossless; quaternion ↔ matrix round trip within 1e-9.

## Rig, recenter and scale

- The driven camera is a child of an empty **`VCam_Origin`** that the user moves to
  place the "set".
- **Recenter** (no visual jump):
  - `O` = current converted Blender pose **reduced to translation + yaw** (rotation
    about Z). Pitch and roll stay physical so the horizon remains true.
    (`transform.origin_from_pose`)
  - `VCam_Origin` is moved to the camera's current position + yaw.
  - Then for every pose: `rel = O⁻¹ @ pose_bl`, `rel.translation *= scale`,
    `camera.matrix_basis = rel` (`transform.relative_pose`).
- **Yaw** of a camera = heading of its view direction projected on the XY plane;
  0 when looking along +Y, positive counter-clockwise seen from above
  (`transform.yaw_of`). When looking straight up or down, the camera's up vector
  gives the heading instead.
- **Scale** applies to translation only (×0.1 miniature, ×10 crane).
- If the chosen camera already has a parent other than `VCam_Origin`, compute in
  world space then convert back to local (no forced reparenting).
