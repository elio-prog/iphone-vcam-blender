// SPDX-License-Identifier: MIT
// Wire protocol v0 (Swift side). Source of truth: docs/PROTOCOL.md.
// Must behave like blender_addon/iphone_vcam/net/protocol.py on tests/golden/*.json.

import Foundation

public struct ProtocolError: Error, CustomStringConvertible, Equatable {
    public let description: String
    public init(_ description: String) { self.description = description }
}

/// A control message: a JSON object as produced by JSONSerialization.
public typealias Message = [String: Any]

public enum VCamProtocol {
    public static let version = 0
    public static let defaultControlPort: UInt16 = 9100
    public static let defaultPosePort: UInt16 = 9101
    public static let defaultVideoPort: UInt16 = 9102
    public static let maxLineBytes = 64 * 1024
    public static let maxPoseDatagram = 1024
    public static let maxVideoPayload = 16 * 1024 * 1024
    public static let trackingStates = ["normal", "limited", "notAvailable"]
    public static let transportActions = ["play", "pause", "scrub"]
    public static let videoCodecs = ["jpeg", "h264"]

    // MARK: Control lines

    /// Validate and serialise a control message as one UTF-8 line ending with "\n".
    public static func encodeLine(_ msg: Message) throws -> Data {
        try validate(msg)
        guard JSONSerialization.isValidJSONObject(msg) else { throw ProtocolError("not serialisable as JSON") }
        var data = try JSONSerialization.data(withJSONObject: msg, options: [.withoutEscapingSlashes])
        data.append(0x0A)
        return data
    }

    /// Parse and validate one control line (newline optional).
    public static func decodeLine(_ data: Data) throws -> Message {
        let obj: Any
        do {
            obj = try JSONSerialization.jsonObject(with: data, options: [])
        } catch {
            throw ProtocolError("invalid JSON")
        }
        guard let msg = obj as? Message else { throw ProtocolError("message must be a JSON object") }
        try validate(msg)
        return msg
    }

    public static func decodeLine(_ string: String) throws -> Message {
        try decodeLine(Data(string.utf8))
    }

    // MARK: Validation

    public static func validate(_ msg: Message) throws {
        guard let t = msg["t"] as? String else { throw ProtocolError("missing string field 't'") }
        let v = Fields(msg: msg, type: t)
        switch t {
        case "hello":
            try v.require("v", JSON.isInt, "an int")
            try v.require("sid", JSON.isString, "a string")
            try v.optional("device", JSON.isString, "a string")
            try v.optional("ui", JSON.isString, "a string")
        case "clock_ping":
            try v.require("t0", JSON.isNumber, "a number")
        case "cmd":
            try validateCommand(v)
        case "bye":
            break
        case "welcome":
            try v.require("v", JSON.isInt, "an int")
            try v.require("cameras", { ($0 as? [Any])?.allSatisfy(JSON.isString) ?? false }, "a list of strings")
            try v.require("active", JSON.isStringOrNull, "a string or null")
            try v.require("fps", JSON.isPositive, "a number > 0")
            try v.require("pose_port", JSON.isPort, "a port number")
            try v.require("video_port", JSON.isPort, "a port number")
            try v.optional("pose_formats", { ($0 as? [Any])?.allSatisfy(JSON.isString) ?? false }, "a list of strings")
        case "clock_pong":
            try v.require("t0", JSON.isNumber, "a number")
            try v.require("t1", JSON.isNumber, "a number")
        case "state":
            try v.require("frame", JSON.isInt, "an int")
            for key in ["recording", "playing"] { try v.optional(key, JSON.isBool, "a bool") }
            for key in ["lens_mm", "scale", "smooth"] { try v.optional(key, JSON.isNumber, "a number") }
            try v.optional("take", JSON.isStringOrNull, "a string or null")
            try v.optional("camera", JSON.isStringOrNull, "a string or null")
            try v.optional("tracking", { trackingStates.contains(($0 as? String) ?? "") }, "a tracking state")
            try v.optional("codec", { videoCodecs.contains(($0 as? String) ?? "") }, "jpeg or h264")
            for key in ["frame_start", "frame_end"] { try v.optional(key, JSON.isInt, "an int") }
            try v.optional("cameras", { ($0 as? [Any])?.allSatisfy(JSON.isString) ?? false }, "a list of strings")
        case "error":
            try v.require("msg", JSON.isString, "a string")
        default:
            throw ProtocolError("unknown message type '\(t)'")
        }
    }

