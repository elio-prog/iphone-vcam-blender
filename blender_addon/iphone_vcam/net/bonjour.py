# SPDX-License-Identifier: GPL-3.0-or-later
"""Bonjour (mDNS) advertising of the control port, so the app finds Blender by itself. No bpy.

Uses macOS's own `dns-sd` tool (no extra dependency): `dns-sd -R` keeps the service
registered for as long as the process lives. Service type `_iphvcam._tcp`, TXT
record `v=<protocol version>`, `ip=<this Mac's LAN address>`, `port=<control port>`
(the phone connects with these directly, no extra resolve step).
"""

import shutil
import socket
import subprocess

from . import protocol as proto

SERVICE_TYPE = "_iphvcam._tcp"
DNS_SD = "/usr/bin/dns-sd"


def service_name():
    """Readable name shown on the phone, e.g. "Blender – Studio-MacBook"."""
    host = socket.gethostname().split(".")[0] or "Mac"
    return f"Blender – {host}"[:63]


def txt_record(ip, port):
    return {"v": str(proto.PROTOCOL_VERSION), "ip": ip, "port": str(int(port))}


class BonjourAdvertiser:
    def __init__(self, port, ip, name=None, dns_sd=DNS_SD):
        self.port = port
        self.ip = ip
        self.name = name or service_name()
        self.dns_sd = dns_sd
        self.error = ""
        self._proc = None

    @property
    def running(self):
        return self._proc is not None and self._proc.poll() is None

    def start(self):
        if not (shutil.which(self.dns_sd) or shutil.which("dns-sd")):
            self.error = "dns-sd not found: Bonjour off (type the IP or scan the QR code)"
            return False
        txt = [f"{k}={v}" for k, v in txt_record(self.ip, self.port).items()]
        try:
            self._proc = subprocess.Popen(
                [self.dns_sd, "-R", self.name, SERVICE_TYPE, "local", str(self.port), *txt],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.error = f"Bonjour off: {exc}"
            return False
        return True

    def stop(self):
        if self._proc is None:
            return
        self._proc.terminate()
        try:
            self._proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=1.0)
        self._proc = None
