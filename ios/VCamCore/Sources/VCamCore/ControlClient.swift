// SPDX-License-Identifier: MIT
// TCP control channel to Blender: hello/welcome, heartbeat, clock sync, auto-reconnect.

import Foundation
import Network

public final class ControlClient {
    public enum State: Equatable {
        case idle                 // not asked to connect
        case connecting
        case connected
        case retrying(String)     // lost or unreachable; retries automatically
    }

    /// Link considered lost when Blender is silent this long (it sends `state` >= 5x/s).
    public static var watchdogTimeout: TimeInterval = 1.5
    public static var connectTimeout: TimeInterval = 3.0
    public static var retryDelay: TimeInterval = 1.0
    /// clock_ping period; also our heartbeat for Blender.
    public static var pingPeriod: TimeInterval = 1.0

    public let sid: String
    public let device: String
    /// Called on the client's queue.
    public var onStateChange: ((State) -> Void)?
    /// Every valid message from Blender except clock_pong. Called on the client's queue.
    public var onMessage: ((Message) -> Void)?
    /// Diagnostics (invalid messages...). Called on the client's queue.
    public var onLog: ((String) -> Void)?

    public let queue = DispatchQueue(label: "vcam.control", qos: .userInitiated)
    public private(set) var state: State = .idle
    public private(set) var welcome: Message?
    /// True while running on a connection accepted from the USB bridge (no auto-retry:
    /// the Mac reconnects; on loss we go .idle so the link can fall back to Wi-Fi).
    public private(set) var isIncoming = false

    private var connection: NWConnection?
    private var lines = LineBuffer()
    private var host = ""
    private var port: UInt16 = VCamProtocol.defaultControlPort
    private var wanted = false
    private var lastRx: TimeInterval = 0
    private var connectStart: TimeInterval = 0
    private var retryAt: TimeInterval = 0
    private var nextPing: TimeInterval = 0
    private var burstPingsLeft = 0
    private var timer: DispatchSourceTimer?

    private let clockLock = NSLock()
    private var clock = ClockSync()

    public init(sid: String = UUID().uuidString, device: String) {
        self.sid = sid
        self.device = device
    }

    deinit { timer?.cancel() }

    // MARK: Public API (thread-safe)

    public func connect(host: String, port: UInt16) {
        queue.async {
            self.host = host
            self.port = port
            self.wanted = true
            self.isIncoming = false
            self.startTimer()
            self.open()
        }
    }

    /// Use a connection the Mac opened to us (USB). Replaces any Wi-Fi connection.
    public func adopt(_ conn: NWConnection) {
        queue.async {
            self.wanted = false
            self.isIncoming = true
            self.startTimer()
            self.attach(conn)
        }
    }

    /// Say goodbye and stop reconnecting.
    public func disconnect() {
        queue.async {
            self.wanted = false
            if self.state == .connected { self.sendNow(VCamProtocol.bye()) }
            self.close()
            self.timer?.cancel()
            self.timer = nil
            self.setState(.idle)
        }
    }

    /// Queue a message for Blender. Dropped if not connected.
    public func send(_ msg: Message) {
        queue.async {
            guard self.state == .connected else { return }
            self.sendNow(msg)
        }
    }

    /// host_time = phone_time + offset (nil until the first pong).
    public var clockOffset: Double? {
        clockLock.lock(); defer { clockLock.unlock() }
        return clock.offset
    }

    public var roundTripTime: Double? {
        clockLock.lock(); defer { clockLock.unlock() }
        return clock.rtt
    }

    // MARK: Connection

    private func open() {
        close()
        guard let nwPort = NWEndpoint.Port(rawValue: port), !host.isEmpty else {
            fail("adresse invalide")
            return
        }
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.connectionTimeout = Int(Self.connectTimeout.rounded(.up))
        let params = NWParameters(tls: nil, tcp: tcp)
        params.serviceClass = .responsiveData  // small, latency-sensitive messages
        attach(NWConnection(host: NWEndpoint.Host(host), port: nwPort, using: params))
    }

