// SPDX-License-Identifier: MIT
// Pose datagrams: v0 JSON and v1 binary (docs/PROTOCOL.md section 2).

import Foundation

/// One tracking sample in the raw ARKit frame. q is (x, y, z, w).
public struct Pose: Equatable {
    public var sid: String
    public var seq: UInt32
    public var ts: Double
    public var p: [Double]
    public var q: [Double]
    public var trk: String

    public init(sid: String, seq: UInt32, ts: Double, p: [Double], q: [Double], trk: String = "normal") {
        self.sid = sid
        self.seq = seq
        self.ts = ts
        self.p = p
        self.q = q
        self.trk = trk
    }
}

public enum PoseCodec {
    public static let binarySize = 48
    public static let binaryVersion: UInt8 = 1
    public static let binaryType: UInt8 = 1

    // MARK: v0 JSON

    /// Encoded by hand: called ~60 times per second, and keeps the output compact.
    public static func encodeJSON(_ pose: Pose) -> Data {
        let p = pose.p.map(number).joined(separator: ",")
        let q = pose.q.map(number).joined(separator: ",")
        let text = "{\"t\":\"pose\",\"sid\":\(jsonString(pose.sid)),\"seq\":\(pose.seq),\"ts\":\(number(pose.ts)),"
            + "\"p\":[\(p)],\"q\":[\(q)],\"trk\":\(jsonString(pose.trk))}"
        return Data(text.utf8)
    }

    public static func decodeJSON(_ data: Data) throws -> Pose {
        guard data.count <= VCamProtocol.maxPoseDatagram else { throw ProtocolError("pose datagram too large") }
        let obj: Any
        do { obj = try JSONSerialization.jsonObject(with: data, options: []) } catch { throw ProtocolError("invalid JSON") }
        guard let msg = obj as? Message, msg["t"] as? String == "pose" else { throw ProtocolError("not a pose message") }
        guard let sid = msg["sid"] as? String else { throw ProtocolError("pose: 'sid' must be a string") }
        guard let seqValue = msg["seq"], JSON.isInt(seqValue),
              let seq = UInt32(exactly: (seqValue as! NSNumber).int64Value) else {
            throw ProtocolError("pose: 'seq' must be an int in 0..2^32-1")
        }
        guard let tsValue = msg["ts"], JSON.isNumber(tsValue) else { throw ProtocolError("pose: 'ts' must be a number") }
        let p = try numbers(msg["p"], count: 3, name: "p")
        let q = try numbers(msg["q"], count: 4, name: "q")
        guard let trk = msg["trk"] as? String, VCamProtocol.trackingStates.contains(trk) else {
            throw ProtocolError("pose: bad 'trk'")
        }
        return try make(sid: sid, seq: seq, ts: JSON.double(tsValue), p: p, q: q, trk: trk)
    }

    private static func numbers(_ value: Any?, count: Int, name: String) throws -> [Double] {
        guard let array = value as? [Any], array.count == count, array.allSatisfy(JSON.isNumber) else {
            throw ProtocolError("pose: '\(name)' must be \(count) finite numbers")
        }
        return array.map(JSON.double)
    }

    private static func make(sid: String, seq: UInt32, ts: Double, p: [Double], q: [Double], trk: String) throws -> Pose {
        guard ts.isFinite, (p + q).allSatisfy(\.isFinite) else { throw ProtocolError("pose: non-finite value") }
        guard q.reduce(0, { $0 + $1 * $1 }) >= 1e-12 else { throw ProtocolError("pose: 'q' must not be zero") }
        return Pose(sid: sid, seq: seq, ts: ts, p: p, q: q, trk: trk)
    }

    static func number(_ d: Double) -> String {
        // Swift's description is the shortest round-trip form and valid JSON for finite values.
        d.isFinite ? "\(d)" : "0"
    }

