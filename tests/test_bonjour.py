# SPDX-License-Identifier: GPL-3.0-or-later
"""net/bonjour.py: the add-on advertises _iphvcam._tcp with its port and LAN IP (macOS dns-sd)."""

import shutil
import subprocess
import time
import uuid

import pytest

from iphone_vcam.net import bonjour

pytestmark = pytest.mark.skipif(shutil.which("dns-sd") is None, reason="needs macOS dns-sd")


def lookup(name, seconds=3.0):
    """Resolve a service with `dns-sd -L` and return its raw output."""
    proc = subprocess.Popen(["dns-sd", "-L", name, bonjour.SERVICE_TYPE, "local"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    time.sleep(seconds)
    proc.terminate()
    return proc.communicate(timeout=2)[0]


def test_service_name_is_readable():
    assert bonjour.service_name().startswith("Blender – ")
    assert len(bonjour.service_name()) <= 63


def test_advertised_port_and_txt_then_gone_after_stop():
    name = f"VCam test {uuid.uuid4().hex[:6]}"
    adv = bonjour.BonjourAdvertiser(port=19100, ip="192.168.7.42", name=name)
    assert adv.start() and adv.running
    try:
        out = lookup(name)
        assert ":19100" in out, out
        assert "v=0" in out and "ip=192.168.7.42" in out and "port=19100" in out, out
    finally:
        adv.stop()
    assert not adv.running
    assert ":19100" not in lookup(name, seconds=1.5)


def test_missing_dns_sd_is_reported_not_raised():
    adv = bonjour.BonjourAdvertiser(port=1, ip="1.2.3.4", dns_sd="/nonexistent/dns-sd-xyz")
    # shutil.which falls back to the real dns-sd on PATH; force the failure explicitly
    adv.dns_sd = "/nonexistent/dns-sd-xyz"
    started = adv.start()
    if started:  # PATH has dns-sd but the path given does not exist -> Popen fails
        pytest.fail("should not start with a missing binary")
    assert "Bonjour off" in adv.error or "dns-sd not found" in adv.error


PROBE = __import__("pathlib").Path(__file__).resolve().parents[1] / "ios/VCamCore/.build/debug/vcam-probe"


@pytest.mark.skipif(not PROBE.exists(), reason="build vcam-probe first (swift build in ios/VCamCore)")
def test_app_browser_finds_the_addon():
    """The app's own Bonjour code (vcam-probe --discover) finds what the add-on advertises."""
    import json

    name = f"VCam find {uuid.uuid4().hex[:6]}"
    adv = bonjour.BonjourAdvertiser(port=19112, ip="192.168.7.43", name=name)
    adv.start()
    try:
        out = subprocess.run([str(PROBE), "--discover", "3"], capture_output=True, text=True, timeout=15).stdout
    finally:
        adv.stop()
    found = json.loads(out.strip().splitlines()[-1])["found"]
    assert {"name": name, "host": "192.168.7.43", "port": 19112} in found, found
