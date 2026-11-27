# SPDX-License-Identifier: GPL-3.0-or-later
"""net/video_tx.py: encode + send thread, newest wins, one pending frame max."""

import os
import socket
import threading
import time

import numpy as np
import pytest

from iphone_vcam.net import protocol as proto
from iphone_vcam.net.video_tx import VideoServer
from iphone_vcam.render.encoder import encode_jpeg


def wait_until(pred, timeout=3.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if pred():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


def frame(value, w=64, h=36):
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[..., 0] = value
    img[..., 3] = 255
    return img


class Viewer:
    """Reads frames from the video port in a thread."""

    def __init__(self, port, slow=0.0):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.frames = []
        self.slow = slow
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        reader = proto.VideoFrameReader()
        while not self._stop:
            try:
                data = self.sock.recv(1 << 16)
            except OSError:
                return
            if not data:
                return
            for header, payload in reader.feed(data):
                self.frames.append((header, payload))
                if self.slow:
                    time.sleep(self.slow)

    def close(self):
        self._stop = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # wakes the reader thread (close alone does not on macOS)
        except OSError:
            pass
        self.sock.close()
        self.thread.join(timeout=2)


@pytest.fixture
def server():
    s = VideoServer(host="127.0.0.1", port=0, encoder=lambda img, q: bytes([img[0, 0, 0], q]))
    s.set_allowed_ips({"127.0.0.1"})
    s.start()
    yield s
    s.stop()


def test_no_viewer_means_no_work(server):
    assert not server.has_viewers
    assert server.submit(frame(1), pose_seq=1, render_time_ns=0) is False


def test_frames_reach_viewer_with_header(server):
    v = Viewer(server.port)
    wait_until(lambda: server.has_viewers)
    server.quality = 55
    assert server.submit(frame(7), pose_seq=42, render_time_ns=123)
    wait_until(lambda: len(v.frames) == 1)
    h, payload = v.frames[0]
    assert (h.codec, h.pose_seq, h.render_time_ns, h.w, h.h) == (proto.CODEC_JPEG, 42, 123, 64, 36)
    assert payload == bytes([7, 55])
    v.close()


def test_frame_ids_increase(server):
    v = Viewer(server.port)
    wait_until(lambda: server.has_viewers)
    for i in range(5):
        server.submit(frame(i), pose_seq=i, render_time_ns=0)
        wait_until(lambda: len(v.frames) == i + 1)
    assert [h.frame_id for h, _ in v.frames] == list(range(5))
    v.close()


def test_slow_viewer_gets_newest_frames_without_queueing():
    """Encoding is slow: submitting faster than that must drop frames, never queue them."""
    def slow_encoder(img, q):
        time.sleep(0.05)
        return bytes([img[0, 0, 0]])

    s = VideoServer(host="127.0.0.1", port=0, encoder=slow_encoder)
    s.set_allowed_ips({"127.0.0.1"})
    s.start()
    try:
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        for i in range(100):
            s.submit(frame(i % 256), pose_seq=i, render_time_ns=0)
            time.sleep(0.002)
        wait_until(lambda: v.frames and v.frames[-1][0].pose_seq == 99)
        received = [h.pose_seq for h, _ in v.frames]
        assert len(received) < 20  # most frames were overwritten, not queued
        assert received == sorted(received)
        assert s.stats["dropped"] > 50
        v.close()
    finally:
        s.stop()


def test_two_viewers_both_receive(server):
    a, b = Viewer(server.port), Viewer(server.port)
    wait_until(lambda: server.viewer_count == 2)
    server.submit(frame(3), pose_seq=9, render_time_ns=0)
    wait_until(lambda: len(a.frames) == 1 and len(b.frames) == 1)
    a.close()
    wait_until(lambda: server.viewer_count == 1)
    server.submit(frame(4), pose_seq=10, render_time_ns=0)
    wait_until(lambda: len(b.frames) == 2)
    b.close()


def test_unknown_ip_is_refused(server):
    server.set_allowed_ips({"10.1.2.3"})
    v = Viewer(server.port)
    time.sleep(0.2)
    assert not server.has_viewers
    v.close()


def test_real_jpeg_encoder_roundtrip():
    import simplejpeg
    img = np.zeros((36, 64, 4), dtype=np.uint8)
    img[:18] = (255, 0, 0, 255)   # top half red
    img[18:] = (0, 0, 255, 255)   # bottom half blue
    data = encode_jpeg(img, quality=90)
    assert data[:2] == b"\xff\xd8"
    back = simplejpeg.decode_jpeg(data, colorspace="RGB")
    assert back.shape == (36, 64, 3)
    assert back[2, 2, 0] > 200 and back[2, 2, 2] < 60     # still red on top
    assert back[-3, 2, 2] > 200 and back[-3, 2, 0] < 60   # still blue at the bottom


def test_encoder_accepts_bottom_up_view():
    img = np.zeros((36, 64, 4), dtype=np.uint8)[::-1]  # non-contiguous view
    assert encode_jpeg(img, quality=70)[:2] == b"\xff\xd8"


def test_start_stop_no_leak():
    before = len(os.listdir("/dev/fd"))
    for _ in range(10):
        s = VideoServer(host="127.0.0.1", port=0, encoder=lambda img, q: b"x")
        s.set_allowed_ips({"127.0.0.1"})
        s.start()
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        s.submit(frame(1), pose_seq=1, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 1)
        s.stop()
        v.close()
    assert len(os.listdir("/dev/fd")) == before


# --- H.264 viewers (fake encoder: one byte = picture value, keyframe flag) -------------

class FakeH264:
    created = 0

    def __init__(self, w, h, fps, quality):
        FakeH264.created += 1
        self.w, self.h, self.fps, self.quality = w, h, fps, quality
        self.first = True

    def matches(self, w, h, fps, quality):
        return (w, h, fps, quality) == (self.w, self.h, self.fps, self.quality)

    def encode(self, rgba, keyframe=False):
        key = keyframe or self.first
        self.first = False
        return [bytes([0x4B if key else 0x50, int(rgba[0, 0, 0])])], key

    def close(self):
        pass


def h264_server(factory=FakeH264):
    s = VideoServer(host="127.0.0.1", port=0, encoder=lambda img, q: b"J", h264_factory=factory)
    s.set_allowed_ips({"127.0.0.1"})
    s.start()
    return s


def units_of(payload):
    return proto.unpack_access_units(payload)


def test_h264_viewer_gets_codec_2_starting_with_a_keyframe():
    s = h264_server()
    try:
        s.set_codec("127.0.0.1", "h264")
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        for i in range(3):
            s.submit(frame(i + 1), pose_seq=i, render_time_ns=0)
            wait_until(lambda: len(v.frames) == i + 1)
        assert [h.codec for h, _ in v.frames] == [proto.CODEC_H264] * 3
        assert [units_of(p) for _, p in v.frames] == [[b"K\x01"], [b"P\x02"], [b"P\x03"]]
        assert s.codec_for("127.0.0.1") == "h264"
        v.close()
    finally:
        s.stop()


def test_switching_an_open_stream_to_h264_forces_a_keyframe():
    s = h264_server()
    try:
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        s.submit(frame(1), pose_seq=1, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 1)
        assert v.frames[0][0].codec == proto.CODEC_JPEG
        s.set_codec("127.0.0.1", "h264")
        s.submit(frame(2), pose_seq=2, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 2)
        s.submit(frame(3), pose_seq=3, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 3)
        assert [units_of(p)[0][:1] for _, p in v.frames[1:]] == [b"K", b"P"]
        v.close()
    finally:
        s.stop()


def test_h264_slow_viewer_never_skips_a_picture_silently():
    """Either every P-frame since the last keyframe arrives, or the stream restarts on a keyframe."""
    s = h264_server()
    try:
        s.set_codec("127.0.0.1", "h264")
        v = Viewer(s.port, slow=0.03)
        wait_until(lambda: s.has_viewers)
        for i in range(60):
            s.submit(frame(i % 250 + 1), pose_seq=i, render_time_ns=0)
            time.sleep(0.004)
        time.sleep(0.5)
        pictures = [u for _, p in v.frames for u in units_of(p)]
        assert pictures[0][:1] == b"K"
        values = [u[1] for u in pictures]
        for prev, cur, u in zip(values, values[1:], pictures[1:]):
            assert u[:1] == b"K" or cur == prev + 1, (prev, cur, u)  # gaps only right before a keyframe
        v.close()
    finally:
        s.stop()


def test_h264_failure_falls_back_to_jpeg():
    def broken(*args):
        raise RuntimeError("no hardware encoder")

    s = h264_server(broken)
    try:
        s.set_codec("127.0.0.1", "h264")
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        s.submit(frame(1), pose_seq=1, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 1)
        assert v.frames[0][0].codec == proto.CODEC_JPEG
        assert s.codec_for("127.0.0.1") == "jpeg" and "no hardware" in s.h264_error
        v.close()
    finally:
        s.stop()


def test_h264_encoder_rebuilt_on_quality_change():
    FakeH264.created = 0
    s = h264_server()
    try:
        s.set_codec("127.0.0.1", "h264")
        v = Viewer(s.port)
        wait_until(lambda: s.has_viewers)
        s.submit(frame(1), pose_seq=1, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 1)
        s.quality = 40
        s.submit(frame(2), pose_seq=2, render_time_ns=0)
        wait_until(lambda: len(v.frames) == 2)
        assert FakeH264.created == 2
        assert units_of(v.frames[1][1])[0][:1] == b"K"
        v.close()
    finally:
        s.stop()
