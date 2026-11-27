# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene settings shared by the panel and the phone (scene.iphone_vcam)."""

import bpy


def _is_camera(_self, obj):
    return obj.type == "CAMERA"


class VCamSettings(bpy.types.PropertyGroup):
    camera: bpy.props.PointerProperty(
        name="Camera", type=bpy.types.Object, poll=_is_camera,
        description="Camera driven by the iPhone (empty = scene camera)")
    scale: bpy.props.FloatProperty(
        name="Scale", default=1.0, min=0.01, max=100.0, soft_min=0.1, soft_max=10.0,
        description="Multiplies the phone's movement (0.1 = miniature, 10 = crane)")
    smooth: bpy.props.FloatProperty(
        name="Smoothing", default=0.15, min=0.0, max=1.0, subtype="FACTOR",
        description="Preview smoothing (raw data is kept for recording)")
    preview_delay_ms: bpy.props.IntProperty(
        name="Anti-stutter (ms)", default=40, min=0, max=300,
        description="Replay the live preview this late to absorb Wi-Fi bursts (smoother, adds latency). "
                    "0 = newest pose immediately. Recorded takes are not affected")
    video_color_management: bpy.props.BoolProperty(
        name="Video Color Management", default=True,
        description="Apply the scene's view transform to the iPhone video (turn off if it looks washed out)")
    video_overlays: bpy.props.BoolProperty(
        name="Video Overlays", default=False,
        description="Show the viewport overlays (grid, gizmos, light icons) in the iPhone video")


classes = (VCamSettings,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.iphone_vcam = bpy.props.PointerProperty(type=VCamSettings)


def unregister():
    del bpy.types.Scene.iphone_vcam
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
