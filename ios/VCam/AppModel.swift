// SPDX-License-Identifier: MIT
// App state shared by all views. Network and AR run off the main thread;
// only their results land here, on the main actor.

import Foundation
import SwiftUI
import VCamCore

@MainActor
final class AppModel: ObservableObject {
    // Connection settings (remembered)
    @Published var host: String = UserDefaults.standard.string(forKey: "host") ?? ""
    @Published var controlPort: String = UserDefaults.standard.string(forKey: "controlPort") ?? "9100"
    /// Blenders announced on the Wi-Fi (Bonjour).
    @Published var discovered: [DiscoveredBlender] = []
    /// Bonjour name of the Blender we connected to last (to follow it if its IP changes).
    private var serviceName: String? = UserDefaults.standard.string(forKey: "serviceName")
    /// Connect by itself to a Blender found on the network; off after "Se déconnecter".
    private var autoConnect: Bool = UserDefaults.standard.object(forKey: "autoConnect") as? Bool ?? true
    private let browser = BlenderBrowser()

    // Link
    @Published var connection: ControlClient.State = .idle
    @Published var viaUSB = false
    @Published var showConnect = false
    @Published var lastError: String?

    // Tracking (phone side)
    @Published var tracking = "notAvailable"
    @Published var trackingReason: String? = "Démarrage…"

    // Blender state
    @Published var frame = 0
    @Published var recording = false
    @Published var playing = false
    @Published var lensMM: Double?
    @Published var scale: Double = 1
    @Published var smooth: Double = 0.15
    @Published var camera: String?
    @Published var take: String?
    @Published var cameras: [String] = []
    @Published var frameStart = 1
    @Published var frameEnd = 250

    // Attitude of the phone (horizon), radians
    @Published var roll: Double = 0
    @Published var pitch: Double = 0

    // Recording clock (local)
    @Published var recordingSince: Date?
    @Published var showSettings = false

    static let lensRange: ClosedRange<Double> = 18...200
    static let scaleRange: ClosedRange<Double> = 0.1...10

    // HUD numbers
    @Published var posesPerSecond: Double = 0
    @Published var rttMs: Double?
    @Published var countdown: Int?

    // Viewfinder
    @Published var viewfinder: CGImage?
    @Published var videoFPS: Double = 0
    /// Codec asked of Blender ("h264" | "jpeg"), remembered; `videoCodecInUse` is what Blender sends.
    @Published var videoCodec: String = UserDefaults.standard.string(forKey: "videoCodec") ?? "h264"
    @Published var videoCodecInUse: String?
    @Published var latencyMs: Double?
    private var framesThisSecond = 0
    private var latencyWindow: [Double] = []

    let link: VCamLink
    private let tracker = ARTracker()
    private var statsTimer: Timer?
    private var lastPoseCount = 0
    private var countdownTask: Task<Void, Never>?
    /// Fields edited on the phone recently: Blender's state must not snap them back meanwhile.
    private var localEdits: [String: Date] = [:]
    private var pendingSet: Message = [:]
    private var pendingScrub: Int?
    private var flushTask: Task<Void, Never>?

    init() {
        link = VCamLink(device: AppModel.deviceModel())
        link.stream.codec = videoCodec
        link.onEvent = { [weak self] event in
            Task { @MainActor in self?.handle(event) }
        }
        link.onVideoFrame = { [weak self] frame, latency in
            let image = frame.image
            Task { @MainActor in self?.show(image, latency: latency) }
        }
        tracker.onPose = { [link] timestamp, transform, state in
            link.sendPose(localTime: timestamp, transform: transform, tracking: state)
        }
        tracker.onAttitude = { [weak self] roll, pitch in
            Task { @MainActor in
                self?.roll = roll
                self?.pitch = pitch
            }
        }
        tracker.onTrackingChange = { [weak self] state, reason in
            Task { @MainActor in
                self?.tracking = state
                self?.trackingReason = reason
            }
        }
        tracker.onError = { [weak self] text in
            Task { @MainActor in self?.lastError = text }
        }
    }

    var isConnected: Bool { connection == .connected }

    /// Aspect ratio of the received image (16:9 until the first frame).
    var viewfinderAspect: CGFloat {
        guard let image = viewfinder, image.height > 0 else { return 16.0 / 9.0 }
        return CGFloat(image.width) / CGFloat(image.height)
    }

