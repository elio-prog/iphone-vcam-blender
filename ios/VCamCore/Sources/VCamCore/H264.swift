// SPDX-License-Identifier: MIT
// H.264 viewfinder frames (docs/PROTOCOL.md section 3.2): payload framing and a
// hardware decoder (VideoToolbox). Every picture must be decoded in order, even
// the ones that are not shown, because the next pictures are coded against them.

import CoreMedia
import CoreGraphics
import CoreVideo
import Foundation
import VideoToolbox

public enum H264 {
    public static let nalSlice: UInt8 = 1
    public static let nalIDR: UInt8 = 5
    public static let nalSPS: UInt8 = 7
    public static let nalPPS: UInt8 = 8

    /// Payload -> access units (u32 little-endian length + Annex B bytes, repeated).
    public static func accessUnits(_ payload: Data) throws -> [Data] {
        let bytes = [UInt8](payload)
        var units: [Data] = []
        var i = 0
        while i < bytes.count {
            guard bytes.count - i >= 4 else { throw ProtocolError("h264: truncated access unit length") }
            let size = Int(bytes[i]) | Int(bytes[i + 1]) << 8 | Int(bytes[i + 2]) << 16 | Int(bytes[i + 3]) << 24
            i += 4
            guard size > 0, i + size <= bytes.count else { throw ProtocolError("h264: bad access unit length") }
            units.append(Data(bytes[i..<(i + size)]))
            i += size
        }
        return units
    }

    public static func packAccessUnits(_ units: [Data]) -> Data {
        var out = Data()
        for u in units {
            var n = UInt32(u.count).littleEndian
            withUnsafeBytes(of: &n) { out.append(contentsOf: $0) }
            out.append(u)
        }
        return out
    }

    /// Annex B bytes -> NAL units without their start codes.
    public static func nalUnits(_ au: Data) -> [Data] {
        let b = [UInt8](au)
        var starts: [Int] = []
        var i = 0
        while i + 2 < b.count {
            if b[i] == 0, b[i + 1] == 0, b[i + 2] == 1 {
                starts.append(i + 3)
                i += 3
            } else {
                i += 1
            }
        }
        var nals: [Data] = []
        for (k, s) in starts.enumerated() {
            var end = k + 1 < starts.count ? starts[k + 1] - 3 : b.count
            if k + 1 < starts.count, end > s, b[end - 1] == 0 { end -= 1 }  // 4-byte start code
            if end > s { nals.append(Data(b[s..<end])) }
        }
        return nals
    }

    public static func type(_ nal: Data) -> UInt8 { nal.first.map { $0 & 0x1F } ?? 0 }

    public static func isKeyframe(_ au: Data) -> Bool { nalUnits(au).contains { type($0) == nalIDR } }
}

/// VideoToolbox decoder: access units in, CGImage of the requested ones out. Not thread safe:
/// use it from one queue.
public final class H264Decoder {
    public private(set) var decoded = 0
    public private(set) var waitingForKeyframe = true

    private var format: CMVideoFormatDescription?
    private var session: VTDecompressionSession?
    private var sps: Data?
    private var pps: Data?

    public init() {}

    deinit { invalidate() }

    public func invalidate() {
        if let session { VTDecompressionSessionInvalidate(session) }
        session = nil
        format = nil
    }

