# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread runtime: the only place that touches the scene for live tracking.

A `bpy.app.timers` tick drains network events, applies the newest pose to the
camera (through VCam_Origin), handles phone commands and sends `state` back.
Network work happens in net/ threads, which never import bpy.
"""

import collections
import os
import tempfile
import time
import traceback

import bpy
import numpy as np
from mathutils import Matrix

from ..net import protocol as proto
from ..net.bonjour import BonjourAdvertiser
from ..net.control import ControlServer
from ..net.netinfo import local_ip
from ..net.pose_rx import PoseReceiver
from ..net.usb_bridge import UsbBridge
from ..net.video_tx import VideoServer
from . import diagnostics, takes
from . import transform as T
from .playout import PlayoutBuffer
from .recorder import TakeRecorder
from .session import TrackingSession

ORIGIN_NAME = "VCam_Origin"
TICK_INTERVAL = 1.0 / 120.0
STATE_PERIOD = 0.2        # state sent at least 5x/s
SCENE_INFO_PERIOD = 0.5   # camera list / fps refresh for 'welcome'
REDRAW_PERIOD = 0.25      # panel refresh
LENS_RANGE = (1.0, 5000.0)
STREAM_LIMITS = {"w": (64, 1920), "h": (64, 1080), "fps": (1, 60), "quality": (10, 95)}
DEFAULT_STREAM = {"w": 960, "h": 540, "fps": 30.0, "quality": 70}
GLITCH_PATH = os.path.join(tempfile.gettempdir(), "iphone_vcam_glitch.json")
DIAG_PATH = os.path.join(tempfile.gettempdir(), "iphone_vcam_diagnostic.json")
POSE_STALE_AFTER = 1.0   # s without poses -> tracking shown as notAvailable


# --- Matrix helpers ---------------------------------------------------------------

def to_np(m):
    return np.array([list(row) for row in m], dtype=float)


def to_mu(a):
    return Matrix(a.tolist())


# --- Scene helpers ----------------------------------------------------------------

def scene_cameras(scene):
    return sorted(o.name for o in scene.objects if o.type == "CAMERA")


def target_camera(scene):
    settings = scene.iphone_vcam
    cam = settings.camera or scene.camera
    return cam if cam is not None and cam.type == "CAMERA" else None


def scene_fps(scene):
    return scene.render.fps / scene.render.fps_base


def is_playing():
    wm = bpy.context.window_manager
    return any(w.screen is not None and w.screen.is_animation_playing for w in wm.windows) if wm else False


def _run_in_window(fn):
    wm = bpy.context.window_manager
    for win in (wm.windows if wm else []):
        with bpy.context.temp_override(window=win, screen=win.screen):
            return fn()
    raise RuntimeError("no Blender window available")


def ensure_rig(scene, cam):
    """Create VCam_Origin if needed and parent the camera to it (keeping its place).

    A camera that already has another parent is left alone (driven in world space).
    """
    origin = bpy.data.objects.get(ORIGIN_NAME)
    if origin is None:
        origin = bpy.data.objects.new(ORIGIN_NAME, None)
        origin.empty_display_type = "ARROWS"
        origin.empty_display_size = 0.5
        scene.collection.objects.link(origin)
        origin.matrix_world = to_mu(T.origin_from_pose(to_np(cam.matrix_world)))
    elif scene.objects.get(ORIGIN_NAME) is None:
        scene.collection.objects.link(origin)
    if cam.parent is None:
        world = to_np(cam.matrix_world)
        origin_world = to_np(origin.matrix_world)
        cam.parent = origin
        cam.matrix_parent_inverse = Matrix.Identity(4)
        cam.matrix_basis = to_mu(np.linalg.inv(origin_world) @ world)
    return origin


def _is_identity(m):
    return np.allclose(to_np(m), np.eye(4), atol=1e-9)


# --- Runtime ----------------------------------------------------------------------

class Runtime:
    def __init__(self, host="0.0.0.0", control_port=proto.DEFAULT_CONTROL_PORT,
                 pose_port=proto.DEFAULT_POSE_PORT, video_port=proto.DEFAULT_VIDEO_PORT, usb=False,
                 usbmux_socket=None, bonjour=False):
        self.pose_rx = PoseReceiver(host, pose_port)
        self.bonjour = None         # BonjourAdvertiser when Wi-Fi discovery is enabled
        self._bonjour_wanted = bonjour
        self.usb = None             # UsbBridge when the cable transport is enabled
        self._usb_wanted = usb
        self._usbmux_socket = usbmux_socket
        self.video = VideoServer(host, video_port)
        self.renderer = None        # OffscreenRenderer, created on first frame (needs a GPU context)
        self.stream = dict(DEFAULT_STREAM)
        self.control = None
        self._host = host
        self._control_port = control_port
        self._video_port = video_port
        self.session = TrackingSession()
        self.client = None          # info dict of the connected phone
        self.client_id = None
        self.recording = False
        self.recorder = None        # TakeRecorder while a take is running
        self.last_take = None       # name of the last baked take
        self._take_name = None      # name of the take being recorded
        self.live_paused = None     # name of the Action that blocks live drive, if any
        self._saved_sync_mode = None
        self._live_world = None     # camera world matrix set by the last live pose (np 4x4)
        self._last_pose_seq = 0
        self._next_frame = 0.0
        self.last_error = ""
        self.local_ip = "127.0.0.1"
        self.log = collections.deque(maxlen=20)
        self.stats = {"poses_applied": 0, "poses_per_s": 0.0, "tick_avg_ms": 0.0, "tick_max_ms": 0.0,
                      "pose_tick_avg_ms": 0.0, "ticks": 0, "frames_rendered": 0, "render_ms": 0.0,
                      "video_fps": 0.0, "video_mbps": 0.0, "received_per_s": 0.0, "ticks_per_s": 0.0, "late_pct": 0.0}
        self._rate_f0 = 0
        self._rate_b0 = 0
        self._rate_r0 = 0
        self._rate_k0 = 0
        self.playout = PlayoutBuffer()
        self._last_sample_key = None
        self._raw_history = collections.deque(maxlen=300)  # last raw poses, dumped on a glitch
        self._glitches_seen = 0
        self._diag = None           # running timing diagnostic
        self.last_diag = None       # last diagnostic report (dict)
        self._tick_times = collections.deque(maxlen=240)
        self._pose_tick_times = collections.deque(maxlen=240)
        self._last_rel = None
        self._last_cam_name = None
        self._last_state = None
        self._last_state_time = 0.0
        self._last_info_time = 0.0
        self._last_redraw = 0.0
        self._rate_t0 = time.perf_counter()
        self._rate_n0 = 0

    # -- lifecycle --

    def start(self, scene):
        self.pose_rx.start()
        try:
            self.video.start()
            self.control = ControlServer(self._host, self._control_port, self.pose_rx.port, self.video.port,
                                         on_hello=lambda info: self.video.set_allowed_ips({info["ip"], "127.0.0.1"}))
            self._refresh_scene_info(scene, force=True)
            self.control.start()
        except Exception:
            self.video.stop()
            self.pose_rx.stop()
            raise
        self.session.set_scale(scene.iphone_vcam.scale)
        self.session.set_smooth(scene.iphone_vcam.smooth)
        self.local_ip = local_ip()
        if self._usb_wanted:
            kwargs = {"socket_path": self._usbmux_socket} if self._usbmux_socket else {}
            self.usb = UsbBridge(self.control.port, self.pose_rx.port, self.video.port, **kwargs)
            self.usb.start()
        if self._bonjour_wanted:
            self.bonjour = BonjourAdvertiser(self.control.port, self.local_ip)
            self.bonjour.start()
        self._log(f"listening: control {self.control.port}, pose {self.pose_rx.port}, video {self.video.port}")

    def stop(self):
        if self.recording:
            try:
                self._set_recording(False)
            except Exception as exc:  # never block Stop
                self._log(f"bake failed on stop: {exc}")
        if self.bonjour is not None:
            self.bonjour.stop()
            self.bonjour = None
        if self.usb is not None:
            self.usb.stop()
            self.usb = None
        if self.control is not None:
            self.control.stop()
        self.video.stop()
        self.pose_rx.stop()
        if self.renderer is not None:
            self.renderer.free()
            self.renderer = None
        self.client = None

    @property
    def via_usb(self):
        """The connected phone comes through the USB bridge."""
        return (self.client is not None and self.client.get("ip") == "127.0.0.1"
                and self.usb is not None and self.usb.connected)

    @property
    def control_port(self):
        return self.control.port if self.control else None

    def _log(self, text):
        self.log.append(f"{time.strftime('%H:%M:%S')} {text}")
        print(f"[iPhone VCam] {text}")

    # -- tick --

    def tick(self):
        t0 = time.perf_counter()
        applied = False
        try:
            scene = bpy.context.scene
            settings = scene.iphone_vcam
            self._drain_events(scene, settings)
            if settings.scale != self.session.scale:
                if self.recording:  # the anchor and scale are fixed for the whole take
                    settings.scale = self.session.scale
                else:
                    self.session.set_scale(settings.scale)
            if abs(settings.smooth - self.session.smooth) > 1e-9:
                self.session.set_smooth(settings.smooth)
            item = self.pose_rx.latest()
            fresh = self.pose_rx.drain()
            if self.client is not None:
                self._ingest(scene, fresh)
            # Over the USB cable poses arrive evenly (jitter p95 ~3 ms): no buffer, no added latency.
            self.playout.delay = 0.0 if self.via_usb else settings.preview_delay_ms / 1000.0
            stale = t0 - self.pose_rx.stats["last_time"] > POSE_STALE_AFTER
            if self.client is not None and stale:
                self.session.tracking = "notAvailable"  # app in background, ARKit paused...
            elif self.client is not None and self.playout.delay > 0:
                # Preview replayed at capture time - delay: smooth despite Wi-Fi bursts.
                sample = self.playout.sample(t0)
                key = (sample.seq, sample.ts) if sample is not None else None
                if sample is not None and key != self._last_sample_key:
                    self._last_sample_key = key
                    applied = self._apply_pose(scene, sample, sample.ts)
            elif item is not None and self.client is not None:
                applied = self._apply_pose(scene, *item)  # newest wins
            self._maybe_render(scene, settings)
            self._send_state(scene, settings)
            self._refresh_scene_info(scene)
            self._update_rates()
            self._redraw_panels()
        except Exception as exc:  # never let the timer die silently
            msg = f"{type(exc).__name__}: {exc}"
            if msg != self.last_error:
                self._log(msg)
                traceback.print_exc()
            self.last_error = msg
        if self._diag is not None:
            self._diag_step(t0, applied)
        dt = (time.perf_counter() - t0) * 1000.0
        self._tick_times.append(dt)
        if applied:
            self._pose_tick_times.append(dt)
        st = self.stats
        st["ticks"] += 1
        st["tick_avg_ms"] = sum(self._tick_times) / len(self._tick_times)
        st["tick_max_ms"] = max(self._tick_times)
        if self._pose_tick_times:
            st["pose_tick_avg_ms"] = sum(self._pose_tick_times) / len(self._pose_tick_times)
        return TICK_INTERVAL

    # -- events and commands --

    def _drain_events(self, scene, settings):
        events = self.control.events
        for _ in range(100):  # bounded: never stall the UI
            try:
                ev = events.get_nowait()
            except Exception:  # queue.Empty
                return
            if ev.kind == "connected":
                self.client, self.client_id = ev.data, ev.client_id
                self.pose_rx.set_session(ev.data["ip"], ev.data["sid"])
                self.session.on_connect(ev.data["sid"])
                self.playout.clear()
                self._last_sample_key = None
                self._last_state = None
                self._log(f"phone connected: {ev.data['device'] or '?'} ({ev.data['ip']})")
            elif ev.kind == "disconnected":
                if ev.client_id != self.client_id:
                    continue
                self.client = self.client_id = None
                self.pose_rx.set_session(None, None)
                self.session.on_disconnect()
                if self.recording:
                    self._set_recording(False, scene)
                self._log("phone disconnected: camera frozen, waiting for reconnection")
            elif ev.kind == "command" and ev.client_id == self.client_id:
                try:
                    self._handle_command(scene, settings, ev.data)
                except Exception as exc:  # report to the phone, keep going
                    self.control.send(proto.msg_error(f"{ev.data['cmd']}: {exc}"))
                    self._log(f"command {ev.data['cmd']} failed: {exc}")

    def _handle_command(self, scene, settings, msg):
        cmd = msg["cmd"]
        if self.recording and (cmd == "recenter" or cmd == "select_camera" or (cmd == "set" and "scale" in msg)):
            raise RuntimeError("impossible pendant une prise : arrête l'enregistrement d'abord")
        if cmd == "recenter":
            self.session.request_recenter()
        elif cmd == "record":
            self._set_recording(msg["on"], scene)
        elif cmd == "set":
            if "lens_mm" in msg:
                cam = target_camera(scene)
                if cam is None:
                    raise RuntimeError("no camera")
                cam.data.lens = min(max(float(msg["lens_mm"]), LENS_RANGE[0]), LENS_RANGE[1])
            if "scale" in msg:
                settings.scale = float(msg["scale"])
            if "smooth" in msg:
                settings.smooth = float(msg["smooth"])
        elif cmd == "transport":
            action = msg["action"]
            if action == "scrub":
                scene.frame_set(msg["frame"])
            elif action == "play" and not is_playing():
                _run_in_window(lambda: bpy.ops.screen.animation_play())
            elif action == "pause" and is_playing():
                _run_in_window(lambda: bpy.ops.screen.animation_cancel(restore_frame=False))
        elif cmd == "select_camera":
            obj = scene.objects.get(msg["name"])
            if obj is None or obj.type != "CAMERA":
                raise RuntimeError(f"camera {msg['name']!r} not found")
            settings.camera = obj
        elif cmd == "stream":
            for key, (lo, hi) in STREAM_LIMITS.items():
                if key in msg:
                    self.stream[key] = type(DEFAULT_STREAM[key])(min(max(msg[key], lo), hi))
            self.video.quality = self.stream["quality"]
            self.video.fps = self.stream["fps"]
            if self.client is not None:
                self.video.set_codec(self.client["ip"], msg.get("codec", "jpeg"))
            self._next_frame = 0.0

    def _set_recording(self, on, scene=None):
        """Start a take (buffer raw samples, play from frame_start) or stop and bake it."""
        if on == self.recording:
            return
        scene = scene or bpy.context.scene
        if on:
            self._start_take(scene)
        else:
            self._stop_take(scene)

    def _start_take(self, scene):
        cam = target_camera(scene)
        if cam is None:
            raise RuntimeError("no camera")
        anchor = self.session.anchor
        if anchor is None or self.client is None:
            raise RuntimeError("pas encore de tracking : attends « Tracking OK »")
        if takes.has_animation(cam):
            takes.clear_animation(cam)  # previous take / animation stays in the file, unassigned
        self.live_paused = None
        settings = scene.iphone_vcam
        self.recorder = TakeRecorder(anchor=anchor, scale=self.session.scale, smooth=settings.smooth,
                                     fps=scene_fps(scene), frame_start=scene.frame_start,
                                     t0=time.perf_counter(), camera=cam.name)
        self.recording = True
        self._take_name = takes.next_take_name()
        scene.frame_set(scene.frame_start)
        # Frame dropping keeps playback in real time, so the take lines up with the scene.
        self._saved_sync_mode = scene.sync_mode
        scene.sync_mode = "FRAME_DROP"
        try:
            if not is_playing():
                _run_in_window(lambda: bpy.ops.screen.animation_play())
        except Exception as exc:  # no window (background mode) or operator refused
            self._log(f"playback not started: {exc}")
        self._log(f"recording {self._take_name} on {cam.name}")

    def _stop_take(self, scene):
        recorder, self.recorder = self.recorder, None
        self.recording = False
        try:
            if is_playing():
                _run_in_window(lambda: bpy.ops.screen.animation_cancel(restore_frame=False))
        except RuntimeError:
            pass
        if self._saved_sync_mode is not None:
            scene.sync_mode = self._saved_sync_mode
            self._saved_sync_mode = None
        if recorder is None:
            return
        data = recorder.stop(time.perf_counter())
        cam = scene.objects.get(data.camera)
        origin = bpy.data.objects.get(ORIGIN_NAME)
        if len(recorder) == 0 or cam is None or origin is None:
            self._log("take discarded: no tracking samples")
            return
        action = takes.create_take(cam, origin, data, name=self._take_name)
        self.last_take = action.name
        frames = action["vcam_frames"]
        self._log(f"{action.name}: {len(recorder)} samples baked to frames {frames[0]}-{frames[1]}")

    # -- pose --

    def _apply_pose(self, scene, pose, t):
        cam = target_camera(scene)
        if cam is None:
            self.last_error = "no camera: set one in the panel or make one active"
            return False
        if cam.name != self._last_cam_name:
            if self._last_cam_name is not None:
                self.session.request_recenter()  # the new camera keeps its place
            self._last_cam_name = cam.name
            self._last_rel = None
        up = self.session.update(pose, t, raw=False)
        if up is None:
            return False  # tracking limited or glitch: frozen
        if up.reanchored_after_glitch:
            self._log("tracking stable again: camera resumes from where it froze")
        if not self.recording and takes.has_animation(cam):
            # The camera plays an Action (a take under review): don't fight it.
            action = cam.animation_data.action if cam.animation_data else cam.data.animation_data.action
            self.live_paused = action.name if action else "?"
            self._live_world = None
            return False
        self.live_paused = None
        origin = ensure_rig(scene, cam)
        origin_world = to_np(origin.matrix_world)
        if up.move_origin:
            cam_world = origin_world @ self._last_rel if self._last_rel is not None else to_np(cam.matrix_world)
            new_origin = T.origin_from_pose(cam_world)
            new_origin[:3, :3] *= np.linalg.norm(origin_world[:3, :3], axis=0)  # keep the user's scale
            origin.matrix_world = to_mu(new_origin)
            origin_world = new_origin
        if cam.parent == origin and _is_identity(cam.matrix_parent_inverse):
            cam.matrix_basis = to_mu(up.rel)
        else:
            cam.matrix_world = to_mu(origin_world @ up.rel)
        self._last_rel = up.rel
        self._live_world = origin_world @ up.rel
        self._last_pose_seq = pose.seq
        self.stats["poses_applied"] += 1
        return True

    # -- outgoing --

    def _state(self, scene, settings):
        cam = target_camera(scene)
        state = proto.msg_state(
            scene.frame_current, recording=self.recording, scale=round(settings.scale, 4),
            smooth=round(settings.smooth, 4), take=self._take_label(), playing=is_playing(),
            camera=cam.name if cam else None, tracking=self.session.tracking,
            frame_start=scene.frame_start, frame_end=scene.frame_end, cameras=scene_cameras(scene))
        if cam is not None:
            state["lens_mm"] = round(cam.data.lens, 3)
        if self.client is not None:
            state["codec"] = self.video.codec_for(self.client["ip"])
        return state

    def _take_label(self):
        return self._take_name if self.recording else self.last_take

    def _send_state(self, scene, settings):
        if self.client is None:
            return
        state = self._state(scene, settings)
        now = time.perf_counter()
        if state != self._last_state or now - self._last_state_time >= STATE_PERIOD:
            if self.control.send(state):
                self._last_state, self._last_state_time = state, now

    def _refresh_scene_info(self, scene, force=False):
        now = time.perf_counter()
        if force or now - self._last_info_time >= SCENE_INFO_PERIOD:
            cam = target_camera(scene)
            self.control.set_scene_info(scene_cameras(scene), cam.name if cam else None, scene_fps(scene))
            self._last_info_time = now

    def _update_rates(self):
        now = time.perf_counter()
        if now - self._rate_t0 >= 1.0:
            n, f = self.stats["poses_applied"], self.stats["frames_rendered"]
            r, k = self.pose_rx.stats["accepted"], self.stats["ticks"]
            span = now - self._rate_t0
            self.stats["poses_per_s"] = (n - self._rate_n0) / span
            self.stats["video_fps"] = (f - self._rate_f0) / span
            b = self.video.stats["bytes_total"]
            self.stats["video_mbps"] = (b - self._rate_b0) * 8 / span / 1e6
            self._rate_b0 = b
            self.stats["received_per_s"] = (r - self._rate_r0) / span
            self.stats["ticks_per_s"] = (k - self._rate_k0) / span
            pb = self.playout
            self.stats["late_pct"] = 100.0 * pb.late / pb.samples if pb.samples else 0.0
            pb.late = pb.samples = 0
            self._rate_t0, self._rate_n0, self._rate_f0 = now, n, f
            self._rate_r0, self._rate_k0 = r, k

    def _ingest(self, scene, fresh):
        """Every pose received since the last tick, oldest first (60 Hz, even if ticks are slower).

        Jump guard on raw values, preview buffer, and the take being recorded.
        """
        lens = None
        for pose, arrival in fresh:
            capture_t = PlayoutBuffer.capture_time(pose, arrival)
            self._raw_history.append((arrival, pose.ts, pose.seq, pose.trk, pose.p, pose.q))
            self.playout.push(pose, arrival)
            if pose.trk != "normal":
                continue
            frozen = self.session.check_raw(pose.p, capture_t)
            if self.session.glitches != self._glitches_seen:
                self._glitches_seen = self.session.glitches
                self._on_glitch(scene)
            if frozen or self.recorder is None:
                continue
            if lens is None:
                cam = bpy.data.objects.get(self.recorder.camera)
                lens = cam.data.lens if cam is not None and cam.type == "CAMERA" else 0.0
            self.recorder.add(capture_t, pose.p, pose.q, lens)

    def _on_glitch(self, scene):
        """ARKit jumped: the camera froze. Keep evidence, and end a take cleanly."""
        jump = self.session.last_jump_m
        self._log(f"tracking jump of {jump:.1f} m ignored: camera frozen until ARKit is stable")
        try:
            import json
            with open(GLITCH_PATH, "w", encoding="utf-8") as fh:
                json.dump({"jump_m": jump, "device": (self.client or {}).get("device"),
                           "poses": [{"t": t, "ts": ts, "seq": seq, "trk": trk, "p": list(p), "q": list(q)}
                                     for t, ts, seq, trk, p, q in self._raw_history]}, fh, indent=1)
        except OSError:
            pass
        if self.recording:
            # The jump itself was never recorded: the guard runs before the recorder.
            self._log("take stopped by the tracking jump (what was captured is kept)")
            self._set_recording(False, scene)

    # -- diagnostic --

    def start_diagnostic(self, seconds=10.0):
        """Record pose arrivals, timer ticks and camera updates for `seconds`, then report."""
        self.last_diag = None
        self._diag = {"end": time.perf_counter() + seconds, "seconds": seconds, "ticks": [], "applies": []}
        self.pose_rx.trace = []

    @property
    def diagnostic_running(self):
        return self._diag is not None

    def diagnostic_remaining(self):
        return max(0.0, self._diag["end"] - time.perf_counter()) if self._diag else 0.0

    def _diag_step(self, t, applied):
        d = self._diag
        d["ticks"].append(t)
        if applied:
            d["applies"].append(t)
        if t < d["end"]:
            return
        trace, self.pose_rx.trace = self.pose_rx.trace or [], None
        self._diag = None
        report = diagnostics.build_report(
            capture_s=[ts for _, ts, _ in trace], arrival_s=[a for a, _, _ in trace],
            tick_s=d["ticks"], apply_s=d["applies"], duration_s=d["seconds"])
        report["device"] = (self.client or {}).get("device")
        report["video"] = {"viewers": self.video.viewer_count, "fps": self.stats["video_fps"],
                           "render_ms": self.stats["render_ms"], **self.video.stats}
        self.last_diag = report
        try:
            import json
            with open(DIAG_PATH, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2, ensure_ascii=False)
        except OSError as exc:
            self._log(f"diagnostic not saved: {exc}")
        for line in report["verdict"]:
            self._log(f"diagnostic: {line}")

    # -- video --

    def _maybe_render(self, scene, settings):
        """Render the camera for the viewers, at the requested fps, never ahead of the encoder."""
        if not self.video.has_viewers:
            return
        now = time.perf_counter()
        period = 1.0 / self.stream["fps"]
        if now < self._next_frame or self.video.busy:
            return
        cam = target_camera(scene)
        if cam is None:
            return
        if self.renderer is None:
            from ..render.offscreen import OffscreenRenderer
            self.renderer = OffscreenRenderer()
        self.renderer.color_management = settings.video_color_management
        self.renderer.overlays = settings.video_overlays
        world = self._live_world if (self._live_world is not None and cam.name == self._last_cam_name
                                     and self.live_paused is None) else to_np(cam.matrix_world)
        t0 = time.perf_counter()
        try:
            img = self.renderer.render(scene, bpy.context.view_layer, cam, to_mu(world),
                                       self.stream["w"], self.stream["h"])
        except Exception as exc:  # e.g. no GPU in background mode: never block tracking / state
            self.last_error = f"video render failed: {exc}"
            self._next_frame = now + 2.0  # retry later, not every tick
            return
        if img is None:
            self.last_error = "no 3D viewport open: the video needs one"
            return
        dt = (time.perf_counter() - t0) * 1000.0
        st = self.stats
        st["render_ms"] = 0.9 * st["render_ms"] + 0.1 * dt if st["render_ms"] else dt
        st["frames_rendered"] += 1
        self.video.submit(img, self._last_pose_seq, time.perf_counter_ns())
        self._next_frame = self._next_frame + period if self._next_frame > now - period else now + period

    def _redraw_panels(self):
        now = time.perf_counter()
        if now - self._last_redraw < REDRAW_PERIOD:
            return
        self._last_redraw = now
        wm = bpy.context.window_manager
        for win in (wm.windows if wm else []):
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()


# --- Module-level singleton + timer --------------------------------------------------

_runtime = None


def get():
    return _runtime


def _timer():
    rt = _runtime
    if rt is None:
        return None
    return rt.tick()


def start(scene, host="0.0.0.0", control_port=proto.DEFAULT_CONTROL_PORT,
          pose_port=proto.DEFAULT_POSE_PORT, video_port=proto.DEFAULT_VIDEO_PORT, use_timer=True,
          usb=False, usbmux_socket=None, bonjour=False):
    """Start the servers (and the timer). Tests pass use_timer=False and call tick()."""
    global _runtime
    stop()
    rt = Runtime(host, control_port, pose_port, video_port, usb=usb, usbmux_socket=usbmux_socket,
                 bonjour=bonjour)
    rt.start(scene)
    _runtime = rt
    if use_timer and not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=0.0, persistent=True)
    return rt


def stop():
    global _runtime
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)
    rt, _runtime = _runtime, None
    if rt is not None:
        rt.stop()
        rt._log("stopped")


@bpy.app.handlers.persistent
def _on_load_pre(*_args):
    stop()


def register():
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    stop()
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
