// SPDX-License-Identifier: MIT
// Shooting controls: REC, recenter, lens (slider + pinch), scale / smoothing drawer,
// transport bar (play/pause + timeline scrubber), connection screen.

import SwiftUI
import VCamCore

// MARK: - Layout

struct ControlsView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        ZStack {
            HStack(spacing: 0) {
                LensSlider()
                    .padding(.leading, 14)
                    .padding(.vertical, 70)
                Spacer()
                RightColumn()
            }
            VStack {
                Spacer()
                if model.showSettings {
                    SettingsDrawer()
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
                TransportBar()
            }
            .padding(.leading, 80)
            .padding(.trailing, 110)
            .padding(.bottom, 8)
        }
        .foregroundStyle(.white)
        .animation(.easeInOut(duration: 0.2), value: model.showSettings)
    }
}

struct RightColumn: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        VStack(spacing: 18) {
            Button { model.showConnect = true } label: {
                Image(systemName: "gearshape.fill").font(.title3)
            }
            .buttonStyle(RoundButton(size: 44, color: .black.opacity(0.55)))

            Button { model.showSettings.toggle() } label: {
                Image(systemName: "slider.horizontal.3").font(.title3)
            }
            .buttonStyle(RoundButton(size: 44, color: model.showSettings ? .accentColor : .black.opacity(0.55)))
            .accessibilityLabel("Échelle et lissage")

            Spacer()

            Button(action: model.toggleRecord) {
                RoundedRectangle(cornerRadius: model.recording ? 6 : 30)
                    .fill(.red)
                    .frame(width: model.recording ? 28 : 56, height: model.recording ? 28 : 56)
                    .animation(.easeInOut(duration: 0.15), value: model.recording)
            }
            .buttonStyle(RoundButton(size: 76, color: .white.opacity(0.9)))
            .disabled(!model.isConnected)
            .opacity(model.isConnected ? 1 : 0.4)
            .accessibilityLabel(model.recording ? "Arrêter l'enregistrement" : "Enregistrer")

            Button(action: model.recenter) {
                VStack(spacing: 2) {
                    Image(systemName: "scope").font(.title2)
                    Text("Recentrer").font(.caption2)
                }
            }
            .buttonStyle(RoundButton(size: 64, color: .black.opacity(0.55)))
            .disabled(!model.isConnected || model.recording)
            .opacity(model.isConnected && !model.recording ? 1 : 0.4)

            Spacer()
        }
        .padding(.vertical, 12)
        .padding(.trailing, 16)
    }
}

// MARK: - Lens

/// Vertical focal-length slider, logarithmic (18-200 mm feels even along its length).
struct LensSlider: View {
    @EnvironmentObject var model: AppModel
    private let presets: [Double] = [18, 24, 35, 50, 85, 135, 200]

    private func position(of mm: Double) -> Double {
        let r = AppModel.lensRange
        return log(mm / r.lowerBound) / log(r.upperBound / r.lowerBound)
    }

    private func mm(at position: Double) -> Double {
        let r = AppModel.lensRange
        return r.lowerBound * pow(r.upperBound / r.lowerBound, min(max(position, 0), 1))
    }

    var body: some View {
        VStack(spacing: 6) {
            Text(model.lensMM.map { String(format: "%.0f", $0) } ?? "–")
                .font(.headline.monospacedDigit())
            Text("mm").font(.caption2).opacity(0.7)
            GeometryReader { geo in
                let h = geo.size.height
                let pos = position(of: model.lensMM ?? 35)
                ZStack(alignment: .bottom) {
                    Capsule().fill(.white.opacity(0.2)).frame(width: 6)
                    Capsule().fill(.white.opacity(0.8)).frame(width: 6, height: h * pos)
                    ForEach(presets, id: \.self) { p in
                        Rectangle().fill(.white.opacity(0.5)).frame(width: 14, height: 1)
                            .offset(y: -h * position(of: p))
                    }
                    Circle().fill(.white).frame(width: 22, height: 22)
                        .shadow(radius: 2)
                        .offset(y: -h * pos + 11)
                }
                .frame(width: 44, height: h)
                .contentShape(Rectangle())
                .gesture(DragGesture(minimumDistance: 0).onChanged { g in
                    model.setLens(mm(at: 1 - g.location.y / h))
                })
            }
            .frame(width: 44)
        }
        .padding(.vertical, 10)
        .background(.black.opacity(0.45), in: Capsule())
        .disabled(!model.isConnected)
        .opacity(model.isConnected ? 1 : 0.4)
        .accessibilityLabel("Focale")
    }
}

/// Pinch on the viewfinder to zoom (changes the focal length).
struct PinchToZoom: ViewModifier {
    @EnvironmentObject var model: AppModel
    @State private var startLens: Double?

    func body(content: Content) -> some View {
        content.gesture(
            MagnifyGesture()
                .onChanged { value in
                    let start = startLens ?? model.lensMM ?? 35
                    if startLens == nil { startLens = start }
                    model.setLens(start * value.magnification)
                }
                .onEnded { _ in startLens = nil }
        )
    }
}

// MARK: - Scale and smoothing

