# Latency and video performance

## Method

- **Motion-to-photon (receiver side)**: every video frame carries `pose_seq`, the
  seq of the pose used to render it. The receiver remembers when it sent (fake
  iPhone, probe) or captured (iPhone: `ARFrame.timestamp`) each pose, and computes
  `now − capture_time(pose_seq)` when the frame is decoded. On the iPhone this
  excludes only the display refresh (≤ 16 ms at 60 Hz, ≤ 8 ms on ProMotion).
- **Blender side**: the panel shows render + readback (main thread), JPEG encode
  and send (threads), JPEG size and the stream fps.
- **How to reproduce** (opens a Blender window ~20 s, temporary profile):

  ```bash
  export BLENDER_USER_RESOURCES="$TMPDIR/vcam-gui-profile"
  B=/Applications/Blender.app/Contents/MacOS/Blender
  "$B" --factory-startup --command extension install-file -r user_default --enable dist/iphone_vcam-0.5.0.zip
  "$B" --python tests/blender/gui_video_check.py -- --out "$TMPDIR/gui_check" --seconds 8 --client python
  "$B" --python tests/blender/gui_video_check.py -- --out "$TMPDIR/gui_check" --seconds 8 --client swift
  ```

## Results

### 2026-11-26 — loopback (Mac only), Blender 5.1.0, Apple Silicon

Default cube scene, Solid shading, 960×540 requested at 30 fps, JPEG quality 70,
overlays hidden, client on the same Mac (no Wi-Fi in the loop).

| Measure | Python fake iPhone | Swift `vcam-probe` (app code + ImageIO decode) |
|---|---|---|
| Frames received | 30.4 fps (requested 30) | ~30 fps |
| Motion-to-photon p50 | 14.8–17.6 ms | 17.0 ms |
| Motion-to-photon p95 | 22.3–26.6 ms | 22.2 ms |
| Render + readback (main thread) | 3.0–4.1 ms, of which readback 2.4–2.9 ms | same |
| JPEG encode (thread) | 1.2–1.4 ms | same |
| Send (thread) | 0.06 ms | same |
| JPEG size | 9–25 KB per frame | same |
| Average timer tick | 1.3–1.5 ms | same |

Milestone M5 criterion "960×540 in Solid ≥ 24 fps on Apple Silicon": **met** (30 fps,
limited by the request, not by the pipeline: ~5 ms per frame in total).
Colours: background grey 63/255 in the video and in the viewport camera view
(`do_color_management=True`).

### 2026-11-26 — iPhone 15 over Wi-Fi, Blender 5.1.0 (panel "Diagnostic (10 s)")

Live tracking + 960×540 video at 30 fps, MacBook on battery.

| Measure | App 0.5.0 | App 0.5.3 (real-time service classes) |
|---|---|---|
| ARKit capture cadence | 59.9 Hz, p99 16.7 ms | 59.5 Hz, p99 16.7 ms |
| Pose arrival on the Mac | p95 40.3 ms, p99 61.5 ms, max 190 ms | p95 40.8 ms, p99 59.2 ms, max 92 ms |
| Gaps > 50 ms in 10 s | 18 | 13 |
| Transit jitter p95 / max | 39 ms / 172 ms | 31 ms / 77 ms |
| Blender loop | 81 Hz, max 19 ms | 83 Hz, max 22 ms |
| Video | 30.6 fps, render 3.7 ms, JPEG 1.0 ms, 12 KB | 29.8 fps |

Conclusion: the stutter was the Wi-Fi delivering poses in bursts, not ARKit or Blender.
Fix: preview jitter buffer (`core/playout.py`, "Anti-stutter", 40 ms by default):
motion-to-photon ≈ +40 ms, motion smooth. Takes are unaffected (baked at capture time).

### 2026-11-26 — iPhone 15 over the USB cable (v1), Blender 5.1.0

Real usbmuxd, background Blender with the USB bridge, 10 s diagnostic:

| Measure | Wi-Fi (app 0.5.3) | USB (app 1.0.0) |
|---|---|---|
| Capture cadence | 59.5 Hz | 60.0 Hz |
| Arrival interval p95 / p99 / max | 40.8 / 59.2 / 92 ms | **16.9 / 17.0 / 17.1 ms** |
| Gaps > 50 ms in 10 s | 13 | **0** |
| Transit jitter p95 / max | 31 / 77 ms | **3.3 / 3.7 ms** |

Over USB the anti-stutter buffer is switched off automatically (no added latency).

### 2026-11-26 — H.264 (v1) vs JPEG, loopback, Blender 5.1.0 GUI

`tests/blender/gui_video_check.py --codec h264|jpeg`, default cube, Solid, 960×540
@ 30 fps, quality 70, client on the same Mac. Note: the anti-stutter buffer (40 ms,
added after M5) is active on loopback, hence ~55 ms instead of ~17 ms in M5 for both.

| Measure | JPEG | H.264 (VideoToolbox) |
|---|---|---|
| Frames received (Python / Swift client) | 30.8 / 35.5 fps | 31.0 / 34.3 fps |
| Motion-to-photon p50 (Python / Swift) | 55.0 / 55.6 ms | 53.7–57.1 / 57.2 ms |
| Encode (thread) | 1.2 ms | 4.6 ms (convert 0.6 + hardware + 1 nudge) |
| Stream bitrate (handheld move) | **2.7 Mbit/s** | **0.2 Mbit/s** (~13× less) |
| Decode errors / resyncs | – | 0 / 0 |
| Colours vs JPEG frame | – | mean abs. difference 1/255 |

On loopback H.264 brings no latency gain (+3 ms of encoding); its gain is the
bandwidth, which is what jams Wi-Fi (bursts, retries) with a detailed scene.
VideoToolbox returns a picture only when the next one is submitted (+33 ms at
30 fps); resubmitting the same picture right away ("nudge", ~200 B) cuts that to
~4 ms. To measure on the iPhone over Wi-Fi: same table, both codecs (picker in the
app's settings drawer).

### 2026-11-26 — H.264 vs JPEG on the iPhone 15 over USB, Blender 5.1.0 (panel)

Test scene (cube + plane, Solid), 960×540 requested at 30 fps, quality 70:

| Measure | JPEG | H.264 |
|---|---|---|
| Stream | 31 fps | 30 fps |
| Bitrate | 2.6 Mbit/s | **0.2 Mbit/s** |
| Render (main thread) | 3.6 ms | 3.7 ms |
| Encode (thread) | 1.1 ms | 6.2 ms |

Poses 60/s received and applied in both cases, Blender loop 75–78 Hz.

### To measure on the iPhone (Wi-Fi)

The HUD shows **Vidéo** (fps) and **Latence** (median of the last 30 frames,
motion-to-photon minus display). Write the numbers here with the date, the Wi-Fi
band (2.4 / 5 GHz) and the scene.

## 2026-11-27 — H.264 encoders for Windows (measured on the Mac)

Encode time per 960×540 picture (60 pictures, noisy moving image, PyAV 19.0.2, M-series Mac):

| Encoder | median | p95 | nudges |
|---|---|---|---|
| `h264_videotoolbox` (macOS hardware) | 5.8 ms | 7.2 ms | ~2 per picture |
| `libx264` ultrafast + zerolatency (CPU fallback, used on Windows without a usable GPU encoder) | 0.7 ms | 1.0 ms | 0 |

x264 hands each picture back at once (no nudge needed). NVENC / AMF / Quick Sync on Windows
are not measured yet (no Windows PC available).
