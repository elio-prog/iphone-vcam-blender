// SPDX-License-Identifier: MIT
// UDP pose sender: fire and forget, never queues on the caller's thread.

import Foundation
import Network

public final class PoseSender {
    private let queue = DispatchQueue(label: "vcam.pose", qos: .userInteractive)
    private var connection: NWConnection?
    private var ready = false
    private var overTCP = false   // USB: JSON lines on a stream instead of UDP datagrams
    private var inFlight = 0      // TCP sends not yet handed to the network
    private var binary = false    // UDP: 48-byte binary poses (Blender offered "binary" in welcome)
    private let countLock = NSLock()
    private var _sent = 0

    public init() {}

    public var sent: Int {
        countLock.lock(); defer { countLock.unlock() }
        return _sent
    }

    /// USB: send poses on a TCP connection the Mac opened to us (one JSON line each).
    public func adopt(_ conn: NWConnection) {
        queue.async {
            self.stopNow()
            self.overTCP = true
            self.inFlight = 0
            conn.stateUpdateHandler = { [weak self, weak conn] st in
                guard let self, let conn, conn === self.connection else { return }
                self.ready = (st == .ready)
                if case .failed = st { self.stopNow() }
            }
            self.connection = conn
            conn.start(queue: self.queue)
        }
    }

    /// UDP to Blender. `binary`: 48-byte poses instead of JSON (only if Blender's welcome offers it).
    public func start(host: String, port: UInt16, binary: Bool = false) {
        queue.async {
            self.stopNow()
            self.overTCP = false
            self.binary = binary
            guard let nwPort = NWEndpoint.Port(rawValue: port) else { return }
            let params = NWParameters.udp
            // Real-time traffic class (WMM voice): Wi-Fi batches these packets less.
            params.serviceClass = .interactiveVoice
            let conn = NWConnection(host: NWEndpoint.Host(host), port: nwPort, using: params)
            conn.stateUpdateHandler = { [weak self, weak conn] st in
                guard let self, let conn, conn === self.connection else { return }
                self.ready = (st == .ready)
            }
            self.connection = conn
            conn.start(queue: self.queue)
        }
    }

    public func stop() {
        queue.async { self.stopNow() }
    }

    private func stopNow() {
        connection?.stateUpdateHandler = nil
        connection?.cancel()
        connection = nil
        ready = false
    }

    public func send(_ pose: Pose) {
        queue.async {
            guard self.ready, let conn = self.connection else { return }
            if self.overTCP {
                // Newest wins on a stream too: if the cable is backed up, skip this pose.
                guard self.inFlight < 3 else { return }
                self.inFlight += 1
                var line = PoseCodec.encodeJSON(pose)
                line.append(0x0A)
                conn.send(content: line, completion: .contentProcessed { [weak self] _ in
                    self?.queue.async { self?.inFlight -= 1 }
                })
            } else {
                let datagram = self.binary ? PoseCodec.encodeBinary(pose) : PoseCodec.encodeJSON(pose)
                conn.send(content: datagram, completion: .idempotent)
            }
            self.countLock.lock()
            self._sent += 1
            self.countLock.unlock()
        }
    }
}