struct SettingsDrawer: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        VStack(spacing: 10) {
            HStack {
                Text("Échelle").frame(width: 70, alignment: .leading)
                // log scale: 0.1 ... 10, centre = x1
                Slider(value: Binding(get: { log10(model.scale) }, set: { model.setScale(pow(10, $0)) }),
                       in: -1...1)
                Text(String(format: "×%.2f", model.scale)).font(.caption.monospacedDigit()).frame(width: 54)
                Button("×1") { model.setScale(1) }.font(.caption).buttonStyle(.bordered)
            }
            HStack {
                Text("Lissage").frame(width: 70, alignment: .leading)
                Slider(value: Binding(get: { model.smooth }, set: { model.setSmooth($0) }), in: 0...1)
                Text(String(format: "%.0f %%", model.smooth * 100)).font(.caption.monospacedDigit()).frame(width: 54)
                Spacer().frame(width: 38)
            }
            HStack {
                Text("Vidéo").frame(width: 70, alignment: .leading)
                Picker("Vidéo", selection: Binding(get: { model.videoCodec }, set: { model.setVideoCodec($0) })) {
                    Text("H.264 (léger)").tag("h264")
                    Text("JPEG").tag("jpeg")
                }
                .pickerStyle(.segmented)
                if let inUse = model.videoCodecInUse, inUse != model.videoCodec {
                    Text("Blender envoie du \(inUse == "h264" ? "H.264" : "JPEG")")
                        .font(.caption2).foregroundStyle(.orange)
                }
            }
            if model.cameras.count > 1 {
                HStack {
                    Text("Caméra").frame(width: 70, alignment: .leading)
                    Picker("Caméra", selection: Binding(get: { model.camera ?? "" },
                                                        set: { model.selectCamera($0) })) {
                        ForEach(model.cameras, id: \.self) { Text($0).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .disabled(model.recording)
                }
            }
        }
        .font(.callout)
        .padding(12)
        .background(.black.opacity(0.6), in: RoundedRectangle(cornerRadius: 12))
        .disabled(!model.isConnected)
    }
}

// MARK: - Transport

struct TransportBar: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        HStack(spacing: 12) {
            Button(action: model.togglePlay) {
                Image(systemName: model.playing ? "pause.fill" : "play.fill").font(.title3)
                    .frame(width: 36, height: 36)
            }
            .disabled(model.recording)
            Text("\(model.frame)")
                .font(.callout.monospacedDigit().weight(.semibold))
                .frame(minWidth: 44)
            Slider(value: Binding(get: { Double(model.frame) },
                                  set: { model.scrub(to: Int($0.rounded())) }),
                   in: Double(model.frameStart)...Double(max(model.frameEnd, model.frameStart + 1)))
                .disabled(model.recording)
            Text("\(model.frameEnd)").font(.caption.monospacedDigit()).opacity(0.7)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(.black.opacity(0.5), in: Capsule())
        .disabled(!model.isConnected)
        .opacity(model.isConnected ? 1 : 0.4)
    }
}

// MARK: - Shared

struct RoundButton: ButtonStyle {
    let size: CGFloat
    let color: Color

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .frame(width: size, height: size)
            .background(color, in: Circle())
            .scaleEffect(configuration.isPressed ? 0.92 : 1)
    }
}

struct ConnectView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if !model.discovered.isEmpty {
                    Section {
                        ForEach(model.discovered) { blender in
                            Button {
                                model.connect(to: blender)
                            } label: {
                                HStack {
                                    Image(systemName: "desktopcomputer")
                                    VStack(alignment: .leading) {
                                        Text(blender.name)
                                        Text("\(blender.host):\(blender.port)").font(.caption).foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    if model.isConnected && model.host == blender.host && !model.viaUSB {
                                        Image(systemName: "checkmark").foregroundStyle(.green)
                                    }
                                }
                            }
                        }
                    } header: {
                        Text("Blender sur le Wi‑Fi")
                    } footer: {
                        Text("Trouvés automatiquement (Bonjour). Touche pour te connecter.")
                    }
                }
                Section {
                    TextField("Adresse IP du Mac (ex. 192.168.0.33)", text: $model.host)
                        .keyboardType(.numbersAndPunctuation)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    TextField("Port", text: $model.controlPort)
                        .keyboardType(.numberPad)
                } header: {
                    Text("Adresse manuelle")
                } footer: {
                    Text("Par câble USB : rien à saisir, la connexion est automatique. En Wi‑Fi : Blender apparaît tout seul ci-dessus après Start. Sinon, scanne le QR code du panneau Blender (vue 3D › touche N › iPhone VCam › Connect over Wi‑Fi) avec l'appareil photo, ou tape l'adresse affichée. Le Mac et l'iPhone doivent être sur le même réseau.")
                }
                Section {
                    Button("Se connecter") { model.connect() }
                        .disabled(model.host.trimmingCharacters(in: .whitespaces).isEmpty)
                    if model.connection != .idle {
                        Button("Se déconnecter", role: .destructive) {
                            model.disconnect()
                            dismiss()
                        }
                    }
                }
                if let error = model.lastError {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("Connexion")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Fermer") { dismiss() } }
            }
        }
    }
}