    /// Decode one access unit. Returns the picture as a CGImage when `wantImage` (the newest one),
    /// nil otherwise or on error. Before the first keyframe (or after an error) pictures are skipped.
    @discardableResult
    public func decode(_ au: Data, wantImage: Bool) throws -> CGImage? {
        var slices: [Data] = []
        var newSPS: Data?
        var newPPS: Data?
        var idr = false
        for nal in H264.nalUnits(au) {
            switch H264.type(nal) {
            case H264.nalSPS: newSPS = nal
            case H264.nalPPS: newPPS = nal
            case H264.nalIDR: idr = true; slices.append(nal)
            case H264.nalSlice: slices.append(nal)
            default: break  // SEI, AUD...
            }
        }
        if let newSPS, let newPPS, newSPS != sps || newPPS != pps {
            try configure(sps: newSPS, pps: newPPS)
        }
        if idr { waitingForKeyframe = false }
        guard !slices.isEmpty, !waitingForKeyframe, let session, let format else { return nil }

        let sample = try sampleBuffer(slices, format: format)
        var image: CGImage?
        var failure: OSStatus = noErr
        let status = VTDecompressionSessionDecodeFrame(session, sampleBuffer: sample, flags: [],
                                                       infoFlagsOut: nil) { status, _, buffer, _, _ in
            failure = status
            guard status == noErr, wantImage, let buffer else { return }
            var cg: CGImage?
            VTCreateCGImageFromCVPixelBuffer(buffer, options: nil, imageOut: &cg)
            image = cg
        }
        if status != noErr || failure != noErr {
            waitingForKeyframe = true  // reference picture lost: wait for the next keyframe
            throw ProtocolError("h264: decode failed (\(status != noErr ? status : failure))")
        }
        decoded += 1
        return image
    }

    private func configure(sps: Data, pps: Data) throws {
        invalidate()
        var fmt: CMFormatDescription?
        let status = sps.withUnsafeBytes { s in
            pps.withUnsafeBytes { p in
                let pointers = [s.bindMemory(to: UInt8.self).baseAddress!, p.bindMemory(to: UInt8.self).baseAddress!]
                let sizes = [sps.count, pps.count]
                return CMVideoFormatDescriptionCreateFromH264ParameterSets(
                    allocator: nil, parameterSetCount: 2, parameterSetPointers: pointers,
                    parameterSetSizes: sizes, nalUnitHeaderLength: 4, formatDescriptionOut: &fmt)
            }
        }
        guard status == noErr, let fmt else { throw ProtocolError("h264: bad SPS/PPS (\(status))") }
        let attrs = [kCVPixelBufferPixelFormatTypeKey: kCVPixelFormatType_32BGRA] as CFDictionary
        var newSession: VTDecompressionSession?
        let created = VTDecompressionSessionCreate(allocator: nil, formatDescription: fmt, decoderSpecification: nil,
                                                   imageBufferAttributes: attrs, outputCallback: nil,
                                                   decompressionSessionOut: &newSession)
        guard created == noErr, let newSession else { throw ProtocolError("h264: decoder unavailable (\(created))") }
        VTSessionSetProperty(newSession, key: kVTDecompressionPropertyKey_RealTime, value: kCFBooleanTrue)
        self.sps = sps
        self.pps = pps
        format = fmt
        session = newSession
        waitingForKeyframe = true
    }

    /// Slices -> one AVCC sample (each NAL prefixed by its 4-byte big-endian length).
    private func sampleBuffer(_ slices: [Data], format: CMVideoFormatDescription) throws -> CMSampleBuffer {
        var avcc = Data()
        for nal in slices {
            var n = UInt32(nal.count).bigEndian
            withUnsafeBytes(of: &n) { avcc.append(contentsOf: $0) }
            avcc.append(nal)
        }
        var block: CMBlockBuffer?
        var status = CMBlockBufferCreateWithMemoryBlock(
            allocator: nil, memoryBlock: nil, blockLength: avcc.count, blockAllocator: nil,
            customBlockSource: nil, offsetToData: 0, dataLength: avcc.count, flags: 0, blockBufferOut: &block)
        guard status == noErr, let block else { throw ProtocolError("h264: no memory (\(status))") }
        status = avcc.withUnsafeBytes {
            CMBlockBufferReplaceDataBytes(with: $0.baseAddress!, blockBuffer: block, offsetIntoDestination: 0,
                                          dataLength: avcc.count)
        }
        guard status == noErr else { throw ProtocolError("h264: copy failed (\(status))") }
        var sample: CMSampleBuffer?
        var size = avcc.count
        status = CMSampleBufferCreateReady(allocator: nil, dataBuffer: block, formatDescription: format,
                                           sampleCount: 1, sampleTimingEntryCount: 0, sampleTimingArray: nil,
                                           sampleSizeEntryCount: 1, sampleSizeArray: &size, sampleBufferOut: &sample)
        guard status == noErr, let sample else { throw ProtocolError("h264: sample failed (\(status))") }
        return sample
    }
}
