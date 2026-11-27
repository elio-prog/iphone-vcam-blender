# SPDX-License-Identifier: GPL-3.0-or-later
"""Network threads (no bpy): LatestSlot, PoseReceiver, ControlServer."""

import os
import queue
import socket
import time

import pytest

from iphone_vcam.net import protocol as proto
from iphone_vcam.net.control import ControlServer
from iphone_vcam.net.pose_rx import PoseReceiver
from iphone_vcam.net.slot import LatestSlot


def open_fds():
    return len(os.listdir("/dev/fd"))


def wait_until(pred, timeout=2.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        value = pred()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


# --- LatestSlot -------------------------------------------------------------------

def test_slot_keeps_only_newest():
    slot = LatestSlot()
    assert slot.take() is None
    slot.put(1)
    slot.put(2)
    assert slot.take() == 2
    assert slot.take() is None
    slot.put(3)
    assert slot.peek() == 3 and slot.take() == 3
    assert slot.overwritten == 1


# --- PoseReceiver ---------------------------------------------------------------

def pose_bytes(sid, seq, trk="normal"):
    return proto.encode_pose_json(proto.Pose(sid, seq, 0.0, (0.0, 1.0, 2.0), (0.0, 0.0, 0.0, 1.0), trk))


@pytest.fixture
def rx():
    r = PoseReceiver(host="127.0.0.1", port=0)
    r.start()
    yield r
    r.stop()


@pytest.fixture
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    yield s
    s.close()


def test_pose_rx_drops_everything_without_session(rx, udp):
    udp.sendto(pose_bytes("s", 1), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["rejected_source"] == 1)
    assert rx.latest() is None


def test_pose_rx_newest_wins(rx, udp):
    rx.set_session("127.0.0.1", "s")
    for seq in (1, 5, 3, 5, 4):
        udp.sendto(pose_bytes("s", seq), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["received"] == 5)
    pose, t = rx.latest()
    assert pose.seq == 5 and t > 0
    assert rx.latest() is None  # taken
    assert rx.stats["dropped_old"] == 3
    assert rx.stats["accepted"] == 2


def test_pose_rx_filters_sid_ip_and_garbage(rx, udp):
    rx.set_session("127.0.0.1", "good")
    udp.sendto(pose_bytes("other", 1), ("127.0.0.1", rx.port))
    udp.sendto(b"garbage", ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["received"] == 2)
    assert rx.stats["invalid"] == 1 and rx.stats["rejected_source"] == 1
    rx.set_session("10.9.9.9", "good")  # wrong source IP
    udp.sendto(pose_bytes("good", 1), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["rejected_source"] == 2)
    assert rx.latest() is None


def test_pose_rx_new_session_resets_seq(rx, udp):
    rx.set_session("127.0.0.1", "a")
    udp.sendto(pose_bytes("a", 100), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["accepted"] == 1)
    rx.latest()
    rx.set_session("127.0.0.1", "b")
    udp.sendto(pose_bytes("b", 0), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["accepted"] == 2)
    assert rx.latest()[0].sid == "b"


def binary_bytes(seq, p=(0.5, 1.5, -2.0)):
    return proto.encode_pose_binary(proto.Pose("", seq, 12.25, p, (0.0, 0.0, 0.0, 1.0), "limited"))


def test_pose_rx_accepts_binary_poses_for_the_session(rx, udp):
    rx.set_session("127.0.0.1", "phone")
    for seq in (1, 3, 2):
        udp.sendto(binary_bytes(seq), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["received"] == 3)
    pose, _ = rx.latest()
    assert (pose.sid, pose.seq, pose.ts, pose.p, pose.trk) == ("phone", 3, 12.25, (0.5, 1.5, -2.0), "limited")
    assert rx.stats["binary"] == 2 and rx.stats["dropped_old"] == 1


def test_pose_rx_binary_and_json_share_one_seq_gate(rx, udp):
    rx.set_session("127.0.0.1", "phone")
    udp.sendto(binary_bytes(10), ("127.0.0.1", rx.port))
    udp.sendto(pose_bytes("phone", 9), ("127.0.0.1", rx.port))
    udp.sendto(pose_bytes("phone", 11), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["received"] == 3)
    assert [p.seq for p, _ in rx.drain()] == [10, 11]


def test_pose_rx_binary_needs_a_session_and_the_right_ip(rx, udp):
    udp.sendto(binary_bytes(1), ("127.0.0.1", rx.port))
    wait_until(lambda: rx.stats["rejected_source"] == 1)
    rx.set_session("10.9.9.9", "phone")
    udp.sendto(binary_bytes(2), ("127.0.0.1", rx.port))
    udp.sendto(b"VC" + bytes(40), ("127.0.0.1", rx.port))  # wrong size: not binary, not JSON
    wait_until(lambda: rx.stats["received"] == 3)
    assert rx.stats["rejected_source"] == 2 and rx.stats["invalid"] == 1
    assert rx.latest() is None


def test_welcome_offers_binary_poses():
    msg = proto.msg_welcome(["Camera"], "Camera", 24, 9101, 9102)
    assert msg["pose_formats"] == ["json", "binary"]
    proto.validate_control(msg)


def test_pose_rx_start_stop_no_leak_and_port_reusable():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    before = open_fds()
    for _ in range(20):
        r = PoseReceiver(host="127.0.0.1", port=port)
        r.start()
        assert r.port == port
        r.stop()
    assert open_fds() == before


# --- ControlServer --------------------------------------------------------------

class Client:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=2)
        self.reader = proto.LineReader()
        self.pending = []

    def send(self, msg):
        self.sock.sendall(proto.encode_line(msg))

    def send_raw(self, data):
        self.sock.sendall(data)

    def recv(self, timeout=2.0):
        end = time.perf_counter() + timeout
        while not self.pending:
            self.sock.settimeout(max(0.01, end - time.perf_counter()))
            data = self.sock.recv(65536)
            if not data:
                return None
            self.pending += [proto.decode_line(x) for x in self.reader.feed(data)]
        return self.pending.pop(0)

    def recv_type(self, t, timeout=2.0):
        while True:
            msg = self.recv(timeout)
            if msg is None or msg["t"] == t:
                return msg

    def close(self):
        self.sock.close()


