# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/fake_iphone.py: camera paths, and a full session against a mock Blender server."""

import math
import socket
import threading
import time

import numpy as np
import pytest

import fake_iphone as fi
from iphone_vcam.core import quat as Q
from iphone_vcam.core import transform as T
from iphone_vcam.net import protocol as proto


# --- Paths ---------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(fi.PATHS))
def test_paths_are_finite_with_unit_quaternions(name):
    for t in np.linspace(0, 4, 50):
        p, q = fi.PATHS[name](float(t), 4.0)
        assert p.shape == (3,) and np.all(np.isfinite(p))
        assert math.isclose(np.linalg.norm(q), 1.0, abs_tol=1e-12)


def test_dolly_moves_one_metre_forward_in_blender():
    p0, q0 = fi.path_dolly(0.0, 5.0)
    p1, q1 = fi.path_dolly(5.0, 5.0)
    a = T.arkit_pose_to_blender(p0, q0)
    b = T.arkit_pose_to_blender(p1, q1)
    np.testing.assert_allclose(b[:3, 3] - a[:3, 3], [0, 1, 0], atol=1e-12)


def test_orbit_always_faces_its_center():
    center = np.array([0.0, fi.EYE_HEIGHT, -2.0])
    for t in np.linspace(0, 8, 17):
        p, q = fi.path_orbit(float(t), 8.0)
        view = Q.to_matrix(q) @ [0, 0, -1]
        to_center = (center - p) / np.linalg.norm(center - p)
        np.testing.assert_allclose(view, to_center, atol=1e-9)


# --- Mock Blender ----------------------------------------------------------------

class MockBlender:
    """Minimal protocol v0 server: welcome, pongs, states, and fake video frames."""

    def __init__(self):
        self.ctrl = socket.create_server(("127.0.0.1", 0))
        self.video = socket.create_server(("127.0.0.1", 0))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.1)
        self.port = self.ctrl.getsockname()[1]
        self.messages = []
        self.poses = []
        self.stop = threading.Event()
        self.threads = [threading.Thread(target=f, daemon=True)
                        for f in (self._control, self._poses, self._video)]
        for th in self.threads:
            th.start()

    def close(self):
        self.stop.set()
        for s in (self.ctrl, self.video, self.udp):
            s.close()
        for th in self.threads:
            th.join(timeout=2)

    def _control(self):
        conn, _ = self.ctrl.accept()
        reader = proto.LineReader()
        recording = False
        with conn:
            while not self.stop.is_set():
                data = conn.recv(65536)
                if not data:
                    return
                for line in reader.feed(data):
                    msg = proto.decode_line(line)
                    self.messages.append(msg)
                    if msg["t"] == "hello":
                        reply = proto.msg_welcome(["Camera"], "Camera", 24,
                                                  self.udp.getsockname()[1], self.video.getsockname()[1])
                    elif msg["t"] == "clock_ping":
                        reply = proto.msg_clock_pong(msg["t0"], time.perf_counter() + 100.0)
                    elif msg["t"] == "cmd" and msg["cmd"] == "record":
                        recording = msg["on"]
                        reply = proto.msg_state(len(self.poses), recording=recording)
                    else:
                        continue
                    conn.sendall(proto.encode_line(reply))

    def _poses(self):
        while not self.stop.is_set():
            try:
                data, _ = self.udp.recvfrom(2048)
            except (socket.timeout, OSError):
                continue
            self.poses.append(proto.decode_pose_json(data))

    def _video(self):
        try:
            conn, _ = self.video.accept()
        except OSError:
            return
        frame_id = 0
        with conn:
            while not self.stop.is_set():
                if self.poses:
                    seq = self.poses[-1].seq
                    try:
                        conn.sendall(proto.encode_video_frame(proto.CODEC_JPEG, frame_id, seq, 0, 4, 2, b"\xff\xd8"))
                    except OSError:
                        return
                    frame_id += 1
                time.sleep(0.02)


@pytest.fixture
def mock_blender():
    server = MockBlender()
    yield server
    server.close()


def test_full_session_against_mock(mock_blender):
    phone = fi.FakeIPhone("127.0.0.1", mock_blender.port, path="dolly", duration=0.5, rate=60,
                          record=True, video=True, clock_pings=5, log=lambda *_: None)
    summary = phone.run()
    time.sleep(0.1)

    msgs = mock_blender.messages
    assert msgs[0] == proto.msg_hello(phone.sid, device="fake_iphone")
    assert sum(m["t"] == "clock_ping" for m in msgs) >= 5  # sync burst + 1 s heartbeat
    cmds = [m for m in msgs if m["t"] == "cmd"]
    assert cmds[0]["cmd"] == "stream" and cmds[0]["w"] == 960
    assert [c["on"] for c in cmds if c["cmd"] == "record"] == [True, False]
    assert msgs[-1] == proto.msg_bye()

    poses = mock_blender.poses
    assert summary["poses_sent"] == 61  # 0.5 s lead-in before REC + 0.5 s dolly
    assert len(poses) >= 57  # UDP on loopback: allow a rare drop
    assert all(p.sid == phone.sid for p in poses)
    assert all(b.seq > a.seq for a, b in zip(poses, poses[1:]))
    # synced timestamps are on the mock host clock (perf_counter + 100 s)
    assert abs(poses[-1].ts - (time.perf_counter() + 100.0)) < 2.0
    assert poses[-1].p[2] == pytest.approx(-1.0, abs=1e-6)

    assert summary["clock_offset_s"] == pytest.approx(100.0, abs=0.05)
    assert summary["states_received"] == 2
    assert summary["last_state"]["recording"] is False
    assert summary["video_frames"] > 5
    assert summary["latency_ms_p50"] is not None and summary["latency_ms_p50"] >= 0


def test_connection_refused_is_reported():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    phone = fi.FakeIPhone("127.0.0.1", port, duration=0.1, timeout=1.0, log=lambda *_: None)
    t0 = time.perf_counter()
    with pytest.raises(ConnectionError, match="Blender"):
        phone.run()
    assert time.perf_counter() - t0 < 2.0
