# SPDX-License-Identifier: GPL-3.0-or-later
"""Add-on preferences: network ports."""

import bpy

from .net import protocol as proto


class VCamPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    bind_address: bpy.props.StringProperty(
        name="Listen on", default="0.0.0.0",
        description="0.0.0.0 = all network interfaces (Wi-Fi, Ethernet, USB)")
    control_port: bpy.props.IntProperty(name="Control port (TCP)", default=proto.DEFAULT_CONTROL_PORT,
                                        min=1024, max=65535)
    pose_port: bpy.props.IntProperty(name="Pose port (UDP)", default=proto.DEFAULT_POSE_PORT,
                                     min=1024, max=65535)
    video_port: bpy.props.IntProperty(name="Video port (TCP)", default=proto.DEFAULT_VIDEO_PORT,
                                      min=1024, max=65535)
    usb: bpy.props.BoolProperty(
        name="USB cable", default=True,
        description="Also connect to an iPhone plugged in by cable (works without Wi-Fi, steadier)")

    bonjour: bpy.props.BoolProperty(
        name="Bonjour (Wi-Fi discovery)", default=True,
        description="Announce Blender on the local network so the app finds it without typing the IP")

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "bind_address")
        col.prop(self, "control_port")
        col.prop(self, "pose_port")
        col.prop(self, "video_port")
        col.prop(self, "usb")
        col.prop(self, "bonjour")
        col.label(text="Restart the server (Stop / Start) after changing ports.")


def register():
    bpy.utils.register_class(VCamPreferences)


def unregister():
    bpy.utils.unregister_class(VCamPreferences)
