// swift-tools-version:5.9
// SPDX-License-Identifier: MIT
import PackageDescription

let package = Package(
    name: "VCamCore",
    platforms: [.iOS(.v17), .macOS(.v13)],
    products: [
        .library(name: "VCamCore", targets: ["VCamCore"]),
        .executable(name: "vcam-probe", targets: ["vcam-probe"]),
    ],
    targets: [
        .target(name: "VCamCore"),
        .executableTarget(name: "vcam-probe", dependencies: ["VCamCore"]),
        .testTarget(name: "VCamCoreTests", dependencies: ["VCamCore"]),
    ]
)
