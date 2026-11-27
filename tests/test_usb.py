# SPDX-License-Identifier: GPL-3.0-or-later
"""USB transport: usbmuxd client and the bridge, against a fake usbmuxd."""

import os
import socket
import tempfile
import threading
import time

import numpy as np
import pytest

from fake_usbmuxd import FakeUsbmuxd
from iphone_vcam.net import protocol as proto
from iphone_vcam.net import usbmux
from iphone_vcam.net.control import ControlServer
from iphone_vcam.net.pose_rx import PoseReceiver
from iphone_vcam.net.usb_bridge import UsbBridge
from iphone_vcam.net.video_tx import VideoServer


def wait_until(pred, timeout=3.0):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met in time")


@pytest.fixture
def sock_path():
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("unix sockets: macOS / Linux only (Windows uses the TCP tests)")
    d = tempfile.mkdtemp(prefix="vcam", dir="/tmp" if os.path.isdir("/tmp") else None)  # unix socket paths must stay short
    yield os.path.join(d, "mux.sock")


class FakePhoneUsb:
    """The iPhone side over USB: listens on 3 ports, like the app does."""

    def __init__(self):
        self.listeners = {name: socket.create_server(("127.0.0.1", 0)) for name in ("control", "pose", "video")}
        self.ports = {name: s.getsockname()[1] for name, s in self.listeners.items()}
        self.conns = {}
        self.messages = []
        self.frames = []
        for name, s in self.listeners.items():
            threading.Thread(target=self._accept, args=(name, s), daemon=True).start()

    def _accept(self, name, server):
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            self.conns[name] = conn
            if name == "control":
                threading.Thread(target=self._read_control, args=(conn,), daemon=True).start()
            elif name == "video":
                threading.Thread(target=self._read_video, args=(conn,), daemon=True).start()

    def _read_control(self, conn):
        reader = proto.LineReader()
        while True:
            try:
                data = conn.recv(65536)
            except OSError:
                return
            if not data:
                return
            self.messages += [proto.decode_line(x) for x in reader.feed(data)]

    def _read_video(self, conn):
        reader = proto.VideoFrameReader()
        while True:
            try:
                data = conn.recv(65536)
            except OSError:
                return
            if not data:
                return
            self.frames += reader.feed(data)

    def send_control(self, msg):
        self.conns["control"].sendall(proto.encode_line(msg))

    def send_pose(self, pose):
        self.conns["pose"].sendall(proto.encode_pose_json(pose) + b"\n")

    def hang_up(self):
        for c in self.conns.values():
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        self.conns.clear()

    def close(self):
        self.hang_up()
        for s in self.listeners.values():
            s.close()


def test_list_devices_and_usb_filter(sock_path):
    mux = FakeUsbmuxd(sock_path, {}).start()
    try:
        assert usbmux.list_devices(sock_path) == [{"id": 7, "connection": "USB", "serial": "FAKE-0001"}]
        mux.connection = "Network"
        assert usbmux.usb_devices(sock_path) == []
    finally:
        mux.stop()


def test_connect_relays_and_refusal_has_code(sock_path):
    echo = socket.create_server(("127.0.0.1", 0))
    port = echo.getsockname()[1]

    def serve():
        c, _ = echo.accept()
        c.sendall(c.recv(100).upper())
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    mux = FakeUsbmuxd(sock_path, {9200: port}).start()
    try:
        s = usbmux.connect(7, 9200, sock_path)
        s.sendall(b"hello")
        assert s.recv(100) == b"HELLO"
        s.close()
        with pytest.raises(usbmux.UsbmuxError) as err:
            usbmux.connect(7, 9201, sock_path)
        assert err.value.code == usbmux.RESULT_CONNECTION_REFUSED
        with pytest.raises(usbmux.UsbmuxError) as err:
            usbmux.connect(99, 9200, sock_path)
        assert err.value.code == usbmux.RESULT_BAD_DEVICE
    finally:
        mux.stop()
        echo.close()


def test_missing_usbmuxd_raises():
    with pytest.raises(usbmux.UsbmuxError):
        usbmux.list_devices("/tmp/does-not-exist.sock")


@pytest.fixture(params=["unix", "tcp"])
def mux_address(request):
    """macOS-style unix socket, or Windows-style TCP port (Apple Mobile Device Service)."""
    return request.getfixturevalue("sock_path") if request.param == "unix" else ("127.0.0.1", 0)


