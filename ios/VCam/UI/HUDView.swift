// SPDX-License-Identifier: MIT
// Heads-up display: link, tracking alert, REC clock, camera, horizon, numbers.

import SwiftUI
import VCamCore

struct HUDView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        ZStack {
            Horizon()
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    connectionBadge
                    trackingBadge
                    Spacer()
                    if model.recording { RecordingBadge() }
                    Spacer()
                    cameraMenu
                }
                statsLine
                if model.tracking != "normal" && model.isConnected {
                    TrackingAlert(text: model.trackingReason ?? "Tracking perdu")
                        .frame(maxWidth: .infinity)
                        .padding(.top, 30)
                }
                Spacer()
                if let error = model.lastError {
                    Text(error)
                        .font(.caption)
                        .padding(6)
                        .background(.red.opacity(0.7), in: RoundedRectangle(cornerRadius: 6))
                        .padding(.bottom, 56)
                }
            }
            .padding(.leading, 80)
            .padding(.trailing, 110)
            .padding(.vertical, 10)
        }
        .foregroundStyle(.white)
    }

    private var connectionBadge: some View {
        let (text, color): (String, Color) = {
            switch model.connection {
            case .connected: return (model.viaUSB ? "Blender · USB" : "Blender · Wi-Fi", .green)
            case .connecting: return ("Connexion…", .orange)
            case .retrying(let reason): return ("Reconnexion — \(reason)", .red)
            case .idle: return ("Déconnecté", .gray)
            }
        }()
        return badge(text, color: color, icon: model.viaUSB ? "cable.connector" : "wifi")
            .onTapGesture { model.showConnect = true }
    }

    private var trackingBadge: some View {
        let color: Color = model.tracking == "normal" ? .green : (model.tracking == "limited" ? .orange : .red)
        return badge(model.tracking == "normal" ? "Tracking" : "Tracking !", color: color, icon: "move.3d")
    }

    private var cameraMenu: some View {
        Menu {
            ForEach(model.cameras, id: \.self) { name in
                Button { model.selectCamera(name) } label: {
                    if name == model.camera { Label(name, systemImage: "checkmark") } else { Text(name) }
                }
            }
        } label: {
            badge(model.camera ?? "Caméra", color: .white.opacity(0.8), icon: "video")
        }
        .disabled(model.recording || model.cameras.isEmpty)
    }

    private var statsLine: some View {
        HStack(spacing: 12) {
            stat("Échelle", String(format: "×%.2f", model.scale))
            stat("Lissage", String(format: "%.0f %%", model.smooth * 100))
            stat("Vidéo", String(format: "%.0f i/s", model.videoFPS)
                 + (model.videoCodecInUse.map { $0 == "h264" ? " · H.264" : " · JPEG" } ?? ""))
            stat("Latence", model.latencyMs.map { String(format: "%.0f ms", $0) } ?? "–")
            stat("Poses", String(format: "%.0f/s", model.posesPerSecond))
            if !model.recording, let take = model.take { stat("Dernière prise", take) }
        }
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(.black.opacity(0.35), in: RoundedRectangle(cornerRadius: 6))
    }

    private func badge(_ text: String, color: Color, icon: String) -> some View {
        HStack(spacing: 6) {
            Circle().fill(color).frame(width: 8, height: 8)
            Image(systemName: icon)
            Text(text).lineLimit(1)
        }
        .font(.caption.weight(.semibold))
        .padding(.horizontal, 10).padding(.vertical, 5)
        .background(.black.opacity(0.55), in: Capsule())
    }

    private func stat(_ label: String, _ value: String) -> some View {
        HStack(spacing: 4) {
            Text(label).opacity(0.6)
            Text(value).monospacedDigit().fontWeight(.semibold)
        }
        .font(.caption2)
    }
}

/// REC badge with the elapsed time of the take.
struct RecordingBadge: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        TimelineView(.periodic(from: .now, by: 0.1)) { context in
            let elapsed = model.recordingSince.map { context.date.timeIntervalSince($0) } ?? 0
            Label(String(format: "REC  %02d:%04.1f  %@", Int(elapsed) / 60,
                         elapsed.truncatingRemainder(dividingBy: 60), model.take ?? ""),
                  systemImage: "record.circle.fill")
                .font(.subheadline.monospacedDigit().weight(.bold))
                .padding(.horizontal, 10).padding(.vertical, 4)
                .background(.red, in: Capsule())
        }
    }
}

/// Big warning while ARKit tracking is not normal (the Blender camera is frozen).
struct TrackingAlert: View {
    let text: String

    var body: some View {
        Label("\(text) — caméra figée", systemImage: "exclamationmark.triangle.fill")
            .font(.headline)
            .padding(.horizontal, 14).padding(.vertical, 8)
            .background(.orange.opacity(0.85), in: Capsule())
    }
}

/// Artificial horizon: stays level with the real world while the phone rolls.
struct Horizon: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        let degrees = model.roll * 180 / .pi
        let level = abs(degrees) < 1
        ZStack {
            HStack(spacing: 70) {
                Rectangle().frame(width: 70, height: 2)
                Rectangle().frame(width: 70, height: 2)
            }
            .foregroundStyle(level ? Color.green : Color.white.opacity(0.75))
            .rotationEffect(.radians(model.roll))
            Text(String(format: "%+.1f°", -degrees))
                .font(.caption2.monospacedDigit())
                .foregroundStyle(level ? Color.green : Color.white.opacity(0.75))
                .offset(y: 16)
        }
        .allowsHitTesting(false)
    }
}
