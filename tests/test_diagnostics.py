# SPDX-License-Identifier: GPL-3.0-or-later
"""core/diagnostics.py: tells network jitter from a slow Blender loop."""

import numpy as np

from iphone_vcam.core.diagnostics import build_report, interval_stats, transit_jitter


def regular(rate, seconds, start=100.0):
    return list(start + np.arange(int(rate * seconds)) / rate)


def test_interval_stats_regular_60hz():
    s = interval_stats(regular(60, 5))
    assert abs(s["rate_hz"] - 60) < 0.5
    assert abs(s["p50_ms"] - 16.7) < 0.2 and s["gaps_over_50ms"] == 0


def test_interval_stats_too_few():
    assert interval_stats([1.0])["rate_hz"] == 0.0


def test_transit_jitter_constant_delay_is_zero():
    cap = regular(60, 2)
    j = transit_jitter(cap, [c + 0.020 for c in cap])
    assert j["p95_ms"] < 0.5


def test_bursty_network_is_blamed():
    cap = regular(60, 5)
    # iOS Wi-Fi power save: packets released in bursts every ~100 ms
    arr = [c - (c % 0.1) + 0.1 + 0.0005 * (i % 6) for i, c in enumerate(cap)]
    ticks = regular(120, 5)
    r = build_report(cap, arr, ticks, ticks[::2], 5.0)
    assert any("Réseau" in line for line in r["verdict"])
    assert not any("Blender" in line for line in r["verdict"])


def test_slow_blender_loop_is_blamed():
    cap = regular(60, 5)
    arr = [c + 0.01 for c in cap]
    ticks = regular(40, 5)
    r = build_report(cap, arr, ticks, ticks, 5.0)
    assert any("Blender" in line for line in r["verdict"])
    assert not any("Réseau" in line for line in r["verdict"])


def test_all_good():
    cap = regular(60, 5)
    r = build_report(cap, [c + 0.01 for c in cap], regular(120, 5), regular(60, 5), 5.0)
    assert r["verdict"] == ["Rien d'anormal : réseau régulier et Blender assez rapide."]


def test_no_motion_or_no_poses():
    r = build_report([], [], regular(120, 5), [], 5.0)
    assert "Pas assez de poses" in r["verdict"][0]


def test_unsynced_clock_skips_transit_jitter():
    cap = [0.0] * 100
    r = build_report(cap, regular(60, 2), regular(120, 2), regular(60, 2), 2.0)
    assert r["transit_jitter"] is None
