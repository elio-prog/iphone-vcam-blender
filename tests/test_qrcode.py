# SPDX-License-Identifier: GPL-3.0-or-later
"""core/qrcode.py. Readability is proven by Apple's decoder in the Swift tests (same golden file)."""

import json
from pathlib import Path

import pytest

from iphone_vcam.core import qrcode

GOLDEN = json.loads((Path(__file__).parent / "golden" / "qr.json").read_text())


@pytest.mark.parametrize("case", GOLDEN["codes"], ids=lambda c: c["text"][:20])
def test_matches_golden(case):
    rows = ["".join("1" if v else "0" for v in r) for r in qrcode.encode(case["text"])]
    assert rows == case["rows"]


@pytest.mark.parametrize("n,size", [(1, 21), (14, 21), (15, 25), (27, 29), (42, 29), (43, 33), (106, 41)])
def test_smallest_version_is_used(n, size):
    assert len(qrcode.encode("a" * n)) == size


def test_finder_patterns_in_three_corners():
    m = qrcode.encode("iphvcam://192.168.0.33:9100")
    n = len(m)
    for x0, y0 in ((0, 0), (n - 7, 0), (0, n - 7)):
        ring = [m[y0][x0 + i] for i in range(7)] + [m[y0 + 6][x0 + i] for i in range(7)]
        assert all(ring)
        assert not m[y0 + 1][x0 + 1] and m[y0 + 3][x0 + 3]


def test_too_long_raises():
    with pytest.raises(ValueError):
        qrcode.encode("z" * 107)


def test_pixels_for_blender_preview():
    m = qrcode.encode("HELLO")
    size, px = qrcode.to_pixels(m, module_px=2, quiet=4)
    assert size == (21 + 8) * 2 and len(px) == size * size * 4
    top_left_module = ((size - 1 - 4 * 2) * size + 4 * 2) * 4   # first row of the top-left finder
    assert px[top_left_module] == 0.0 and px[0] == 1.0       # dark finder, white quiet zone


# --- connection link -----------------------------------------------------------------

from iphone_vcam.net import protocol as proto  # noqa: E402


def test_connect_url_roundtrip():
    url = proto.connect_url("192.168.0.33", 9100)
    assert url == "iphvcam://192.168.0.33:9100"
    assert proto.parse_connect_url(url) == ("192.168.0.33", 9100)
    assert proto.parse_connect_url("IPHVCAM://mac.local") == ("mac.local", 9100)
    assert proto.parse_connect_url("iphvcam://10.0.0.2:9300/?x=1") == ("10.0.0.2", 9300)


@pytest.mark.parametrize("bad", ["http://1.2.3.4:9100", "iphvcam://", "iphvcam://1.2.3.4:abc", "iphvcam://1.2.3.4:0"])
def test_bad_connect_urls(bad):
    with pytest.raises(proto.ProtocolError):
        proto.parse_connect_url(bad)
