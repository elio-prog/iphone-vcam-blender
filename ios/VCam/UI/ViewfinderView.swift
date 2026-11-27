// SPDX-License-Identifier: MIT
// Viewfinder: Blender's camera render (JPEG stream) with framing guides.

import SwiftUI

struct ViewfinderView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        GeometryReader { geo in
            ZStack {
                Color.black
                if let image = model.viewfinder {
                    // Blender's camera view, letterboxed to its own aspect ratio.
                    Image(decorative: image, scale: 1)
                        .resizable()
                        .interpolation(.medium)
                        .aspectRatio(contentMode: .fit)
                } else {
                    Text(model.isConnected ? "En attente de l'image de Blender…" : "Pas d'image : Blender non connecté")
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.4))
                        .position(x: geo.size.width / 2, y: geo.size.height / 2 - 60)
                }
                FrameGuide(aspect: model.viewfinderAspect)
                    .stroke(.white.opacity(0.5), lineWidth: 1)
                ThirdsGrid(aspect: model.viewfinderAspect)
                    .stroke(.white.opacity(0.25), lineWidth: 1)
            }
        }
        .ignoresSafeArea()
        .contentShape(Rectangle())
        .modifier(PinchToZoom())
    }
}

/// Rule-of-thirds grid, inside the image area.
struct ThirdsGrid: Shape {
    let aspect: CGFloat

    func path(in full: CGRect) -> Path {
        let rect = FrameGuide(aspect: aspect).frame(in: full)
        var p = Path()
        for i in 1...2 {
            let x = rect.minX + rect.width * CGFloat(i) / 3
            let y = rect.minY + rect.height * CGFloat(i) / 3
            p.move(to: CGPoint(x: x, y: rect.minY))
            p.addLine(to: CGPoint(x: x, y: rect.maxY))
            p.move(to: CGPoint(x: rect.minX, y: y))
            p.addLine(to: CGPoint(x: rect.maxX, y: y))
        }
        return p
    }
}

/// Largest rectangle of the given aspect ratio, centred.
struct FrameGuide: Shape {
    let aspect: CGFloat

    func frame(in rect: CGRect) -> CGRect {
        var w = rect.width
        var h = w / aspect
        if h > rect.height {
            h = rect.height
            w = h * aspect
        }
        return CGRect(x: rect.midX - w / 2, y: rect.midY - h / 2, width: w, height: h)
    }

    func path(in rect: CGRect) -> Path {
        Path(frame(in: rect))
    }
}
