// SPDX-License-Identifier: MIT
// ARKit world tracking without showing the camera image (the screen shows Blender).

import ARKit

final class ARTracker: NSObject, ARSessionDelegate {
    /// (ARFrame.timestamp, camera -> world transform, "normal" | "limited" | "notAvailable").
    /// Called on the AR delegate queue, ~60 times per second.
    var onPose: ((TimeInterval, simd_float4x4, String) -> Void)?
    /// Tracking state and a human-readable reason, only when it changes. Delegate queue.
    var onTrackingChange: ((String, String?) -> Void)?
    var onError: ((String) -> Void)?
    /// (roll, pitch) in radians, ~15 times per second, for the artificial horizon.
    var onAttitude: ((Double, Double) -> Void)?
    private var lastAttitude: TimeInterval = 0

    private let session = ARSession()
    private let queue = DispatchQueue(label: "vcam.ar", qos: .userInteractive)
    private var lastTracking = ""
    private var lastReason: String?

    static var isSupported: Bool { ARWorldTrackingConfiguration.isSupported }

    func start() {
        guard Self.isSupported else {
            onError?("Cet appareil ne gère pas le suivi ARKit.")
            return
        }
        let config = ARWorldTrackingConfiguration()
        config.worldAlignment = .gravity  // Y up, as expected by docs/COORDINATES.md
        config.planeDetection = []
        // Prefer a 60 fps video format: one pose per frame.
        if let format = ARWorldTrackingConfiguration.supportedVideoFormats
            .filter({ $0.framesPerSecond >= 60 })
            .min(by: { $0.imageResolution.width < $1.imageResolution.width }) {
            config.videoFormat = format
        }
        session.delegate = self
        session.delegateQueue = queue
        session.run(config, options: [.resetTracking, .removeExistingAnchors])
    }

    func pause() { session.pause() }

    // MARK: ARSessionDelegate

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        // Copy what we need; never keep the ARFrame (it would stall ARKit).
        let camera = frame.camera
        let (state, reason) = Self.describe(camera.trackingState)
        onPose?(frame.timestamp, camera.transform, state)
        if frame.timestamp - lastAttitude > 1.0 / 15.0 {
            lastAttitude = frame.timestamp
            let m = camera.transform
            let right = m.columns.0, up = m.columns.1, back = m.columns.2
            // Landscape-right camera frame: +X screen right, +Y screen up, looks along -Z.
            let roll = atan2(Double(right.y), Double(up.y))   // < 0: right side dips
            let pitch = asin(Double(max(-1, min(1, -back.y))))  // > 0: looking up
            onAttitude?(roll, pitch)
        }
        if state != lastTracking || reason != lastReason {
            lastTracking = state
            lastReason = reason
            onTrackingChange?(state, reason)
        }
    }

    func session(_ session: ARSession, didFailWithError error: Error) {
        onError?("ARKit : \(error.localizedDescription)")
    }

    func sessionWasInterrupted(_ session: ARSession) {
        onTrackingChange?("notAvailable", "Suivi interrompu")
    }

    static func describe(_ state: ARCamera.TrackingState) -> (String, String?) {
        switch state {
        case .normal:
            return ("normal", nil)
        case .notAvailable:
            return ("notAvailable", "Suivi indisponible")
        case .limited(let reason):
            switch reason {
            case .initializing: return ("limited", "Initialisation… bouge un peu le téléphone")
            case .excessiveMotion: return ("limited", "Mouvement trop rapide")
            case .insufficientFeatures: return ("limited", "Pas assez de détails visibles")
            case .relocalizing: return ("limited", "Relocalisation…")
            @unknown default: return ("limited", "Suivi limité")
            }
        }
    }
}