    func start() {
        UIApplication.shared.isIdleTimerDisabled = true
        tracker.start()
        link.startUsb()  // the Mac connects by itself when the cable is plugged in
        browser.onChange = { [weak self] list in self?.discoveredChanged(list) }
        browser.start()  // Wi-Fi: Blender announces itself (Bonjour)
        if !host.isEmpty && autoConnect {
            connect()
        }
        // Nothing found by cable, Bonjour or the saved address: show the connection screen.
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if let self, !self.isConnected, !self.viaUSB { self.showConnect = true }
        }
        statsTimer?.invalidate()
        statsTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.updateStats() }
        }
    }

    func connect() {
        let trimmed = host.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty, let port = UInt16(controlPort) else {
            lastError = "Adresse ou port invalide"
            return
        }
        host = trimmed
        UserDefaults.standard.set(trimmed, forKey: "host")
        UserDefaults.standard.set(controlPort, forKey: "controlPort")
        setAutoConnect(true)
        lastError = nil
        if !link.usbActive { link.disconnect() }  // never cut the cable link: Wi-Fi waits as fallback
        link.connect(host: trimmed, port: port)
        showConnect = false
    }

    /// A Blender picked in the list, or found by Bonjour.
    func connect(to blender: DiscoveredBlender) {
        host = blender.host
        controlPort = String(blender.port)
        serviceName = blender.name
        UserDefaults.standard.set(blender.name, forKey: "serviceName")
        connect()
    }

    /// iphvcam://<ip>:<port> link (QR code scanned with the Camera app).
    func open(_ url: URL) {
        guard let (h, p) = ConnectLink.parse(url) else {
            lastError = "Lien de connexion invalide : \(url.absoluteString)"
            return
        }
        host = h
        controlPort = String(p)
        serviceName = nil
        UserDefaults.standard.removeObject(forKey: "serviceName")
        connect()
    }

    func disconnect() {
        setAutoConnect(false)
        link.disconnect()
    }

    private func setAutoConnect(_ on: Bool) {
        autoConnect = on
        UserDefaults.standard.set(on, forKey: "autoConnect")
    }

    /// Bonjour list changed (or the link dropped): connect by ourselves when it is obvious which Blender.
    private func discoveredChanged(_ list: [DiscoveredBlender]) {
        discovered = list
        guard autoConnect, !link.usbActive else { return }
        switch connection {
        case .connected, .connecting:
            return
        case .idle, .retrying:
            let pick = list.first { $0.name == serviceName && serviceName != nil }
                ?? list.first { $0.host == host }
                ?? (list.count == 1 ? list[0] : nil)
            guard let pick else { return }
            if case .retrying = connection, pick.host == host, String(pick.port) == controlPort {
                return  // already retrying that address
            }
            connect(to: pick)
        }
    }

    // MARK: Shooting controls

    /// REC: 3-2-1 countdown then record; tap again to stop (or cancel the countdown).
    func toggleRecord() {
        if countdownTask != nil {
            countdownTask?.cancel()
            countdownTask = nil
            countdown = nil
            return
        }
        if recording {
            link.command("record", ["on": false])
            return
        }
        countdownTask = Task { [weak self] in
            for n in [3, 2, 1] {
                self?.countdown = n
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if Task.isCancelled { return }
            }
            self?.countdown = nil
            self?.countdownTask = nil
            self?.link.command("record", ["on": true])
        }
    }

    func recenter() {
        link.command("recenter")
    }

    // MARK: Lens, scale, smoothing (sent at most 20x/s, merged in one "set")

    func setLens(_ mm: Double) {
        let v = min(max(mm, Self.lensRange.lowerBound), Self.lensRange.upperBound)
        lensMM = v
        queueSet("lens_mm", (v * 10).rounded() / 10)
    }

    func setScale(_ value: Double) {
        let v = min(max(value, Self.scaleRange.lowerBound), Self.scaleRange.upperBound)
        scale = v
        queueSet("scale", (v * 100).rounded() / 100)
    }

    func setVideoCodec(_ codec: String) {
        videoCodec = codec
        UserDefaults.standard.set(codec, forKey: "videoCodec")
        link.stream.codec = codec
        if isConnected { link.requestStream() }
    }

    func setSmooth(_ value: Double) {
        let v = min(max(value, 0), 1)
        smooth = v
        queueSet("smooth", (v * 100).rounded() / 100)
    }

    private func queueSet(_ key: String, _ value: Double) {
        localEdits[key] = Date()
        pendingSet[key] = value
        scheduleFlush()
    }

    // MARK: Transport and camera

    func togglePlay() {
        link.command("transport", ["action": playing ? "pause" : "play"])
        playing.toggle()
        localEdits["playing"] = Date()
    }

    func scrub(to value: Int) {
        frame = value
        localEdits["frame"] = Date()
        pendingScrub = value
        scheduleFlush()
    }

    func selectCamera(_ name: String) {
        camera = name
        localEdits["camera"] = Date()
        link.command("select_camera", ["name": name])
    }

    private func scheduleFlush() {
        guard flushTask == nil else { return }
        flushTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 50_000_000)
            self?.flush()
        }
    }

    private func flush() {
        flushTask = nil
        if !pendingSet.isEmpty {
            link.command("set", pendingSet)
            pendingSet = [:]
        }
        if let f = pendingScrub {
            link.command("transport", ["action": "scrub", "frame": f])
            pendingScrub = nil
        }
    }

    /// True while the user changed `key` less than 0.6 s ago (ignore Blender's echo meanwhile).
    private func editing(_ key: String) -> Bool {
        guard let t = localEdits[key] else { return false }
        return Date().timeIntervalSince(t) < 0.6
    }

    // MARK: Events

    private func handle(_ event: VCamLink.Event) {
        switch event {
        case .connection(let state):
            connection = state
            if state != .connected {
                recording = false
                recordingSince = nil
                viewfinder = nil
            }
            if case .retrying = state { discoveredChanged(discovered) }  // Blender's IP may have changed
        case .message(let msg):
            handle(msg)
        case .log(let text):
            print("[VCam] \(text)")
        case .transport(let usb):
            viaUSB = usb
            if usb { showConnect = false }
        }
    }

    private func handle(_ msg: Message) {
        switch msg["t"] as? String {
        case "welcome":
            cameras = msg["cameras"] as? [String] ?? []
            camera = msg["active"] as? String
        case "state":
            if !editing("frame") { frame = (msg["frame"] as? NSNumber)?.intValue ?? frame }
            let isRecording = (msg["recording"] as? Bool) ?? recording
            if isRecording && !recording { recordingSince = Date() }
            if !isRecording { recordingSince = nil }
            recording = isRecording
            if !editing("playing") { playing = (msg["playing"] as? Bool) ?? playing }
            if let v = msg["lens_mm"] as? NSNumber, !editing("lens_mm") { lensMM = v.doubleValue }
            if let v = msg["scale"] as? NSNumber, !editing("scale") { scale = v.doubleValue }
            if let v = msg["smooth"] as? NSNumber, !editing("smooth") { smooth = v.doubleValue }
            if let v = msg["camera"] as? String, !editing("camera") { camera = v }
            if let v = msg["frame_start"] as? NSNumber { frameStart = v.intValue }
            if let v = msg["frame_end"] as? NSNumber { frameEnd = max(v.intValue, frameStart + 1) }
            if let v = msg["cameras"] as? [String] { cameras = v }
            take = msg["take"] as? String
            videoCodecInUse = msg["codec"] as? String
        case "error":
            lastError = msg["msg"] as? String
        default:
            break
        }
    }

    private func show(_ image: CGImage, latency: Double?) {
        viewfinder = image
        framesThisSecond += 1
        if let latency {
            latencyWindow.append(latency * 1000)
            if latencyWindow.count > 30 { latencyWindow.removeFirst(latencyWindow.count - 30) }
        }
    }

    private func updateStats() {
        videoFPS = Double(framesThisSecond)
        framesThisSecond = 0
        latencyMs = latencyWindow.isEmpty ? nil : latencyWindow.sorted()[latencyWindow.count / 2]  // median
        let sent = link.poses.sent
        posesPerSecond = Double(sent - lastPoseCount)
        lastPoseCount = sent
        rttMs = link.control.roundTripTime.map { $0 * 1000 }
    }

    static func deviceModel() -> String {
        var info = utsname()
        uname(&info)
        let model = withUnsafeBytes(of: &info.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        return model.isEmpty ? "iPhone" : model
    }
}
