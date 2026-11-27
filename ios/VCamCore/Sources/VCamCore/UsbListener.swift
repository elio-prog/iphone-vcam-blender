// SPDX-License-Identifier: MIT
// USB transport (v1): the app listens; the Mac connects through usbmuxd (the cable).

import Foundation
import Network

/// Listens on the loopback interface, where usbmuxd delivers connections from the Mac.
/// Nothing on the Wi-Fi network can reach these ports.
public final class UsbListener {
    public enum Channel: CaseIterable {
        case control, pose, video
    }

    public static let defaultPorts: [Channel: UInt16] = [.control: 9200, .pose: 9201, .video: 9202]

    /// Called on the listener queue with each new connection (not started yet).
    public var onConnection: ((Channel, NWConnection) -> Void)?
    public var onLog: ((String) -> Void)?

    private let queue = DispatchQueue(label: "vcam.usb")
    private let ports: [Channel: UInt16]
    private var listeners: [NWListener] = []

    public init(ports: [Channel: UInt16] = UsbListener.defaultPorts) {
        self.ports = ports
    }

    public func start() {
        queue.async {
            guard self.listeners.isEmpty else { return }
            for channel in Channel.allCases {
                guard let raw = self.ports[channel], let port = NWEndpoint.Port(rawValue: raw) else { continue }
                let tcp = NWProtocolTCP.Options()
                tcp.noDelay = true
                let params = NWParameters(tls: nil, tcp: tcp)
                params.allowLocalEndpointReuse = true
                params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: port)
                do {
                    let listener = try NWListener(using: params)
                    listener.newConnectionHandler = { [weak self] conn in self?.onConnection?(channel, conn) }
                    listener.stateUpdateHandler = { [weak self] state in
                        if case .failed(let error) = state { self?.onLog?("USB \(raw) : \(error.localizedDescription)") }
                    }
                    listener.start(queue: self.queue)
                    self.listeners.append(listener)
                } catch {
                    self.onLog?("USB \(raw) : \(error.localizedDescription)")
                }
            }
        }
    }

    public func stop() {
        queue.async {
            self.listeners.forEach { $0.cancel() }
            self.listeners.removeAll()
        }
    }
}
