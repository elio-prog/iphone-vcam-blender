# SPDX-License-Identifier: GPL-3.0-or-later
"""TCP control server (no bpy): one phone at a time, JSON lines.

Network threads answer `clock_ping` themselves (accurate timing) and push everything
the scene must react to into `events`, drained by the main-thread timer.
`send()` never blocks the caller: a per-client writer thread does the I/O.
"""

import collections
import queue
import socket
import threading
import time

from . import protocol as proto

Event = collections.namedtuple("Event", "kind client_id data")  # connected | command | disconnected

_OUT_MAX = 256


class _Client:
    def __init__(self, server, sock, ip, client_id):
        self.server = server
        self.sock = sock
        self.ip = ip
        self.id = client_id
        self.hello = None
        self.last_rx = time.perf_counter()
        self._out = collections.deque(maxlen=_OUT_MAX)
        self._cv = threading.Condition()
        self._closing = False
        self._close_after_flush = False
        self._closed_once = threading.Lock()
        self._closed = False
        self.threads = [
            threading.Thread(target=self._read_loop, name=f"vcam-ctl-rx-{client_id}", daemon=True),
            threading.Thread(target=self._write_loop, name=f"vcam-ctl-tx-{client_id}", daemon=True),
        ]

    def start(self):
        for th in self.threads:
            th.start()

    def enqueue(self, msg, close_after=False):
        with self._cv:
            if self._closing:
                return False
            self._out.append(proto.encode_line(msg))
            self._close_after_flush = self._close_after_flush or close_after
            self._cv.notify()
        return True

    def close(self):
        with self._closed_once:
            if self._closed:
                return
            self._closed = True
        with self._cv:
            self._closing = True
            self._cv.notify()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        if self.hello is not None:
            self.server._push("disconnected", self.id, None)
        self.server._forget(self)

    def join(self, timeout=1.0):
        for th in self.threads:
            if th is not threading.current_thread():
                th.join(timeout)

    # -- threads --

    def _write_loop(self):
        while True:
            with self._cv:
                while not self._out and not self._closing and not self._close_after_flush:
                    self._cv.wait()
                if self._closing:
                    return
                data = b"".join(self._out)
                self._out.clear()
                close_after = self._close_after_flush
            try:
                if data:
                    self.sock.sendall(data)
            except OSError:
                self.close()
                return
            if close_after:
                self.close()
                return

    def _read_loop(self):
        reader = proto.LineReader()
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                break
            if not data:
                break
            self.last_rx = time.perf_counter()
            try:
                lines = reader.feed(data)
            except proto.ProtocolError:
                break  # line too long: drop the client
            for line in lines:
                try:
                    msg = proto.decode_line(line)
                except proto.ProtocolError as exc:
                    self.enqueue(proto.msg_error(f"invalid message: {exc}"))
                    continue
                if not self._on_message(msg):
                    self.close()
                    return
        self.close()

    def _on_message(self, msg):
        """Handle one message. Return False to close the connection."""
        t = msg["t"]
        if t == "clock_ping":
            self.enqueue(proto.msg_clock_pong(msg["t0"], time.perf_counter()))
            return True
        if t == "hello":
            if msg["v"] != proto.PROTOCOL_VERSION:
                self.enqueue(proto.msg_error(
                    f"protocol version {msg['v']} not supported (Blender speaks v{proto.PROTOCOL_VERSION})"),
                    close_after=True)
                return True
            first = self.hello is None
            self.hello = msg
            info = {"sid": msg["sid"], "device": msg.get("device", ""), "ip": self.ip, "ui": msg.get("ui")}
            if self.server.on_hello is not None:
                self.server.on_hello(info)
            self.enqueue(self.server._welcome())
            if first:
                self.server._push("connected", self.id, info)
            return True
        if self.hello is None:
            self.enqueue(proto.msg_error("send 'hello' first"))
            return True
        if t == "bye":
            return False
        if t == "cmd":
            self.server._push("command", self.id, msg)
            return True
        self.enqueue(proto.msg_error(f"unexpected message {t!r}"))
        return True


class ControlServer:
    def __init__(self, host="0.0.0.0", port=proto.DEFAULT_CONTROL_PORT,
                 pose_port=proto.DEFAULT_POSE_PORT, video_port=proto.DEFAULT_VIDEO_PORT,
                 idle_timeout=proto.CLIENT_IDLE_TIMEOUT, on_hello=None):
        self.host = host
        # Called from the network thread with the phone's info dict, before 'welcome' is sent
        # (e.g. to open the video port to that IP before the phone connects to it).
        self.on_hello = on_hello
        self.idle_timeout = idle_timeout
        self.requested_port = port
        self.port = None
        self.pose_port = pose_port
        self.video_port = video_port
        self.events = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._scene_info = ([], None, 24)
        self._client = None
        self._next_id = 1
        self._listener = None
        self._thread = None
        self._stop = threading.Event()
        self._old_clients = []

    # -- lifecycle --

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.requested_port))
            sock.listen(2)
            sock.settimeout(0.2)
        except OSError:
            sock.close()
            raise
        self._listener = sock
        self.port = sock.getsockname()[1]
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="vcam-ctl-accept", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._lock:
            clients = [c for c in [self._client] + self._old_clients if c is not None]
            self._client = None
            self._old_clients = []
        for c in clients:
            c.close()
            c.join()

    # -- API for the main thread --

    def set_scene_info(self, cameras, active, fps):
        with self._lock:
            self._scene_info = (list(cameras), active, fps)

    def send(self, msg):
        """Queue a message for the current phone. False if no phone is connected."""
        with self._lock:
            client = self._client
        if client is None or client.hello is None:
            return False
        return client.enqueue(msg)

    @property
    def connected(self):
        with self._lock:
            return self._client is not None and self._client.hello is not None

    @property
    def client_id(self):
        with self._lock:
            return self._client.id if self._client else None

    # -- internals --

    def _welcome(self):
        with self._lock:
            cameras, active, fps = self._scene_info
        return proto.msg_welcome(cameras, active, fps, self.pose_port, self.video_port)

    def _push(self, kind, client_id, data):
        self.events.put(Event(kind, client_id, data))

    def _forget(self, client):
        with self._lock:
            if self._client is client:
                self._client = None

    def _drop_idle_client(self):
        """Phone silent too long (Wi-Fi lost without a TCP reset): treat as disconnected."""
        with self._lock:
            client = self._client
        if client is not None and client.hello is not None \
                and time.perf_counter() - client.last_rx > self.idle_timeout:
            client.close()

    def _accept_loop(self):
        while not self._stop.is_set():
            self._drop_idle_client()
            try:
                sock, addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                old = self._client
                client = _Client(self, sock, addr[0], self._next_id)
                self._next_id += 1
                self._client = client
                # finished clients are joined lazily to avoid growing forever
                self._old_clients = [c for c in self._old_clients if any(t.is_alive() for t in c.threads)]
                if old is not None:
                    self._old_clients.append(old)
            if old is not None:
                old.close()
            client.start()
