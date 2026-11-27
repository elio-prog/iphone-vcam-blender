// SPDX-License-Identifier: MIT
// Same golden vectors as tests/test_protocol.py: Swift and Python must agree byte for byte.

import Foundation
import XCTest
@testable import VCamCore

private let goldenDir = URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent()  // VCamCoreTests
    .deletingLastPathComponent()  // Tests
    .deletingLastPathComponent()  // VCamCore
    .deletingLastPathComponent()  // ios
    .deletingLastPathComponent()  // repo root
    .appendingPathComponent("tests/golden")

private func loadGolden(_ name: String) throws -> [String: Any] {
    let data = try Data(contentsOf: goldenDir.appendingPathComponent(name))
    return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
}

private func cases(_ file: [String: Any], _ key: String) -> [[String: Any]] {
    (file[key] as? [[String: Any]]) ?? []
}

private func hex(_ s: String) -> Data {
    var data = Data()
    var it = s.makeIterator()
    while let a = it.next(), let b = it.next() { data.append(UInt8(String([a, b]), radix: 16)!) }
    return data
}

final class GoldenTests: XCTestCase {
    func testControlValid() throws {
        let file = try loadGolden("control.json")
        let valid = cases(file, "valid")
        XCTAssertGreaterThan(valid.count, 10)
        for c in valid {
            let name = c["name"] as! String
            let expect = c["expect"] as! [String: Any]
            let decoded = try VCamProtocol.decodeLine(c["line"] as! String)
            XCTAssertEqual(decoded as NSDictionary, expect as NSDictionary, name)
            let line = try VCamProtocol.encodeLine(expect)
            XCTAssertEqual(line.last, 0x0A, name)
            XCTAssertEqual(line.filter { $0 == 0x0A }.count, 1, name)
            XCTAssertEqual(try VCamProtocol.decodeLine(line) as NSDictionary, expect as NSDictionary, name)
        }
    }

    func testControlInvalid() throws {
        let file = try loadGolden("control.json")
        for c in cases(file, "invalid") {
            XCTAssertThrowsError(try VCamProtocol.decodeLine(c["line"] as! String), c["name"] as! String)
        }
    }

    func testPoseJSON() throws {
        let file = try loadGolden("pose_json.json")
        for c in cases(file, "valid") {
            let name = c["name"] as! String
            let e = c["expect"] as! [String: Any]
            let pose = try PoseCodec.decodeJSON(Data((c["datagram"] as! String).utf8))
            XCTAssertEqual(pose.sid, e["sid"] as? String, name)
            XCTAssertEqual(Int(pose.seq), (e["seq"] as! NSNumber).intValue, name)
            XCTAssertEqual(pose.ts, (e["ts"] as! NSNumber).doubleValue, name)
            XCTAssertEqual(pose.p, (e["p"] as! [NSNumber]).map(\.doubleValue), name)
            XCTAssertEqual(pose.q, (e["q"] as! [NSNumber]).map(\.doubleValue), name)
            XCTAssertEqual(pose.trk, e["trk"] as? String, name)
            XCTAssertEqual(try PoseCodec.decodeJSON(PoseCodec.encodeJSON(pose)), pose, name)
        }
        for c in cases(file, "invalid") {
            XCTAssertThrowsError(try PoseCodec.decodeJSON(Data((c["datagram"] as! String).utf8)), c["name"] as! String)
        }
    }

    func testPoseBinary() throws {
        let file = try loadGolden("pose_binary.json")
        for c in cases(file, "valid") {
            let name = c["name"] as! String
            let e = c["expect"] as! [String: Any]
            let data = hex(c["hex"] as! String)
            XCTAssertEqual(data.count, PoseCodec.binarySize)
            let pose = try PoseCodec.decodeBinary(data)
            XCTAssertEqual(pose.sid, "", name)
            XCTAssertEqual(Int(pose.seq), (e["seq"] as! NSNumber).intValue, name)
            XCTAssertEqual(pose.ts, (e["ts"] as! NSNumber).doubleValue, name)
            XCTAssertEqual(pose.p, (e["p"] as! [NSNumber]).map(\.doubleValue), name)
            XCTAssertEqual(pose.q, (e["q"] as! [NSNumber]).map(\.doubleValue), name)
            XCTAssertEqual(pose.trk, e["trk"] as? String, name)
            XCTAssertEqual(PoseCodec.encodeBinary(pose), data, name)
        }
        for c in cases(file, "invalid") {
            XCTAssertThrowsError(try PoseCodec.decodeBinary(hex(c["hex"] as! String)), c["name"] as! String)
        }
    }

