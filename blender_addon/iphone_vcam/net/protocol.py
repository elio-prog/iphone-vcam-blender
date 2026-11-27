# SPDX-License-Identifier: GPL-3.0-or-later
"""Wire protocol v0: encode / decode / validate. Pure Python, no bpy, no threads.

Source of truth: docs/PROTOCOL.md. Golden vectors: tests/golden/*.json.
"""

import collections
import json
import math
import struct
from dataclasses import dataclass

PROTOCOL_VERSION = 0

DEFAULT_CONTROL_PORT = 9100
DEFAULT_POSE_PORT = 9101
DEFAULT_VIDEO_PORT = 9102

# USB (v1): the iPhone app listens on these ports; the Mac connects through usbmuxd.
PHONE_CONTROL_PORT = 9200   # control, same JSON lines as TCP 9100
PHONE_POSE_PORT = 9201      # poses as JSON lines (one v0 pose datagram per line)
PHONE_VIDEO_PORT = 9202     # video frames, same framing as TCP 9102

MAX_LINE_BYTES = 64 * 1024
MAX_POSE_DATAGRAM = 1024
MAX_VIDEO_PAYLOAD = 16 * 1024 * 1024

# Liveness (docs/PROTOCOL.md section 1.3)
STATE_MIN_RATE_HZ = 5           # Blender sends state at least this often
PHONE_PING_PERIOD = 1.0         # the phone sends clock_ping at least this often
PHONE_WATCHDOG_TIMEOUT = 1.5    # phone: Blender silent this long -> reconnect
CLIENT_IDLE_TIMEOUT = 3.0       # Blender: phone silent this long -> disconnected

TRACKING_STATES = ("normal", "limited", "notAvailable")
TRANSPORT_ACTIONS = ("play", "pause", "scrub")

CODEC_JPEG = 1
CODEC_H264 = 2
VIDEO_CODECS = (CODEC_JPEG, CODEC_H264)
CODEC_NAMES = {"jpeg": CODEC_JPEG, "h264": CODEC_H264}  # `codec` field of `stream` / `state`


class ProtocolError(ValueError):
    """A message that does not follow docs/PROTOCOL.md."""


# --- Small type checks ------------------------------------------------------

def _is_number(v):
    # bool is a subclass of int in Python: exclude it explicitly.
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _require(msg, key, check, what):
    if key not in msg or not check(msg[key]):
        raise ProtocolError(f"{msg.get('t')!r}: field {key!r} must be {what}")


def _optional(msg, key, check, what):
    if key in msg and not check(msg[key]):
        raise ProtocolError(f"{msg.get('t')!r}: field {key!r} must be {what}")


_is_str = lambda v: isinstance(v, str)  # noqa: E731
_is_bool = lambda v: isinstance(v, bool)  # noqa: E731
_is_port = lambda v: _is_int(v) and 0 < v < 65536  # noqa: E731
_is_pos_number = lambda v: _is_number(v) and v > 0  # noqa: E731
_is_str_or_none = lambda v: v is None or isinstance(v, str)  # noqa: E731


# --- Control channel validation --------------------------------------------

def _check_cmd(msg):
    cmd = msg.get("cmd")
    if cmd == "recenter":
        pass
    elif cmd == "record":
        _require(msg, "on", _is_bool, "a bool")
    elif cmd == "set":
        keys = [k for k in ("lens_mm", "scale", "smooth") if k in msg]
        if not keys:
            raise ProtocolError("'set' needs at least one of lens_mm, scale, smooth")
        _optional(msg, "lens_mm", _is_pos_number, "a number > 0")
        _optional(msg, "scale", _is_pos_number, "a number > 0")
        _optional(msg, "smooth", lambda v: _is_number(v) and 0 <= v <= 1, "a number in 0..1")
    elif cmd == "transport":
        _require(msg, "action", lambda v: v in TRANSPORT_ACTIONS, f"one of {TRANSPORT_ACTIONS}")
        if msg["action"] == "scrub":
            _require(msg, "frame", _is_int, "an int")
        else:
            _optional(msg, "frame", _is_int, "an int")
    elif cmd == "select_camera":
        _require(msg, "name", _is_str, "a string")
    elif cmd == "stream":
        _require(msg, "w", lambda v: _is_int(v) and v > 0, "an int > 0")
        _require(msg, "h", lambda v: _is_int(v) and v > 0, "an int > 0")
        _require(msg, "fps", _is_pos_number, "a number > 0")
        _optional(msg, "quality", lambda v: _is_int(v) and 1 <= v <= 100, "an int in 1..100")
        _optional(msg, "codec", lambda v: v in CODEC_NAMES, f"one of {tuple(CODEC_NAMES)}")
    else:
        raise ProtocolError(f"unknown command {cmd!r}")


