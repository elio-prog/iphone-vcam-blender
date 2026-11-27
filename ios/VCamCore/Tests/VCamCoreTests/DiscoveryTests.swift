// SPDX-License-Identifier: MIT
// Bonjour TXT parsing, connection links, and the add-on's QR codes read by Apple's decoder.

import CoreImage
import Foundation
import XCTest
@testable import VCamCore

private let goldenQR = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("tests/golden/qr.json")

final class DiscoveryTests: XCTestCase {
    func testTxtRecord() {
        let b = DiscoveredBlender.from(name: "Blender – Mac", txt: ["v": "0", "ip": "192.168.0.33", "port": "9100"])
        XCTAssertEqual(b, DiscoveredBlender(name: "Blender – Mac", host: "192.168.0.33", port: 9100))
        XCTAssertNil(DiscoveredBlender.from(name: "x", txt: ["ip": "192.168.0.33"]))
        XCTAssertNil(DiscoveredBlender.from(name: "x", txt: ["ip": "127.0.0.1", "port": "9100"]))
        XCTAssertNil(DiscoveredBlender.from(name: "x", txt: ["v": "1", "ip": "10.0.0.1", "port": "9100"]))
    }

    func testConnectLink() {
        let p = ConnectLink.parse(URL(string: "iphvcam://192.168.0.33:9100")!)
        XCTAssertEqual(p?.host, "192.168.0.33")
        XCTAssertEqual(p?.port, 9100)
        XCTAssertEqual(ConnectLink.parse(URL(string: "IPHVCAM://mac.local")!)?.port, 9100)
        XCTAssertNil(ConnectLink.parse(URL(string: "http://192.168.0.33:9100")!))
        XCTAssertEqual(ConnectLink.make(host: "10.0.0.2", port: 9300)?.absoluteString, "iphvcam://10.0.0.2:9300")
    }

    /// The Python encoder's QR codes must be readable by Apple's decoder (what the Camera app uses).
    func testAddonQRCodesDecodeWithCoreImage() throws {
        let file = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: goldenQR)) as? [String: Any])
        let codes = file["codes"] as! [[String: Any]]
        let detector = CIDetector(ofType: CIDetectorTypeQRCode, context: nil,
                                  options: [CIDetectorAccuracy: CIDetectorAccuracyHigh])!
        XCTAssertGreaterThanOrEqual(codes.count, 3)
        for code in codes {
            let rows = code["rows"] as! [String]
            let n = rows.count, quiet = 4, s = 8, size = (n + 2 * quiet) * s
            var px = [UInt8](repeating: 255, count: size * size)
            for (y, row) in rows.enumerated() {
                for (x, c) in row.enumerated() where c == "1" {
                    for dy in 0..<s { for dx in 0..<s { px[((y + quiet) * s + dy) * size + (x + quiet) * s + dx] = 0 } }
                }
            }
            let image = CIImage(bitmapData: Data(px), bytesPerRow: size, size: CGSize(width: size, height: size),
                                format: .L8, colorSpace: CGColorSpaceCreateDeviceGray())
            let text = (detector.features(in: image).first as? CIQRCodeFeature)?.messageString
            XCTAssertEqual(text, code["text"] as? String)
        }
    }
}
