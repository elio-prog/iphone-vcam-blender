#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fake iPhone: talks protocol v0 to the Blender add-on, no phone needed.

- control TCP: hello, clock sync, commands (record, stream...), bye
- pose UDP: a scripted camera path at ~60 Hz, in the raw ARKit frame
- video TCP (optional): receives frames, measures fps and motion-to-photon latency

Example:
    python3 tools/fake_iphone.py --host 127.0.0.1 --path dolly --duration 10 --record
"""

import argparse
import math
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender_addon"))

import numpy as np  # noqa: E402

from iphone_vcam.core import quat as Q  # noqa: E402
from iphone_vcam.net import protocol as proto  # noqa: E402

EYE_HEIGHT = 1.5  # metres, ARKit +Y


# --- Camera paths (ARKit frame: Y-up, camera looks along -Z) -------------------

def _ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3.0 - 2.0 * x)


def path_static(t, duration):
    return np.array([0.0, EYE_HEIGHT, 0.0]), Q.identity()


def path_dolly(t, duration, distance=1.0):
    """Walk `distance` metres straight forward (ARKit -Z), eased in and out."""
    return np.array([0.0, EYE_HEIGHT, -distance * _ease(t / duration)]), Q.identity()


def path_orbit(t, duration, radius=2.0):
    """One full turn around a point `radius` metres in front, always facing it."""
    a = 2.0 * math.pi * t / duration
    center = np.array([0.0, EYE_HEIGHT, -radius])
    p = center + radius * np.array([math.sin(a), 0.0, math.cos(a)])
    return p, Q.from_axis_angle([0, 1, 0], a)


def path_crane(t, duration):
    """Rise from 1 m to 3 m while tilting down 35 degrees."""
    s = _ease(t / duration)
    return np.array([0.0, 1.0 + 2.0 * s, 0.0]), Q.from_axis_angle([1, 0, 0], -math.radians(35) * s)


def path_handheld(t, duration):
    """Standing still with a small, deterministic hand shake (~1 cm, ~1 degree)."""
    p = np.array([
        0.006 * math.sin(2 * math.pi * 1.3 * t) + 0.003 * math.sin(2 * math.pi * 4.1 * t),
        EYE_HEIGHT + 0.005 * math.sin(2 * math.pi * 0.9 * t + 1.0),
        0.004 * math.sin(2 * math.pi * 1.7 * t + 2.0),
    ])
    yaw = math.radians(1.0) * math.sin(2 * math.pi * 0.7 * t)
    pitch = math.radians(0.8) * math.sin(2 * math.pi * 1.1 * t + 0.5)
    q = Q.multiply(Q.from_axis_angle([0, 1, 0], yaw), Q.from_axis_angle([1, 0, 0], pitch))
    return p, q


PATHS = {
    "static": path_static,
    "dolly": path_dolly,
    "orbit": path_orbit,
    "crane": path_crane,
    "handheld": path_handheld,
}


def percentile(values, pct):
    if not values:
        return None
    return float(np.percentile(np.asarray(values), pct))


# --- Low-level phone (for tests): one pose / one command at a time ------------------

class PhoneClient:
    def __init__(self, host, port, sid=None, timeout=3.0):
        self.host = host
        self.sid = sid or str(uuid.uuid4())
        self.timeout = timeout
        self.seq = 0
        self.welcome = None
        self.messages = []
        self._lock = threading.Lock()
        self._tcp = socket.create_connection((host, port), timeout=timeout)
        self._tcp.settimeout(None)
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        self._heartbeat = threading.Thread(target=self._beat, daemon=True)
        self._heartbeat.start()

    def _beat(self):
        while not self._closed.wait(proto.PHONE_PING_PERIOD):
            try:
                self.send(proto.msg_clock_ping(time.perf_counter()))
            except OSError:
                return

    def _read(self):
        reader = proto.LineReader()
        while True:
            try:
                data = self._tcp.recv(65536)
            except OSError:
                return
            if not data:
                return
            for line in reader.feed(data):
                msg = proto.decode_line(line)
                with self._lock:
                    self.messages.append(msg)

    def last(self, t):
        with self._lock:
            for msg in reversed(self.messages):
                if msg["t"] == t:
                    return msg
        return None

    def send(self, msg):
        self._tcp.sendall(proto.encode_line(msg))

    def hello(self):
        self.send(proto.msg_hello(self.sid, device="PhoneClient"))
        end = time.perf_counter() + self.timeout
        while time.perf_counter() < end:
            self.welcome = self.last("welcome")
            if self.welcome:
                return self.welcome
            time.sleep(0.005)
        raise ConnectionError("no 'welcome' from Blender")

    def send_cmd(self, cmd, **fields):
        self.send(proto.msg_cmd(cmd, **fields))

    def send_pose(self, p, q=(0.0, 0.0, 0.0, 1.0), trk="normal"):
        self.seq += 1
        pose = proto.Pose(self.sid, self.seq, 0.0, tuple(map(float, p)), tuple(map(float, q)), trk)
        self._udp.sendto(proto.encode_pose_json(pose), (self.host, self.welcome["pose_port"]))

    def close(self, bye=True):
        self._closed.set()
        try:
            if bye:
                self.send(proto.msg_bye())
            self._tcp.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._tcp.close()
        self._udp.close()
        self._thread.join(timeout=1.0)
        self._heartbeat.join(timeout=1.0)


# --- The fake phone --------------------------------------------------------------

class FakeIPhone:
    def __init__(self, host, control_port=proto.DEFAULT_CONTROL_PORT, path="dolly", duration=10.0,
                 rate=60.0, record=False, countdown=0.0, video=False, stream=(960, 540, 30, 70),
                 codec="jpeg", clock_pings=20, timeout=3.0, lead_in=0.5, log=print):
        if path not in PATHS:
            raise ValueError(f"unknown path {path!r}, choose from {sorted(PATHS)}")
        self.host = host
        self.control_port = control_port
        self.path = PATHS[path]
        self.duration = float(duration)
        self.rate = float(rate)
        self.record = record
        self.countdown = float(countdown)
        # Poses sent before REC so Blender has tracking when the take starts.
        self.lead_in = float(lead_in) if record else 0.0
        self.video = video
        self.stream = stream
        self.codec = codec
        self.codecs_seen = {}
        self.video_bytes = 0
        self.decoded = 0          # H.264 pictures decoded (needs PyAV), to prove the stream is valid
        self.decode_errors = 0
        self._h264_decoder = None
        self.clock_pings = clock_pings
        self.timeout = timeout
        self.log = log

        self.sid = str(uuid.uuid4())
        self.clock = proto.ClockSync()
        self.welcome = None
        self.last_state = None
        self.states = 0
        self.errors = []
        self.pongs = 0
        self.frames = 0
        self.latencies = []
        self.last_frame = None  # (VideoHeader, JPEG bytes)

        self._welcome_event = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._send_times = {}  # pose seq -> local send time
        self._tcp = None
        self._threads = []

    # -- helpers --

    @staticmethod
    def now():
        return time.perf_counter()

    def _send(self, msg):
        self._tcp.sendall(proto.encode_line(msg))

    def _spawn(self, target):
        th = threading.Thread(target=target, daemon=True)
        th.start()
        self._threads.append(th)

    # -- control channel --

    def _control_reader(self):
        reader = proto.LineReader()
        while not self._stop.is_set():
            try:
                data = self._tcp.recv(65536)
            except OSError:
                break
            if not data:
                break
            for line in reader.feed(data):
                try:
                    self._on_control(proto.decode_line(line))
                except proto.ProtocolError as exc:
                    self.log(f"[fake_iphone] bad control message: {exc}")

    def _on_control(self, msg):
        t = msg["t"]
        if t == "welcome":
            self.welcome = msg
            self._welcome_event.set()
        elif t == "clock_pong":
            self.clock.add_sample(msg["t0"], msg["t1"], self.now())
            self.pongs += 1
        elif t == "state":
            changed = {k: v for k, v in msg.items() if (self.last_state or {}).get(k) != v and k != "frame"}
            self.last_state = msg
            self.states += 1
            if changed:
                self.log(f"[fake_iphone] state frame={msg['frame']} {changed}")
        elif t == "error":
            self.errors.append(msg["msg"])
            self.log(f"[fake_iphone] Blender error: {msg['msg']}")

    def _sync_clock(self):
        for _ in range(self.clock_pings):
            self._send(proto.msg_clock_ping(self.now()))
            time.sleep(0.01)
        deadline = self.now() + 1.0
        while self.pongs < self.clock_pings and self.now() < deadline:
            time.sleep(0.01)

    # -- video channel --

    def _video_reader(self):
        try:
            sock = socket.create_connection((self.host, self.welcome["video_port"]), timeout=self.timeout)
        except OSError as exc:
            self.log(f"[fake_iphone] video connection failed: {exc}")
            return
        sock.settimeout(0.2)
        reader = proto.VideoFrameReader()
        with sock:
            while not self._stop.is_set():
                try:
                    data = sock.recv(1 << 16)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                try:
                    frames = reader.feed(data)
                except proto.ProtocolError as exc:
                    self.log(f"[fake_iphone] bad video stream: {exc}")
                    break
                now = self.now()
                for header, payload in frames:
                    self.frames += 1
                    self.last_frame = (header, payload)
                    self.video_bytes += len(payload)
                    self.codecs_seen[header.codec] = self.codecs_seen.get(header.codec, 0) + 1
                    if header.codec == proto.CODEC_H264:
                        self._decode_h264(payload)
                    with self._lock:
                        sent = self._send_times.get(header.pose_seq)
                    if sent is not None:
                        self.latencies.append(now - sent)

    def _decode_h264(self, payload):
        """Decode every picture, like the phone must (skipping one breaks the following ones)."""
        try:
            import av
        except ImportError:
            return
        if self._h264_decoder is None:
            self._h264_decoder = av.CodecContext.create("h264", "r")
        try:
            for unit in proto.unpack_access_units(payload):
                self.decoded += len(self._h264_decoder.decode(av.Packet(unit)))
        except (proto.ProtocolError, av.error.FFmpegError):
            self.decode_errors += 1

    # -- pose stream --

    def _stream_poses(self, udp, pose_addr):
        n = int(round((self.lead_in + self.duration) * self.rate))
        lead = int(round(self.lead_in * self.rate))
        start = self.now()
        next_ping = start + proto.PHONE_PING_PERIOD
        for seq in range(n + 1):
            t = seq / self.rate
            delay = start + t - self.now()
            if delay > 0:
                time.sleep(delay)
            if self.record and seq == lead:
                self._send(proto.msg_cmd("record", on=True))
            p, q = self.path(max(0.0, t - self.lead_in), self.duration)
            now = self.now()
            if now >= next_ping:  # heartbeat + keeps the clock sync fresh
                self._send(proto.msg_clock_ping(now))
                next_ping = now + proto.PHONE_PING_PERIOD
            ts = self.clock.to_host(now) if self.clock.ready else 0.0
            pose = proto.Pose(self.sid, seq, ts, tuple(float(v) for v in p), tuple(float(v) for v in q), "normal")
            udp.sendto(proto.encode_pose_json(pose), pose_addr)
            with self._lock:
                self._send_times[seq] = now
                self._send_times.pop(seq - 600, None)  # keep ~10 s of history
        return n + 1

    # -- session --

    def run(self):
        """Run a full session. Returns a summary dict. Raises ConnectionError if Blender is absent."""
        try:
            self._tcp = socket.create_connection((self.host, self.control_port), timeout=self.timeout)
        except OSError as exc:
            raise ConnectionError(
                f"cannot reach {self.host}:{self.control_port} ({exc}). "
                "Is Blender running with the iPhone VCam server started?") from exc
        self._tcp.settimeout(None)
        self._tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._spawn(self._control_reader)
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        poses_sent = 0
        try:
            self._send(proto.msg_hello(self.sid, device="fake_iphone"))
            if not self._welcome_event.wait(self.timeout):
                raise ConnectionError("no 'welcome' from Blender")
            self.log(f"[fake_iphone] connected: {self.welcome}")
            self._sync_clock()
            if self.clock.ready:
                self.log(f"[fake_iphone] clock offset {self.clock.offset:+.6f} s, rtt {self.clock.rtt * 1000:.2f} ms")

            if self.video:
                w, h, fps, quality = self.stream
                extra = {"codec": self.codec} if self.codec != "jpeg" else {}
                self._send(proto.msg_cmd("stream", w=w, h=h, fps=fps, quality=quality, **extra))
                self._spawn(self._video_reader)
            if self.record:
                for i in range(int(self.countdown), 0, -1):
                    self.log(f"[fake_iphone] {i}...")
                    time.sleep(1.0)

            pose_addr = (self.host, self.welcome["pose_port"])
            poses_sent = self._stream_poses(udp, pose_addr)

            if self.record:
                self._send(proto.msg_cmd("record", on=False))
            time.sleep(0.3)  # let the last state / frames arrive
            self._send(proto.msg_bye())
        finally:
            self._stop.set()
            udp.close()
            try:
                self._tcp.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._tcp.close()
            for th in self._threads:
                th.join(timeout=1.0)

        lat_ms = [x * 1000.0 for x in self.latencies]
        return {
            "sid": self.sid,
            "poses_sent": poses_sent,
            "clock_offset_s": self.clock.offset if self.clock.ready else None,
            "clock_rtt_ms": self.clock.rtt * 1000.0 if self.clock.ready else None,
            "states_received": self.states,
            "last_state": self.last_state,
            "errors": self.errors,
            "video_frames": self.frames,
            "video_fps": self.frames / self.duration if self.video and self.duration > 0 else None,
            "latency_ms_p50": percentile(lat_ms, 50),
            "latency_ms_p95": percentile(lat_ms, 95),
            "video_size": [self.last_frame[0].w, self.last_frame[0].h] if self.last_frame else None,
            "jpeg_bytes": len(self.last_frame[1]) if self.last_frame else None,
            "video_codecs": {("jpeg" if k == proto.CODEC_JPEG else "h264"): n for k, n in self.codecs_seen.items()},
            "video_mbps": self.video_bytes * 8 / self.duration / 1e6 if self.video and self.duration > 0 else None,
            "h264_decoded": self.decoded,
            "h264_decode_errors": self.decode_errors,
        }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="Mac running Blender (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=proto.DEFAULT_CONTROL_PORT, help="control TCP port")
    ap.add_argument("--path", choices=sorted(PATHS), default="dolly", help="camera move to simulate")
    ap.add_argument("--duration", type=float, default=10.0, help="seconds of poses to send")
    ap.add_argument("--rate", type=float, default=60.0, help="poses per second")
    ap.add_argument("--record", action="store_true", help="record a take during the move")
    ap.add_argument("--countdown", type=float, default=0.0, help="seconds of 3-2-1 before recording")
    ap.add_argument("--video", action="store_true", help="also receive the viewfinder video")
    ap.add_argument("--stream", default="960x540@30q70", help="video request, WxH@FPSqQUALITY")
    ap.add_argument("--codec", choices=("jpeg", "h264"), default="jpeg", help="video codec to ask for")
    ap.add_argument("--save-frame", metavar="PATH", help="write the last received video frame (JPEG) there")
    ap.add_argument("--json", action="store_true", help="print the summary as one JSON line")
    args = ap.parse_args(argv)

    size, _, rest = args.stream.partition("@")
    fps, _, quality = rest.partition("q")
    w, _, h = size.partition("x")
    phone = FakeIPhone(args.host, args.port, path=args.path, duration=args.duration, rate=args.rate,
                       record=args.record, countdown=args.countdown, video=args.video,
                       stream=(int(w), int(h), float(fps), int(quality or 70)), codec=args.codec)
    try:
        summary = phone.run()
    except ConnectionError as exc:
        print(f"[fake_iphone] {exc}", file=sys.stderr)
        return 1
    if args.save_frame and phone.last_frame is not None and phone.last_frame[0].codec == proto.CODEC_JPEG:
        Path(args.save_frame).write_bytes(phone.last_frame[1])
    if args.json:
        import json
        print(json.dumps(summary))
        return 0
    print("[fake_iphone] summary:")
    for key, value in summary.items():
        print(f"  {key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
