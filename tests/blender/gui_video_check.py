# SPDX-License-Identifier: GPL-3.0-or-later
"""Video feedback check in Blender WITH its UI (offscreen rendering needs a GPU context).

Needs the extension installed and enabled (wheels included). Usage:
    Blender --factory-startup --python tests/blender/gui_video_check.py -- --out DIR [--seconds 8]

Streams with tools/fake_iphone.py (--video), then writes DIR/results.json,
DIR/frame.jpg (last frame received by the fake phone) and DIR/viewport.png
(the same camera seen in the 3D viewport, for a colour comparison), and quits.
"""

import json
import subprocess
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = Path(argv[argv.index("--out") + 1]) if "--out" in argv else ROOT / "dist" / "gui_check"
SECONDS = float(argv[argv.index("--seconds") + 1]) if "--seconds" in argv else 8.0
PYTHON = str(ROOT / ".venv" / "bin" / "python")
CLIENT = argv[argv.index("--client") + 1] if "--client" in argv else "python"  # python | swift
CODEC = argv[argv.index("--codec") + 1] if "--codec" in argv else "jpeg"  # jpeg | h264
PROBE = ROOT / "ios" / "VCamCore" / ".build" / "debug" / "vcam-probe"
OUT.mkdir(parents=True, exist_ok=True)

runtime = next(m for name, m in sys.modules.items() if name.endswith("iphone_vcam.core.runtime"))
state = {}


def view3d_area():
    win = bpy.context.window_manager.windows[0]
    area = max((a for a in win.screen.areas if a.type == "VIEW_3D"), key=lambda a: a.width * a.height)
    return win, area


def begin():
    win, area = view3d_area()
    area.spaces.active.region_3d.view_perspective = "CAMERA"
    bpy.context.preferences.view.show_splash = False
    # the fake phone is held level: put the camera level, 6 m in front of the default cube
    cam = bpy.context.scene.camera
    cam.location = (0.0, -6.0, 0.3)
    cam.rotation_euler = (1.5708, 0.0, 0.0)
    rt = runtime.start(bpy.context.scene, host="127.0.0.1", control_port=0, pose_port=0, video_port=0)
    if CLIENT == "swift":  # the iPhone app's own networking + JPEG decoding, built for macOS
        cmd = [str(PROBE), "--host", "127.0.0.1", "--port", str(rt.control_port), "--duration", str(SECONDS),
               "--video", "--path", "static", "--codec", CODEC, "--save-frame", str(OUT / "frame.png")]
    else:
        cmd = [PYTHON, str(ROOT / "tools" / "fake_iphone.py"), "--host", "127.0.0.1", "--port", str(rt.control_port),
               "--path", "handheld", "--duration", str(SECONDS), "--video", "--save-frame", str(OUT / "frame.jpg"),
               "--json", "--codec", CODEC]
    state["proc"] = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    bpy.app.timers.register(poll, first_interval=0.5)
    return None


def poll():
    proc = state["proc"]
    if proc.poll() is None:
        return 0.25
    out = proc.stdout.read().strip().splitlines()
    rt = runtime.get()
    results = {
        "blender": bpy.app.version_string,
        "fake_iphone": json.loads(out[-1]) if out else None,
        "runtime": dict(rt.stats) if rt else None,
        "video": dict(rt.video.stats) if rt else None,
        "stream": dict(rt.stream) if rt else None,
        "errors": [rt.last_error, rt.video.last_error] if rt else None,
        "readback": [rt.renderer.readback_method, rt.renderer.readback_ms] if rt and rt.renderer else None,
    }
    win, area = view3d_area()
    with bpy.context.temp_override(window=win, area=area):
        bpy.ops.screen.screenshot_area(filepath=str(OUT / "viewport.png"))
    (OUT / "results.json").write_text(json.dumps(results, indent=2))
    runtime.stop()
    bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(begin, first_interval=1.5)
