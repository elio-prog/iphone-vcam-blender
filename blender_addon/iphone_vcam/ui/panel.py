# SPDX-License-Identifier: GPL-3.0-or-later
"""N-panel tab "iPhone VCam" and its operators."""

import bpy

from ..core import qrcode, runtime, takes
from ..net import protocol as proto
from ..net.usb_bridge import describe as describe_usb

_previews = None        # bpy.utils.previews collection holding the QR code icon
_qr_url = None          # link currently drawn in that icon
_ENCODER_LABELS = {"h264_videotoolbox": "VideoToolbox", "h264_nvenc": "NVIDIA", "h264_amf": "AMD",
                   "h264_qsv": "Intel", "libx264": "CPU"}

ADDON_ID = __package__.rsplit(".", 1)[0]


def addon_prefs(context):
    addon = context.preferences.addons.get(ADDON_ID)
    return addon.preferences if addon else None


class IPHONE_VCAM_OT_start(bpy.types.Operator):
    bl_idname = "iphone_vcam.start"
    bl_label = "Start"
    bl_description = "Start listening for the iPhone"

    def execute(self, context):
        prefs = addon_prefs(context)
        kwargs = {}
        if prefs is not None:
            kwargs = dict(host=prefs.bind_address, control_port=prefs.control_port,
                          pose_port=prefs.pose_port, video_port=prefs.video_port, usb=prefs.usb,
                          bonjour=prefs.bonjour)
        else:
            kwargs = dict(usb=True, bonjour=True)
        try:
            runtime.start(context.scene, **kwargs)
        except OSError as exc:
            self.report({"ERROR"}, f"Cannot open network ports: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class IPHONE_VCAM_OT_stop(bpy.types.Operator):
    bl_idname = "iphone_vcam.stop"
    bl_label = "Stop"
    bl_description = "Stop listening and release the network ports"

    def execute(self, context):
        runtime.stop()
        return {"FINISHED"}


class IPHONE_VCAM_OT_recenter(bpy.types.Operator):
    bl_idname = "iphone_vcam.recenter"
    bl_label = "Recenter"
    bl_description = "Make the phone's current spot the camera's current spot"

    @classmethod
    def poll(cls, context):
        rt = runtime.get()
        return rt is not None and rt.client is not None

    def execute(self, context):
        runtime.get().session.request_recenter()
        return {"FINISHED"}


def _target_camera(context):
    settings = context.scene.iphone_vcam
    cam = settings.camera or context.scene.camera
    return cam if cam is not None and cam.type == "CAMERA" else None


def _take_camera(context, action):
    """Camera a take was recorded on (if still there), else the current target camera."""
    name = action[takes.RAW_KEY].get("camera", "") if takes.is_take(action) else ""
    cam = context.scene.objects.get(name) if name else None
    return cam if cam is not None and cam.type == "CAMERA" else _target_camera(context)


class IPHONE_VCAM_OT_review_take(bpy.types.Operator):
    bl_idname = "iphone_vcam.review_take"
    bl_label = "Review Take"
    bl_description = "Put this take on its camera (live tracking pauses for that camera)"
    bl_options = {"REGISTER", "UNDO"}

    take: bpy.props.StringProperty()

    def execute(self, context):
        action = bpy.data.actions.get(self.take)
        cam = _take_camera(context, action) if action else None
        if action is None or cam is None:
            self.report({"ERROR"}, "Take or camera not found")
            return {"CANCELLED"}
        takes.assign_take(action, cam)
        frames = action.get("vcam_frames")
        if frames:
            context.scene.frame_set(int(frames[0]))
        return {"FINISHED"}


class IPHONE_VCAM_OT_rebake_take(bpy.types.Operator):
    bl_idname = "iphone_vcam.rebake_take"
    bl_label = "Re-bake Take"
    bl_description = "Recompute this take from its raw tracking data with another smoothing or scale"
    bl_options = {"REGISTER", "UNDO"}

    take: bpy.props.StringProperty()
    smooth: bpy.props.FloatProperty(name="Smoothing", min=0.0, max=1.0, subtype="FACTOR")
    scale: bpy.props.FloatProperty(name="Scale", min=0.01, max=100.0, soft_min=0.1, soft_max=10.0)

    def invoke(self, context, event):
        action = bpy.data.actions.get(self.take)
        if not takes.is_take(action):
            self.report({"ERROR"}, "Not a VCam take")
            return {"CANCELLED"}
        raw = action[takes.RAW_KEY]
        self.smooth = raw["smooth"]
        self.scale = raw["scale"]
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        action = bpy.data.actions.get(self.take)
        cam = _take_camera(context, action) if action else None
        origin = bpy.data.objects.get(runtime.ORIGIN_NAME)
        if not takes.is_take(action) or cam is None or origin is None:
            self.report({"ERROR"}, "Take, camera or VCam_Origin not found")
            return {"CANCELLED"}
        n = takes.rebake(action, cam, origin, smooth=self.smooth, scale=self.scale)
        self.report({"INFO"}, f"{action.name}: {n} frames re-baked")
        return {"FINISHED"}


class IPHONE_VCAM_OT_go_live(bpy.types.Operator):
    bl_idname = "iphone_vcam.go_live"
    bl_label = "Live"
    bl_description = "Remove the animation from the camera so the iPhone drives it again (takes are kept)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        cam = _target_camera(context)
        if cam is None:
            return {"CANCELLED"}
        takes.clear_animation(cam)
        return {"FINISHED"}


class IPHONE_VCAM_OT_diagnostic(bpy.types.Operator):
    bl_idname = "iphone_vcam.diagnostic"
    bl_label = "Diagnostic (10 s)"
    bl_description = "Measure for 10 s where stutter comes from (network or Blender). Move the iPhone meanwhile"

    @classmethod
    def poll(cls, context):
        rt = runtime.get()
        return rt is not None and rt.client is not None and not rt.diagnostic_running

    def execute(self, context):
        runtime.get().start_diagnostic(10.0)
        return {"FINISHED"}


class IPHONE_VCAM_PT_main(bpy.types.Panel):
    bl_label = "iPhone VCam"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "iPhone VCam"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.iphone_vcam
        rt = runtime.get()

        if rt is None:
            layout.operator(IPHONE_VCAM_OT_start.bl_idname, icon="PLAY")
        else:
            layout.operator(IPHONE_VCAM_OT_stop.bl_idname, icon="PAUSE")
            box = layout.box()
            box.label(text=f"This computer: {rt.local_ip}", icon="WORLD")
            box.label(text=f"Ports: control {rt.control_port}, pose {rt.pose_rx.port}")
            if rt.usb is not None:
                box.label(text=describe_usb(rt.usb.state),
                          icon="LINKED" if rt.usb.connected else "UNLINKED")
            if rt.client:
                via = "USB" if rt.via_usb else rt.client["ip"]
                box.label(text=f"{rt.client['device'] or 'iPhone'} ({via})", icon="CHECKMARK")
                trk = rt.session.tracking
                box.label(text=f"Tracking: {trk}", icon="CHECKMARK" if trk == "normal" else "ERROR")
                if rt.session.frozen_reason == "glitch":
                    box.label(text=f"ARKit jumped {rt.session.last_jump_m:.0f} m: camera frozen, waiting",
                              icon="ERROR")
                elif rt.session.glitches:
                    box.label(text=f"Tracking jumps ignored: {rt.session.glitches} "
                                   f"(last {rt.session.last_jump_m:.1f} m)", icon="INFO")
                st = rt.stats
                fmt = f" · {rt.pose_rx.last_format}" if rt.pose_rx.last_format else ""
                box.label(text=f"Poses: {st['received_per_s']:.0f}/s received · {st['poses_per_s']:.0f}/s applied{fmt}")
                box.label(text=f"Blender loop: {st['ticks_per_s']:.0f} Hz · tick {st['tick_avg_ms']:.2f} ms")
                if rt.via_usb:
                    box.label(text="Anti-stutter off over USB (poses arrive evenly)")
                elif context.scene.iphone_vcam.preview_delay_ms > 0:
                    box.label(text=f"Anti-stutter: poses late {st['late_pct']:.0f}% of the time "
                                   f"(raise the delay if high)")
                if rt.recording:
                    box.label(text=f"REC  {rt._take_name}", icon="REC")
            else:
                box.label(text="Waiting for the iPhone…", icon="TIME")
            v = rt.video
            if v.has_viewers:
                st = rt.stats
                box.label(text=f"Video: {rt.stream['w']}x{rt.stream['h']} · {st['video_fps']:.0f} fps "
                               f"· {v.viewer_count} viewer(s)", icon="CAMERA_DATA")
                codec = v.codec_for(rt.client["ip"]).upper() if rt.client else "JPEG"
                if codec == "H264" and v.stats.get("h264", {}).get("encoder"):
                    codec = f"H264 ({_ENCODER_LABELS.get(v.stats['h264']['encoder'], v.stats['h264']['encoder'])})"
                box.label(text=f"{codec} · {st['video_mbps']:.1f} Mbit/s · render {st['render_ms']:.1f} ms "
                               f"· encode {v.stats['encode_ms']:.1f} ms · send {v.stats['send_ms']:.1f} ms")
            if v.h264_error:
                box.label(text=f"H.264 off, JPEG used: {v.h264_error}", icon="ERROR")
            if v.last_error:
                box.label(text=v.last_error, icon="ERROR")
            if rt.last_error:
                box.label(text=rt.last_error, icon="ERROR")
            if rt.diagnostic_running:
                box.label(text=f"Diagnostic… {rt.diagnostic_remaining():.0f} s: move the iPhone", icon="TIME")
            else:
                box.operator(IPHONE_VCAM_OT_diagnostic.bl_idname, icon="VIEWZOOM")
            if rt.last_diag:
                for line in rt.last_diag["verdict"]:
                    box.label(text=line, icon="INFO")
                box.label(text=f"Details: {runtime.DIAG_PATH}")

        col = layout.column()
        col.prop(settings, "camera")
        col.prop(settings, "scale")
        col.prop(settings, "smooth")
        col.prop(settings, "preview_delay_ms")
        col.prop(settings, "video_color_management")
        col.prop(settings, "video_overlays")
        cam = settings.camera or context.scene.camera
        if cam is not None and cam.type == "CAMERA":
            col.prop(cam.data, "lens", text="Focal Length")
        layout.operator(IPHONE_VCAM_OT_recenter.bl_idname, icon="PIVOT_CURSOR")

        cam = _target_camera(context)
        if cam is not None and takes.has_animation(cam):
            box = layout.box()
            action = (cam.animation_data.action if cam.animation_data and cam.animation_data.action
                      else cam.data.animation_data.action)
            box.label(text=f"Camera plays {action.name}", icon="PLAY")
            box.label(text="Live tracking is paused for it.")
            box.operator(IPHONE_VCAM_OT_go_live.bl_idname, icon="REC")


def _qr_icon(url):
    """Icon id of the QR code for `url` (regenerated only when the link changes)."""
    global _qr_url
    preview = _previews.get("qr") or _previews.new("qr")
    if url != _qr_url:
        size, pixels = qrcode.to_pixels(qrcode.encode(url), module_px=6)
        preview.image_size = (size, size)
        preview.image_pixels_float = pixels
        _qr_url = url
    return preview.icon_id


class IPHONE_VCAM_PT_connect(bpy.types.Panel):
    bl_label = "Connect over Wi-Fi"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "iPhone VCam"
    bl_parent_id = "IPHONE_VCAM_PT_main"

    @classmethod
    def poll(cls, context):
        return runtime.get() is not None

    def draw(self, context):
        layout = self.layout
        rt = runtime.get()
        if rt.bonjour is not None and rt.bonjour.running:
            layout.label(text=f"Bonjour: the app finds “{rt.bonjour.name}” by itself", icon="CHECKMARK")
        elif rt.bonjour is not None:
            layout.label(text=rt.bonjour.error or "Bonjour stopped", icon="ERROR")
        url = proto.connect_url(rt.local_ip, rt.control_port)
        layout.label(text="Or scan with the iPhone Camera app:")
        if _previews is not None:
            layout.template_icon(icon_value=_qr_icon(url), scale=9.0)
        layout.label(text=url)


class IPHONE_VCAM_PT_takes(bpy.types.Panel):
    bl_label = "Takes"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "iPhone VCam"
    bl_parent_id = "IPHONE_VCAM_PT_main"

    def draw(self, context):
        layout = self.layout
        all_takes = takes.list_takes()
        if not all_takes:
            layout.label(text="No take yet: press REC on the iPhone")
            return
        cam = _target_camera(context)
        current = cam.animation_data.action if cam and cam.animation_data else None
        for action in reversed(all_takes[-15:]):
            row = layout.row(align=True)
            frames = action.get("vcam_frames")
            label = f"{action.name}  ({frames[0]}–{frames[1]})" if frames else action.name
            row.label(text=label, icon="CHECKMARK" if action == current else "SEQUENCE")
            op = row.operator(IPHONE_VCAM_OT_review_take.bl_idname, text="", icon="PLAY")
            op.take = action.name
            op = row.operator(IPHONE_VCAM_OT_rebake_take.bl_idname, text="", icon="FILE_REFRESH")
            op.take = action.name


classes = (IPHONE_VCAM_OT_start, IPHONE_VCAM_OT_stop, IPHONE_VCAM_OT_recenter, IPHONE_VCAM_OT_review_take,
           IPHONE_VCAM_OT_rebake_take, IPHONE_VCAM_OT_go_live, IPHONE_VCAM_OT_diagnostic, IPHONE_VCAM_PT_main, IPHONE_VCAM_PT_connect, IPHONE_VCAM_PT_takes)


def register():
    global _previews, _qr_url
    import bpy.utils.previews
    _previews, _qr_url = bpy.utils.previews.new(), None
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    global _previews
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    if _previews is not None:
        bpy.utils.previews.remove(_previews)
        _previews = None