@pytest.fixture
def server():
    s = ControlServer(host="127.0.0.1", port=0, pose_port=9101, video_port=9102)
    s.set_scene_info(["Camera", "Cam2"], "Camera", 24)
    s.start()
    yield s
    s.stop()


def next_event(server, timeout=2.0):
    return server.events.get(timeout=timeout)


def test_hello_gets_welcome_and_connected_event(server):
    c = Client(server.port)
    c.send(proto.msg_hello("sid1", device="Test"))
    welcome = c.recv()
    assert welcome == proto.msg_welcome(["Camera", "Cam2"], "Camera", 24, 9101, 9102)
    ev = next_event(server)
    assert ev.kind == "connected" and ev.data["sid"] == "sid1" and ev.data["ip"] == "127.0.0.1"
    assert ev.data["device"] == "Test"
    assert server.connected
    c.close()
    ev2 = next_event(server)
    assert ev2.kind == "disconnected" and ev2.client_id == ev.client_id
    wait_until(lambda: not server.connected)


def test_on_hello_called_before_welcome():
    seen = []
    s = ControlServer(host="127.0.0.1", port=0, on_hello=lambda info: seen.append(info["ip"]))
    s.start()
    try:
        c = Client(s.port)
        c.send(proto.msg_hello("s"))
        assert c.recv()["t"] == "welcome"
        assert seen == ["127.0.0.1"]  # already done when the welcome arrives
        c.close()
    finally:
        s.stop()


