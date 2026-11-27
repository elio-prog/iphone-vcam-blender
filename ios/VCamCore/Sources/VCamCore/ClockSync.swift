// SPDX-License-Identifier: MIT
// NTP-style clock offset (docs/PROTOCOL.md section 4). host_time = phone_time + offset.

import Foundation
import QuartzCore

/// Phone clock used everywhere: same timebase as ARFrame.timestamp.
public func phoneClock() -> TimeInterval { CACurrentMediaTime() }

public struct ClockSync {
    private var samples: [(rtt: Double, offset: Double)] = []
    public let window: Int

    public init(window: Int = 20) { self.window = window }

    public mutating func addSample(t0: Double, t1: Double, t2: Double) {
        let rtt = t2 - t0
        guard rtt >= 0 else { return }
        samples.append((rtt, t1 - (t0 + t2) / 2))
        if samples.count > window { samples.removeFirst(samples.count - window) }
    }

    public var ready: Bool { !samples.isEmpty }

    private var best: (rtt: Double, offset: Double)? { samples.min { $0.rtt < $1.rtt } }

    public var offset: Double? { best?.offset }
    public var rtt: Double? { best?.rtt }

    public func toHost(_ t: Double) -> Double? { offset.map { t + $0 } }
}
