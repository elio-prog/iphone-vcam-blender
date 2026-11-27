# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal usbmuxd client (no bpy): talk to an iPhone over the USB cable.

macOS runs usbmuxd (unix socket /var/run/usbmuxd); on Windows Apple's "Apple Mobile
Device Service" (installed with the Apple Devices app or iTunes) speaks the same
protocol on TCP 127.0.0.1:27015. A "Connect" request turns the socket into a raw TCP stream to a port the iPhone app listens on. Protocol:
16-byte header (length, version 1, message type 8 = plist, tag) + XML plist.
Written from the usbmuxd plist protocol; no code copied.
"""

import os
import plistlib
import socket
import struct
import sys

SOCKET_PATH = "/var/run/usbmuxd"           # macOS / Linux
WINDOWS_ADDRESS = ("127.0.0.1", 27015)      # Windows: Apple Mobile Device Service
_HEADER = struct.Struct("<IIII")
_VERSION = 1
_TYPE_PLIST = 8

RESULT_OK = 0
RESULT_BAD_DEVICE = 2
RESULT_CONNECTION_REFUSED = 3


class UsbmuxError(OSError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _send(sock, message, tag):
    body = plistlib.dumps(dict(message, ClientVersionString="iphone_vcam", ProgName="iphone_vcam"))
    sock.sendall(_HEADER.pack(_HEADER.size + len(body), _VERSION, _TYPE_PLIST, tag) + body)


def _recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise UsbmuxError("usbmuxd closed the connection")
        data += chunk
    return bytes(data)


def _receive(sock):
    length, _version, _type, _tag = _HEADER.unpack(_recv_exact(sock, _HEADER.size))
    if length < _HEADER.size or length > 1 << 20:
        raise UsbmuxError(f"bad usbmuxd message length {length}")
    return plistlib.loads(_recv_exact(sock, length - _HEADER.size))


def parse_address(text):
    """"UNIX:/path" or "/path" -> path; "host:port" -> (host, port) (libimobiledevice's
    USBMUXD_SOCKET_ADDRESS convention)."""
    text = text.strip()
    if text.upper().startswith("UNIX:"):
        return text[5:]
    if text.startswith("/"):
        return text
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"bad usbmuxd address {text!r} (expected host:port or UNIX:/path)")
    return host, int(port)


def default_address(platform=None, environ=None):
    """Where usbmuxd listens on this OS (overridable with USBMUXD_SOCKET_ADDRESS)."""
    environ = os.environ if environ is None else environ
    if environ.get("USBMUXD_SOCKET_ADDRESS"):
        return parse_address(environ["USBMUXD_SOCKET_ADDRESS"])
    platform = sys.platform if platform is None else platform
    return WINDOWS_ADDRESS if platform == "win32" else SOCKET_PATH


def _open(path, timeout):
    """`path`: a unix socket path, a (host, port) tuple, or None for this OS's default."""
    if path is None:
        path = default_address()
    if isinstance(path, (tuple, list)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        target, shown = tuple(path), f"{path[0]}:{path[1]}"
    else:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        target, shown = path, path
    sock.settimeout(timeout)
    try:
        sock.connect(target)
    except OSError as exc:
        sock.close()
        raise UsbmuxError(f"usbmuxd not reachable at {shown}: {exc}") from exc
    if sock.family == socket.AF_INET:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def list_devices(path=None, timeout=1.0):
    """Devices known to usbmuxd: [{"id", "connection" ("USB" | "Network"), "serial"}]."""
    sock = _open(path, timeout)
    try:
        _send(sock, {"MessageType": "ListDevices"}, tag=1)
        reply = _receive(sock)
    finally:
        sock.close()
    devices = []
    for entry in reply.get("DeviceList", []):
        props = entry.get("Properties", {})
        devices.append({"id": int(entry.get("DeviceID", props.get("DeviceID", 0))),
                        "connection": props.get("ConnectionType", ""),
                        "serial": props.get("SerialNumber", "")})
    return devices


def usb_devices(path=None, timeout=1.0):
    """Only devices plugged with a cable (usbmuxd also lists Wi-Fi paired ones)."""
    return [d for d in list_devices(path, timeout) if d["connection"] == "USB"]


def connect(device_id, port, path=None, timeout=2.0):
    """Raw stream socket to `port` on the device. Raises UsbmuxError (code 3 = nobody listens)."""
    sock = _open(path, timeout)
    try:
        # usbmuxd expects the port in network byte order inside the integer.
        _send(sock, {"MessageType": "Connect", "DeviceID": int(device_id),
                     "PortNumber": socket.htons(port)}, tag=2)
        reply = _receive(sock)
    except Exception:
        sock.close()
        raise
    code = reply.get("Number")
    if reply.get("MessageType") != "Result" or code != RESULT_OK:
        sock.close()
        reason = {RESULT_CONNECTION_REFUSED: "connection refused (app not listening?)",
                  RESULT_BAD_DEVICE: "unknown device"}.get(code, f"error {code}")
        raise UsbmuxError(f"usbmuxd connect to port {port}: {reason}", code)
    sock.settimeout(None)
    return sock