    static func jsonString(_ s: String) -> String {
        var out = "\""
        for scalar in s.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out.unicodeScalars.append(scalar)
                }
            }
        }
        return out + "\""
    }

    // MARK: v1 binary (48 bytes, little-endian)

    public static func encodeBinary(_ pose: Pose) -> Data {
        var w = ByteWriter()
        w.bytes([0x56, 0x43])  // "VC"
        w.u8(binaryVersion)
        w.u8(binaryType)
        w.u32(pose.seq)
        w.f64(pose.ts)
        for v in pose.p { w.f32(Float(v)) }
        for v in pose.q { w.f32(Float(v)) }
        w.u8(UInt8(VCamProtocol.trackingStates.firstIndex(of: pose.trk) ?? 2))
        w.bytes([0, 0, 0])
        return w.data
    }

    public static func decodeBinary(_ data: Data) throws -> Pose {
        guard data.count == binarySize else { throw ProtocolError("binary pose must be \(binarySize) bytes") }
        var r = ByteReader(data)
        guard r.bytes(2) == [0x56, 0x43] else { throw ProtocolError("binary pose: bad magic") }
        guard r.u8() == binaryVersion else { throw ProtocolError("binary pose: unsupported version") }
        guard r.u8() == binaryType else { throw ProtocolError("binary pose: unknown type") }
        let seq = r.u32()
        let ts = r.f64()
        let p = (0..<3).map { _ in Double(r.f32()) }
        let q = (0..<4).map { _ in Double(r.f32()) }
        let trk = Int(r.u8())
        guard trk < VCamProtocol.trackingStates.count else { throw ProtocolError("binary pose: bad tracking state") }
        return try make(sid: "", seq: seq, ts: ts, p: p, q: q, trk: VCamProtocol.trackingStates[trk])
    }
}

/// Newest-wins filter on (sid, seq), same rules as SeqGate in protocol.py.
public struct SeqGate {
    public private(set) var sid: String?
    public private(set) var lastSeq: Int64 = -1
    private var oldSids = Set<String>()

    public init() {}

    public mutating func accept(sid: String, seq: UInt32) -> Bool {
        if sid != self.sid {
            if oldSids.contains(sid) { return false }
            if let current = self.sid { oldSids.insert(current) }
            self.sid = sid
            lastSeq = -1
        }
        guard Int64(seq) > lastSeq else { return false }
        lastSeq = Int64(seq)
        return true
    }
}

// MARK: - Little-endian helpers

struct ByteWriter {
    var data = Data()
    mutating func bytes(_ b: [UInt8]) { data.append(contentsOf: b) }
    mutating func u8(_ v: UInt8) { data.append(v) }
    mutating func u16(_ v: UInt16) { withUnsafeBytes(of: v.littleEndian) { data.append(contentsOf: $0) } }
    mutating func u32(_ v: UInt32) { withUnsafeBytes(of: v.littleEndian) { data.append(contentsOf: $0) } }
    mutating func u64(_ v: UInt64) { withUnsafeBytes(of: v.littleEndian) { data.append(contentsOf: $0) } }
    mutating func f32(_ v: Float) { u32(v.bitPattern) }
    mutating func f64(_ v: Double) { u64(v.bitPattern) }
}

struct ByteReader {
    private let data: [UInt8]
    private var offset = 0
    init(_ data: Data) { self.data = [UInt8](data) }

    mutating func bytes(_ n: Int) -> [UInt8] {
        defer { offset += n }
        return Array(data[offset..<offset + n])
    }

    mutating func u8() -> UInt8 { bytes(1)[0] }
    mutating func u16() -> UInt16 { UInt16(littleEndianBytes: bytes(2)) }
    mutating func u32() -> UInt32 { UInt32(littleEndianBytes: bytes(4)) }
    mutating func u64() -> UInt64 { UInt64(littleEndianBytes: bytes(8)) }
    mutating func f32() -> Float { Float(bitPattern: u32()) }
    mutating func f64() -> Double { Double(bitPattern: u64()) }
}

extension FixedWidthInteger {
    init(littleEndianBytes b: [UInt8]) {
        var value: Self = 0
        for (i, byte) in b.enumerated() { value |= Self(byte) << (8 * i) }
        self = value
    }
}
