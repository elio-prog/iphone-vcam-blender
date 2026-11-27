# SPDX-License-Identifier: GPL-3.0-or-later
"""Bonjour (mDNS) advertising of the control port, so the app finds Blender by itself. No bpy.

macOS: the system's own `dns-sd` tool (no extra dependency), `dns-sd -R` keeps the
service registered for as long as the process lives.
Windows 10 (1809) and later: the system's DNS-SD API (dnsapi.dll DnsServiceRegister,
through ctypes); if that fails, Apple's `dns-sd.exe` (Bonjour) when installed.
Service type `_iphvcam._tcp`, TXT
record `v=<protocol version>`, `ip=<this Mac's LAN address>`, `port=<control port>`
(the phone connects with these directly, no extra resolve step).
"""

import os
import shutil
import socket
import subprocess
import sys
import threading

from . import protocol as proto

SERVICE_TYPE = "_iphvcam._tcp"
DNS_SD = "/usr/bin/dns-sd"
WINDOWS_DNS_SD = [r"C:\Program Files\Bonjour\dns-sd.exe", r"C:\Program Files (x86)\Bonjour\dns-sd.exe"]


def service_name():
    """Readable name shown on the phone, e.g. "Blender – Studio-MacBook"."""
    host = socket.gethostname().split(".")[0] or "Mac"
    return f"Blender – {host}"[:63]


def txt_record(ip, port):
    return {"v": str(proto.PROTOCOL_VERSION), "ip": ip, "port": str(int(port))}


def find_dns_sd(platform=None, which=shutil.which, exists=os.path.exists):
    """Path of a usable dns-sd tool, or None."""
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        for path in WINDOWS_DNS_SD:
            if exists(path):
                return path
        return which("dns-sd.exe") or which("dns-sd")
    return which(DNS_SD) or which("dns-sd")


class WindowsDnsService:
    """Registration through Windows' built-in DNS-SD API (Windows 10 1809+). No bpy."""

    DNS_REQUEST_PENDING = 9506

    def __init__(self, name, port, ip, txt):
        self.instance_name = f"{name}.{SERVICE_TYPE}.local"
        self.host_name = f"{socket.gethostname().split('.')[0] or 'pc'}.local"
        self.port, self.ip, self.txt = int(port), ip, dict(txt)
        self._request = self._cancel = self._instance = self._callback = None
        self._done = threading.Event()
        self.status = None

    def start(self):
        import ctypes
        from ctypes import wintypes

        api = ctypes.WinDLL("dnsapi.dll")
        callback_type = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)

        class Request(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("InterfaceIndex", wintypes.ULONG),
                        ("pServiceInstance", ctypes.c_void_p), ("pRegisterCompletionCallback", callback_type),
                        ("pQueryContext", ctypes.c_void_p), ("hCredentials", wintypes.HANDLE),
                        ("unicastEnabled", wintypes.BOOL)]

        class Cancel(ctypes.Structure):
            _fields_ = [("reserved", ctypes.c_void_p)]

        api.DnsServiceConstructInstance.restype = ctypes.c_void_p
        api.DnsServiceConstructInstance.argtypes = [
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
            wintypes.WORD, wintypes.WORD, wintypes.WORD, wintypes.DWORD,
            ctypes.POINTER(wintypes.LPCWSTR), ctypes.POINTER(wintypes.LPCWSTR)]
        api.DnsServiceFreeInstance.argtypes = [ctypes.c_void_p]
        api.DnsServiceRegister.restype = wintypes.DWORD
        api.DnsServiceRegister.argtypes = [ctypes.POINTER(Request), ctypes.POINTER(Cancel)]
        api.DnsServiceDeRegister.restype = wintypes.DWORD
        api.DnsServiceDeRegister.argtypes = [ctypes.POINTER(Request), ctypes.POINTER(Cancel)]

        keys = (wintypes.LPCWSTR * len(self.txt))(*self.txt.keys())
        values = (wintypes.LPCWSTR * len(self.txt))(*self.txt.values())
        ip4 = wintypes.DWORD(int.from_bytes(socket.inet_aton(self.ip), "little"))  # network byte order
        self._instance = api.DnsServiceConstructInstance(
            self.instance_name, self.host_name, ctypes.byref(ip4), None,
            self.port, 0, 0, len(self.txt), keys, values)
        if not self._instance:
            raise OSError("DnsServiceConstructInstance failed")

        def completed(status, _context, instance):
            self.status = status
            if instance:
                api.DnsServiceFreeInstance(instance)
            self._done.set()

        self._api, self._keep = api, (keys, values, ip4)
        self._callback = callback_type(completed)   # must outlive the registration
        self._request = Request(1, 0, self._instance, self._callback, None, None, False)
        self._cancel = Cancel()
        code = api.DnsServiceRegister(ctypes.byref(self._request), ctypes.byref(self._cancel))
        if code != self.DNS_REQUEST_PENDING:
            raise OSError(f"DnsServiceRegister error {code}")
        return self

    def stop(self):
        if self._request is None:
            return
        import ctypes
        self._done.clear()
        if self._api.DnsServiceDeRegister(ctypes.byref(self._request), None) == self.DNS_REQUEST_PENDING:
            self._done.wait(1.0)   # the callback must not run after we drop it
        self._api.DnsServiceFreeInstance(self._instance)
        self._request = self._instance = None


class BonjourAdvertiser:
    def __init__(self, port, ip, name=None, dns_sd=None, platform=None):
        self.port = port
        self.ip = ip
        self.name = name or service_name()
        self.platform = sys.platform if platform is None else platform
        self.dns_sd = dns_sd
        self.error = ""
        self.backend = ""      # "dnsapi" | "dns-sd" once started
        self._proc = None
        self._win = None

    @property
    def running(self):
        if self._win is not None:
            return True
        return self._proc is not None and self._proc.poll() is None

    def start(self):
        if self.platform == "win32" and self.dns_sd is None:
            try:
                self._win = WindowsDnsService(self.name, self.port, self.ip,
                                              txt_record(self.ip, self.port)).start()
                self.backend = "dnsapi"
                return True
            except (OSError, AttributeError) as exc:   # older Windows: no DnsServiceRegister
                self._win = None
                win_error = str(exc)
        else:
            win_error = ""
        if self.dns_sd:   # an explicit tool (tests, custom installs): that one or nothing
            tool = shutil.which(self.dns_sd)
        else:
            tool = find_dns_sd(self.platform)
        if not tool:
            why = f" ({win_error})" if win_error else ""
            self.error = f"Bonjour unavailable{why}: scan the QR code or type the IP"
            return False
        txt = [f"{k}={v}" for k, v in txt_record(self.ip, self.port).items()]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # Windows: no console window
        try:
            self._proc = subprocess.Popen(
                [tool, "-R", self.name, SERVICE_TYPE, "local", str(self.port), *txt],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags)
        except OSError as exc:
            self.error = f"Bonjour off: {exc}"
            return False
        self.backend = "dns-sd"
        return True

    def stop(self):
        if self._win is not None:
            self._win.stop()
            self._win = None
        if self._proc is None:
            return
        self._proc.terminate()
        try:
            self._proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=1.0)
        self._proc = None