    func testVideoHeader() throws {
        let file = try loadGolden("video_header.json")
        for c in cases(file, "valid") {
            let name = c["name"] as! String
            let e = c["expect"] as! [String: Any]
            let data = hex(c["hex"] as! String)
            let h = try VideoHeader.decode(Data(data.prefix(VideoHeader.size)))
            XCTAssertEqual(Int(h.codec), (e["codec"] as! NSNumber).intValue, name)
            XCTAssertEqual(h.frameId, (e["frame_id"] as! NSNumber).uint32Value, name)
            XCTAssertEqual(h.poseSeq, (e["pose_seq"] as! NSNumber).uint32Value, name)
            XCTAssertEqual(String(h.renderTimeNs), (e["render_time_ns"] as! NSNumber).stringValue, name)
            XCTAssertEqual(Int(h.width), (e["w"] as! NSNumber).intValue, name)
            XCTAssertEqual(Int(h.height), (e["h"] as! NSNumber).intValue, name)
            XCTAssertEqual(Int(h.length), (e["length"] as! NSNumber).intValue, name)
            let payload = hex(e["payload_hex"] as! String)
            XCTAssertEqual(h.encode(payload: payload), data, name)
        }
        for c in cases(file, "invalid_headers") {
            XCTAssertThrowsError(try VideoHeader.decode(hex(c["hex"] as! String)), c["name"] as! String)
        }
    }

    func testClockSync() throws {
        let file = try loadGolden("clock_sync.json")
        let tol = (file["tolerance"] as! NSNumber).doubleValue
        for c in cases(file, "cases") {
            var cs = ClockSync()
            XCTAssertFalse(cs.ready)
            for s in c["samples"] as! [[NSNumber]] {
                cs.addSample(t0: s[0].doubleValue, t1: s[1].doubleValue, t2: s[2].doubleValue)
            }
            let e = c["expect"] as! [String: NSNumber]
            XCTAssertEqual(cs.offset!, e["offset"]!.doubleValue, accuracy: tol)
            XCTAssertEqual(cs.rtt!, e["rtt"]!.doubleValue, accuracy: tol)
        }
    }
}

final class FramingTests: XCTestCase {
    func testLineBufferByteByByteWithCRLFAndEmptyLines() throws {
        var buf = LineBuffer()
        let stream = Data("{\"t\":\"bye\"}\r\n\n  \n{\"t\":\"cmd\",\"cmd\":\"recenter\"}\n".utf8)
        var lines: [Data] = []
        for byte in stream { lines += try buf.feed(Data([byte])) }
        XCTAssertEqual(try lines.map { try VCamProtocol.decodeLine($0)["t"] as! String }, ["bye", "cmd"])
    }

    func testLineBufferRejectsHugeLine() {
        var buf = LineBuffer(maxBytes: 10)
        XCTAssertThrowsError(try buf.feed(Data(repeating: 0x41, count: 11)))
    }

    func testVideoReaderByteByByte() throws {
        var stream = Data()
        for i in 0..<4 {
            let h = VideoHeader(codec: VideoHeader.codecJPEG, frameId: UInt32(i), poseSeq: UInt32(100 + i),
                                renderTimeNs: 5, width: 4, height: 2, length: 0)
            stream += h.encode(payload: Data(repeating: UInt8(i), count: i * 7))
        }
        var reader = VideoFrameReader()
        var frames: [(VideoHeader, Data)] = []
        for byte in stream { frames += try reader.feed(Data([byte])) }
        XCTAssertEqual(frames.map(\.0.poseSeq), [100, 101, 102, 103])
        XCTAssertEqual(frames.map(\.1.count), [0, 7, 14, 21])
    }

    func testSeqGate() {
        var gate = SeqGate()
        XCTAssertTrue(gate.accept(sid: "a", seq: 5))
        XCTAssertFalse(gate.accept(sid: "a", seq: 5))
        XCTAssertFalse(gate.accept(sid: "a", seq: 3))
        XCTAssertTrue(gate.accept(sid: "b", seq: 0))
        XCTAssertFalse(gate.accept(sid: "a", seq: 6))
    }

    func testBuildersAreValid() throws {
        let msgs: [Message] = [
            VCamProtocol.hello(sid: "s", device: "iPhone"),
            VCamProtocol.clockPing(1.25),
            VCamProtocol.command("recenter"),
            VCamProtocol.command("record", ["on": true]),
            VCamProtocol.command("set", ["lens_mm": 35.0, "smooth": 0.2]),
            VCamProtocol.bye(),
        ]
        for m in msgs {
            XCTAssertEqual(try VCamProtocol.decodeLine(VCamProtocol.encodeLine(m)) as NSDictionary, m as NSDictionary)
        }
        XCTAssertThrowsError(try VCamProtocol.encodeLine(VCamProtocol.command("record")))
        XCTAssertThrowsError(try VCamProtocol.encodeLine(["t": "clock_ping", "t0": Double.nan]))
    }

    func testPoseJSONIsCompactAndExact() throws {
        let pose = Pose(sid: "a\"b", seq: 7, ts: 98765.4402, p: [0.1, -2, 1e-7], q: [0, 0.38268343236508984, 0, 0.9238795325112867])
        let data = PoseCodec.encodeJSON(pose)
        XCTAssertLessThan(data.count, 200)
        XCTAssertEqual(try PoseCodec.decodeJSON(data), pose)
    }
}
