# SPDX-License-Identifier: GPL-3.0-or-later
"""H.264 payload framing (pure) and the VideoToolbox encoder (needs PyAV on a Mac)."""

import time

import numpy as np
import pytest

from iphone_vcam.net import protocol as proto

SPS = b"\x00\x00\x00\x01\x27\x64\x00\x1f"
PPS = b"\x00\x00\x00\x01\x28\xee\x3c\xb0"
IDR = b"\x00\x00\x01\x25\x88\x84\x00"
P = b"\x00\x00\x00\x01\x21\xe1\x04"


def test_access_units_roundtrip():
    units = [SPS + PPS + IDR, P, P + b"\x01"]
    payload = proto.pack_access_units(units)
    assert payload[:4] == len(units[0]).to_bytes(4, "little")
    assert proto.unpack_access_units(payload) == units


@pytest.mark.parametrize("payload", [b"\x05\x00\x00", b"\x09\x00\x00\x00abc", b"\x00\x00\x00\x00"])
def test_access_units_reject_truncated(payload):
    with pytest.raises(proto.ProtocolError):
        proto.unpack_access_units(payload)


def test_split_nal_units_handles_3_and_4_byte_start_codes():
    nals = proto.split_nal_units(SPS + PPS + IDR)
    assert [proto.nal_type(n) for n in nals] == [proto.NAL_SPS, proto.NAL_PPS, proto.NAL_IDR]
    assert nals[0] == b"\x27\x64\x00\x1f"
    assert nals[2] == b"\x25\x88\x84\x00"[:3] + b"\x00"  # payload bytes kept as is (last NAL)


def test_keyframe_detection():
    assert proto.is_keyframe(SPS + PPS + IDR)
    assert not proto.is_keyframe(P)


def test_stream_and_state_accept_optional_codec():
    proto.validate_control({"t": "cmd", "cmd": "stream", "w": 960, "h": 540, "fps": 30, "codec": "h264"})
    proto.validate_control({"t": "state", "frame": 1, "codec": "jpeg"})
    with pytest.raises(proto.ProtocolError):
        proto.validate_control({"t": "cmd", "cmd": "stream", "w": 960, "h": 540, "fps": 30, "codec": "vp9"})


# --- encoder (hardware) -----------------------------------------------------------

h264 = pytest.importorskip("iphone_vcam.render.h264")
if not h264.available():
    pytest.skip("PyAV with h264_videotoolbox not available", allow_module_level=True)
import av  # noqa: E402

W, H = 320, 180


@pytest.fixture(params=["default", "libx264"])
def names(request):
    """This OS's first choice (VideoToolbox on a Mac) and the software fallback used
    on any Windows PC without a usable GPU encoder."""
    if request.param == "default":
        return None
    if request.param not in av.codecs_available:
        pytest.skip(f"{request.param} not in this FFmpeg build")
    return [request.param]


def test_candidates_per_platform():
    everything = {"h264_videotoolbox", "h264_nvenc", "h264_amf", "h264_qsv", "libx264"}
    assert h264.candidates("darwin", everything) == ["h264_videotoolbox", "libx264"]
    assert h264.candidates("win32", everything) == ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]
    assert h264.candidates("win32", {"libx264"}) == ["libx264"]
    assert h264.candidates("linux", everything) == ["libx264"]


def test_falls_back_when_an_encoder_does_not_open():
    enc = h264.H264Encoder(W, H, names=["h264_does_not_exist", "libx264"])
    assert enc.name == "libx264" and not enc.hardware
    assert "h264_does_not_exist" in enc.failures
    with pytest.raises(h264.EncoderUnavailable):
        h264.H264Encoder(W, H, names=["h264_does_not_exist"])


def _pattern(i):
    img = np.zeros((H, W, 4), np.uint8)
    img[..., 3] = 255
    img[:, : W // 3, 0] = 200                 # red band
    img[:, W // 3: 2 * W // 3, 1] = 200       # green band
    img[:, 2 * W // 3:, 2] = 200              # blue band
    img[(i * 4) % H: (i * 4) % H + 10, :, :3] = 255  # moving white bar
    return img


def _decode_all(units):
    dec = av.CodecContext.create("h264", "r")
    frames = []
    for u in units:
        frames += dec.decode(av.Packet(u))
    return frames


def test_encoder_first_picture_is_a_keyframe_and_comes_out_immediately(names):
    enc = h264.H264Encoder(W, H, fps=30, quality=70, names=names)
    units, key = enc.encode(_pattern(0))
    assert key and units
    assert proto.is_keyframe(units[-1])
    nals = proto.split_nal_units(units[-1])
    assert {proto.NAL_SPS, proto.NAL_PPS} <= {proto.nal_type(n) for n in nals}


def test_encoder_low_latency_and_decodable_colors(names):
    enc = h264.H264Encoder(W, H, fps=30, quality=70, names=names)
    sent = []
    for i in range(20):
        units, _ = enc.encode(_pattern(i))
        assert units, f"picture {i} did not come out"
        sent += units
    frames = _decode_all(sent)
    assert len(frames) >= 20
    rgb = frames[-1].to_ndarray(format="rgb24")
    # bands keep their color (BT.709 limited range both ways): sample away from the moving bar
    y = (19 * 4 + 60) % H
    for x, channel in ((W // 6, 0), (W // 2, 1), (5 * W // 6, 2)):
        px = rgb[y, x].astype(int)
        assert abs(px[channel] - 200) < 16, (x, px)
        assert max(np.delete(px, channel)) < 30, (x, px)


def test_forced_keyframe_and_odd_sizes(names):
    enc = h264.H264Encoder(W + 1, H + 1, fps=30, quality=50, names=names)
    assert (enc.w, enc.h) == (W, H)
    enc.encode(np.zeros((H + 1, W + 1, 4), np.uint8))
    _, key = enc.encode(np.zeros((H + 1, W + 1, 4), np.uint8))
    assert not key
    _, key = enc.encode(np.zeros((H + 1, W + 1, 4), np.uint8), keyframe=True)
    assert key


def test_bitrate_grows_with_quality():
    assert h264.bitrate_for(960, 540, 30, 90) > h264.bitrate_for(960, 540, 30, 40) > 0


def test_keyframe_once_per_second_whatever_the_nudges(names):
    enc = h264.H264Encoder(W, H, fps=30, quality=50, names=names)
    keys = []
    for i in range(45):
        _, key = enc.encode(_pattern(i))
        keys.append(key)
        time.sleep(1 / 30)
    assert keys[0]
    assert 2 <= sum(keys) <= 3, keys  # t = 0 s, ~1 s (and maybe ~2 s on a slow run)
