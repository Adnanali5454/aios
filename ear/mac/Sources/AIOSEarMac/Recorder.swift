import AVFoundation
import ScreenCaptureKit
import CoreMedia
import ObjCShim

/// Two-track meeting recorder.
///   channel 0 (L) = microphone (The user), with Apple voice processing (echo cancellation) when available
///   channel 1 (R) = system audio (everyone else), via ScreenCaptureKit, excluding this app's own audio
/// Written as 16 kHz stereo AAC .m4a, rotated every 5 minutes. The server transcribes each channel separately,
/// so "who said it" is exact even without speaker ID.
final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate {
    static let sampleRate = 16_000.0
    static let rotateSeconds = 300.0

    private let outFmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 1, interleaved: false)!
    private let fileFmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 2, interleaved: false)!
    private let engine = AVAudioEngine()
    private var stream: SCStream?
    private let q = DispatchQueue(label: "recorder")
    private let lock = NSLock()
    private var mic = [Float](), sys = [Float]()
    private var micConv: AVAudioConverter?, sysConv: AVAudioConverter?
    private var sysInFmt: AVAudioFormat?
    private var micInRate: Double = 0
    private var file: AVAudioFile?
    private var fileURL: URL?
    private var fileStart = Date()
    private var timer: DispatchSourceTimer?
    private(set) var running = false
    var voiceProcessing = false

    var meetingID = UUID().uuidString
    var appName = "manual"
    var onChunk: ((URL, Date, Date, [String: Any]) -> Void)?
    var onError: ((String) -> Void)?

    func start(app: String) async throws {
        guard !running else { return }
        appName = app
        meetingID = UUID().uuidString
        lock.withLock { mic.removeAll(); sys.removeAll() }
        do {
            try startMic()
            try await startSystemAudio()
        } catch {
            teardown()          // a half-started engine left a tap installed; the next start then crashed (v1.1.1)
            throw error
        }
        running = true
        q.sync { openFile() }
        let t = DispatchSource.makeTimerSource(queue: q)
        t.schedule(deadline: .now() + 0.5, repeating: 0.5)
        t.setEventHandler { [weak self] in self?.flush(final: false) }
        t.resume()
        timer = t
        Log.write("recording started app=\(app) vp=\(voiceProcessing)")
    }

    /// Idempotent: safe to call whatever state the mic engine / system-audio stream are in.
    private func teardown() {
        _ = EarTry { self.engine.inputNode.removeTap(onBus: 0); if self.engine.isRunning { self.engine.stop() } }
        if let s = stream { Task { try? await s.stopCapture() } }
        stream = nil
    }

    func stop() async {
        guard running else { return }
        running = false
        timer?.cancel(); timer = nil
        _ = EarTry { self.engine.inputNode.removeTap(onBus: 0); if self.engine.isRunning { self.engine.stop() } }
        if let s = stream { try? await s.stopCapture() }
        stream = nil
        q.sync { flush(final: true) }
        Log.write("recording stopped")
    }

    // MARK: microphone
    private func startMic() throws {
        let input = engine.inputNode
        // NEVER enable voice processing (setVoiceProcessingEnabled): on macOS it switches the mic into a system-wide
        // voice-processing mode that suppressed the user's voice inside Zoom/Meet (2026-09-23). A plain tap only listens
        // and shares the device with the meeting app. Speaker echo is removed on the server (transcribe_meeting).
        voiceProcessing = false
        let inFmt = input.outputFormat(forBus: 0)
        guard inFmt.sampleRate > 0, inFmt.channelCount > 0 else {     // no mic / no permission
            throw NSError(domain: "AIOSEar", code: 2, userInfo: [NSLocalizedDescriptionKey: "microphone unavailable (permission?)"])
        }
        // format: nil = whatever the device delivers. Passing an explicit format crashed on the laptop
        // (installTap format mismatch, 2026-09-23). Each buffer is converted by its own format below.
        var err: String? = EarTry {
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 4096, format: nil) { [weak self] buf, _ in
                guard let self else { return }
                let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: buf.format.sampleRate, channels: 1, interleaved: false)!
                if self.micInRate != buf.format.sampleRate {
                    self.micConv = AVAudioConverter(from: mono, to: self.outFmt); self.micInRate = buf.format.sampleRate
                }
                guard let m = Self.downmix(buf, to: mono) else { return }
                self.append(m, conv: self.micConv, toMic: true)
            }
            self.engine.prepare()
        }
        if let err { throw NSError(domain: "AIOSEar", code: 3, userInfo: [NSLocalizedDescriptionKey: "mic tap: " + err]) }
        var startErr: Error?
        err = EarTry { do { try self.engine.start() } catch { startErr = error } }
        if let err { throw NSError(domain: "AIOSEar", code: 4, userInfo: [NSLocalizedDescriptionKey: "audio engine: " + err]) }
        if let startErr { throw startErr }
    }

    // MARK: system audio (ScreenCaptureKit)
    private func startSystemAudio() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else { throw NSError(domain: "AIOSEar", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display"]) }
        let filter = SCContentFilter(display: display, excludingApplications: [], exceptingWindows: [])
        let cfg = SCStreamConfiguration()
        cfg.capturesAudio = true
        cfg.excludesCurrentProcessAudio = true
        cfg.sampleRate = 48_000
        cfg.channelCount = 1
        cfg.width = 2; cfg.height = 2                       // we only want audio; keep video negligible
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        cfg.queueDepth = 3
        let s = SCStream(filter: filter, configuration: cfg, delegate: self)
        try s.addStreamOutput(self, type: .audio, sampleHandlerQueue: DispatchQueue(label: "sck.audio"))
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: DispatchQueue(label: "sck.video"))
        try await s.startCapture()
        stream = s
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sb.isValid, let desc = sb.formatDescription,
              var asbd = desc.audioStreamBasicDescription, let inFmt = AVAudioFormat(streamDescription: &asbd) else { return }
        let frames = AVAudioFrameCount(sb.numSamples)
        guard frames > 0, let pcm = AVAudioPCMBuffer(pcmFormat: inFmt, frameCapacity: frames) else { return }
        pcm.frameLength = frames
        guard CMSampleBufferCopyPCMDataIntoAudioBufferList(sb, at: 0, frameCount: Int32(frames),
                                                            into: pcm.mutableAudioBufferList) == noErr else { return }
        let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inFmt.sampleRate, channels: 1, interleaved: false)!
        if sysInFmt?.sampleRate != inFmt.sampleRate { sysConv = AVAudioConverter(from: mono, to: outFmt); sysInFmt = inFmt }
        guard let m = Self.downmix(pcm, to: mono) else { return }
        append(m, conv: sysConv, toMic: false)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        Log.write("system audio stream stopped: \(error)")
        onError?("System audio capture stopped: \(error.localizedDescription)")
    }

    // MARK: buffers
    private static func downmix(_ b: AVAudioPCMBuffer, to mono: AVAudioFormat) -> AVAudioPCMBuffer? {
        guard let out = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: b.frameLength), let dst = out.floatChannelData?[0] else { return nil }
        out.frameLength = b.frameLength
        let n = Int(b.frameLength), ch = Int(b.format.channelCount)
        if let src = b.floatChannelData {
            if b.format.isInterleaved {
                let p = src[0]
                for i in 0..<n { var s: Float = 0; for c in 0..<ch { s += p[i * ch + c] }; dst[i] = s / Float(ch) }
            } else {
                for i in 0..<n { var s: Float = 0; for c in 0..<ch { s += src[c][i] }; dst[i] = s / Float(ch) }
            }
        } else if let src = b.int16ChannelData {
            for i in 0..<n { var s: Float = 0; for c in 0..<ch { s += Float(src[c][i]) / 32768 }; dst[i] = s / Float(ch) }
        } else { return nil }
        return out
    }

    private func append(_ buf: AVAudioPCMBuffer, conv: AVAudioConverter?, toMic: Bool) {
        guard let conv else { return }
        let cap = AVAudioFrameCount(Double(buf.frameLength) * Self.sampleRate / buf.format.sampleRate) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: outFmt, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true; status.pointee = .haveData; return buf
        }
        guard err == nil, let p = out.floatChannelData?[0] else { return }
        let arr = Array(UnsafeBufferPointer(start: p, count: Int(out.frameLength)))
        lock.lock()
        if toMic { mic += arr } else { sys += arr }
        lock.unlock()
    }

    // MARK: file writing (on q)
    private func openFile() {
        let url = Config.queueDir.appendingPathComponent("meet-\(Int(Date().timeIntervalSince1970 * 1000)).m4a")
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: Self.sampleRate,
                                       AVNumberOfChannelsKey: 2, AVEncoderBitRateKey: 48_000]
        do {
            file = try AVAudioFile(forWriting: url.appendingPathExtension("part"), settings: settings,
                                   commonFormat: .pcmFormatFloat32, interleaved: false)
            fileURL = url
            fileStart = Date()
        } catch {
            Log.write("cannot open chunk file: \(error)")
            onError?("Cannot write audio: \(error.localizedDescription)")
        }
    }

    private func closeFile(final: Bool) {
        guard let url = fileURL else { return }
        let frames = file?.length ?? 0
        file = nil                                   // AVAudioFile finalises the container on release
        fileURL = nil
        let part = url.appendingPathExtension("part")
        if frames < AVAudioFramePosition(Self.sampleRate * 2) {       // < 2 s: nothing worth uploading
            try? FileManager.default.removeItem(at: part); return
        }
        try? FileManager.default.moveItem(at: part, to: url)
        let end = fileStart.addingTimeInterval(Double(frames) / Self.sampleRate)
        onChunk?(url, fileStart, end, ["meeting_id": meetingID, "app": appName, "final": final,
                                      "channels": "L=mic(The user) R=system(others)", "voice_processing": voiceProcessing])
    }

    /// Moves aligned audio from both sources into the file. If one source goes quiet (e.g. nothing playing),
    /// it is padded with silence once it lags by more than 2 s, so the channels stay time-aligned.
    private func flush(final: Bool) {
        lock.lock()
        let lagLimit = Int(Self.sampleRate * 2)
        if mic.count - sys.count > lagLimit { sys += [Float](repeating: 0, count: mic.count - sys.count - lagLimit / 4) }
        if sys.count - mic.count > lagLimit { mic += [Float](repeating: 0, count: sys.count - mic.count - lagLimit / 4) }
        var n = min(mic.count, sys.count)
        if final { n = max(mic.count, sys.count); mic += [Float](repeating: 0, count: n - mic.count); sys += [Float](repeating: 0, count: n - sys.count) }
        let m = Array(mic.prefix(n)), s = Array(sys.prefix(n))
        mic.removeFirst(n); sys.removeFirst(n)
        lock.unlock()
        if n > 0, let f = file, let buf = AVAudioPCMBuffer(pcmFormat: fileFmt, frameCapacity: AVAudioFrameCount(n)) {
            buf.frameLength = AVAudioFrameCount(n)
            m.withUnsafeBufferPointer { buf.floatChannelData![0].update(from: $0.baseAddress!, count: n) }
            s.withUnsafeBufferPointer { buf.floatChannelData![1].update(from: $0.baseAddress!, count: n) }
            do { try f.write(from: buf) } catch { Log.write("write failed: \(error)") }
        }
        if final { closeFile(final: true); return }
        if Date().timeIntervalSince(fileStart) >= Self.rotateSeconds { closeFile(final: false); openFile() }
    }
}
