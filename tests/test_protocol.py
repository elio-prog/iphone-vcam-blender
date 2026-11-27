# SPDX-License-Identifier: GPL-3.0-or-later
"""Protocol v0 tests: golden vectors, round trips, stream framing, seq gate, clock sync."""

import json
import math
from pathlib import Path

import pytest

from iphone_vcam.net import protocol as proto

GOLDEN = Path(__file__).parent / "golden"


def load(name):
    return json.loads((GOLDEN / name).read_text(encoding="utf-8"))


def names(cases):
    return [c["name"] for c in cases]


# --- Control channel -------------------------------------------------------

CONTROL = load("control.json")


@pytest.mark.parametrize("case", CONTROL["valid"], ids=names(CONTROL["valid"]))
def test_control_golden_decode(case):
    assert proto.decode_line(case["line"]) == case["expect"]
    assert proto.decode_line(case["line"].encode("utf-8")) == case["expect"]


@pytest.mark.parametrize("case", CONTROL["valid"], ids=names(CONTROL["valid"]))
def test_control_roundtrip(case):
    line = proto.encode_line(case["expect"])
    assert isinstance(line, bytes)
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert proto.decode_line(line) == case["expect"]


@pytest.mark.parametrize("case", CONTROL["invalid"], ids=names(CONTROL["invalid"]))
def test_control_golden_invalid(case):
    with pytest.raises(proto.ProtocolError):
        proto.decode_line(case["line"])


def test_encode_line_validates():
    with pytest.raises(proto.ProtocolError):
        proto.encode_line({"t": "cmd", "cmd": "record"})
    with pytest.raises(proto.ProtocolError):
        proto.encode_line({"t": "clock_ping", "t0": float("nan")})


def test_encode_line_keeps_unicode():
    line = proto.encode_line(proto.msg_error("Caméra introuvable"))
    assert "Caméra".encode("utf-8") in line


def test_builders_produce_valid_messages():
    msgs = [
        proto.msg_hello("sid-1", device="iPhone", ui="landscapeRight"),
        proto.msg_clock_ping(1.25),
        proto.msg_cmd("recenter"),
        proto.msg_cmd("record", on=True),
        proto.msg_cmd("set", lens_mm=35, smooth=0.2),
        proto.msg_cmd("transport", action="scrub", frame=12),
        proto.msg_cmd("select_camera", name="Camera"),
        proto.msg_cmd("stream", w=960, h=540, fps=30, quality=70),
        proto.msg_bye(),
        proto.msg_welcome(["Camera"], "Camera", 24, 9101, 9102),
        proto.msg_clock_pong(1.25, 99.0),
        proto.msg_state(frame=3, recording=False, take=None),
        proto.msg_error("oops"),
    ]
    for m in msgs:
        assert proto.decode_line(proto.encode_line(m)) == m
    assert proto.msg_hello("x")["v"] == proto.PROTOCOL_VERSION


def test_line_reader_splits_and_reassembles():
    reader = proto.LineReader()
    a = proto.encode_line(proto.msg_cmd("recenter"))
    b = proto.encode_line(proto.msg_bye())
    stream = a + b"\n" + b  # an empty line in between is ignored
    lines = []
    for i in range(len(stream)):  # worst case: one byte at a time
        lines += reader.feed(stream[i:i + 1])
    assert [proto.decode_line(x) for x in lines] == [proto.msg_cmd("recenter"), proto.msg_bye()]


def test_line_reader_handles_crlf_and_split_utf8():
    reader = proto.LineReader()
    data = proto.encode_line(proto.msg_error("é")).replace(b"\n", b"\r\n")
    cut = data.index("é".encode()) + 1  # split in the middle of the UTF-8 sequence
    out = reader.feed(data[:cut]) + reader.feed(data[cut:])
    assert proto.decode_line(out[0]) == proto.msg_error("é")


def test_line_reader_rejects_huge_line():
    reader = proto.LineReader(max_bytes=100)
    with pytest.raises(proto.ProtocolError):
        reader.feed(b"x" * 101)


# --- Pose v0 (JSON) --------------------------------------------------------

POSE_JSON = load("pose_json.json")


def pose_as_dict(pose):
    return {"sid": pose.sid, "seq": pose.seq, "ts": pose.ts, "p": list(pose.p), "q": list(pose.q), "trk": pose.trk}


@pytest.mark.parametrize("case", POSE_JSON["valid"], ids=names(POSE_JSON["valid"]))
def test_pose_json_golden(case):
    pose = proto.decode_pose_json(case["datagram"].encode("utf-8"))
    assert pose_as_dict(pose) == case["expect"]
    again = proto.decode_pose_json(proto.encode_pose_json(pose))
    assert again == pose


@pytest.mark.parametrize("case", POSE_JSON["invalid"], ids=names(POSE_JSON["invalid"]))
def test_pose_json_invalid(case):
    with pytest.raises(proto.ProtocolError):
        proto.decode_pose_json(case["datagram"].encode("utf-8"))


def test_pose_json_rejects_oversized_datagram():
    with pytest.raises(proto.ProtocolError):
        proto.decode_pose_json(b" " * (proto.MAX_POSE_DATAGRAM + 1))


