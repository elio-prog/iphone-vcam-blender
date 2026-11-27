// SPDX-License-Identifier: MIT
// Video frame header (docs/PROTOCOL.md section 3). Used by the viewfinder in M5.

import Foundation

public struct VideoHeader: Equatable {
    public static let size = 28
    public static let version: UInt8 = 0
    public static let codecJPEG: UInt8 = 1
    public static let codecH264: UInt8 = 2

    public var codec: UInt8
    public var frameId: UInt32
    public var poseSeq: UInt32
    public var renderTimeNs: UInt64
    public var width: UInt16
    public var height: UInt16
    public var length: UInt32

    public init(codec: UInt8, frameId: UInt32, poseSeq: UInt32, renderTimeNs: UInt64,
                width: UInt16, height: UInt16, length: UInt32) {
        self.codec = codec
        self.frameId = frameId
        self.poseSeq = poseSeq
        self.renderTimeNs = renderTimeNs
        self.width = width
        self.height = height
        self.length = length
    }

    public static func decode(_ data: Data) throws -> VideoHeader {
        guard data.count == size else { throw ProtocolError("video header must be \(size) bytes") }
        var r = ByteReader(data)
        guard r.bytes(2) == [0x56, 0x46] else { throw ProtocolError("video: bad magic") }
        guard r.u8() == version else { throw ProtocolError("video: unsupported version") }
        let codec = r.u8()
        guard codec == codecJPEG || codec == codecH264 else { throw ProtocolError("video: unknown codec") }
        let header = VideoHeader(codec: codec, frameId: r.u32(), poseSeq: r.u32(), renderTimeNs: r.u64(),
                                 width: r.u16(), height: r.u16(), length: r.u32())
        guard header.length <= VCamProtocol.maxVideoPayload else { throw ProtocolError("video: payload too large") }
        return header
    }

    /// Header followed by the payload (length taken from the payload).
    public func encode(payload: Data) -> Data {
        var w = ByteWriter()
        w.bytes([0x56, 0x46])
        w.u8(Self.version)
        w.u8(codec)
        w.u32(frameId)
        w.u32(poseSeq)
        w.u64(renderTimeNs)
        w.u16(width)
        w.u16(height)
        w.u32(UInt32(payload.count))
        return w.data + payload
    }
}

/// Splits a TCP byte stream into (header, payload) frames.
public struct VideoFrameReader {
    private var buffer = Data()
    private var header: VideoHeader?

    public init() {}

    public mutating func feed(_ data: Data) throws -> [(VideoHeader, Data)] {
        buffer.append(data)
        var frames: [(VideoHeader, Data)] = []
        while true {
            if header == nil {
                guard buffer.count >= VideoHeader.size else { break }
                header = try VideoHeader.decode(Data(buffer.prefix(VideoHeader.size)))
                buffer = Data(buffer.dropFirst(VideoHeader.size))
            }
            guard let h = header, buffer.count >= Int(h.length) else { break }
            frames.append((h, Data(buffer.prefix(Int(h.length)))))
            buffer = Data(buffer.dropFirst(Int(h.length)))
            header = nil
        }
        return frames
    }
}
