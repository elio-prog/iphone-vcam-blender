# SPDX-License-Identifier: GPL-3.0-or-later
"""Local network helpers (no bpy)."""

import socket


def local_ip():
    """IPv4 address of this Mac on the LAN.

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