def test_pose_fields_are_floats_and_tuples():
    pose = proto.decode_pose_json(POSE_JSON["valid"][1]["datagram"].encode())
    assert isinstance(pose.p, tuple) and isinstance(pose.q, tuple)
    assert all(isinstance(v, float) for v in pose.p + pose.q + (pose.ts,))


# --- Pose v1 (binary) ------------------------------------------------------

POSE_BIN = load("pose_binary.json")


@pytest.mark.parametrize("case", POSE_BIN["valid"], ids=names(POSE_BIN["valid"]))
def test_pose_binary_golden(case):
    data = bytes.fromhex(case["hex"])
    assert len(data) == proto.POSE_BINARY_SIZE == 48
    pose = proto.decode_pose_binary(data)
    exp = dict(case["expect"], sid="")
    assert pose_as_dict(pose) == exp
    assert proto.encode_pose_binary(pose) == data


@pytest.mark.parametrize("case", POSE_BIN["invalid"], ids=names(POSE_BIN["invalid"]))
def test_pose_binary_invalid(case):
    with pytest.raises(proto.ProtocolError):
        proto.decode_pose_binary(bytes.fromhex(case["hex"]))


# --- Video header ----------------------------------------------------------

VIDEO = load("video_header.json")


@pytest.mark.parametrize("case", VIDEO["valid"], ids=names(VIDEO["valid"]))
def test_video_golden(case):
    data = bytes.fromhex(case["hex"])
    e = case["expect"]
    hdr = proto.decode_video_header(data[:proto.VIDEO_HEADER_SIZE])
    assert proto.VIDEO_HEADER_SIZE == 28
    assert (hdr.codec, hdr.frame_id, hdr.pose_seq, hdr.render_time_ns, hdr.w, hdr.h, hdr.length) == (
        e["codec"], e["frame_id"], e["pose_seq"], e["render_time_ns"], e["w"], e["h"], e["length"])
    payload = bytes.fromhex(e["payload_hex"])
    encoded = proto.encode_video_frame(e["codec"], e["frame_id"], e["pose_seq"], e["render_time_ns"],
                                       e["w"], e["h"], payload)
    assert encoded == data


@pytest.mark.parametrize("case", VIDEO["invalid_headers"], ids=names(VIDEO["invalid_headers"]))
def test_video_invalid_header(case):
    with pytest.raises(proto.ProtocolError):
        proto.decode_video_header(bytes.fromhex(case["hex"]))


def test_video_frame_reader_byte_by_byte():
    frames = [proto.encode_video_frame(proto.CODEC_JPEG, i, 100 + i, 5, 4, 2, bytes([i]) * (i * 7))
              for i in range(4)]
    stream = b"".join(frames)
    reader = proto.VideoFrameReader()
    out = []
    for i in range(len(stream)):
        out += reader.feed(stream[i:i + 1])
    assert [(h.frame_id, h.pose_seq, p) for h, p in out] == [(i, 100 + i, bytes([i]) * (i * 7)) for i in range(4)]


def test_video_frame_reader_bad_magic_raises():
    reader = proto.VideoFrameReader()
    with pytest.raises(proto.ProtocolError):
        reader.feed(b"XX" + b"\0" * 40)


# --- Newest-wins sequence gate --------------------------------------------

def test_seq_gate_drops_old_and_duplicate():
    gate = proto.SeqGate()
    assert gate.accept("a", 5)
    assert not gate.accept("a", 5)
    assert not gate.accept("a", 3)
    assert gate.accept("a", 9)  # gaps are fine (UDP loss)
    assert gate.last_seq == 9


def test_seq_gate_new_session_resets():
    gate = proto.SeqGate()
    assert gate.accept("a", 1000)
    assert gate.accept("b", 0)  # app restarted with a new sid
    assert not gate.accept("a", 1001)  # the old session is gone for good
    gate.reset()
    assert gate.accept("a", 0)


# --- Clock sync ------------------------------------------------------------

CLOCK = load("clock_sync.json")


@pytest.mark.parametrize("case", CLOCK["cases"], ids=names(CLOCK["cases"]))
def test_clock_sync_golden(case):
    cs = proto.ClockSync()
    assert not cs.ready
    for t0, t1, t2 in case["samples"]:
        cs.add_sample(t0, t1, t2)
    tol = CLOCK["tolerance"]
    assert cs.ready
    assert math.isclose(cs.offset, case["expect"]["offset"], abs_tol=tol)
    assert math.isclose(cs.rtt, case["expect"]["rtt"], abs_tol=tol)
    assert math.isclose(cs.to_host(1.0), 1.0 + case["expect"]["offset"], abs_tol=tol)


def test_clock_sync_window_forgets_old_samples():
    cs = proto.ClockSync(window=3)
    cs.add_sample(0.0, 50.0, 0.001)  # excellent but old sample
    for i in range(3):
        cs.add_sample(10.0 + i, 110.05 + i, 10.1 + i)
    assert math.isclose(cs.offset, 100.0, abs_tol=1e-9)


def test_clock_sync_ignores_negative_rtt():
    cs = proto.ClockSync()
    cs.add_sample(10.0, 5.0, 9.0)
    assert not cs.ready
