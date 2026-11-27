# SPDX-License-Identifier: GPL-3.0-or-later
"""Local network helpers (no bpy)."""

import socket
import sys


def local_ip():
    """IPv4 address of this computer on the LAN.

    Connecting a UDP socket only picks a route: no packet is sent, no Internet needed.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def allow_quick_rebind(sock):
    """Let Start work again right after Stop. macOS/Linux: SO_REUSEADDR. On Windows
    SO_REUSEADDR would let a second program steal the port, so use SO_EXCLUSIVEADDRUSE
    (Windows rebinds a closed listening port without help)."""
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def ignore_udp_resets(sock):
    """Windows: an ICMP "port unreachable" makes the next recvfrom() fail with
    WSAECONNRESET; switch that off so the pose receiver keeps listening."""
    if sys.platform == "win32" and hasattr(socket, "SIO_UDP_CONNRESET"):
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
