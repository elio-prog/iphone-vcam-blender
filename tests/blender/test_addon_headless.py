# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless checks that need Blender (bpy / mathutils).

Run:
    "/Applications/Blender.app/Contents/MacOS/Blender" --background --factory-startup \
        --python tests/blender/test_addon_headless.py

Exits with code 1 on failure. Timers do not run in --background, so the tests call
runtime tick() themselves, as the timer would.
"""

import math
import os
import random
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT / "tools"))

import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Quaternion, Vector  # noqa: E402

import fake_iphone as fi  # noqa: E402
import iphone_vcam  # noqa: E402
from iphone_vcam.core import quat as Q  # noqa: E402
from iphone_vcam.core import runtime  # noqa: E402
from iphone_vcam.core import transform as T  # noqa: E402

TOL = 1e-6  # mathutils works in float32
TIMINGS = {}


def as_np(m):
    return np.array([list(row) for row in m], dtype=float)


def close(a, b, tol=TOL):
    return np.allclose(np.asarray(a, float), np.asarray(b, float), atol=tol)


def random_quat_xyzw(rng):
    q = [rng.gauss(0, 1) for _ in range(4)]
    n = math.sqrt(sum(v * v for v in q))
    return [v / n for v in q]


# --- M1: transform.py vs mathutils ---------------------------------------------------

def test_conversion_matrix_matches_mathutils():
    c = Matrix.Rotation(math.radians(90), 4, "X")
    assert close(T.C_ARKIT_TO_BLENDER, as_np(c))


def test_quaternion_order_matches_mathutils():
    rng = random.Random(0)
    for _ in range(50):
        q = random_quat_xyzw(rng)
        mq = Quaternion(T.xyzw_to_wxyz(q))
        assert close(Q.to_matrix(q), as_np(mq.to_matrix()))
        assert close(T.wxyz_to_xyzw(tuple(mq)), q)


def test_arkit_to_blender_matches_mathutils():
    rng = random.Random(1)
    c = Matrix.Rotation(math.radians(90), 4, "X")
    for _ in range(50):
        p = [rng.uniform(-3, 3) for _ in range(3)]
        q = random_quat_xyzw(rng)
        m_ar = Matrix.Translation(p) @ Quaternion(T.xyzw_to_wxyz(q)).to_matrix().to_4x4()
        expected = c @ m_ar @ Matrix.Identity(4)
        assert close(T.arkit_pose_to_blender(p, q), as_np(expected))


def test_identity_camera_looks_plus_y_in_blender():
    m = Matrix(T.arkit_to_blender(np.eye(4)).tolist())
    view_dir = m.to_3x3() @ Vector((0.0, 0.0, -1.0))
    assert close(view_dir, (0, 1, 0))


def test_numpy_matrix_to_mathutils_is_lossless():
    rng = np.random.default_rng(2)
    m = T.arkit_pose_to_blender(rng.normal(size=3), rng.normal(size=4))
    assert close(as_np(Matrix(m.tolist())), m)


# --- M2 helpers ------------------------------------------------------------------------

def scene():
    return bpy.context.scene


def update():
    bpy.context.view_layer.update()


def add_camera(name, location=(1.0, 2.0, 1.5), yaw_deg=0.0, parent=None):
    cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    scene().collection.objects.link(cam)
    cam.parent = parent
    cam.location = location
    cam.rotation_euler = (math.radians(90), 0.0, math.radians(yaw_deg))  # looking +Y rotated by yaw
    return cam


def fresh_scene():
    """Empty scene with one camera 'Camera' at (1, 2, 1.5) looking +Y."""
    runtime.stop()
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    for action in list(bpy.data.actions):
        bpy.data.actions.remove(action)
    sc = scene()
    cam = add_camera("Camera")
    sc.camera = cam
    st = sc.iphone_vcam
    st.camera = None
    st.scale = 1.0
    st.smooth = 0.0
    update()
    return cam


def start():
    return runtime.start(scene(), host="127.0.0.1", control_port=0, pose_port=0, video_port=0,
                         use_timer=False)


def tick_until(rt, pred, timeout=3.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        rt.tick()
        if pred():
            return
        time.sleep(0.001)
    raise AssertionError("condition not met in time")


def tick_for(rt, seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        rt.tick()
        time.sleep(0.001)


def connect(rt, sid=None):
    phone = fi.PhoneClient("127.0.0.1", rt.control_port, sid=sid)
    phone.hello()
    tick_until(rt, lambda: rt.client is not None)
    return phone


def send_and_apply(rt, phone, p, q=(0, 0, 0, 1), trk="normal"):
    """Move the phone to `p` like a real hand would (<= 0.3 m steps), apply the last pose."""
    p = np.asarray(p, dtype=float)
    last = getattr(phone, "_last_p", None)
    if last is not None and trk == "normal":
        steps = int(np.ceil(np.linalg.norm(p - last) / 0.3))
        for k in range(1, steps):
            phone.send_pose(last + (p - last) * k / steps, q, trk)
            tick_for(rt, 0.02)
    phone.send_pose(p, q, trk)
    if trk == "normal":
        phone._last_p = p
    tick_until(rt, lambda: rt._last_pose_seq == phone.seq)
    update()


def world(obj):
    return as_np(obj.matrix_world)


def forward(m):
    return -as_np(m)[:3, 2] if not isinstance(m, np.ndarray) else -m[:3, 2]


def yaw_q(deg):
    return tuple(Q.from_axis_angle([0, 1, 0], math.radians(deg)))


EYE = (0.0, 1.5, 0.0)


# --- M2 tests ---------------------------------------------------------------------------

def _run_fake_dolly(scale, smooth):
    cam = fresh_scene()
    scene().iphone_vcam.scale = scale
    scene().iphone_vcam.smooth = smooth
    rt = start()
    start_pos = world(cam)[:3, 3]
    phone = fi.FakeIPhone("127.0.0.1", rt.control_port, path="dolly", duration=1.0, rate=60,
                          clock_pings=5, log=lambda *_: None)
    result = {}
    th = threading.Thread(target=lambda: result.update(phone.run()))
    th.start()
    while th.is_alive():
        rt.tick()
        time.sleep(0.001)
    tick_for(rt, 0.1)
    update()
    m = world(cam)
    stats = dict(rt.stats)
    runtime.stop()
    return m, start_pos, stats, result


def test_m2_fake_iphone_dolly_moves_camera_one_metre_times_scale():
    for scale in (1.0, 2.0):
        m, start_pos, stats, result = _run_fake_dolly(scale, smooth=0.15)
        delta = m[:3, 3] - start_pos
        assert close(delta, (0, scale, 0), tol=0.01), f"scale {scale}: moved {delta}"
        assert close(forward(m), (0, 1, 0), tol=1e-4)
        assert stats["poses_applied"] >= 50, stats
        assert stats["tick_avg_ms"] < 2.0 and stats["pose_tick_avg_ms"] < 2.0, stats
        assert result["states_received"] > 0
        TIMINGS[f"dolly x{scale}"] = (f"tick avg {stats['tick_avg_ms']:.3f} ms, with pose "
                                      f"{stats['pose_tick_avg_ms']:.3f} ms, max {stats['tick_max_ms']:.3f} ms, "
                                      f"{stats['poses_applied']} poses applied")


def test_m2_rig_created_and_camera_parented_in_place():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    origin = bpy.data.objects["VCam_Origin"]
    assert cam.parent == origin
    assert close(world(origin)[:3, 3], (1, 2, 1.5))
    assert close(world(cam)[:3, 3], (1, 2, 1.5), tol=1e-5)
    phone.close()
    runtime.stop()


def test_m2_recenter_has_no_jump_and_moves_origin():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    q = tuple(Q.multiply(Q.from_axis_angle([0, 1, 0], math.radians(30)),
                         Q.from_axis_angle([1, 0, 0], math.radians(10))))
    p = (0.5, 1.5, -1.0)
    send_and_apply(rt, phone, p, q)
    w1 = world(cam)
    phone.send_cmd("recenter")
    tick_until(rt, lambda: rt.session._pending_recenter)
    send_and_apply(rt, phone, p, q)
    w2 = world(cam)
    assert close(w1, w2, tol=1e-5), "camera jumped on recenter"
    origin = bpy.data.objects["VCam_Origin"]
    assert close(world(origin)[:3, 3], w1[:3, 3], tol=1e-5)
    # walk 1 m along the phone's heading -> camera moves 1 m along its own heading
    heading = np.array([-math.sin(math.radians(30)), 0.0, -math.cos(math.radians(30))])
    send_and_apply(rt, phone, np.array(p) + heading, q)
    f = forward(w1)
    f_xy = np.array([f[0], f[1], 0.0]) / np.hypot(f[0], f[1])
    assert close(world(cam)[:3, 3] - w1[:3, 3], f_xy, tol=1e-4)
    phone.close()
    runtime.stop()


def test_m2_set_lens_scale_smooth_and_state():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    phone.send_cmd("set", lens_mm=35, scale=1.5, smooth=0.3)
    tick_until(rt, lambda: abs(cam.data.lens - 35) < 1e-6)
    st = scene().iphone_vcam
    assert abs(st.scale - 1.5) < 1e-6 and abs(st.smooth - 0.3) < 1e-6

    def state_ok():
        s = phone.last("state")
        return s and s.get("lens_mm") == 35 and s.get("scale") == 1.5 and s.get("camera") == "Camera"
    tick_until(rt, state_ok)
    # lens changed in Blender -> phone HUD updated (bidirectional)
    cam.data.lens = 50
    tick_until(rt, lambda: phone.last("state").get("lens_mm") == 50)
    phone.close()
    runtime.stop()


def test_m2_state_sent_at_least_5_per_second():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    tick_for(rt, 0.1)
    n0 = sum(m["t"] == "state" for m in phone.messages)
    tick_for(rt, 1.0)
    n1 = sum(m["t"] == "state" for m in phone.messages)
    assert n1 - n0 >= 5, n1 - n0
    phone.close()
    runtime.stop()


def test_m2_limited_tracking_freezes_camera():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    w = world(cam)
    accepted = rt.pose_rx.stats["accepted"]
    phone.send_pose((0, 1.5, -1), trk="limited")
    tick_until(rt, lambda: rt.session.tracking == "limited")
    update()
    assert rt.pose_rx.stats["accepted"] == accepted + 1
    assert close(world(cam), w)
    tick_until(rt, lambda: (phone.last("state") or {}).get("tracking") == "limited")
    phone.close()
    runtime.stop()


def test_m2_disconnect_freezes_reconnect_same_sid_keeps_anchor():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt, sid="session-A")
    send_and_apply(rt, phone, EYE)
    send_and_apply(rt, phone, (0, 1.5, -1))
    w = world(cam)
    phone.close(bye=False)  # Wi-Fi drop
    tick_until(rt, lambda: rt.client is None)
    update()
    assert close(world(cam), w)
    phone2 = connect(rt, sid="session-A")
    phone2.seq = phone.seq
    send_and_apply(rt, phone2, (0, 1.5, -1.5))
    assert close(world(cam)[:3, 3] - w[:3, 3], (0, 0.5, 0), tol=1e-5)
    phone2.close()
    runtime.stop()


def test_m2_camera_with_foreign_parent_is_not_reparented():
    runtime.stop()
    fresh_scene()
    rig = bpy.data.objects.new("Rig", None)
    scene().collection.objects.link(rig)
    rig.location = (5.0, 0.0, 0.0)
    rig.rotation_euler = (0.0, 0.0, math.radians(90))
    cam2 = add_camera("Crane", location=(0, 0, 2), parent=rig)  # looks -X in world
    scene().camera = cam2
    update()
    w0 = world(cam2)
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    assert cam2.parent == rig
    assert close(world(cam2), w0, tol=1e-5)
    send_and_apply(rt, phone, (0, 1.5, -1))
    assert close(world(cam2)[:3, 3] - w0[:3, 3], (-1, 0, 0), tol=1e-5)
    phone.close()
    runtime.stop()


def test_m2_select_camera_keeps_new_camera_in_place():
    fresh_scene()
    cam2 = add_camera("Cam2", location=(-3, 0, 1), yaw_deg=45)
    update()
    w0 = world(cam2)
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    send_and_apply(rt, phone, (0, 1.5, -0.5))
    phone.send_cmd("select_camera", name="Cam2")
    tick_until(rt, lambda: scene().iphone_vcam.camera == cam2)
    send_and_apply(rt, phone, (0, 1.5, -0.5))
    assert close(world(cam2), w0, tol=1e-5)
    phone.send_cmd("select_camera", name="Nope")
    tick_until(rt, lambda: phone.last("error") is not None)
    phone.close()
    runtime.stop()


def test_m2_transport_scrub():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    phone.send_cmd("transport", action="scrub", frame=42)
    tick_until(rt, lambda: scene().frame_current == 42)
    tick_until(rt, lambda: (phone.last("state") or {}).get("frame") == 42)
    phone.close()
    runtime.stop()


def open_fds():
    return len(os.listdir("/dev/fd"))


def test_m2_start_stop_repeated_without_socket_leak():
    fresh_scene()
    before = open_fds()
    for i in range(20):
        rt = runtime.start(scene(), host="127.0.0.1", control_port=29100, pose_port=29101,
                           video_port=29102, use_timer=False)
        assert rt.control_port == 29100 and rt.pose_rx.port == 29101
        if i % 4 == 0:
            phone = connect(rt)
            send_and_apply(rt, phone, EYE)
            phone.close()
        runtime.stop()
    assert open_fds() == before, (before, open_fds())


PROBE = ROOT / "ios" / "VCamCore" / ".build" / "debug" / "vcam-probe"


def test_m3_swift_link_drives_camera():
    """The iPhone app's own networking code (VCamLink, built for macOS) against the add-on.

    Build first:  cd ios/VCamCore && swift build
    """
    import json
    import subprocess

    if not PROBE.exists():
        print(f"SKIP test_m3_swift_link_drives_camera: build {PROBE} with 'swift build'")
        return
    cam = fresh_scene()
    rt = start()
    start_pos = world(cam)[:3, 3]
    proc = subprocess.Popen([str(PROBE), "--host", "127.0.0.1", "--port", str(rt.control_port),
                             "--duration", "1.0"], stdout=subprocess.PIPE, text=True)
    connected_seen = False
    while proc.poll() is None:
        rt.tick()
        connected_seen = connected_seen or rt.client is not None
        time.sleep(0.001)
    tick_for(rt, 0.1)
    update()
    out = proc.stdout.read()
    summary = json.loads(out.strip().splitlines()[-1])
    assert proc.returncode == 0 and summary["ok"], out
    assert connected_seen
    assert summary["states"] >= 5, summary
    assert 0 <= summary["rtt_ms"] < 50, summary
    assert close(world(cam)[:3, 3] - start_pos, (0, 1, 0), tol=0.01), world(cam)[:3, 3] - start_pos
    assert rt.client is None  # the probe said bye
    st = rt.pose_rx.stats
    assert st["binary"] > 50 and st["binary"] == st["accepted"], st  # welcome offers binary: app uses it
    TIMINGS["swift probe"] = f"{summary['poses_sent']} poses ({st['binary']} binary), rtt {summary['rtt_ms']:.2f} ms"


def test_m3_silent_phone_is_disconnected():
    cam = fresh_scene()
    rt = start()
    rt.control.idle_timeout = 0.5
    phone = connect(rt)
    phone._closed.set()  # stop the heartbeat, keep the socket open (Wi-Fi vanished)
    send_and_apply(rt, phone, EYE)
    w = world(cam)
    tick_until(rt, lambda: rt.client is None, timeout=3.0)
    update()
    assert close(world(cam), w)
    phone.close(bye=False)


# --- M4: recording ------------------------------------------------------------------------

from iphone_vcam.core import takes  # noqa: E402


def take_curves(action):
    """{(data_path, index): fcurve} for the camera object and the lens."""
    out = {}
    for id_type, slot in (("OBJECT", takes.SLOT_OBJECT), ("CAMERA", takes.SLOT_LENS)):
        curves, _ = takes._channelbag(action, id_type, slot)
        for fc in curves:
            out[(fc.data_path, fc.array_index)] = fc
    return out


def record_with_fake(path, seconds, fps=24, frame_start=1):
    cam = fresh_scene()
    sc = scene()
    sc.render.fps, sc.render.fps_base, sc.frame_start = fps, 1.0, frame_start
    rt = start()
    start_world = world(cam)
    phone = fi.FakeIPhone("127.0.0.1", rt.control_port, path=path, duration=seconds, rate=60,
                          record=True, clock_pings=5, log=lambda *_: None)
    result = {}
    th = threading.Thread(target=lambda: result.update(phone.run()))
    th.start()
    while th.is_alive():
        rt.tick()
        time.sleep(0.001)
    tick_for(rt, 0.2)
    last_take = rt.last_take
    runtime.stop()
    return cam, start_world, bpy.data.actions.get(last_take or ""), result


def max_key_step(fc):
    values = [kp.co[1] for kp in fc.keyframe_points]
    return max(abs(b - a) for a, b in zip(values, values[1:]))


def test_m4_ten_second_take_gives_240_keys_per_channel():
    cam, w0, action, result = record_with_fake("dolly", 10.0, fps=24)
    assert action is not None and action.name == "VCam_Take_001", action
    assert action.use_fake_user
    curves = take_curves(action)
    channels = [("location", i) for i in range(3)] + [("rotation_euler", i) for i in range(3)] + [("lens", 0)]
    for ch in channels:
        n = len(curves[ch].keyframe_points)
        assert abs(n - 240) <= 1, (ch, n)
    assert curves[("location", 0)].keyframe_points[0].co[0] == 1
    # the camera stays live after the take (not assigned automatically)
    assert not takes.has_animation(cam)
    # review: assign the take, go to the last frame -> 1 m forward
    takes.assign_take(action, cam)
    scene().frame_set(int(action["vcam_frames"][1]))
    update()
    assert close(world(cam)[:3, 3] - w0[:3, 3], (0, 1, 0), tol=0.01), world(cam)[:3, 3] - w0[:3, 3]
    TIMINGS["take 10 s @24"] = f"{len(curves[('location', 0)].keyframe_points)} keys/channel"


def test_m4_full_turn_has_no_euler_jump():
    _cam, _w0, action, _ = record_with_fake("orbit", 4.0, fps=24)
    curves = take_curves(action)
    for i in range(3):
        step = math.degrees(max_key_step(curves[("rotation_euler", i)]))
        assert step < 180, (i, step)
    z = [kp.co[1] for kp in curves[("rotation_euler", 2)].keyframe_points]
    assert abs(math.degrees(z[-1] - z[0])) > 300  # a full turn is unwrapped, not folded back


def test_m4_rebake_with_other_scale_and_smoothing():
    cam, w0, action, _ = record_with_fake("dolly", 2.0, fps=24)
    origin = bpy.data.objects["VCam_Origin"]
    raw_before = takes.take_data(action)
    n = takes.rebake(action, cam, origin, scale=2.0, smooth=0.5)
    assert abs(n - 48) <= 1
    assert action[takes.RAW_KEY]["scale"] == 2.0 and action[takes.RAW_KEY]["smooth"] == 0.5
    raw_after = takes.take_data(action)
    assert np.array_equal(raw_before.p, raw_after.p) and np.array_equal(raw_before.t, raw_after.t)
    takes.assign_take(action, cam)
    scene().frame_set(int(action["vcam_frames"][1]))
    update()
    assert close(world(cam)[:3, 3] - w0[:3, 3], (0, 2, 0), tol=0.03), world(cam)[:3, 3] - w0[:3, 3]


def test_m4_disconnect_during_take_bakes_what_was_captured():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    phone.send_cmd("record", on=True)
    tick_until(rt, lambda: rt.recording)
    for i in range(30):
        send_and_apply(rt, phone, (0, 1.5, -i / 30))
    phone.close(bye=False)
    tick_until(rt, lambda: not rt.recording, timeout=5.0)
    action = bpy.data.actions.get(rt.last_take or "")
    assert action is not None and takes.is_take(action)
    assert len(takes.take_data(action).t) >= 29
    runtime.stop()


def test_m4_recenter_and_scale_refused_during_take():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    phone.send_cmd("record", on=True)
    tick_until(rt, lambda: rt.recording)
    phone.send_cmd("recenter")
    tick_until(rt, lambda: phone.last("error") is not None)
    assert not rt.session._pending_recenter
    scene().iphone_vcam.scale = 3.0  # panel slider moved during the take
    tick_for(rt, 0.05)
    assert scene().iphone_vcam.scale == 1.0
    tick_until(rt, lambda: (phone.last("state") or {}).get("take") == "VCam_Take_001")
    phone.send_cmd("record", on=False)
    tick_until(rt, lambda: not rt.recording)
    phone.close()
    runtime.stop()


def test_m4_record_without_tracking_is_refused():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    phone.send_cmd("record", on=True)
    tick_until(rt, lambda: phone.last("error") is not None)
    assert not rt.recording
    phone.close()
    runtime.stop()


def test_m4_review_pauses_live_and_go_live_resumes():
    cam, _w0, action, _ = record_with_fake("dolly", 1.0)
    rt = start()
    phone = connect(rt)
    takes.assign_take(action, cam)
    n = rt.stats["poses_applied"]
    phone.send_pose(EYE)
    tick_until(rt, lambda: rt.live_paused == action.name)
    assert rt.stats["poses_applied"] == n
    takes.clear_animation(cam)
    send_and_apply(rt, phone, EYE)
    assert rt.live_paused is None
    # recording again detaches any animation by itself
    takes.assign_take(action, cam)
    phone.send_cmd("record", on=True)
    tick_until(rt, lambda: rt.recording)
    assert not takes.has_animation(cam)
    send_and_apply(rt, phone, (0, 1.5, -0.2))
    phone.send_cmd("record", on=False)
    tick_until(rt, lambda: not rt.recording)
    assert rt.last_take == "VCam_Take_002"
    phone.close()
    runtime.stop()


def test_m4_panel_operators():
    cam, w0, action, _ = record_with_fake("dolly", 1.0)
    assert bpy.ops.iphone_vcam.rebake_take("EXEC_DEFAULT", take=action.name, smooth=0.0, scale=0.5) == {"FINISHED"}
    assert bpy.ops.iphone_vcam.review_take("EXEC_DEFAULT", take=action.name) == {"FINISHED"}
    assert cam.animation_data.action == action and cam.data.animation_data.action == action
    scene().frame_set(int(action["vcam_frames"][1]))
    update()
    assert close(world(cam)[:3, 3] - w0[:3, 3], (0, 0.5, 0), tol=0.01)
    assert bpy.ops.iphone_vcam.go_live("EXEC_DEFAULT") == {"FINISHED"}
    assert not takes.has_animation(cam)
    assert [a.name for a in takes.list_takes()] == [action.name]


def test_diagnostic_reports_a_regular_stream():
    import json

    fresh_scene()
    rt = start()
    phone = fi.FakeIPhone("127.0.0.1", rt.control_port, path="handheld", duration=3.0, rate=60,
                          clock_pings=5, log=lambda *_: None)
    th = threading.Thread(target=phone.run)
    th.start()
    tick_until(rt, lambda: rt.stats["poses_applied"] > 5)
    rt.start_diagnostic(1.5)
    tick_until(rt, lambda: rt.last_diag is not None, timeout=4.0)
    while th.is_alive():
        rt.tick()
        time.sleep(0.001)
    report = rt.last_diag
    assert abs(report["capture"]["rate_hz"] - 60) < 3, report["capture"]
    assert abs(report["arrival"]["rate_hz"] - 60) < 5, report["arrival"]
    assert report["transit_jitter"] is not None
    assert report["verdict"], report
    assert json.load(open(runtime.DIAG_PATH))["arrival"]["count"] == report["arrival"]["count"]
    assert rt.pose_rx.trace is None  # tracing stops after the diagnostic
    runtime.stop()


def test_arkit_jump_is_ignored_and_camera_resumes_without_jump():
    """Bug seen on device: ARKit diverged ~1.2 km while 'normal' and the camera flew away."""
    import json

    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    send_and_apply(rt, phone, (0, 1.5, -0.4))
    w_before = world(cam)
    far = (-631.0, 1.5, 645.0)
    phone.send_pose(far)
    tick_until(rt, lambda: rt.session.frozen_reason == "glitch")
    update()
    assert close(world(cam), w_before), "camera must not follow an ARKit jump"
    assert json.load(open(runtime.GLITCH_PATH))["jump_m"] > 800
    for _ in range(rt.session.SETTLE_POSES + 2):  # ARKit consistent again (in its new frame)
        phone.send_pose(far)
        tick_for(rt, 0.02)
    tick_until(rt, lambda: rt.session.frozen_reason is None)
    update()
    assert close(world(cam), w_before, tol=1e-4), "no jump when resuming"
    phone._last_p = np.array(far)
    send_and_apply(rt, phone, (-631.0, 1.5, 644.0))  # 1 m forward in the new frame
    assert close(world(cam)[:3, 3] - w_before[:3, 3], (0, 1, 0), tol=1e-4)
    phone.close()
    runtime.stop()


def test_arkit_jump_during_take_stops_and_keeps_it():
    fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    phone.send_cmd("record", on=True)
    tick_until(rt, lambda: rt.recording)
    for i in range(10):
        send_and_apply(rt, phone, (0, 1.5, -0.02 * i))
    phone.send_pose((500.0, 1.5, 0.0))
    tick_until(rt, lambda: not rt.recording)
    action = bpy.data.actions.get(rt.last_take or "")
    assert action is not None and len(takes.take_data(action).t) >= 9
    phone.close()
    runtime.stop()


def test_anti_stutter_delay_zero_is_direct_and_positive_is_delayed():
    cam = fresh_scene()
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    scene().iphone_vcam.preview_delay_ms = 0
    phone.send_pose((0, 1.5, -0.3))
    t_sent = time.perf_counter()
    tick_until(rt, lambda: rt._last_pose_seq == phone.seq)
    assert time.perf_counter() - t_sent < 0.05  # applied as soon as received
    scene().iphone_vcam.preview_delay_ms = 100
    phone.send_pose((0, 1.5, -0.6))
    t_sent = time.perf_counter()
    tick_for(rt, 0.05)
    update()
    assert world(cam)[1, 3] - 2.0 < 0.31  # not there yet: replayed 100 ms late
    tick_until(rt, lambda: rt._last_pose_seq == phone.seq)
    assert time.perf_counter() - t_sent >= 0.09
    update()
    assert close(world(cam)[:3, 3] - np.array([1.0, 2.0, 1.5]), (0, 0.6, 0), tol=1e-4)
    phone.close()
    runtime.stop()


def _reflected_within(rt, phone, check, budget=0.1):
    """Time from now until the phone has a state for which check(state) is true."""
    t0 = time.perf_counter()
    tick_until(rt, lambda: check(phone.last("state") or {}), timeout=2.0)
    return time.perf_counter() - t0


def test_m6_every_command_is_reflected_in_state_under_100ms():
    fresh_scene()
    add_camera("Cam2", location=(-3, 0, 1))
    sc = scene()
    sc.frame_start, sc.frame_end = 10, 120
    rt = start()
    phone = connect(rt)
    send_and_apply(rt, phone, EYE)
    tick_until(rt, lambda: (phone.last("state") or {}).get("cameras") == ["Cam2", "Camera"])
    st = phone.last("state")
    assert (st["frame_start"], st["frame_end"]) == (10, 120)
    timings = {}
    cases = [
        ("lens", lambda: phone.send_cmd("set", lens_mm=85), lambda s: s.get("lens_mm") == 85),
        ("scale", lambda: phone.send_cmd("set", scale=2.5), lambda s: s.get("scale") == 2.5),
        ("smooth", lambda: phone.send_cmd("set", smooth=0.6), lambda s: s.get("smooth") == 0.6),
        ("scrub", lambda: phone.send_cmd("transport", action="scrub", frame=77), lambda s: s.get("frame") == 77),
        ("camera", lambda: phone.send_cmd("select_camera", name="Cam2"), lambda s: s.get("camera") == "Cam2"),
    ]
    for name, send, check in cases:
        t0 = time.perf_counter()
        send()
        tick_until(rt, lambda: check(phone.last("state") or {}), timeout=2.0)
        timings[name] = (time.perf_counter() - t0) * 1000
    assert max(timings.values()) < 100, timings
    # bidirectional: a change made in Blender reaches the phone too
    t0 = time.perf_counter()
    sc.frame_end = 300
    tick_until(rt, lambda: (phone.last("state") or {}).get("frame_end") == 300)
    assert (time.perf_counter() - t0) * 1000 < 100
    TIMINGS["command -> state (ms)"] = {k: round(v, 1) for k, v in timings.items()}
    phone.close()
    runtime.stop()


def test_video_render_failure_does_not_block_state():
    """Background mode has no GPU: a video viewer must not stop the state messages."""
    import socket as _socket

    fresh_scene()
    rt = start()
    phone = connect(rt)
    viewer = _socket.create_connection(("127.0.0.1", rt.video.port))
    tick_until(rt, lambda: rt.video.has_viewers)
    n = sum(m["t"] == "state" for m in phone.messages)
    tick_for(rt, 0.5)
    assert sum(m["t"] == "state" for m in phone.messages) - n >= 2
    assert "video render failed" in rt.last_error
    viewer.close()
    phone.close()
    runtime.stop()


def test_v1_stream_codec_request_is_reflected_in_state():
    """Phone asks for H.264: state says h264 if this Blender has PyAV + VideoToolbox, jpeg otherwise."""
    from iphone_vcam.render import h264

    fresh_scene()
    rt = start()
    phone = connect(rt)
    phone.send({"t": "cmd", "cmd": "stream", "w": 960, "h": 540, "fps": 30, "codec": "h264"})
    expected = "h264" if h264.available() else "jpeg"
    tick_until(rt, lambda: any(m["t"] == "state" and m.get("codec") == expected for m in phone.messages))
    assert rt.video.fps == 30
    phone.send({"t": "cmd", "cmd": "stream", "w": 960, "h": 540, "fps": 24, "codec": "jpeg"})
    tick_until(rt, lambda: phone.messages[-1].get("codec") == "jpeg" and rt.video.fps == 24)
    TIMINGS["h264 in this Blender"] = expected == "h264"
    phone.close()
    runtime.stop()


def test_v1_bonjour_and_qr_panel():
    """Start with Bonjour: dns-sd runs while started; the panel builds the QR icon of the link."""
    import shutil

    from iphone_vcam.net import protocol as proto
    from iphone_vcam.ui import panel

    fresh_scene()
    rt = runtime.start(scene(), host="127.0.0.1", control_port=0, pose_port=0, video_port=0,
                       use_timer=False, bonjour=True)
    try:
        if shutil.which("dns-sd"):
            assert rt.bonjour.running, rt.bonjour.error
        url = proto.connect_url(rt.local_ip, rt.control_port)
        panel._qr_icon(url)  # icon id is 0 in --background (no UI icons), the pixels are set
        assert panel._qr_url == url
        assert panel._previews["qr"].image_size[0] > 100
        bonjour = rt.bonjour
    finally:
        runtime.stop()
    assert not bonjour.running


def test_v1_usb_swift_app_code_through_fake_cable():
    """App networking (vcam-probe --usb) <- fake usbmuxd (the cable) <- add-on USB bridge."""
    import json
    import subprocess
    import tempfile

    from fake_usbmuxd import FakeUsbmuxd

    if not PROBE.exists():
        print("SKIP test_v1_usb_swift_app_code_through_fake_cable: build vcam-probe first")
        return
    cam = fresh_scene()
    sock = os.path.join(tempfile.mkdtemp(prefix="vcam", dir="/tmp"), "mux.sock")
    base = 19200
    mux = FakeUsbmuxd(sock, {9200: base, 9201: base + 1, 9202: base + 2}).start()
    proc = subprocess.Popen([str(PROBE), "--usb", str(base), "--duration", "1.0"],
                            stdout=subprocess.PIPE, text=True)
    rt = runtime.start(scene(), host="127.0.0.1", control_port=0, pose_port=0, video_port=0,
                       use_timer=False, usb=True, usbmux_socket=sock)
    rt.usb.poll = 0.1
    start_pos = world(cam)[:3, 3]
    via_usb = False
    try:
        while proc.poll() is None:
            rt.tick()
            via_usb = via_usb or (rt.client is not None and rt.client["ip"] == "127.0.0.1" and rt.usb.connected)
            time.sleep(0.001)
        tick_for(rt, 0.2)
        update()
        summary = json.loads(proc.stdout.read().strip().splitlines()[-1])
        assert summary["ok"] and summary["usb"], summary
        assert via_usb
        assert rt.usb.poses > 50, rt.usb.poses
        assert close(world(cam)[:3, 3] - start_pos, (0, 1, 0), tol=0.01), world(cam)[:3, 3] - start_pos
        TIMINGS["usb probe"] = f"{rt.usb.poses} poses over the fake cable, rtt {summary['rtt_ms']:.2f} ms"
    finally:
        runtime.stop()
        mux.stop()
        if proc.poll() is None:
            proc.kill()


def test_m2_register_unregister_cycle():
    for _ in range(3):
        iphone_vcam.unregister()
        iphone_vcam.register()
    assert hasattr(scene(), "iphone_vcam")
    assert hasattr(bpy.ops.iphone_vcam, "start")


# --- Runner -----------------------------------------------------------------------------

def main():
    iphone_vcam.register()
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
        finally:
            runtime.stop()
    for k, v in TIMINGS.items():
        print(f"TIMING {k}: {v}")
    print(f"\n{len(tests) - failed} passed, {failed} failed")
    iphone_vcam.unregister()
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
