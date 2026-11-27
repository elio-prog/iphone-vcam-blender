# SPDX-License-Identifier: GPL-3.0-or-later
"""UDP pose receiver thread (no bpy). Newest wins: keeps only the latest valid pose."""

import collections
import dataclasses
import socket
import threading
import time

from . import protocol as proto
from . import netinfo
from .slot import LatestSlot


class PoseReceiver:
    """Receives JSON or 48-byte binary poses; only from the IP and sid of the connected phone.

    Binary poses carry no sid: they belong to the session of the phone at the allowed IP
    (its sid comes from `hello`; a restarted app sends a new hello, which resets the seq gate).
    """

    def __init__(self, host="0.0.0.0", port=proto.DEFAULT_POSE_PORT):
        self.host = host
        self.requested_port = port
        self.port = None
        self._sock = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._allowed_ip = None
        self._allowed_sid = None
        self._gate = proto.SeqGate()
        self._slot = LatestSlot()
        # Every accepted pose since the last drain(), for recording and the preview buffer.
        self._history = collections.deque(maxlen=512)
        self.last_format = None  # "binary" | "JSON" of the last accepted pose (panel)
        self.trace = None  # list of (arrival_time, capture_ts, seq) while a diagnostic runs
        self.stats = {"received": 0, "accepted": 0, "dropped_old": 0,
                      "rejected_source": 0, "invalid": 0, "binary": 0, "last_time": 0.0}

    # -- lifecycle --

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            netinfo.allow_quick_rebind(sock)
            netinfo.ignore_udp_resets(sock)
            sock.bind((self.host, self.requested_port))
            sock.settimeout(0.2)
        except OSError:
            sock.close()
            raise
        self._sock = sock
        self.port = sock.getsockname()[1]
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="vcam-pose-rx", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    # -- session --

    def set_session(self, ip, sid):
        """Accept poses only from this source IP and sid (None, None = accept nothing)."""
        with self._lock:
            self._allowed_ip = ip
            self._allowed_sid = sid
            self._gate.reset()
        self._slot.take()
        self._history.clear()

    def drain(self):
        """All (Pose, arrival_time) accepted since the last call, oldest first."""
        items = []
        history = self._history
        while True:
            try:
                items.append(history.popleft())
            except IndexError:
                return items

    def latest(self):
        """(Pose, receive_time) of the newest pose not yet taken, or None."""
        return self._slot.take()

    # -- thread --

    def _run(self):
        sock = self._sock
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except ConnectionResetError:   # Windows ICMP echo of an old datagram: keep going
                continue
            except OSError:
                break
            now = time.perf_counter()
            self._handle(data, addr[0], now)

    def _handle(self, data, ip, now):
        st = self.stats
        st["received"] += 1
        binary = proto.is_binary_pose(data)
        try:
            pose = proto.decode_pose_binary(data) if binary else proto.decode_pose_json(data)
        except proto.ProtocolError:
            st["invalid"] += 1
            return
        with self._lock:
            if binary and self._allowed_sid is not None:
                pose = dataclasses.replace(pose, sid=self._allowed_sid)
            if self._allowed_ip is None or ip != self._allowed_ip or pose.sid != self._allowed_sid:
                st["rejected_source"] += 1
                return
            if not self._gate.accept(pose.sid, pose.seq):
                st["dropped_old"] += 1
                return
        st["accepted"] += 1
        st["binary"] += binary
        self.last_format = "binary" if binary else "JSON"
        st["last_time"] = now
        trace = self.trace
        if trace is not None:
            trace.append((now, pose.ts, pose.seq))
        self._history.append((pose, now))
        self._slot.put((pose, now))
