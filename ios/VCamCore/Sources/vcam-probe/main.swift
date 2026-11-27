// SPDX-License-Identifier: MIT
// vcam-probe: runs the app's exact networking code (VCamLink) on the Mac.
// Sends a 1 m dolly to Blender, like the iPhone would, and prints a JSON summary.
//
//   swift run vcam-probe --host 127.0.0.1 --port 9100 --duration 2

import Foundation
import ImageIO
import VCamCore

var host = "127.0.0.1"
var port: UInt16 = VCamProtocol.defaultControlPort
var duration = 2.0
var rate = 60.0
var wantVideo = false
var path = "dolly"
var codec = "jpeg"
var saveFrame: String? = nil  // --save-frame out.png: last decoded viewfinder image
var discoverSeconds: Double? = nil  // --discover 3: list the Blenders found by Bonjour, then exit
var usbBase: UInt16? = nil   // --usb 19200: listen like the app on 19200/19201/19202
var args = CommandLine.arguments.dropFirst().makeIterator()
while let arg = args.next() {
    switch arg {
    case "--host": host = args.next() ?? host
    case "--port": port = UInt16(args.next() ?? "") ?? port
    case "--duration": duration = Double(args.next() ?? "") ?? duration
    case "--rate": rate = Double(args.next() ?? "") ?? rate
    case "--video": wantVideo = true
    case "--path": path = args.next() ?? path
    case "--codec": codec = args.next() ?? codec
    case "--save-frame": saveFrame = args.next()
    case "--discover": discoverSeconds = Double(args.next() ?? "") ?? 3
    case "--usb": usbBase = UInt16(args.next() ?? "") ?? 9200
    default:
        FileHandle.standardError.write(Data("unknown argument \(arg)\n".utf8))
        exit(64)
    }
}

if let seconds = discoverSeconds {
    let browser = BlenderBrowser()
    browser.start()
    let end = Date().addingTimeInterval(seconds)
    while Date() < end { RunLoop.main.run(until: Date().addingTimeInterval(0.1)) }
    let list = browser.found.map { ["name": $0.name, "host": $0.host, "port": Int($0.port)] as [String: Any] }
    let json = try JSONSerialization.data(withJSONObject: ["found": list], options: [.sortedKeys])
    print(String(decoding: json, as: UTF8.self))
    exit(0)
}

final class Probe {
    let lock = NSLock()
    var states = 0
    var lastState: Message?
    var connected = DispatchSemaphore(value: 0)
    var log: [String] = []
    var frames = 0
    var latencies: [Double] = []
    var size: [Int] = []
    var codecs: [String: Int] = [:]
    var lastImage: CGImage?

    func video(_ frame: VideoReceiver.Frame, _ latency: Double?) {
        lock.lock(); defer { lock.unlock() }
        frames += 1
        codecs[frame.header.codec == VideoHeader.codecH264 ? "h264" : "jpeg", default: 0] += 1
        lastImage = frame.image
        size = [frame.image.width, frame.image.height]
        if let latency { latencies.append(latency * 1000) }
    }

    func record(_ event: VCamLink.Event) {
        lock.lock(); defer { lock.unlock() }
        switch event {
        case .connection(let s):
            log.append("connection: \(s)")
            if s == .connected { connected.signal() }
        case .message(let m):
            if m["t"] as? String == "state" {
                states += 1
                lastState = m
            } else {
                log.append("message: \(m["t"] ?? "?")")
            }
        case .log(let text):
            log.append(text)
        case .transport(let usb):
            log.append("transport: \(usb ? "usb" : "wifi")")
        }
    }
}

func ease(_ x: Double) -> Double {
    let c = min(max(x, 0), 1)
    return c * c * (3 - 2 * c)
}

let probe = Probe()
let link: VCamLink
if let base = usbBase {
    link = VCamLink(device: "vcam-probe", usbPorts: [.control: base, .pose: base + 1, .video: base + 2])
} else {
    link = VCamLink(device: "vcam-probe")
}
link.videoEnabled = wantVideo
link.stream.codec = codec
link.onEvent = { probe.record($0) }
link.onVideoFrame = { probe.video($0, $1) }

func percentile(_ values: [Double], _ p: Double) -> Double? {
    guard !values.isEmpty else { return nil }
    let sorted = values.sorted()
    return sorted[min(sorted.count - 1, Int((Double(sorted.count - 1) * p).rounded()))]
}
if usbBase != nil {
    link.startUsb()  // wait for the Mac (USB bridge) to connect to us
} else {
    link.connect(host: host, port: port)
}

guard probe.connected.wait(timeout: .now() + (usbBase != nil ? 15 : 5)) == .success else {
    print("{\"ok\":false,\"error\":\"no welcome from Blender\"}")
    exit(2)
}
Thread.sleep(forTimeInterval: 0.8)  // initial clock-sync burst + pose socket ready

let n = Int((duration * rate).rounded())
let start = phoneClock()
for i in 0...n {
    let t = Double(i) / rate
    let wait = start + t - phoneClock()
    if wait > 0 { Thread.sleep(forTimeInterval: wait) }
    let z = path == "static" ? 0 : -ease(t / duration)
    link.sendPose(localTime: phoneClock(), p: [0, 1.5, z], q: [0, 0, 0, 1], tracking: "normal")
}
Thread.sleep(forTimeInterval: 0.3)
let rttMs = (link.control.roundTripTime ?? -1) * 1000
let offset = link.control.clockOffset ?? 0
let wasUsb = link.usbActive
link.disconnect()
Thread.sleep(forTimeInterval: 0.2)

probe.lock.lock()
let summary: [String: Any] = [
    "ok": true,
    "poses_sent": link.poses.sent,
    "states": probe.states,
    "rtt_ms": rttMs,
    "clock_offset_s": offset,
    "log": probe.log,
    "usb": wasUsb,
    "video_frames": probe.frames,
    "video_fps": Double(probe.frames) / duration,
    "video_size": probe.size,
    "latency_ms_p50": percentile(probe.latencies, 0.5) ?? -1,
    "latency_ms_p95": percentile(probe.latencies, 0.95) ?? -1,
    "video_codecs": probe.codecs,
    "state_codec": probe.lastState?["codec"] as? String ?? "",
    "video_skipped": link.video.counters.skipped,
]
if let saveFrame, let image = probe.lastImage,
   let dest = CGImageDestinationCreateWithURL(URL(fileURLWithPath: saveFrame) as CFURL, "public.png" as CFString, 1, nil) {
    CGImageDestinationAddImage(dest, image, nil)
    CGImageDestinationFinalize(dest)
}
probe.lock.unlock()
let json = try JSONSerialization.data(withJSONObject: summary, options: [.sortedKeys])
print(String(decoding: json, as: UTF8.self))
