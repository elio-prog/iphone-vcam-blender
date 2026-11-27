# iPhone VCam for Blender

*[Français](README.fr.md)*

Use an iPhone as a **virtual camera in Blender**, the way you would film a real set:

- **6DoF tracking** — the iPhone (ARKit) streams its position and rotation; a Blender camera follows it live.
- **Viewfinder** — Blender renders that camera and streams the image back to the phone's screen (H.264, 960×540 @ 30 fps).
- **Shooting controls on the phone** — record takes (keyframed Actions), focal length (slider or pinch), movement scale, smoothing, recenter, play / pause / timeline scrub, camera picker.

Connection by **USB cable** (works with Wi‑Fi off, steadiest) or **Wi‑Fi**, found automatically (Bonjour) or by scanning a **QR code** shown in Blender. Everything runs locally; nothing goes to the Internet.

| Requirement | |
|---|---|
| Mac | macOS on Apple Silicon (arm64) |
| Blender | 4.2+ (extension). **5.1+** for H.264 video; older versions fall back to JPEG automatically |
| iPhone | iOS 17+, ARKit world tracking (iPhone XS or newer) |
| To build the app | Xcode, [XcodeGen](https://github.com/yonaskolb/XcodeGen) (`brew install xcodegen`), a free Apple ID |

The app is not on the App Store: you build it once with Xcode (steps below).

## Repository

| Folder | Content |
|---|---|
| `blender_addon/iphone_vcam/` | the Blender extension (GPL-3.0-or-later) |
| `ios/` | the iPhone app: `VCam/` (UI, ARKit), `VCamCore/` (protocol + networking, tested on the Mac), `project.yml` (XcodeGen) (MIT) |
| `docs/` | `PROTOCOL.md` (wire format), `COORDINATES.md` (ARKit → Blender axes), `LATENCY.md` (measurements) |
| `tools/` | `fake_iphone.py` (iPhone simulator), `view_stream.py` (watch the video on the Mac), `fake_usbmuxd.py` |
| `tests/` | Python, Swift and Blender headless tests; `tests/golden/` vectors shared by Python and Swift |

## 1. Install the Blender add-on

1. Download `iphone_vcam-<version>.zip` from the **Releases** page, or build it:

   ```bash
   "/Applications/Blender.app/Contents/MacOS/Blender" --command extension build --source-dir blender_addon/iphone_vcam --output-dir dist
   ```

2. Blender: **Edit › Preferences › Get Extensions**, **⌄** menu (top right) › **Install from Disk…**, pick the zip.
3. 3D viewport, **N** › **iPhone VCam** tab › **Start**.
4. The first time, macOS asks to let Blender **accept incoming connections** (and sometimes **local network** access): allow it.

Ports (9100 control, 9101 pose, 9102 video), USB and Bonjour can be changed in the add-on preferences.

## 2. Build and install the iPhone app

Once:

1. **Xcode › Settings › Components**: install the iOS platform.
2. **Xcode › Settings › Accounts**: **+** › Apple ID. A free "Personal Team" appears.
3. Create `ios/Config/Local.xcconfig` (not committed) with your team and a bundle id of your own:

   ```
   DEVELOPMENT_TEAM = ABCDE12345
   PRODUCT_BUNDLE_IDENTIFIER = com.yourname.iphonevcam
   ```

   (Your Team ID is shown in Xcode › Settings › Accounts, or pick the team in *Signing & Capabilities* and copy it.)
4. iPhone: plug it into the Mac, trust the computer, then **Settings › Privacy & Security › Developer Mode** → on (the phone restarts).
5. Generate and open the project, select your iPhone at the top of the window, **Cmd+R**:

   ```bash
   cd ios && xcodegen generate && open VCam.xcodeproj
   ```

6. First launch: **Settings › General › VPN & Device Management** › your Apple ID › **Trust**. Open the app again and allow **Camera** (used for ARKit tracking only, no image is recorded or sent) and **Local Network**.

With a free Apple ID the app **expires after 7 days**: plug the phone in and press **Cmd+R** again. (A paid developer account gives one-year profiles.)

## 3. Connect

1. Blender: **iPhone VCam** tab › **Start**.
2. Open VCam on the iPhone. It connects by itself:
   - **USB cable** (recommended): just plug the phone in. Works with Wi‑Fi off; poses arrive evenly (~3 ms jitter vs ~35 ms on Wi‑Fi). The panel shows "USB: connected by cable".
   - **Wi‑Fi**: Blender announces itself (Bonjour) and the app finds it. With several Macs, pick yours in the connection screen (gear button); the app remembers it. Mac and iPhone must be on the same network (no guest Wi‑Fi isolation, no VPN).
   - If the network blocks Bonjour: Blender panel › **Connect over Wi‑Fi** shows a **QR code**; scan it with the iPhone Camera app and tap "Open in VCam". Last resort: type the IP shown in the panel.
3. **Hold the phone in landscape, bottom edge (charging port) on the RIGHT**, back camera towards the set. The UI is upright only that way.
4. Move a little until the badge shows **Tracking**, then **Recenter**.

## Using it

- The driven camera is the one picked in the panel, else the scene camera. On first contact the add-on parents it to an empty **`VCam_Origin`**: move / rotate / scale `VCam_Origin` to place your "set".
- **Recenter**: your current spot in the room becomes the camera's current spot, without a jump. Pitch and roll stay real so the horizon stays true.
- **Scale** multiplies your moves (0.1 = miniature, 10 = crane). **Smoothing** (0 raw … 0.5+ very soft) affects the live preview only.
- **Anti-stutter (ms)**: Wi‑Fi delivers poses in bursts; the preview is replayed slightly late (40 ms default) and interpolated. Switched off automatically over USB. Takes are not affected.
- If ARKit diverges (impossible jump of several metres) or tracking becomes "limited", the camera freezes and resumes without a jump.
- **Diagnostic (10 s)** in the panel tells whether stutter comes from Wi‑Fi or from Blender.

### Phone controls

| Where | What |
|---|---|
| Left | **Focal length** 18–200 mm (vertical slider), or **pinch** the viewfinder |
| Right | connection ⚙︎, **settings** (scale, smoothing, video codec, camera), **REC** (3‑2‑1), **Recenter** |
| Bottom | **play / pause**, **timeline scrubber**, current frame |
| Top | link and tracking state, **REC timer** + take name, **camera menu**, fps, latency |
| Centre | **artificial horizon** (green when level), tracking alert |

Control is two-way: a lens or frame changed in Blender shows on the phone, and vice versa.

### Viewfinder

- The image follows the shading of the **largest open 3D viewport** (Solid, Material Preview…). Keep a dedicated viewport set the way you want to see the scene on the phone.
- Overlays are hidden in the video (tick **Video Overlays** to keep them). If colours look washed out, untick **Video Color Management**.
- **H.264** (default) is ~10× lighter than JPEG; switch in the app's settings drawer. The HUD shows what Blender really sends.
- Watch the stream on the Mac (JPEG only): `python3 tools/view_stream.py --host 127.0.0.1`, then open http://localhost:8090.

### Recording takes

1. Press **REC** on the phone: 3‑2‑1 countdown, Blender jumps to the scene's start frame and plays, so you film along with the scene's animation.
2. Press **REC** again to stop. The take becomes an Action **`VCam_Take_001`**, `VCam_Take_002`… with one key per frame (location, rotation, focal length) at the scene frame rate.
3. Panel › **Takes**: ▶ review a take on the camera, ⟳ **re-bake** it from the raw samples with another smoothing or scale (non-destructive), **Live** to give the camera back to the phone.

If the link drops during a take, what was captured is still baked.

## Testing without an iPhone

With **Start** pressed in Blender:

```bash
python3 tools/fake_iphone.py --host 127.0.0.1 --path dolly --duration 10 --record
```

Paths: `static`, `dolly`, `orbit`, `crane`, `handheld`. Add `--video --codec h264` to receive the viewfinder too.

## Running the tests (Mac)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
tests/run_all.sh        # pytest + swift test (ios/VCamCore) + Blender headless
```

H.264 encoder tests need PyAV in the venv (`.venv/bin/pip install blender_addon/iphone_vcam/wheels/av-*.whl`); they are skipped otherwise.

## How it works

```
 iPhone (Swift, ARKit)                          Mac (Blender add-on, Python)
 ARTracker ─ pose 60 Hz (UDP, 48-byte binary) ─▶ pose receiver (thread, newest wins)
 ControlClient ◀── control (TCP, JSON lines) ──▶ control server (thread) ─▶ main-thread timer:
 VideoReceiver ◀─ video (TCP, H.264 / JPEG) ─── video sender (thread) ◀── apply pose, record,
                                                                            offscreen render
 Over USB the Mac connects to the phone through usbmuxd and relays to the same servers.
```

`bpy` is only touched on Blender's main thread; network and encoding run in threads. Details in [`docs/PROTOCOL.md`](docs/PROTOCOL.md) and [`docs/COORDINATES.md`](docs/COORDINATES.md); measurements in [`docs/LATENCY.md`](docs/LATENCY.md).

## Licence

Blender add-on: **GPL-3.0-or-later**. iPhone app: **MIT**. See [`LICENSE`](LICENSE) and [`THIRD_PARTY.md`](THIRD_PARTY.md) (bundled simplejpeg and PyAV/FFmpeg wheels).
