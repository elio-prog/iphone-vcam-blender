# Third-party code and references

## Code copied into this repository

Every copied file or snippet must be listed here with its source URL, licence and
the files it went into. Only MIT, Apache-2.0 or GPL code may be copied.

| What | Source | Licence | Where |
|---|---|---|---|
| Offscreen 3D-view render pattern | Blender API example `gpu.9.py` — https://github.com/blender/blender/blob/main/doc/python_api/examples/gpu.9.py | GPL | `blender_addon/iphone_vcam/render/offscreen.py` (adapted) |

## Bundled binaries

| Package | Version | Licence | Where |
|---|---|---|---|
| simplejpeg — https://github.com/jfolz/simplejpeg | 1.10.1 (macOS arm64 and Windows x64 wheels, cp311 + cp313) | MIT; bundles libjpeg-turbo (IJG + BSD-3-Clause + zlib) — full texts inside each wheel's `LICENSE` | `blender_addon/iphone_vcam/wheels/` |
| PyAV — https://github.com/PyAV-Org/PyAV | 19.0.2 (macOS arm64 and Windows x64 wheels, abi3 cp312+, i.e. Blender 5.1+) | BSD-3-Clause; bundles FFmpeg 9.0.2 (libavcodec reports LGPL-3.0-or-later) and codec libraries including x264 / x265 (GPL-2.0-or-later), dav1d, libvpx, opus, libwebp, SVT-AV1, vmaf. All compatible with the add-on's GPL-3.0-or-later. Used H.264 encoders: `h264_videotoolbox` (macOS), `h264_nvenc` / `h264_amf` / `h264_qsv` (Windows GPUs), `libx264` (CPU fallback, GPL-2.0-or-later). Texts inside the wheel (`*.dist-info/licenses/`) | `blender_addon/iphone_vcam/wheels/` |

## Algorithms implemented from publications

| What | Source | Where |
|---|---|---|
| One-Euro filter | G. Casiez, N. Roussel, D. Vogel, "1€ Filter: A Simple Speed-based Low-pass Filter for Noisy Input in Interactive Systems", CHI 2012 | `blender_addon/iphone_vcam/core/filters.py` |
| QR code (byte mode, level M, versions 1–6) | ISO/IEC 18004; structure as described by Project Nayuki, "QR Code generator library" (algorithm only, no code copied) | `blender_addon/iphone_vcam/core/qrcode.py` |
| Slerp | K. Shoemake, "Animating rotation with quaternion curves", SIGGRAPH 1985 | `blender_addon/iphone_vcam/core/quat.py` |

## Design references (no code copied)

| Project | Licence | Used for |
|---|---|---|
| PocketCam Bridge — https://github.com/ScientistBear/PocketCam | MIT | planned base for M2/M3 |
| Sightline — https://github.com/0xkr4t0s/Sightline | GPL-3.0+ / Apache-2.0 | protocol ideas, golden vectors, `VCam_Origin` rig |
| PeerTalk — https://github.com/rsms/peertalk | MIT | USB design (phone listens on loopback, Mac connects via usbmuxd); no code copied, usbmux client written from the protocol |
| ExVirtuCamera-Blender — https://github.com/festivities/ExVirtuCamera-Blender | unspecified | architecture reading only, **never copy** |
