// SPDX-License-Identifier: MIT
// Finding Blender without typing its IP (docs/PROTOCOL.md section 6):
// - Bonjour: the add-on advertises _iphvcam._tcp with TXT ip=, port=, v=
// - QR code: iphvcam://<ip>:<port>, scanned with the Camera app, opens VCam.

import Foundation
import Network

/// One Blender found on the local network.
public struct DiscoveredBlender: Equatable, Identifiable {
    public let name: String
    public let host: String
    public let port: UInt16
    public var id: String { name }

    public init(name: String, host: String, port: UInt16) {
        self.name = name
        self.host = host
        self.port = port
    }

    /// From a Bonjour TXT record; nil if it lacks a usable ip/port or speaks another protocol version.
    public static func from(name: String, txt: [String: String]) -> DiscoveredBlender? {
        guard let host = txt["ip"], !host.isEmpty, host != "127.0.0.1",
              let port = txt["port"].flatMap(UInt16.init), port > 0 else { return nil }
        if let v = txt["v"], Int(v) != VCamProtocol.version { return nil }
        return DiscoveredBlender(name: name, host: host, port: port)
    }
}

public enum ConnectLink {
    public static let scheme = "iphvcam"

    /// "iphvcam://192.168.0.33:9100" -> ("192.168.0.33", 9100); port defaults to 9100.
    public static func parse(_ url: URL) -> (host: String, port: UInt16)? {
        guard url.scheme?.lowercased() == scheme, let host = url.host, !host.isEmpty else { return nil }
        if let p = url.port {
            guard p > 0, p < 65536 else { return nil }
            return (host, UInt16(p))
        }
        return (host, VCamProtocol.defaultControlPort)
    }

    public static func make(host: String, port: UInt16) -> URL? {
        URL(string: "\(scheme)://\(host):\(port)")
    }
}

/// Bonjour browser for `_iphvcam._tcp`. `onChange` is called on the main queue.
public final class BlenderBrowser {
    public static let serviceType = "_iphvcam._tcp"
    public var onChange: (([DiscoveredBlender]) -> Void)?
    public private(set) var found: [DiscoveredBlender] = []
    private var browser: NWBrowser?

    public init() {}

    public func start() {
        guard browser == nil else { return }
        let params = NWParameters()
        params.includePeerToPeer = false
        let b = NWBrowser(for: .bonjourWithTXTRecord(type: Self.serviceType, domain: nil), using: params)
        b.browseResultsChangedHandler = { [weak self] results, _ in
            let list = results.compactMap { r -> DiscoveredBlender? in
                guard case let .service(name, _, _, _) = r.endpoint,
                      case let .bonjour(record) = r.metadata else { return nil }
                return DiscoveredBlender.from(name: name, txt: record.dictionary)
            }
            let unique = Dictionary(list.map { ($0.name, $0) }, uniquingKeysWith: { a, _ in a })
            let sorted = unique.values.sorted { $0.name < $1.name }
            DispatchQueue.main.async {
                self?.found = sorted
                self?.onChange?(sorted)
            }
        }
        b.stateUpdateHandler = { [weak self] state in
            if case .failed = state {  // e.g. network changed: start over
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self?.restart() }
            }
        }
        b.start(queue: .global(qos: .utility))
        browser = b
    }

    public func stop() {
        browser?.cancel()
        browser = nil
    }

    private func restart() {
        stop()
        start()
    }
}
