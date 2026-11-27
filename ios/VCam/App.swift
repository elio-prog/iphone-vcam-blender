// SPDX-License-Identifier: MIT
// iPhone VCam: the phone is a tracked virtual camera for Blender.

import SwiftUI

@main
struct VCamApp: App {
    @StateObject private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                .preferredColorScheme(.dark)
        }
    }
}

struct RootView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        ZStack {
            ViewfinderView()
            HUDView()
            ControlsView()
            if let n = model.countdown {
                Text("\(n)")
                    .font(.system(size: 160, weight: .heavy, design: .rounded))
                    .foregroundStyle(.white)
                    .shadow(radius: 12)
                    .transition(.scale)
            }
        }
        .statusBarHidden()
        .persistentSystemOverlays(.hidden)
        .sheet(isPresented: $model.showConnect) {
            ConnectView().environmentObject(model)
        }
        .onAppear { model.start() }
        .onOpenURL { model.open($0) }  // iphvcam:// link from the QR code in Blender
    }
}
