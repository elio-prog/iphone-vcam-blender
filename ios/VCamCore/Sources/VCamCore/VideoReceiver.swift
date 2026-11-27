// SPDX-License-Identifier: MIT
// Video feedback from Blender: TCP frames -> decoded CGImage, newest wins.
// JPEG frames are independent: a newer one replaces the waiting one. H.264 frames
// all go through the decoder in order (skipping one corrupts the next ones), but
// only the newest decoded picture becomes an image.

import CoreGraphics
import Foundation
import ImageIO
import Network

public final class VideoReceiver {
    public struct Frame {
        public let header: VideoHeader
        public let image: CGImage
        public let receivedAt: TimeInterval  // phoneClock()
    }

    /// Called on the decode queue with the newest decoded frame.
    public var onFrame: ((Frame) -> Void)?
    public var onLog: ((String) -> Void)?

    private let netQueue = DispatchQueue(label: "vcam.video.net", qos: .userInteractive)
    private let decodeQueue = DispatchQueue(label: "vcam.video.decode", qos: .userInteractive)
    private var connection: NWConnection?
    private var reader = VideoFrameReader()
    private var target: (String, UInt16)?  // set while we want a stream: reconnect if it drops
    private let lock = NSLock()
    private var pending: [(VideoHeader, Data, TimeInterval)] = []
    private let h264 = H264Decoder()   // used on decodeQueue only
    private static let maxPendingH264 = 30  // ~1 s: past that, drop and wait for a keyframe
    private var decoding = false
    private var _received = 0
    private var _decoded = 0
    private var _skipped = 0

    public init() {}

    public var counters: (received: Int, decoded: Int, skipped: Int) {
        lock.lock(); defer { lock.unlock() }
        return (_received, _decoded, _skipped)
    }

    /// USB: read frames from a connection the Mac opened to us (no reconnect: the Mac does it).
    public func adopt(_ conn: NWConnection) {
        netQueue.async {
            self.target = nil
            self.stopNow()
            self.connection = conn
            self.reader = VideoFrameReader()
            conn.stateUpdateHandler = { [weak self, weak conn] state in
                guard let self, let conn, conn === self.connection else { return }
                switch state {
                case .ready: self.receive(on: conn)
                case .failed: self.stopNow()
                default: break
                }
            }
            conn.start(queue: self.netQueue)
        }
    }

    public func start(host: String, port: UInt16) {
        netQueue.async {
            self.target = (host, port)
            self.open()
        }
    }

    private func open() {
        stopNow()
        guard let (host, port) = target else { return }
        do {
            guard let nwPort = NWEndpoint.Port(rawValue: port) else { return }
            let tcp = NWProtocolTCP.Options()
            tcp.noDelay = true
            let params = NWParameters(tls: nil, tcp: tcp)
            params.serviceClass = .interactiveVideo
            let conn = NWConnection(host: NWEndpoint.Host(host), port: nwPort, using: params)
            self.connection = conn
            self.reader = VideoFrameReader()
            conn.stateUpdateHandler = { [weak self, weak conn] state in
                guard let self, let conn, conn === self.connection else { return }
                switch state {
                case .ready: self.receive(on: conn)
                case .failed, .waiting: self.dropped()
                default: break
                }
            }
            conn.start(queue: self.netQueue)
        }
    }

    public func stop() {
        netQueue.async {
            self.target = nil
            self.stopNow()
        }
    }

    /// Connection lost or refused: try again in 1 s while the stream is wanted.
    private func dropped() {
        stopNow()
        guard target != nil else { return }
        netQueue.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self, self.target != nil, self.connection == nil else { return }
            self.open()
        }
    }

    private func stopNow() {
        connection?.stateUpdateHandler = nil
        connection?.cancel()
        connection = nil
    }

    private func receive(on conn: NWConnection) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, done, error in
            guard let self, conn === self.connection else { return }
            if let data, !data.isEmpty {
                do {
                    let now = phoneClock()
                    for (header, payload) in try self.reader.feed(data) { self.enqueue(header, payload, now) }
                } catch {
                    self.onLog?("flux vidéo invalide : \(error)")
                    self.dropped()
                    return
                }
            }
            if done || error != nil { self.dropped(); return }
            self.receive(on: conn)
        }
    }

    /// Newest wins for display: while a frame is being decoded, a newer JPEG replaces the waiting ones.
    private func enqueue(_ header: VideoHeader, _ payload: Data, _ receivedAt: TimeInterval) {
        lock.lock()
        _received += 1
        if header.codec == VideoHeader.codecJPEG {
            _skipped += pending.count
            pending = [(header, payload, receivedAt)]
        } else if pending.count >= Self.maxPendingH264 {
            _skipped += pending.count
            pending = [(header, payload, receivedAt)]  // decoder resyncs on the next keyframe
        } else {
            pending.append((header, payload, receivedAt))
        }
        let start = !decoding
        decoding = true
        lock.unlock()
        if start { decodeQueue.async { self.decodeLoop() } }
    }

    private func decodeLoop() {
        while true {
            lock.lock()
            let batch = pending
            pending = []
            if batch.isEmpty {
                decoding = false
                lock.unlock()
                return
            }
            lock.unlock()
            for (index, (header, payload, receivedAt)) in batch.enumerated() {
                let newest = index == batch.count - 1
                if header.codec == VideoHeader.codecH264 {
                    decodeH264(header, payload, receivedAt, show: newest)
                } else if newest {
                    guard let image = Self.decodeJPEG(payload) else {
                        onLog?("image vidéo illisible")
                        continue
                    }
                    deliver(Frame(header: header, image: image, receivedAt: receivedAt))
                }
            }
        }
    }

    private func decodeH264(_ header: VideoHeader, _ payload: Data, _ receivedAt: TimeInterval, show: Bool) {
        do {
            let units = try H264.accessUnits(payload)
            var image: CGImage?
            for (i, unit) in units.enumerated() {
                image = try h264.decode(unit, wantImage: show && i == units.count - 1) ?? image
            }
            if show, let image { deliver(Frame(header: header, image: image, receivedAt: receivedAt)) }
        } catch {
            onLog?("vidéo H.264 : \(error)")
        }
    }

    private func deliver(_ frame: Frame) {
        lock.lock(); _decoded += 1; lock.unlock()
        onFrame?(frame)
    }

    public static func decodeJPEG(_ data: Data) -> CGImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options = [kCGImageSourceShouldCacheImmediately: true] as CFDictionary  // decode now, off main
        return CGImageSourceCreateImageAtIndex(source, 0, options)
    }
}