def _check_hello(msg):
    _require(msg, "v", _is_int, "an int")
    _require(msg, "sid", _is_str, "a string")
    _optional(msg, "device", _is_str, "a string")
    _optional(msg, "ui", _is_str, "a string")


def _check_welcome(msg):
    _require(msg, "v", _is_int, "an int")
    _require(msg, "cameras", lambda v: isinstance(v, list) and all(map(_is_str, v)), "a list of strings")
    _require(msg, "active", _is_str_or_none, "a string or null")
    _require(msg, "fps", _is_pos_number, "a number > 0")
    _require(msg, "pose_port", _is_port, "a port number")
    _require(msg, "video_port", _is_port, "a port number")
    _optional(msg, "pose_formats", lambda v: isinstance(v, list) and all(map(_is_str, v)), "a list of strings")


def _check_state(msg):
    _require(msg, "frame", _is_int, "an int")
    for key in ("recording", "playing"):
        _optional(msg, key, _is_bool, "a bool")
    for key in ("lens_mm", "scale", "smooth"):
        _optional(msg, key, _is_number, "a number")
    _optional(msg, "take", _is_str_or_none, "a string or null")
    _optional(msg, "camera", _is_str_or_none, "a string or null")
    _optional(msg, "tracking", lambda v: v in TRACKING_STATES, f"one of {TRACKING_STATES}")
    _optional(msg, "codec", lambda v: v in CODEC_NAMES, f"one of {tuple(CODEC_NAMES)}")
    for key in ("frame_start", "frame_end"):
        _optional(msg, key, _is_int, "an int")
    _optional(msg, "cameras", lambda v: isinstance(v, list) and all(map(_is_str, v)), "a list of strings")


_CHECKERS = {
    # iPhone -> Blender
    "hello": _check_hello,
    "clock_ping": lambda m: _require(m, "t0", _is_number, "a number"),
    "cmd": _check_cmd,
    "bye": lambda m: None,
    # Blender -> iPhone
    "welcome": _check_welcome,
    "clock_pong": lambda m: (_require(m, "t0", _is_number, "a number"),
                             _require(m, "t1", _is_number, "a number")),
    "state": _check_state,
    "error": lambda m: _require(m, "msg", _is_str, "a string"),
}


def validate_control(msg):
    """Raise ProtocolError if `msg` is not a valid control message. Returns msg."""
    if not isinstance(msg, dict):
        raise ProtocolError("message must be a JSON object")
    t = msg.get("t")
    if not isinstance(t, str):
        raise ProtocolError("missing string field 't'")
    checker = _CHECKERS.get(t)
    if checker is None:
        raise ProtocolError(f"unknown message type {t!r}")
    checker(msg)
    return msg


def _reject_constant(name):
    raise ProtocolError(f"{name} is not valid JSON")