    private static func validateCommand(_ v: Fields) throws {
        let cmd = v.msg["cmd"] as? String
        switch cmd {
        case "recenter":
            break
        case "record":
            try v.require("on", JSON.isBool, "a bool")
        case "set":
            guard ["lens_mm", "scale", "smooth"].contains(where: { v.msg[$0] != nil }) else {
                throw ProtocolError("'set' needs at least one of lens_mm, scale, smooth")
            }
            try v.optional("lens_mm", JSON.isPositive, "a number > 0")
            try v.optional("scale", JSON.isPositive, "a number > 0")
            try v.optional("smooth", { JSON.isNumber($0) && (0...1).contains(JSON.double($0)) }, "a number in 0..1")
        case "transport":
            try v.require("action", { transportActions.contains(($0 as? String) ?? "") }, "play, pause or scrub")
            if v.msg["action"] as? String == "scrub" {
                try v.require("frame", JSON.isInt, "an int")
            } else {
                try v.optional("frame", JSON.isInt, "an int")
            }
        case "select_camera":
            try v.require("name", JSON.isString, "a string")
        case "stream":
            try v.require("w", { JSON.isInt($0) && JSON.double($0) > 0 }, "an int > 0")
            try v.require("h", { JSON.isInt($0) && JSON.double($0) > 0 }, "an int > 0")
            try v.require("fps", JSON.isPositive, "a number > 0")
            try v.optional("quality", { JSON.isInt($0) && (1...100).contains(JSON.double($0)) }, "an int in 1..100")
            try v.optional("codec", { videoCodecs.contains(($0 as? String) ?? "") }, "jpeg or h264")
        default:
            throw ProtocolError("unknown command '\(cmd ?? "nil")'")
        }
    }

    // MARK: Builders (iPhone -> Blender)

    public static func hello(sid: String, device: String? = nil, ui: String? = "landscapeRight") -> Message {
        var m: Message = ["t": "hello", "v": version, "sid": sid]
        if let device { m["device"] = device }
        if let ui { m["ui"] = ui }
        return m
    }

    public static func clockPing(_ t0: Double) -> Message { ["t": "clock_ping", "t0": t0] }

    public static func command(_ cmd: String, _ fields: Message = [:]) -> Message {
        var m: Message = ["t": "cmd", "cmd": cmd]
        for (k, v) in fields { m[k] = v }
        return m
    }

    public static func bye() -> Message { ["t": "bye"] }
}

/// Field checker bound to one message, for readable validation code.
struct Fields {
    let msg: Message
    let type: String

    func require(_ key: String, _ ok: (Any) -> Bool, _ what: String) throws {
        guard let value = msg[key], ok(value) else {
            throw ProtocolError("'\(type)': field '\(key)' must be \(what)")
        }
    }

    func optional(_ key: String, _ ok: (Any) -> Bool, _ what: String) throws {
        if let value = msg[key], !ok(value) {
            throw ProtocolError("'\(type)': field '\(key)' must be \(what)")
        }
    }
}

/// Type checks on JSONSerialization values (NSNumber hides bool / int / float).
public enum JSON {
    public static func isBool(_ v: Any) -> Bool {
        guard let n = v as? NSNumber else { return false }
        return CFGetTypeID(n) == CFBooleanGetTypeID()
    }

    public static func isNumber(_ v: Any) -> Bool {
        guard let n = v as? NSNumber, !isBool(n) else { return false }
        return n.doubleValue.isFinite
    }

    public static func isInt(_ v: Any) -> Bool {
        guard isNumber(v), let n = v as? NSNumber else { return false }
        let type = String(cString: n.objCType)
        return type != "d" && type != "f"
    }

    public static func isString(_ v: Any) -> Bool { v is String }

    public static func isStringOrNull(_ v: Any) -> Bool { v is String || v is NSNull }

    public static func isPositive(_ v: Any) -> Bool { isNumber(v) && double(v) > 0 }

    public static func isPort(_ v: Any) -> Bool { isInt(v) && double(v) > 0 && double(v) < 65536 }

    public static func double(_ v: Any) -> Double { (v as? NSNumber)?.doubleValue ?? .nan }
}

// MARK: - Stream framing

/// Splits a TCP byte stream into lines (no newline, CR stripped). Empty lines are skipped.
public struct LineBuffer {
    private var buffer = Data()
    public let maxBytes: Int

    public init(maxBytes: Int = VCamProtocol.maxLineBytes) { self.maxBytes = maxBytes }

    public mutating func feed(_ data: Data) throws -> [Data] {
        buffer.append(data)
        var lines: [Data] = []
        while let nl = buffer.firstIndex(of: 0x0A) {
            var line = buffer[buffer.startIndex..<nl]
            buffer = Data(buffer[(nl + 1)...])
            if line.last == 0x0D { line = line.dropLast() }
            if line.count > maxBytes { throw ProtocolError("control line too long") }
            if line.contains(where: { $0 != 0x20 && $0 != 0x09 }) { lines.append(Data(line)) }
        }
        if buffer.count > maxBytes { throw ProtocolError("control line too long") }
        return lines
    }
}
