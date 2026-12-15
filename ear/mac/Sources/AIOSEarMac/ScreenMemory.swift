import AppKit
import ApplicationServices
import CoreGraphics
import ScreenCaptureKit
import Vision

/// Screen memory for Rewind: once a minute while the user is active, capture the display the front window is on, read its
/// text ON THIS MAC (Apple Vision OCR) and queue {small JPEG, text, app, bundle, window title, web address} for the
/// home server Mac. Nothing leaves the tailnet; the home server Mac stores images encrypted and deletes them after 30 days.
///
/// Never captured: password managers, banking/payment pages, private/incognito windows, the lock screen, idle time,
/// and AIOS Ear itself. Those minutes are logged only as "(private)".
final class ScreenMemory {
    static let interval: TimeInterval = 60
    private let q = DispatchQueue(label: "screenmemory", qos: .utility)
    private let dir = Config.dir.appendingPathComponent("screen-queue", isDirectory: true)
    private var lastHash = ""
    private var lastKey = ""
    private var busy = false
    var pausedUntil: Date?

    var enabled: Bool { UserDefaults.standard.object(forKey: "screenMemory") as? Bool ?? true }
    var lastError: String?

    private static let privateBundles: Set<String> = [
        "com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.lastpass.LastPass",
        "com.apple.keychainaccess", "com.apple.Passwords", "com.dashlane.dashlanephonefinal", "dev.aios.ear.mac",
        "com.apple.loginwindow", "com.apple.ScreenSaver.Engine",
    ]
    private static let privateText = try! NSRegularExpression(pattern:
        #"(bank|netbanking|hdfc|icici|\bsbi\b|axis ?bank|kotak|paypal|razorpay|password|private browsing|incognito|\(private\)|sign in to|log in to)"#,
        options: [.caseInsensitive])

