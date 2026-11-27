# SPDX-License-Identifier: GPL-3.0-or-later
"""Video feedback server (no bpy): encode + send off the main thread, newest wins.

The main thread only copies the rendered pixels and calls submit(). One encoder
thread compresses the newest submitted frame; each viewer has its own sender
thread with a single overwritable slot, so a slow viewer just skips frames.

H.264 viewers cannot skip a picture (the next ones are coded against it): their
pending message may grow to MAX_H264_PENDING pictures; past that, everything
pending is dropped, the viewer waits for a keyframe and one is requested. A
keyframe always replaces whatever is pending (it decodes on its own).
"""

import select
import socket
import threading
import time

from . import protocol as proto
from . import netinfo
from .slot import LatestSlot


MAX_H264_PENDING = 3  # pictures (~100 ms at 30 fps) before resyncing on a keyframe


class _Viewer:
    def __init__(self, server, sock, ip, codec=proto.CODEC_JPEG):
        self.server = server
        self.sock = sock
        self.ip = ip
        self.codec = codec
        self.need_key = codec == proto.CODEC_H264
        self.slot = LatestSlot()
        self._h264 = []          # pending H.264 messages, sent together
        self._h264_lock = threading.Lock()
        self.wake = threading.Event()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"vcam-video-{ip}", daemon=True)

    def offer(self, packet):
        self.slot.put(packet)
        self.wake.set()

    def offer_h264(self, packet, key):
        """Queue an H.264 message; False if the viewer needs a keyframe to resync."""
        with self._h264_lock:
            if key:
                self._h264 = [packet]
                self.need_key = False
            elif self.need_key:
                return False
            elif len(self._h264) >= MAX_H264_PENDING:
                self._h264 = []
                self.need_key = True
                return False
            else:
                self._h264.append(packet)
        self.wake.set()
        return True

    def set_codec(self, codec):
        with self._h264_lock:
            if codec != self.codec:
                self.codec = codec
                self._h264 = []
                self.need_key = codec == proto.CODEC_H264

    def _take(self):
        """Next bytes to send: JPEG slot (also used when H.264 fell back), else pending H.264."""
        packet = self.slot.take()
        if packet is not None:
            return packet
        with self._h264_lock:
            packets, self._h264 = self._h264, []
        return b"".join(packets) if packets else None

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self.wake.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self.server._forget(self)

    def _peer_closed(self):
        """The phone never sends on this channel: readable means it hung up."""
        try:
            readable, _, _ = select.select([self.sock], [], [], 0)
            return bool(readable) and self.sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _run(self):
        while not self.closed.is_set():
            if not self.wake.wait(0.2):
                if self._peer_closed():
                    self.close()
                    return
                continue
            self.wake.clear()
            packet = self._take()
            if packet is None:
                continue
            t0 = time.perf_counter()
            try:
                self.sock.sendall(packet)
            except OSError:
                self.close()
                return
            self.server._record("send_ms", (time.perf_counter() - t0) * 1000.0)


