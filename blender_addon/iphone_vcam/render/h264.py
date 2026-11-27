# SPDX-License-Identifier: GPL-3.0-or-later
"""H.264 encoding through PyAV (FFmpeg). No bpy.

The first encoder that opens wins, hardware first:
- macOS: VideoToolbox, then libx264 (software);
- Windows: NVIDIA NVENC, AMD AMF, Intel Quick Sync, then libx264 (software).

Low latency settings: no B-frames, keyframe every second (plus on demand), and a
"nudge": some hardware encoders (VideoToolbox) hand back each picture only when
the *next* one is submitted (+1 frame of delay), so right after a real frame we
resubmit the same picture. The nudge costs a few hundred bytes (nothing changed)
and gets the real frame out in ~5 ms instead of one frame period. Encoders that
answer at once (x264 zerolatency, NVENC) never need it.
"""

import fractions
import sys
import time

import numpy as np

# FFmpeg encoder name -> low-latency private options.
ENCODER_OPTIONS = {
    "h264_videotoolbox": {"realtime": "1", "allow_sw": "0", "profile": "high"},
    "h264_nvenc": {"preset": "p1", "tune": "ull", "zerolatency": "1", "delay": "0",
                   "rc": "cbr", "forced-idr": "1", "profile": "high"},
    "h264_amf": {"usage": "ultralowlatency", "quality": "speed", "rc": "cbr", "profile": "high"},
    "h264_qsv": {"preset": "veryfast", "async_depth": "1", "look_ahead": "0",
                 "forced_idr": "1", "profile": "high"},
    "libx264": {"preset": "ultrafast", "tune": "zerolatency", "forced-idr": "1", "profile": "high",
                "x264-params": "scenecut=0:repeat-headers=1"},
}
PREFERRED = {
    "darwin": ["h264_videotoolbox", "libx264"],
    "win32": ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"],
}
CODEC_NAME = "h264_videotoolbox"   # kept for older callers: the Mac's first choice


def candidates(platform=None, codecs=None):
    """Encoder names to try on this OS, in order, limited to what this FFmpeg build has."""
    names = PREFERRED.get(sys.platform if platform is None else platform, ["libx264"])
    return [n for n in names if codecs is None or n in codecs]


class EncoderUnavailable(RuntimeError):
    pass


def _av():
    try:
        import av
    except ImportError as exc:
        raise EncoderUnavailable("PyAV is missing: reinstall the extension zip") from exc
    if not candidates(codecs=av.codecs_available):
        raise EncoderUnavailable("this FFmpeg build has no usable H.264 encoder")
    return av


def available():
    try:
        _av()
        return True
    except (EncoderUnavailable, OSError):
        return False


def bitrate_for(w, h, fps, quality):
    """Target bits/s: 0.1-0.3 bit per pixel per frame depending on quality (1-100)."""
    bits_per_pixel = 0.1 + 0.2 * min(max(quality, 1), 100) / 100.0
    return int(w * h * fps * bits_per_pixel)


class H264Encoder:
    """RGBA frames in, access units (Annex B bytes) out."""

    NUDGE_WAIT_S = 0.002     # pause before each nudge: the hardware needs ~2-4 ms per picture
    MAX_NUDGES = 8
    KEYFRAME_INTERVAL_S = 1.0  # a lost picture is repaired within a second

    def __init__(self, w, h, fps=30.0, quality=70, names=None):
        av = _av()
        self.w, self.h = w - (w % 2), h - (h % 2)   # 4:2:0 needs even sizes
        self.fps = fps
        self.quality = quality
        self._av = av
        self.name = None
        self.failures = {}   # encoder name -> why it did not open (shown in the panel on demand)
        for name in names or candidates(codecs=av.codecs_available):
            try:
                self._ctx = self._open(name)
            except Exception as exc:  # no GPU / driver for this encoder: try the next one
                self.failures[name] = str(exc) or type(exc).__name__
                continue
            self.name = name
            break
        if self.name is None:
            raise EncoderUnavailable("no H.264 encoder could be opened: " +
                                     "; ".join(f"{k}: {v}" for k, v in self.failures.items()))
        self._pts = 0
        self.nudges = 0
        self._last_key = -1e9
        self.timings = {"convert_ms": 0.0, "encode_ms": 0.0}  # last picture, for the panel / tests

    def _open(self, name):
        ctx = self._av.CodecContext.create(name, "w")
        ctx.width, ctx.height, ctx.pix_fmt = self.w, self.h, "nv12"
        ctx.time_base = fractions.Fraction(1, 1000)
        ctx.framerate = fractions.Fraction(round(self.fps * 1000), 1000)
        ctx.bit_rate = bitrate_for(self.w, self.h, self.fps, self.quality)
        ctx.gop_size = 1 << 20   # keyframes are placed by encode() (nudges would skew a picture count)
        ctx.max_b_frames = 0
        ctx.colorspace = ctx.color_primaries = ctx.color_trc = 1  # BT.709, tagged in the stream
        ctx.color_range = 1                                        # limited (video) range
        ctx.options = dict(ENCODER_OPTIONS.get(name, {}))
        ctx.open()
        return ctx

    @property
    def hardware(self):
        return self.name not in (None, "libx264")

    def matches(self, w, h, fps, quality):
        return (w - (w % 2), h - (h % 2), fps, quality) == (self.w, self.h, self.fps, self.quality)

    def _frame(self, rgba):
        img = np.ascontiguousarray(rgba[:self.h, :self.w], dtype=np.uint8)
        frame = self._av.VideoFrame.from_ndarray(img, format="rgba")
        return frame.reformat(format="nv12", dst_colorspace="itu709", dst_color_range="MPEG")

    def _submit(self, frame, key=False):
        self._pts += 1
        frame.pts = self._pts
        frame.pict_type = self._av.video.frame.PictureType.I if key else self._av.video.frame.PictureType.NONE
        return self._pts, self._ctx.encode(frame)

    def encode(self, rgba, keyframe=False):
        """Encode one picture. Returns (access_units, is_key) where access_units ends with
        this picture and may start with earlier nudge pictures (all must be sent, in order)."""
        t0 = time.perf_counter()
        if t0 - self._last_key >= self.KEYFRAME_INTERVAL_S:
            keyframe = True
        frame = self._frame(rgba)
        t1 = time.perf_counter()
        want, packets = self._submit(frame, keyframe)
        self.timings["convert_ms"] = (t1 - t0) * 1000.0
        self.timings["encode_ms"] = (time.perf_counter() - t1) * 1000.0
        units, key = [], False
        for _ in range(self.MAX_NUDGES + 1):
            for p in packets:
                units.append(bytes(p))
                if p.pts == want:
                    key = bool(p.is_keyframe)
                    if key:
                        self._last_key = t0
            if any(p.pts == want for p in packets):
                self.timings["total_ms"] = (time.perf_counter() - t0) * 1000.0
                return units, key
            time.sleep(self.NUDGE_WAIT_S)
            self.nudges += 1
            _, packets = self._submit(frame)
        return units, key  # encoder stalled: the picture will come out with the next one

    def close(self):
        self._ctx = None
