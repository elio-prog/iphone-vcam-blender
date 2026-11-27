// SPDX-License-Identifier: MIT
// ControlClient against a mock Blender: watchdog (< 2 s) and automatic reconnection.

import Foundation
import Network
import XCTest
@testable import VCamCore

/// Minimal Blender: welcome, pongs, and `state` every 100 ms while `talking` is true.
final class MockBlender {
    private let queue = DispatchQueue(label: "mock-blender")
    private let listener: NWListener
    private var connections: [NWConnection] = []
    private var timer: DispatchSourceTimer?
    private let lock = NSLock()
    private var _talking = true
    private var _hellos = 0

    var talking: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _talking }
        set { lock.lock(); _talking = newValue; lock.unlock() }
    }

    var hellos: Int { lock.lock(); defer { lock.unlock() }; return _hellos }

    var port: UInt16 { listener.port!.rawValue }

    init() throws {
        listener = try NWListener(using: .tcp, on: .any)
        let ready = DispatchSemaphore(value: 0)
        listener.stateUpdateHandler = { if case .ready = $0 { ready.signal() } }
        listener.newConnectionHandler = { [weak self] conn in self?.accept(conn) }
        listener.start(queue: queue)
        guard ready.wait(timeout: .now() + 2) == .success else { throw ProtocolError("listener not ready") }
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now(), repeating: 0.1)
        t.setEventHandler { [weak self] in
            guard let self, self.talking else { return }
            for c in self.connections { self.send(["t": "state", "frame": 1], on: c) }
        }
        t.resume()
        timer = t
    }

    func shutdown() {
        timer?.cancel()
        listener.cancel()
        queue.sync { for c in connections { c.cancel() } ; connections = [] }
    }

    private func accept(_ conn: NWConnection) {
        connections.append(conn)
        conn.start(queue: queue)
        var buffer = LineBuffer()
        func loop() {
            conn.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, done, error in
                guard let self else { return }
                if let data, let lines = try? buffer.feed(data) {
                    for line in lines { self.handle(try! VCamProtocol.decodeLine(line), on: conn) }
                }
                if !done && error == nil { loop() }
            }
        }
        loop()
    }

    private func handle(_ msg: Message, on conn: NWConnection) {
        switch msg["t"] as? String {
        case "hello":
            lock.lock(); _hellos += 1; lock.unlock()
            send(["t": "welcome", "v": 0, "cameras": ["Camera"], "active": "Camera", "fps": 24,
                  "pose_port": 9101, "video_port": 9102], on: conn)
        case "clock_ping":
            guard talking else { return }  // a dead link answers nothing
            send(["t": "clock_pong", "t0": msg["t0"]!, "t1": phoneClock() + 100], on: conn)
        default:
            break
        }
    }

    private func send(_ msg: Message, on conn: NWConnection) {
        var data = try! JSONSerialization.data(withJSONObject: msg)
        data.append(0x0A)
        conn.send(content: data, completion: .idempotent)
    }
}

final class StateRecorder {
    private let lock = NSLock()
    private var states: [(TimeInterval, ControlClient.State)] = []

    func add(_ s: ControlClient.State) { lock.lock(); states.append((phoneClock(), s)); lock.unlock() }

    /// Time at which a state matching `pred` was first seen after `after`.
    func wait(after: TimeInterval = 0, timeout: TimeInterval, _ pred: (ControlClient.State) -> Bool) -> TimeInterval? {
        let end = phoneClock() + timeout
        while phoneClock() < end {
            lock.lock()
            let hit = states.first { $0.0 >= after && pred($0.1) }
            lock.unlock()
            if let hit { return hit.0 }
            Thread.sleep(forTimeInterval: 0.01)
        }
        return nil
    }
}

private func isRetrying(_ s: ControlClient.State) -> Bool {
    if case .retrying = s { return true }
    return false
}

final class ControlClientTests: XCTestCase {
    var mock: MockBlender!
    var client: ControlClient!
    let recorder = StateRecorder()

    override func setUpWithError() throws {
        mock = try MockBlender()
        client = ControlClient(device: "test")
        client.onStateChange = { [recorder] in recorder.add($0) }
    }

    override func tearDown() {
        client.disconnect()
        mock.shutdown()
    }

    func testConnectsAndSyncsClock() {
        client.connect(host: "127.0.0.1", port: mock.port)
        XCTAssertNotNil(recorder.wait(timeout: 3) { $0 == .connected })
        Thread.sleep(forTimeInterval: 0.8)
        XCTAssertEqual(client.clockOffset ?? 0, 100, accuracy: 0.01)
        XCTAssertLessThan(client.roundTripTime ?? 1, 0.05)
        XCTAssertEqual(mock.hellos, 1)
    }

    func testSilentBlenderDetectedUnderTwoSecondsThenReconnects() {
        client.connect(host: "127.0.0.1", port: mock.port)
        XCTAssertNotNil(recorder.wait(timeout: 3) { $0 == .connected })
        let silenceStart = phoneClock()
        mock.talking = false  // Wi-Fi gone: no FIN, no RST, just silence
        guard let lost = recorder.wait(after: silenceStart, timeout: 3, isRetrying) else {
            return XCTFail("link loss not detected")
        }
        XCTAssertLessThan(lost - silenceStart, 2.0, "loss must be detected in < 2 s")
        mock.talking = true
        XCTAssertNotNil(recorder.wait(after: lost, timeout: 4) { $0 == .connected }, "no automatic reconnection")
        XCTAssertGreaterThanOrEqual(mock.hellos, 2)
    }

    func testUnreachableBlenderKeepsRetrying() {
        let port = mock.port
        mock.shutdown()
        client.connect(host: "127.0.0.1", port: port)
        XCTAssertNotNil(recorder.wait(timeout: 4, isRetrying))
    }

    func testDisconnectGoesIdleAndStopsRetrying() {
        client.connect(host: "127.0.0.1", port: mock.port)
        XCTAssertNotNil(recorder.wait(timeout: 3) { $0 == .connected })
        client.disconnect()
        let t = phoneClock()
        XCTAssertNotNil(recorder.wait(after: t - 0.1, timeout: 2) { $0 == .idle })
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(mock.hellos, 1)
    }
}
