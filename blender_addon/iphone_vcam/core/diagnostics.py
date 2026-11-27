# SPDX-License-Identifier: GPL-3.0-or-later
"""Timing diagnostics (no bpy): where does the stutter come from?

Compares three clocks over a few seconds of live tracking:
- capture: ARKit timestamps of the poses (phone cadence, ~60 Hz),
- arrival: when each pose datagram reached the Mac (network),
- ticks / applies: when Blender's timer ran and moved the camera.
"""

import numpy as np


def interval_stats(times_s):
    """Rate (Hz) and interval percentiles (ms) of a sorted list of times."""
    t = np.asarray(sorted(times_s), dtype=float)
    if len(t) < 3:
        return {"count": int(len(t)), "rate_hz": 0.0, "p50_ms": None, "p95_ms": None, "p99_ms": None,
                "max_ms": None, "gaps_over_50ms": 0}
    d = np.diff(t) * 1000.0
    span = t[-1] - t[0]
    return {
        "count": int(len(t)),
        "rate_hz": round((len(t) - 1) / span, 1) if span > 0 else 0.0,
        "p50_ms": round(float(np.percentile(d, 50)), 1),
        "p95_ms": round(float(np.percentile(d, 95)), 1),
        "p99_ms": round(float(np.percentile(d, 99)), 1),
        "max_ms": round(float(d.max()), 1),
        "gaps_over_50ms": int((d > 50).sum()),
    }


def transit_jitter(capture_s, arrival_s):
    """Spread of (arrival - capture): how much the network delays vary (ms).

    Only meaningful when the capture timestamps are synced to the host clock.
    """
    c = np.asarray(capture_s, dtype=float)
    a = np.asarray(arrival_s, dtype=float)
    ok = c > 0
    if ok.sum() < 3:
        return None
    transit = (a[ok] - c[ok]) * 1000.0
    base = np.percentile(transit, 5)
    return {
        "p50_ms": round(float(np.percentile(transit, 50) - base), 1),
        "p95_ms": round(float(np.percentile(transit, 95) - base), 1),
        "max_ms": round(float(transit.max() - base), 1),
    }


def verdict(report):
    """Human-readable conclusion (French, shown in the panel)."""
    cap, arr, ticks = report["capture"], report["arrival"], report["ticks"]
    jit = report.get("transit_jitter")
    lines = []
    if cap["count"] < 30:
        return ["Pas assez de poses : bouge l'iPhone pendant la mesure."]
    if cap["rate_hz"] < 50:
        lines.append(f"iPhone : seulement {cap['rate_hz']:.0f} poses/s capturées (ARKit ralenti, chaleur ?).")
    net_bad = arr["gaps_over_50ms"] > max(3, 2 * cap["gaps_over_50ms"]) or (jit and jit["p95_ms"] > 30)
    if net_bad:
        lines.append(f"Réseau : poses groupées / retardées ({arr['gaps_over_50ms']} trous > 50 ms, "
                     f"gigue p95 {jit['p95_ms'] if jit else '?'} ms). Cause probable des saccades.")
    if ticks["rate_hz"] and ticks["rate_hz"] < 55:
        lines.append(f"Blender : la boucle ne tourne qu'à {ticks['rate_hz']:.0f} Hz "
                     f"(intervalle p95 {ticks['p95_ms']} ms) : redessin trop lent.")
    if not lines:
        lines.append("Rien d'anormal : réseau régulier et Blender assez rapide.")
    return lines


def build_report(capture_s, arrival_s, tick_s, apply_s, duration_s):
    report = {
        "duration_s": duration_s,
        "capture": interval_stats([c for c in capture_s if c > 0]),
        "arrival": interval_stats(arrival_s),
        "ticks": interval_stats(tick_s),
        "applies": interval_stats(apply_s),
        "transit_jitter": transit_jitter(capture_s, arrival_s),
    }
    report["verdict"] = verdict(report)
    return report