def test_clock_ping_answered_from_network_thread(server):
    c = Client(server.port)
    c.send(proto.msg_hello("s"))
    c.recv()
    t_before = time.perf_counter()
    c.send(proto.msg_clock_ping(1.5))
    pong = c.recv_type("clock_pong")
    assert pong["t0"] == 1.5 and t_before <= pong["t1"] <= time.perf_counter()
    c.close()


def test_commands_go_to_the_queue(server):
    c = Client(server.port)
    c.send(proto.msg_hello("s"))
    c.recv()
    next_event(server)
    c.send(proto.msg_cmd("set", lens_mm=35))
    c.send(proto.msg_cmd("recenter"))
    assert next_event(server).data == proto.msg_cmd("set", lens_mm=35)
    assert next_event(server).data == proto.msg_cmd("recenter")
    c.close()


def test_invalid_line_gets_error_and_connection_stays(server):
    c = Client(server.port)
    c.send(proto.msg_hello("s"))
    c.recv()
    c.send_raw(b'{"t":"cmd","cmd":"explode"}\n')
    assert c.recv()["t"] == "error"
    c.send(proto.msg_clock_ping(2.0))
    assert c.recv_type("clock_pong")["t0"] == 2.0
    c.close()


def test_commands_before_hello_are_refused(server):
    c = Client(server.port)
    c.send(proto.msg_cmd("recenter"))
    assert c.recv()["t"] == "error"
    with pytest.raises(queue.Empty):
        server.events.get(timeout=0.2)
    c.close()


def test_wrong_version_is_rejected_and_closed(server):
    c = Client(server.port)
    c.send({"t": "hello", "v": 99, "sid": "s"})
    assert c.recv()["t"] == "error"
    assert c.recv() is None  # closed by the server
    c.close()


def test_bye_closes(server):
    c = Client(server.port)
    c.send(proto.msg_hello("s"))
    c.recv()
    assert next_event(server).kind == "connected"
    c.send(proto.msg_bye())
    assert next_event(server).kind == "disconnected"
    assert c.recv() is None
    c.close()


def test_new_client_replaces_old(server):
    a = Client(server.port)
    a.send(proto.msg_hello("a"))
    a.recv()
    ev_a = next_event(server)
    b = Client(server.port)
    b.send(proto.msg_hello("b"))
    assert b.recv()["t"] == "welcome"
    kinds = {next_event(server).kind, next_event(server).kind}
    assert kinds == {"disconnected", "connected"}
    assert a.recv() is None  # old client closed
    server.send(proto.msg_state(5))
    assert b.recv_type("state") == proto.msg_state(5)
    assert ev_a.client_id != server.client_id
    a.close()
    b.close()


def test_silent_phone_is_dropped_after_idle_timeout():
    s = ControlServer(host="127.0.0.1", port=0, idle_timeout=0.3)
    s.start()
    try:
        c = Client(s.port)
        c.send(proto.msg_hello("s"))
        c.recv()
        assert next_event(s).kind == "connected"
        t0 = time.perf_counter()
        assert next_event(s, timeout=2.0).kind == "disconnected"
        assert time.perf_counter() - t0 < 1.0
        c.close()
    finally:
        s.stop()


def test_heartbeat_keeps_phone_connected():
    s = ControlServer(host="127.0.0.1", port=0, idle_timeout=0.3)
    s.start()
    try:
        c = Client(s.port)
        c.send(proto.msg_hello("s"))
        c.recv()
        next_event(s)
        for _ in range(8):
            time.sleep(0.1)
            c.send(proto.msg_clock_ping(0.0))
        with pytest.raises(queue.Empty):
            s.events.get(timeout=0.05)
        assert s.connected
        c.close()
    finally:
        s.stop()


def test_send_without_client_is_harmless(server):
    assert server.send(proto.msg_state(1)) is False


def test_control_start_stop_no_leak_with_client():
    before = open_fds()
    for _ in range(10):
        s = ControlServer(host="127.0.0.1", port=0)
        s.start()
        c = Client(s.port)
        c.send(proto.msg_hello("s"))
        c.recv()
        s.stop()
        c.close()
    assert open_fds() == before