def _loads(data):
    if isinstance(data, (bytes, bytearray)):
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("not UTF-8") from exc
    try:
        return json.loads(data, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON: {exc.msg}") from exc


def _dumps(obj):
    try:
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise ProtocolError(str(exc)) from exc


def encode_line(msg):
    """Validate a control message and return it as UTF-8 bytes ending with '\\n'."""
    validate_control(msg)
    return (_dumps(msg) + "\n").encode("utf-8")


def decode_line(line):
    """Parse and validate one control line (str or bytes, newline optional)."""
    return validate_control(_loads(line))


class LineReader:
    """Splits a TCP byte stream into lines. Empty lines are skipped."""

    def __init__(self, max_bytes=MAX_LINE_BYTES):
        self.max_bytes = max_bytes
        self._buf = bytearray()

    def feed(self, data):
        """Add received bytes; return the list of complete lines (bytes, no newline)."""
        self._buf += data
        lines = []
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                break
            line = bytes(self._buf[:i]).rstrip(b"\r")
            del self._buf[:i + 1]
            if len(line) > self.max_bytes:
                raise ProtocolError("control line too long")
            if line.strip():
                lines.append(line)
        if len(self._buf) > self.max_bytes:
            raise ProtocolError("control line too long")
        return lines


# --- Message builders ---------------------------------------------------------

def msg_hello(sid, device=None, ui="landscapeRight"):
    msg = {"t": "hello", "v": PROTOCOL_VERSION, "sid": sid}
    if device is not None:
        msg["device"] = device
    if ui is not None:
        msg["ui"] = ui
    return msg


def msg_clock_ping(t0):
    return {"t": "clock_ping", "t0": t0}


def msg_cmd(cmd, **fields):
    return {"t": "cmd", "cmd": cmd, **fields}


def msg_bye():
    return {"t": "bye"}


POSE_FORMATS = ("json", "binary")  # what this side accepts on the UDP pose port


def msg_welcome(cameras, active, fps, pose_port, video_port):
    return {"t": "welcome", "v": PROTOCOL_VERSION, "cameras": list(cameras), "active": active,
            "fps": fps, "pose_port": pose_port, "video_port": video_port, "pose_formats": list(POSE_FORMATS)}


def msg_clock_pong(t0, t1):
    return {"t": "clock_pong", "t0": t0, "t1": t1}


def msg_state(frame, **fields):
    return {"t": "state", "frame": frame, **fields}


def msg_error(text):
    return {"t": "error", "msg": text}


# --- Pose ---------------------------------------------------------------------

@dataclass(frozen=True)
class Pose:
    """One tracking sample, raw ARKit frame. q is (x, y, z, w)."""
    sid: str
    seq: int
    ts: float
    p: tuple
    q: tuple
    trk: str = "normal"


def _float_tuple(values, n, name):
    if not isinstance(values, (list, tuple)) or len(values) != n or not all(map(_is_number, values)):
        raise ProtocolError(f"pose: {name!r} must be {n} finite numbers")
    return tuple(float(v) for v in values)


def _make_pose(sid, seq, ts, p, q, trk):
    if not _is_int(seq) or not 0 <= seq < 2 ** 32:
        raise ProtocolError("pose: 'seq' must be an int in 0..2^32-1")
    if not _is_number(ts):
        raise ProtocolError("pose: 'ts' must be a finite number")
    p = _float_tuple(p, 3, "p")
    q = _float_tuple(q, 4, "q")
    if math.fsum(v * v for v in q) < 1e-12:
        raise ProtocolError("pose: 'q' must not be zero")
    if trk not in TRACKING_STATES:
        raise ProtocolError(f"pose: 'trk' must be one of {TRACKING_STATES}")
    return Pose(sid=sid, seq=seq, ts=float(ts), p=p, q=q, trk=trk)


def encode_pose_json(pose):
    """v0 datagram (UTF-8 JSON bytes, no newline)."""
    return _dumps({"t": "pose", "sid": pose.sid, "seq": pose.seq, "ts": pose.ts,
                   "p": list(pose.p), "q": list(pose.q), "trk": pose.trk}).encode("utf-8")


def decode_pose_json(data):
    """Parse and validate a v0 pose datagram."""
    if len(data) > MAX_POSE_DATAGRAM:
        raise ProtocolError("pose datagram too large")
    msg = _loads(data)
    if not isinstance(msg, dict) or msg.get("t") != "pose":
        raise ProtocolError("not a pose message")
    if not isinstance(msg.get("sid"), str):
        raise ProtocolError("pose: 'sid' must be a string")
    return _make_pose(msg["sid"], msg.get("seq"), msg.get("ts"), msg.get("p"), msg.get("q"), msg.get("trk"))


# v1 binary pose: magic, ver, type, seq, ts, px py pz, qx qy qz qw, trk, pad
_POSE_STRUCT = struct.Struct("<2sBBIdfffffffB3x")
POSE_BINARY_SIZE = _POSE_STRUCT.size  # 48
POSE_MAGIC = b"VC"
POSE_BINARY_VERSION = 1
POSE_TYPE = 1


def encode_pose_binary(pose):
    """v1 48-byte pose (sid is not carried)."""
    return _POSE_STRUCT.pack(POSE_MAGIC, POSE_BINARY_VERSION, POSE_TYPE, pose.seq, pose.ts,
                             *pose.p, *pose.q, TRACKING_STATES.index(pose.trk))


def is_binary_pose(data):
    return len(data) == POSE_BINARY_SIZE and bytes(data[:2]) == POSE_MAGIC


def decode_pose_binary(data):
    if len(data) != POSE_BINARY_SIZE:
        raise ProtocolError(f"binary pose must be {POSE_BINARY_SIZE} bytes")
    magic, ver, typ, seq, ts, px, py, pz, qx, qy, qz, qw, trk = _POSE_STRUCT.unpack(data)
    if magic != POSE_MAGIC:
        raise ProtocolError("binary pose: bad magic")
    if ver != POSE_BINARY_VERSION:
        raise ProtocolError(f"binary pose: unsupported version {ver}")
    if typ != POSE_TYPE:
        raise ProtocolError(f"binary pose: unknown type {typ}")
    if trk >= len(TRACKING_STATES):
        raise ProtocolError(f"binary pose: bad tracking state {trk}")
    return _make_pose("", seq, ts, (px, py, pz), (qx, qy, qz, qw), TRACKING_STATES[trk])


class SeqGate:
    """Newest-wins filter: accept a pose only if its seq is newer for the current sid.

    A new sid (app restarted) becomes the current session and resets the counter;
    poses from older sessions are then dropped.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.sid = None
        self.last_seq = -1
        self._old_sids = set()

    def accept(self, sid, seq):
        if sid != self.sid:
            if sid in self._old_sids:
                return False
            if self.sid is not None:
                self._old_sids.add(self.sid)
            self.sid = sid
            self.last_seq = -1
        if seq <= self.last_seq:
            return False
        self.last_seq = seq
        return True


# --- Video frames ---------------------------------------------------------------

_VIDEO_STRUCT = struct.Struct("<2sBBIIQHHI")
VIDEO_HEADER_SIZE = _VIDEO_STRUCT.size  # 28
VIDEO_MAGIC = b"VF"
VIDEO_VERSION = 0


@dataclass(frozen=True)
class VideoHeader:
    codec: int
    frame_id: int
    pose_seq: int
    render_time_ns: int
    w: int
    h: int
    length: int


def encode_video_frame(codec, frame_id, pose_seq, render_time_ns, w, h, payload):
    """Header + payload bytes, ready to send."""
    if codec not in VIDEO_CODECS:
        raise ProtocolError(f"unknown codec {codec}")
    if len(payload) > MAX_VIDEO_PAYLOAD:
        raise ProtocolError("video payload too large")
    header = _VIDEO_STRUCT.pack(VIDEO_MAGIC, VIDEO_VERSION, codec, frame_id & 0xFFFFFFFF,
                                pose_seq & 0xFFFFFFFF, render_time_ns, w, h, len(payload))
    return header + bytes(payload)


def decode_video_header(data):
    if len(data) != VIDEO_HEADER_SIZE:
        raise ProtocolError(f"video header must be {VIDEO_HEADER_SIZE} bytes")
    magic, ver, codec, frame_id, pose_seq, rt, w, h, length = _VIDEO_STRUCT.unpack(data)
    if magic != VIDEO_MAGIC:
        raise ProtocolError("video: bad magic")
    if ver != VIDEO_VERSION:
        raise ProtocolError(f"video: unsupported version {ver}")
    if codec not in VIDEO_CODECS:
        raise ProtocolError(f"video: unknown codec {codec}")
    if length > MAX_VIDEO_PAYLOAD:
        raise ProtocolError("video: payload too large")
    return VideoHeader(codec, frame_id, pose_seq, rt, w, h, length)


class VideoFrameReader:
    """Splits a TCP byte stream into (VideoHeader, payload) frames."""

    def __init__(self):
        self._buf = bytearray()
        self._header = None

    def feed(self, data):
        self._buf += data
        frames = []
        while True:
            if self._header is None:
                if len(self._buf) < VIDEO_HEADER_SIZE:
                    break
                self._header = decode_video_header(bytes(self._buf[:VIDEO_HEADER_SIZE]))
                del self._buf[:VIDEO_HEADER_SIZE]
            n = self._header.length
            if len(self._buf) < n:
                break
            frames.append((self._header, bytes(self._buf[:n])))
            del self._buf[:n]
            self._header = None
        return frames


# --- Connection link (QR code) ------------------------------------------------
# iphvcam://<Mac IP>:<control port> — scanned with the iPhone Camera app, opens VCam.

CONNECT_SCHEME = "iphvcam"


def connect_url(host, port):
    return f"{CONNECT_SCHEME}://{host}:{int(port)}"


def parse_connect_url(url):
    """'iphvcam://192.168.0.33:9100' -> ('192.168.0.33', 9100). Port defaults to 9100."""
    prefix = CONNECT_SCHEME + "://"
    if not url.lower().startswith(prefix):
        raise ProtocolError(f"not an {CONNECT_SCHEME}:// link")
    rest = url[len(prefix):].split("/", 1)[0].split("?", 1)[0]
    host, sep, port = rest.rpartition(":")
    if not sep:
        host, port = rest, str(DEFAULT_CONTROL_PORT)
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ProtocolError(f"bad connection link {url!r}")
    return host, int(port)


# --- H.264 payload (codec 2) ---------------------------------------------------
# One or more access units (one coded picture each, Annex B start codes inside),
# each prefixed by its length as u32 little-endian. Keyframes carry SPS + PPS.

_AU_LEN = struct.Struct("<I")
NAL_SLICE, NAL_IDR, NAL_SEI, NAL_SPS, NAL_PPS, NAL_AUD = 1, 5, 6, 7, 8, 9


def pack_access_units(units):
    return b"".join(_AU_LEN.pack(len(u)) + bytes(u) for u in units)


def unpack_access_units(payload):
    units, i, n = [], 0, len(payload)
    while i < n:
        if n - i < _AU_LEN.size:
            raise ProtocolError("h264: truncated access unit length")
        (size,) = _AU_LEN.unpack_from(payload, i)
        i += _AU_LEN.size
        if size == 0 or i + size > n:
            raise ProtocolError("h264: bad access unit length")
        units.append(bytes(payload[i:i + size]))
        i += size
    return units


def split_nal_units(au):
    """Annex B bytes -> list of NAL units (start codes removed)."""
    data = bytes(au)
    starts, i = [], 0
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    nals = []
    for k, s in enumerate(starts):
        end = starts[k + 1] - 3 if k + 1 < len(starts) else len(data)
        nal = data[s:end]
        if k + 1 < len(starts) and nal.endswith(b"\x00"):  # 4-byte start code of the next NAL
            nal = nal[:-1]
        if nal:
            nals.append(nal)
    return nals


def nal_type(nal):
    return nal[0] & 0x1F


def is_keyframe(au):
    """True for an IDR picture (decodable on its own, carries SPS/PPS)."""
    return any(nal_type(n) == NAL_IDR for n in split_nal_units(au))


# --- Clock sync -----------------------------------------------------------------

class ClockSync:
    """NTP-style offset estimate: keeps the min-RTT sample among the last `window`.

    host_time = phone_time + offset.
    """

    def __init__(self, window=20):
        self._samples = collections.deque(maxlen=window)

    def add_sample(self, t0, t1, t2):
        rtt = t2 - t0
        if rtt < 0:
            return  # clock went backwards or bogus pong: ignore
        self._samples.append((rtt, t1 - (t0 + t2) / 2.0))

    @property
    def ready(self):
        return bool(self._samples)

    def _best(self):
        if not self._samples:
            raise RuntimeError("no clock sample yet")
        return min(self._samples)

    @property
    def rtt(self):
        return self._best()[0]

    @property
    def offset(self):
        return self._best()[1]

    def to_host(self, t_local):
        return t_local + self.offset
