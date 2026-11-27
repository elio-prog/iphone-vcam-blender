#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fake usbmuxd for tests: a unix socket (macOS style) or a TCP port on 127.0.0.1
(Windows style, pass a (host, port) tuple / --tcp PORT) speaking the usbmuxd plist protocol.

"Connect" to a device port is relayed to a local TCP port (port_map), so a fake
iPhone (or vcam-probe in USB mode) running on this Mac can stand in for the
real phone behind the cable.

    python3 tools/fake_usbmuxd.py --socket /tmp/fake_usbmuxd.sock --map 9200:9200 9201:9201 9202:9202
"""

import argparse
import os
import plistlib
import socket
import struct
import sys
import threading
import time

_HEADER = struct.Struct("<IIII")


def _recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            return None
        data += chunk
    return bytes(data)


def _reply(sock, message, tag):
    body = plistlib.dumps(message)
    sock.sendall(_HEADER.pack(_HEADER.size + len(body), 1, 8, tag) + body)


def _pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    for s in (src, dst):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class FakeUsbmuxd:
    def __init__(self, path, port_map, device_id=7, connection="USB"):
        self.path = path
        self.port_map = dict(port_map)
        self.device_id = device_id
        self.connection = connection
        self.attached = True
        self.connects = []  # ports requested, in order
        self._server = None
        self._stop = threading.Event()
        self._sockets = []

    @property
    def is_tcp(self):
        return isinstance(self.path, (tuple, list))

    def start(self):
        if self.is_tcp:
            self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server.bind(tuple(self.path))
            self.path = self._server.getsockname()   # port 0 -> the real port
        else:
            if os.path.exists(self.path):
                os.unlink(self.path)
            self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._server.bind(self.path)
        self._server.listen(16)
        self._server.settimeout(0.2)
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        if self._server:
            self._server.close()
        for s in self._sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        if not self.is_tcp and os.path.exists(self.path):
            os.unlink(self.path)

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                client, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            client.settimeout(None)
            self._sockets.append(client)
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        header = _recv_exact(client, _HEADER.size)
        if header is None:
            client.close()
            return
        length, _v, _t, tag = _HEADER.unpack(header)
        msg = plistlib.loads(_recv_exact(client, length - _HEADER.size))
        kind = msg.get("MessageType")
        if kind == "ListDevices":
            devices = []
            if self.attached:
                devices.append({"DeviceID": self.device_id, "MessageType": "Attached",
                                "Properties": {"ConnectionType": self.connection, "DeviceID": self.device_id,
                                               "SerialNumber": "FAKE-0001"}})
            _reply(client, {"DeviceList": devices}, tag)
            client.close()
        elif kind == "Connect":
            port = socket.ntohs(msg["PortNumber"])
            self.connects.append(port)
            target = self.port_map.get(port)
            if not self.attached or msg.get("DeviceID") != self.device_id:
                _reply(client, {"MessageType": "Result", "Number": 2}, tag)
                client.close()
                return
            try:
                if target is None:
                    raise OSError("not mapped")
                phone = socket.create_connection(("127.0.0.1", target), timeout=1)
                phone.settimeout(None)
            except OSError:
                _reply(client, {"MessageType": "Result", "Number": 3}, tag)
                client.close()
                return
            self._sockets.append(phone)
            _reply(client, {"MessageType": "Result", "Number": 0}, tag)
            threading.Thread(target=_pipe, args=(client, phone), daemon=True).start()
            threading.Thread(target=_pipe, args=(phone, client), daemon=True).start()
        else:
            _reply(client, {"MessageType": "Result", "Number": 1}, tag)
            client.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--socket", help="unix socket path (macOS style)")
    where.add_argument("--tcp", type=int, help="TCP port on 127.0.0.1 (Windows style, real one is 27015)")
    ap.add_argument("--map", nargs="+", default=["9200:9200", "9201:9201", "9202:9202"],
                    help="device_port:local_port pairs")
    args = ap.parse_args(argv)
    mapping = {int(a): int(b) for a, b in (m.split(":") for m in args.map)}
    fake = FakeUsbmuxd(args.socket or ("127.0.0.1", args.tcp), mapping).start()
    print(f"[fake_usbmuxd] listening on {fake.path}, map {mapping}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
