# SPDX-License-Identifier: GPL-3.0-or-later
"""USB bridge (no bpy): plugs the iPhone's USB ports into Blender's own servers.

Over the cable the Mac must connect *to* the phone (usbmuxd). The app listens on
PHONE_CONTROL_PORT / PHONE_POSE_PORT / PHONE_VIDEO_PORT; this bridge connects to
them and relays to the local control, pose and video servers, so the rest of the
add-on cannot tell USB from Wi-Fi (the phone appears as 127.0.0.1).

- control: bytes both ways
- poses: JSON lines from the phone -> one UDP datagram each to the pose port
- video: bytes from the video server -> phone
"""

import socket
import threading
import time

from . import protocol as proto
from . import usbmux


class UsbBridge:
    def __init__(self, control_port, pose_port, video_port, socket_path=None, poll=1.0):
        self.control_port = control_port
        self.pose_port = pose_port
        self.video_port = video_port
        self.socket_path = socket_path
        self.poll = poll
        self.state = "starting"   # no_usbmuxd | no_device | waiting_app | connected
        self.device = None
        self.sessions = 0
        self.poses = 0
        self._stop = threading.Event()
        self._thread = None
        self._sockets = []
        self._lock = threading.Lock()

    # -- lifecycle --

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="vcam-usb-bridge", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._close_all()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    @property
    def connected(self):
        return self.state == "connected"

    # -- main loop --

    def _run(self):
        while not self._stop.is_set():
            try:
                devices = usbmux.usb_devices(self.socket_path)
            except usbmux.UsbmuxError:
                self.state, self.device = "no_usbmuxd", None
                self._stop.wait(self.poll * 3)
                continue
            if not devices:
                self.state, self.device = "no_device", None
                self._stop.wait(self.poll)
                continue
            self.device = devices[0]
            try:
                done = self._open_session(self.device["id"])
            except (usbmux.UsbmuxError, OSError):
                self._close_all()
                self.state = "waiting_app"  # cable in, app not open or not in the foreground
                self._stop.wait(self.poll)
                continue
            self.state = "connected"
            self.sessions += 1
            done.wait()  # until one of the relays ends (app closed, cable pulled, Stop)
            self._close_all()
            if not self._stop.is_set():
                self.state = "waiting_app"
                self._stop.wait(0.3)

    def _open_session(self, device_id):
        """Open the 3 phone ports and the 3 local ends; start relays. Returns an Event set on end."""
        phone_ctl = self._track(usbmux.connect(device_id, proto.PHONE_CONTROL_PORT, self.socket_path))
        phone_pose = self._track(usbmux.connect(device_id, proto.PHONE_POSE_PORT, self.socket_path))
        phone_video = self._track(usbmux.connect(device_id, proto.PHONE_VIDEO_PORT, self.socket_path))
        local_ctl = self._track(socket.create_connection(("127.0.0.1", self.control_port), timeout=2))
        local_video = self._track(socket.create_connection(("127.0.0.1", self.video_port), timeout=2))
        for s in (local_ctl, local_video):
            s.settimeout(None)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        udp = self._track(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        udp.connect(("127.0.0.1", self.pose_port))
        done = threading.Event()
        relays = [
            (self._pipe, phone_ctl, local_ctl),
            (self._pipe, local_ctl, phone_ctl),
            (self._pipe, local_video, phone_video),
            (self._poses, phone_pose, udp),
        ]
        for fn, src, dst in relays:
            threading.Thread(target=self._relay, args=(fn, src, dst, done), daemon=True).start()
        return done

    # -- relays --

    def _relay(self, fn, src, dst, done):
        try:
            fn(src, dst)
        except OSError:
            pass
        done.set()

    @staticmethod
    def _pipe(src, dst):
        while True:
            data = src.recv(65536)
            if not data:
                return
            dst.sendall(data)

    def _poses(self, src, udp):
        reader = proto.LineReader(max_bytes=proto.MAX_POSE_DATAGRAM)
        while True:
            data = src.recv(65536)
            if not data:
                return
            try:
                lines = reader.feed(data)
            except proto.ProtocolError:
                return
            for line in lines:
                udp.send(line)
                self.poses += 1

    # -- sockets --

    def _track(self, sock):
        with self._lock:
            self._sockets.append(sock)
        return sock

    def _close_all(self):
        with self._lock:
            sockets, self._sockets = self._sockets, []
        for s in sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


def describe(state):
    """Panel text for a bridge state."""
    return {
        "starting": "USB: starting…",
        "no_usbmuxd": "USB: unavailable (usbmuxd not found; on Windows install Apple Devices or iTunes)",
        "no_device": "USB: no iPhone plugged in",
        "waiting_app": "USB: iPhone plugged in, open the VCam app",
        "connected": "USB: connected by cable",
    }.get(state, f"USB: {state}")