    init() {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        Timer.scheduledTimer(withTimeInterval: Self.interval, repeats: true) { [weak self] _ in self?.tick() }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.q.async { self?.drain() } }
    }

    // MARK: capture
    private func tick() {
        guard enabled, (pausedUntil ?? .distantPast) < Date(), !busy else { return }
        let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!)
        let locked = CGSessionCopyCurrentDictionary().map { ($0 as NSDictionary)["CGSSessionScreenIsLocked"] as? Bool ?? false } ?? false
        guard idle < Self.interval, !locked, let app = NSWorkspace.shared.frontmostApplication else { return }
        let bundle = app.bundleIdentifier ?? ""
        let name = app.localizedName ?? bundle
        let (title, bounds) = frontWindow(pid: app.processIdentifier)
        let url = browserURL(pid: app.processIdentifier) ?? ""
        let now = Date().timeIntervalSince1970
        var meta: [String: Any] = ["ts": now, "end_ts": now + Self.interval, "app": name, "bundle": bundle,
                                   "title": String(title.prefix(300)), "url": String(url.prefix(500)),
                                   "host": Host.current().localizedName ?? ""]
        let probe = "\(name) \(title) \(url)"
        if Self.privateBundles.contains(bundle) ||
            Self.privateText.firstMatch(in: probe, range: NSRange(probe.startIndex..., in: probe)) != nil {
            meta["private"] = true
            enqueue(meta: meta, jpeg: nil)
            return
        }
        guard #available(macOS 14.0, *) else { enqueue(meta: meta, jpeg: nil); return }
        busy = true
        Task {
            defer { self.busy = false }
            do {
                let img = try await self.capture(near: bounds)
                let hash = Self.averageHash(img)
                meta["img_hash"] = hash
                let key = "\(bundle)|\(title)"
                if hash == self.lastHash && key == self.lastKey {         // nothing changed: the server extends the last frame
                    self.enqueue(meta: meta, jpeg: nil); return
                }
                self.lastHash = hash; self.lastKey = key
                meta["text"] = String(Self.ocr(img).prefix(12000))
                self.enqueue(meta: meta, jpeg: Self.jpeg(img, maxWidth: 1280, quality: 0.55))
                self.lastError = nil
            } catch {
                self.lastError = "screen capture: \(error.localizedDescription)"
                Log.write("screen memory: \(error)")
                self.enqueue(meta: meta, jpeg: nil)                      // still keep the app/title minute
            }
        }
    }

    @available(macOS 14.0, *)
    private func capture(near bounds: CGRect?) async throws -> CGImage {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let center = bounds.map { CGPoint(x: $0.midX, y: $0.midY) }
        let display = content.displays.first(where: { d in center.map { d.frame.contains($0) } ?? false }) ?? content.displays.first
        guard let display else { throw NSError(domain: "ScreenMemory", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display"]) }
        let mine = content.applications.filter { $0.bundleIdentifier == Bundle.main.bundleIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: mine, exceptingWindows: [])
        let cfg = SCStreamConfiguration()
        let scale = min(1.0, 2048.0 / Double(display.width))            // enough pixels for accurate OCR
        cfg.width = Int(Double(display.width) * scale)
        cfg.height = Int(Double(display.height) * scale)
        cfg.showsCursor = false
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
    }

    private func frontWindow(pid: pid_t) -> (String, CGRect?) {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return ("", nil) }
        for w in list where (w[kCGWindowOwnerPID as String] as? pid_t) == pid && (w[kCGWindowLayer as String] as? Int) == 0 {
            var rect: CGRect?
            if let b = w[kCGWindowBounds as String] as? NSDictionary { rect = CGRect(dictionaryRepresentation: b) }
            return ((w[kCGWindowName as String] as? String) ?? "", rect)
        }
        return ("", nil)
    }

    /// Web address of the front browser tab via Accessibility (AXWebArea's AXURL). Nil without the permission.
    private func browserURL(pid: pid_t) -> String? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.25)
        var win: AnyObject?
        guard AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &win) == .success, let w = win else { return nil }
        var queue: [AXUIElement] = [w as! AXUIElement]
        var i = 0
        while i < queue.count && i < 400 {
            let e = queue[i]; i += 1
            var role: AnyObject?
            AXUIElementCopyAttributeValue(e, kAXRoleAttribute as CFString, &role)
            if (role as? String) == "AXWebArea" {
                var u: AnyObject?
                if AXUIElementCopyAttributeValue(e, kAXURLAttribute as CFString, &u) == .success {
                    if let url = u as? URL { return url.absoluteString }
                    if let s = u as? String { return s }
                }
            }
            var kids: AnyObject?
            if AXUIElementCopyAttributeValue(e, kAXChildrenAttribute as CFString, &kids) == .success, let k = kids as? [AXUIElement] {
                queue.append(contentsOf: k)
            }
        }
        return nil
    }

    private static func ocr(_ img: CGImage) -> String {
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.usesLanguageCorrection = true
        if #available(macOS 13.0, *) { req.automaticallyDetectsLanguage = true }
        let h = VNImageRequestHandler(cgImage: img, options: [:])
        try? h.perform([req])
        return (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    }

    private static func jpeg(_ img: CGImage, maxWidth: Int, quality: Double) -> Data? {
        let s = min(1.0, Double(maxWidth) / Double(img.width))
        let w = Int(Double(img.width) * s), h = Int(Double(img.height) * s)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.interpolationQuality = .medium
        ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let small = ctx.makeImage() else { return nil }
        let rep = NSBitmapImageRep(cgImage: small)
        return rep.representation(using: .jpeg, properties: [.compressionFactor: quality])
    }

    /// 16x16 grayscale average hash — identical screens produce the same string.
    private static func averageHash(_ img: CGImage) -> String {
        let n = 16
        guard let ctx = CGContext(data: nil, width: n, height: n, bitsPerComponent: 8, bytesPerRow: n,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return "" }
        ctx.draw(img, in: CGRect(x: 0, y: 0, width: n, height: n))
        guard let p = ctx.data?.assumingMemoryBound(to: UInt8.self) else { return "" }
        let px = (0..<(n * n)).map { Int(p[$0]) }
        let avg = px.reduce(0, +) / px.count
        var bits = ""
        for v in px { bits += v >= avg ? "1" : "0" }
        return stride(from: 0, to: bits.count, by: 4).map { i -> String in
            let s = bits.index(bits.startIndex, offsetBy: i), e = bits.index(s, offsetBy: 4)
            return String(Int(bits[s..<e], radix: 2)!, radix: 16)
        }.joined()
    }

    // MARK: queue + upload
    private func enqueue(meta: [String: Any], jpeg: Data?) {
        q.async {
            let stem = String(format: "%.0f", (meta["ts"] as? Double ?? Date().timeIntervalSince1970) * 1000)
            if let d = try? JSONSerialization.data(withJSONObject: meta) { try? d.write(to: self.dir.appendingPathComponent(stem + ".json")) }
            if let j = jpeg { try? j.write(to: self.dir.appendingPathComponent(stem + ".jpg")) }
            self.trim()
        }
    }

    private func trim() {                        // offline for days: keep the newest 3000 minutes, drop older images first
        let files = ((try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        guard files.count > 3000 else { return }
        for f in files.prefix(files.count - 3000) {
            try? FileManager.default.removeItem(at: f)
            try? FileManager.default.removeItem(at: f.deletingPathExtension().appendingPathExtension("jpg"))
        }
    }

    var queueDepth: Int {
        ((try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []).filter { $0.hasSuffix(".json") }.count
    }

    private func drain() {
        guard let cfg = Config.load() else { return }
        let files = ((try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        for f in files.prefix(120) {
            guard let meta = try? Data(contentsOf: f) else { continue }
            let jpgURL = f.deletingPathExtension().appendingPathExtension("jpg")
            let img = try? Data(contentsOf: jpgURL)
            var sent = false
            for base in [cfg.base, cfg.fallback] where !base.isEmpty && !sent {
                sent = post(base: base, token: cfg.token, meta: meta, jpeg: img)
            }
            if !sent { lastError = "screen upload failed (will retry)"; return }
            try? FileManager.default.removeItem(at: f)
            try? FileManager.default.removeItem(at: jpgURL)
        }
    }

    private func post(base: String, token: String, meta: Data, jpeg: Data?) -> Bool {
        guard let url = URL(string: base + "/v1/screen") else { return false }
        let boundary = "ear-" + UUID().uuidString
        var body = Data()
        func part(_ name: String, _ data: Data, filename: String? = nil, type: String? = nil) {
            body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"".data(using: .utf8)!)
            if let fn = filename { body.append("; filename=\"\(fn)\"".data(using: .utf8)!) }
            body.append("\r\n".data(using: .utf8)!)
            if let t = type { body.append("Content-Type: \(t)\r\n".data(using: .utf8)!) }
            body.append("\r\n".data(using: .utf8)!); body.append(data); body.append("\r\n".data(using: .utf8)!)
        }
        part("meta", meta)
        if let j = jpeg { part("image", j, filename: "screen.jpg", type: "image/jpeg") }
        body.append("--\(boundary)--\r\n".data(using: .utf8)!)
        var req = URLRequest(url: url, timeoutInterval: 30)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        let sem = DispatchSemaphore(value: 0); var ok = false
        URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
        _ = sem.wait(timeout: .now() + 35)
        return ok
    }
}