class VideoServer:
    def __init__(self, host="0.0.0.0", port=proto.DEFAULT_VIDEO_PORT, encoder=None, h264_factory=None):
        if encoder is None:
            from ..render.encoder import encode_jpeg as encoder
        self.host = host
        self.requested_port = port
        self.port = None
        self.quality = 70
        self.fps = 30.0
        self._encode = encoder
        self._h264_factory = h264_factory   # (w, h, fps, quality) -> H264Encoder-like; None = default
        self._h264 = None
        self._h264_failed = ""              # why H.264 is off (viewers then get JPEG)
        self._want_key = False
        self._codec_by_ip = {}
        self._listener = None
        self._threads = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._viewers = []
        self._allowed = {"127.0.0.1"}
        self._pending = LatestSlot()
        self._wake = threading.Event()
        self._frame_id = 0
        self.last_error = ""
        self.stats = {"submitted": 0, "encoded": 0, "dropped": 0, "bytes": 0, "bytes_total": 0,
                      "encode_ms": 0.0, "send_ms": 0.0, "keyframes": 0, "resyncs": 0}

    # -- lifecycle --

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            netinfo.allow_quick_rebind(sock)
            sock.bind((self.host, self.requested_port))
            sock.listen(4)
            sock.settimeout(0.2)
        except OSError:
            sock.close()
            raise
        self._listener = sock
        self.port = sock.getsockname()[1]
        self._stop.clear()
        self._threads = [threading.Thread(target=self._accept_loop, name="vcam-video-accept", daemon=True),
                         threading.Thread(target=self._encode_loop, name="vcam-video-encode", daemon=True)]
        for th in self._threads:
            th.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        for th in self._threads:
            th.join(timeout=1.0)
        self._threads = []
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._lock:
            viewers = list(self._viewers)
        for v in viewers:
            v.close()
            v.thread.join(timeout=1.0)

    # -- main-thread API --

    def set_allowed_ips(self, ips):
        """Only these addresses may open the video stream (the phone + this Mac)."""
        with self._lock:
            self._allowed = set(ips)

    def set_codec(self, ip, codec_name):
        """Codec the viewer at `ip` asked for ("jpeg" | "h264"); applies to open streams too."""
        codec = proto.CODEC_NAMES.get(codec_name, proto.CODEC_JPEG)
        with self._lock:
            self._codec_by_ip[ip] = codec
            viewers = [v for v in self._viewers if v.ip == ip]
        for v in viewers:
            v.set_codec(codec)
        if codec == proto.CODEC_H264:
            self._want_key = True
            if self._h264_factory is None and not self._h264_failed:
                from ..render import h264
                if not h264.available():  # e.g. Blender < 5.1: no PyAV wheel for its Python
                    self._h264_failed = "PyAV (H.264) not available in this Blender"

    def codec_for(self, ip):
        """Codec actually sent to `ip` ("jpeg" | "h264"): JPEG when H.264 is unavailable."""
        with self._lock:
            codec = self._codec_by_ip.get(ip, proto.CODEC_JPEG)
        return "h264" if codec == proto.CODEC_H264 and not self._h264_failed else "jpeg"

    @property
    def h264_error(self):
        return self._h264_failed

    @property
    def viewer_count(self):
        with self._lock:
            return len(self._viewers)

    @property
    def has_viewers(self):
        return self.viewer_count > 0

    def submit(self, rgba, pose_seq, render_time_ns):
        """Hand over a rendered frame (H, W, 4) uint8, top row first. Never blocks.

        The array must not be modified afterwards (pass a copy). False if nobody watches.
        """
        if not self.has_viewers:
            return False
        if self._pending.peek() is not None:
            self.stats["dropped"] += 1
        self._pending.put((rgba, int(pose_seq) & 0xFFFFFFFF, int(render_time_ns)))
        self.stats["submitted"] += 1
        self._wake.set()
        return True

    @property
    def busy(self):
        """True while a frame waits for the encoder: rendering another one now is wasted work."""
        return self._pending.peek() is not None

    # -- internals --

    def _record(self, key, value_ms):
        self.stats[key] = 0.9 * self.stats[key] + 0.1 * value_ms if self.stats[key] else value_ms

    def _forget(self, viewer):
        with self._lock:
            if viewer in self._viewers:
                self._viewers.remove(viewer)

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                sock, addr = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                allowed = addr[0] in self._allowed
            if not allowed:
                sock.close()
                continue
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
            with self._lock:
                viewer = _Viewer(self, sock, addr[0], self._codec_by_ip.get(addr[0], proto.CODEC_JPEG))
                self._viewers.append(viewer)
            if viewer.codec == proto.CODEC_H264:
                self._want_key = True
            viewer.thread.start()

    def _encode_loop(self):
        while not self._stop.is_set():
            self._wake.wait(0.2)
            self._wake.clear()
            item = self._pending.take()
            if item is None:
                continue
            rgba, pose_seq, render_time_ns = item
            with self._lock:
                viewers = list(self._viewers)
            h264_viewers = [v for v in viewers if v.codec == proto.CODEC_H264 and not self._h264_failed]
            jpeg_viewers = [v for v in viewers if v not in h264_viewers]
            if h264_viewers:
                self._send_h264(h264_viewers, rgba, pose_seq, render_time_ns)
            if jpeg_viewers:
                self._send_jpeg(jpeg_viewers, rgba, pose_seq, render_time_ns)

    def _next_id(self):
        frame_id = self._frame_id
        self._frame_id = (self._frame_id + 1) & 0xFFFFFFFF
        return frame_id

    def _sent(self, payload, t0):
        self._record("encode_ms", (time.perf_counter() - t0) * 1000.0)
        self.stats["encoded"] += 1
        self.stats["bytes"] = len(payload)
        self.stats["bytes_total"] += len(payload)

    def _send_jpeg(self, viewers, rgba, pose_seq, render_time_ns):
        t0 = time.perf_counter()
        try:
            payload = self._encode(rgba, self.quality)
        except Exception as exc:  # keep the thread alive; the panel shows the error
            self.last_error = f"{type(exc).__name__}: {exc}"
            return
        self._sent(payload, t0)
        h, w = rgba.shape[:2]
        packet = proto.encode_video_frame(proto.CODEC_JPEG, self._next_id(), pose_seq, render_time_ns,
                                          w, h, payload)
        for v in viewers:
            v.offer(packet)

    def _h264_encoder(self, w, h):
        enc = self._h264
        if enc is not None and enc.matches(w, h, self.fps, self.quality):
            return enc
        if enc is not None:
            enc.close()
        if self._h264_factory is None:
            from ..render.h264 import H264Encoder as factory
        else:
            factory = self._h264_factory
        self._h264 = factory(w, h, self.fps, self.quality)
        self._want_key = True
        return self._h264

    def _send_h264(self, viewers, rgba, pose_seq, render_time_ns):
        t0 = time.perf_counter()
        h, w = rgba.shape[:2]
        try:
            enc = self._h264_encoder(w, h)
            want_key, self._want_key = self._want_key, False
            units, key = enc.encode(rgba, keyframe=want_key)
        except Exception as exc:  # no PyAV / no hardware encoder: these viewers fall back to JPEG
            self._h264_failed = f"{type(exc).__name__}: {exc}"
            self._h264 = None
            self._send_jpeg(viewers, rgba, pose_seq, render_time_ns)
            return
        if not units:
            return
        payload = proto.pack_access_units(units)
        self._sent(payload, t0)
        if key:
            self.stats["keyframes"] += 1
        self.stats["h264"] = dict(getattr(enc, "timings", {}), nudges=getattr(enc, "nudges", 0),
                                  encoder=getattr(enc, "name", None) or "h264")
        packet = proto.encode_video_frame(proto.CODEC_H264, self._next_id(), pose_seq, render_time_ns,
                                          enc.w, enc.h, payload)
        for v in viewers:
            if not v.offer_h264(packet, key):
                if not self._want_key:
                    self.stats["resyncs"] += 1
                self._want_key = True