    private func attach(_ conn: NWConnection) {
        close()
        connection = conn
        lines = LineBuffer()
        welcome = nil
        connectStart = phoneClock()
        setState(.connecting)
        conn.stateUpdateHandler = { [weak self, weak conn] st in
            guard let self, let conn, conn === self.connection else { return }
            switch st {
            case .ready:
                self.lastRx = phoneClock()
                self.sendNow(VCamProtocol.hello(sid: self.sid, device: self.device))
                self.receive(on: conn)
            case .waiting(let error):
                self.fail("réseau indisponible (\(error.localizedDescription))")
            case .failed(let error):
                self.fail("connexion impossible (\(error.localizedDescription))")
            default:
                break
            }
        }
        conn.start(queue: queue)
    }

    private func close() {
        connection?.stateUpdateHandler = nil
        connection?.cancel()
        connection = nil
    }

    private func fail(_ reason: String) {
        close()
        if isIncoming {
            isIncoming = false
            setState(.idle)  // the USB link is gone; VCamLink falls back to Wi-Fi
        } else if wanted {
            retryAt = phoneClock() + Self.retryDelay
            setState(.retrying(reason))
        } else {
            setState(.idle)
        }
    }

    private func setState(_ new: State) {
        guard new != state else { return }
        state = new
        onStateChange?(new)
    }

    private func receive(on conn: NWConnection) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, isComplete, error in
            guard let self, conn === self.connection else { return }
            if let data, !data.isEmpty {
                self.lastRx = phoneClock()
                do {
                    for line in try self.lines.feed(data) { self.handle(line) }
                } catch {
                    self.fail("message trop long")
                    return
                }
            }
            if isComplete || error != nil {
                self.fail("connexion fermée par Blender")
                return
            }
            self.receive(on: conn)
        }
    }

    private func handle(_ line: Data) {
        let msg: Message
        do {
            msg = try VCamProtocol.decodeLine(line)
        } catch {
            onLog?("message invalide de Blender : \(error)")
            return
        }
        switch msg["t"] as? String {
        case "welcome":
            if (msg["v"] as? NSNumber)?.intValue != VCamProtocol.version {
                wanted = false
                fail("version de protocole différente")
                return
            }
            welcome = msg
            setState(.connected)
            burstPingsLeft = 20  // initial clock sync
            nextPing = phoneClock()
            onMessage?(msg)
        case "clock_pong":
            let t2 = phoneClock()
            let t0 = JSON.double(msg["t0"]!)
            let t1 = JSON.double(msg["t1"]!)
            clockLock.lock()
            clock.addSample(t0: t0, t1: t1, t2: t2)
            clockLock.unlock()
        default:
            onMessage?(msg)
        }
    }

    private func sendNow(_ msg: Message) {
        guard let conn = connection else { return }
        do {
            conn.send(content: try VCamProtocol.encodeLine(msg), completion: .contentProcessed { [weak self] error in
                if error != nil { self?.queue.async { self?.fail("envoi impossible") } }
            })
        } catch {
            onLog?("message non envoyé : \(error)")
        }
    }

    // MARK: Timer: watchdog, retries, pings

    private func startTimer() {
        guard timer == nil else { return }
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + 0.03, repeating: 0.03)
        t.setEventHandler { [weak self] in self?.tick() }
        t.resume()
        timer = t
    }

    private func tick() {
        let now = phoneClock()
        switch state {
        case .connecting:
            if now - connectStart > Self.connectTimeout { fail("Blender injoignable") }
        case .connected:
            if now - lastRx > Self.watchdogTimeout {
                fail("Blender ne répond plus")
            } else if now >= nextPing {
                sendNow(VCamProtocol.clockPing(now))
                if burstPingsLeft > 0 {
                    burstPingsLeft -= 1
                    nextPing = now + 0.03
                } else {
                    nextPing = now + Self.pingPeriod
                }
            }
        case .retrying:
            if wanted && now >= retryAt { open() }
        case .idle:
            break
        }
    }
}
