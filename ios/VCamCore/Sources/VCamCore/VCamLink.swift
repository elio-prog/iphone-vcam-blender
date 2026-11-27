// SPDX-License-Identifier: MIT
// Everything the phone says to Blender: control channel + pose stream.

import Foundation
import Network
import simd

public final class VCamLink {
    public enum Event {
        case connection(ControlClient.State)
        case message(Message)
        case log(String)
        case transport(usb: Bool)
    }

    /// Video request sent after each welcome (docs/PROTOCOL.md `stream`).
    public struct StreamRequest {
        public var width = 960
        public var height = 540
        public var fps = 30.0
        public var quality = 70
        public var codec = "h264"   // "jpeg" | "h264"; Blender falls back to JPEG if it cannot encode
        public init() {}
    }

    /// One decoded viewfinder frame with its motion-to-photon latency (seconds, nil if unknown).
    public var onVideoFrame: ((VideoReceiver.Frame, Double?) -> Void)?
    public var stream = StreamRequest()
    public var videoEnabled = true
    public let video = VideoReceiver()
    public let usb: UsbListener

    public let control: ControlClient
    public let poses = PoseSender()
    /// Called on a background queue: hop to the main thread for UI.
    public var onEvent: ((Event) -> Void)?

    private let lock = NSLock()
    private var seq: UInt32 = 0
    private var host = ""
    private var wifiPort: UInt16 = VCamProtocol.defaultControlPort
    private var wifiWanted = false
    private var _usbActive = false
    /// Capture time (phoneClock) of recent poses, by seq, for latency.
    private var captureTimes = [UInt32: TimeInterval]()

    public init(sid: String = UUID().uuidString, device: String,
                usbPorts: [UsbListener.Channel: UInt16] = UsbListener.defaultPorts) {
        control = ControlClient(sid: sid, device: device)
        usb = UsbListener(ports: usbPorts)
        control.onStateChange = { [weak self] state in
            guard let self else { return }
            if self.usbActive {
                if state == .idle { self.usbLost() }
            } else if state != .connected {
                self.poses.stop()
                self.video.stop()
            }
            self.onEvent?(.connection(state))
        }
        control.onMessage = { [weak self] msg in
            guard let self else { return }
            if msg["t"] as? String == "welcome" {
                if self.videoEnabled { self.requestStream() }
                // Over USB, pose and video already flow on the connections the Mac opened.
                if !self.usbActive, let port = (msg["pose_port"] as? NSNumber)?.uint16Value {
                    let formats = msg["pose_formats"] as? [String] ?? ["json"]
                    self.poses.start(host: self.currentHost, port: port, binary: formats.contains("binary"))
                    if self.videoEnabled, let videoPort = (msg["video_port"] as? NSNumber)?.uint16Value {
                        self.video.start(host: self.currentHost, port: videoPort)
                    }
                }
            }
            self.onEvent?(.message(msg))
        }
        control.onLog = { [weak self] text in self?.onEvent?(.log(text)) }
        video.onLog = { [weak self] text in self?.onEvent?(.log(text)) }
        usb.onLog = { [weak self] text in self?.onEvent?(.log(text)) }
        usb.onConnection = { [weak self] channel, conn in self?.usbConnection(channel, conn) }
        video.onFrame = { [weak self] frame in
            guard let self else { return }
            self.onVideoFrame?(frame, self.latency(of: frame))
        }
    }

    /// Motion-to-photon so far: from ARKit capture of the pose used for the render, to now.
    private func latency(of frame: VideoReceiver.Frame) -> Double? {
        lock.lock(); defer { lock.unlock() }
        return captureTimes[frame.header.poseSeq].map { phoneClock() - $0 }
    }

    public var sid: String { control.sid }

    /// True while Blender is reached through the USB cable.
    public var usbActive: Bool {
        lock.lock(); defer { lock.unlock() }
        return _usbActive
    }

    private func setUsbActive(_ value: Bool) -> Bool {
        lock.lock(); defer { lock.unlock() }
        let changed = _usbActive != value
        _usbActive = value
        return changed
    }

    /// Start accepting the Mac's USB connections (call once at launch).
    public func startUsb() {
        usb.start()
    }

    private func usbConnection(_ channel: UsbListener.Channel, _ conn: NWConnection) {
        if setUsbActive(true) {
            poses.stop()   // stop the Wi-Fi streams; the cable takes over
            video.stop()
            onEvent?(.transport(usb: true))
        }
        switch channel {
        case .control: control.adopt(conn)
        case .pose: poses.adopt(conn)
        case .video: video.adopt(conn)
        }
    }

    /// Cable unplugged or Blender stopped: go back to Wi-Fi if it was configured.
    private func usbLost() {
        guard setUsbActive(false) else { return }
        poses.stop()
        video.stop()
        onEvent?(.transport(usb: false))
        lock.lock()
        let (wanted, h, p) = (wifiWanted, host, wifiPort)
        lock.unlock()
        if wanted && !h.isEmpty { control.connect(host: h, port: p) }
    }

    private var currentHost: String {
        lock.lock(); defer { lock.unlock() }
        return host
    }

    public func connect(host: String, port: UInt16 = VCamProtocol.defaultControlPort) {
        lock.lock()
        self.host = host
        wifiPort = port
        wifiWanted = true
        let viaUsb = _usbActive
        lock.unlock()
        if !viaUsb { control.connect(host: host, port: port) }  // over USB, Wi-Fi waits as fallback
    }

    public func disconnect() {
        lock.lock()
        wifiWanted = false
        lock.unlock()
        control.disconnect()
        poses.stop()
        video.stop()
    }

    /// Send one ARKit sample. Safe to call from the ARSession delegate queue.
    /// - localTime: ARFrame.timestamp (same clock as phoneClock()).
    public func sendPose(localTime: TimeInterval, transform: simd_float4x4, tracking: String) {
        let t = transform.columns.3
        let q = simd_quatf(transform).vector
        sendPose(localTime: localTime,
                 p: [Double(t.x), Double(t.y), Double(t.z)],
                 q: [Double(q.x), Double(q.y), Double(q.z), Double(q.w)],
                 tracking: tracking)
    }

    public func sendPose(localTime: TimeInterval, p: [Double], q: [Double], tracking: String) {
        lock.lock()
        seq &+= 1
        let s = seq
        captureTimes[s] = localTime
        captureTimes[s &- 600] = nil  // keep ~10 s
        lock.unlock()
        let ts = control.clockOffset.map { localTime + $0 } ?? 0
        poses.send(Pose(sid: sid, seq: s, ts: ts, p: p, q: q, trk: tracking))
    }

    /// Send the current `stream` request (after a welcome, or when the codec/size changes).
    public func requestStream() {
        let s = stream
        command("stream", ["w": s.width, "h": s.height, "fps": s.fps, "quality": s.quality, "codec": s.codec])
    }

    public func command(_ cmd: String, _ fields: Message = [:]) {
        control.send(VCamProtocol.command(cmd, fields))
    }
}