def test_default_address_per_platform():
    assert usbmux.default_address("darwin", {}) == "/var/run/usbmuxd"
    assert usbmux.default_address("win32", {}) == ("127.0.0.1", 27015)
    assert usbmux.default_address("win32", {"USBMUXD_SOCKET_ADDRESS": "10.0.0.2:5000"}) == ("10.0.0.2", 5000)
    assert usbmux.default_address("darwin", {"USBMUXD_SOCKET_ADDRESS": "UNIX:/tmp/m"}) == "/tmp/m"
    with pytest.raises(ValueError):
        usbmux.parse_address("nonsense")


def test_tcp_usbmuxd_like_windows():
    echo = socket.create_server(("127.0.0.1", 0))
    port = echo.getsockname()[1]
    threading.Thread(target=lambda: (lambda c: (c.sendall(c.recv(100).upper()), c.close()))(echo.accept()[0]),
                     daemon=True).start()
    mux = FakeUsbmuxd(("127.0.0.1", 0), {9200: port}).start()
    try:
        assert usbmux.usb_devices(mux.path)[0]["id"] == 7
        s = usbmux.connect(7, 9200, mux.path)
        s.sendall(b"win")
        assert s.recv(100) == b"WIN"
        s.close()
    finally:
        mux.stop()
        echo.close()
    with pytest.raises(usbmux.UsbmuxError):
        usbmux.list_devices(("127.0.0.1", 1))


def test_bridge_end_to_end(mux_address):
    rx = PoseReceiver(host="127.0.0.1", port=0)
    rx.start()
    video = VideoServer(host="127.0.0.1", port=0, encoder=lambda img, q: b"JPEG")
    video.start()
    ctl = ControlServer(host="127.0.0.1", port=0, pose_port=rx.port, video_port=video.port)
    ctl.start()
    phone = FakePhoneUsb()
    mux = FakeUsbmuxd(mux_address, {proto.PHONE_CONTROL_PORT: phone.ports["control"],
                                    proto.PHONE_POSE_PORT: phone.ports["pose"],
                                    proto.PHONE_VIDEO_PORT: phone.ports["video"]}).start()
    bridge = UsbBridge(ctl.port, rx.port, video.port, socket_path=mux.path, poll=0.1)
    bridge.start()
    try:
        wait_until(lambda: bridge.connected and len(phone.conns) == 3)
        # control both ways, phone seen as 127.0.0.1
        phone.send_control(proto.msg_hello("usb-sid", device="iPhone"))
        wait_until(lambda: any(m["t"] == "welcome" for m in phone.messages))
        ev = ctl.events.get(timeout=2)
        assert ev.kind == "connected" and ev.data["ip"] == "127.0.0.1"
        # poses: TCP lines -> UDP datagrams
        rx.set_session("127.0.0.1", "usb-sid")
        for seq in range(1, 6):
            phone.send_pose(proto.Pose("usb-sid", seq, 0.0, (0.0, 1.5, -0.1 * seq), (0, 0, 0, 1.0), "normal"))
        wait_until(lambda: rx.stats["accepted"] == 5)
        assert rx.latest()[0].seq == 5 and bridge.poses == 5
        # video to the phone
        wait_until(lambda: video.has_viewers)
        video.submit(np.zeros((4, 4, 4), np.uint8), 5, 0)
        wait_until(lambda: len(phone.frames) == 1)
        assert phone.frames[0][1] == b"JPEG"
        # the app goes away: bridge notices, waits, reconnects when it is back
        phone.hang_up()
        wait_until(lambda: not bridge.connected)
        wait_until(lambda: bridge.connected and bridge.sessions == 2, timeout=5)
    finally:
        bridge.stop()
        mux.stop()
        phone.close()
        ctl.stop()
        video.stop()
        rx.stop()


def test_bridge_states_without_device_or_app(sock_path):
    mux = FakeUsbmuxd(sock_path, {}).start()
    bridge = UsbBridge(1, 2, 3, socket_path=sock_path, poll=0.05)
    bridge.start()
    try:
        wait_until(lambda: bridge.state == "waiting_app")  # cable in, nothing listening
        mux.attached = False
        wait_until(lambda: bridge.state == "no_device")
    finally:
        bridge.stop()
        mux.stop()
    b2 = UsbBridge(1, 2, 3, socket_path="/tmp/nope-vcam.sock", poll=0.05)
    b2.start()
    try:
        wait_until(lambda: b2.state == "no_usbmuxd")
    finally:
        b2.stop()


def test_bridge_stop_no_leak(sock_path):
    before = len(os.listdir("/dev/fd"))
    mux = FakeUsbmuxd(sock_path, {}).start()
    for _ in range(5):
        b = UsbBridge(1, 2, 3, socket_path=sock_path, poll=0.05)
        b.start()
        wait_until(lambda: b.state == "waiting_app")
        b.stop()
    mux.stop()
    time.sleep(0.2)
    assert len(os.listdir("/dev/fd")) <= before + 1
