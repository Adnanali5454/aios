import AppKit
import ApplicationServices

/// Reads WHO IS SPEAKING from the meeting app's own window, once a second while a meeting is being recorded.
///
/// Teams, Zoom and Meet all mark the active speaker in their UI ("Alex Sharma, speaking", "Active speaker: …").
/// The macOS Accessibility API exposes those labels (the same thing screen readers use), so no screenshots or OCR.
/// The server uses the timeline to name each line of the call audio; the voice model is only a fallback.
///
/// Needs System Settings → Privacy & Security → Accessibility → AIOS Ear. Without it, recording works as before.
/// Also keeps a few "UI probes" (the window's text labels) in the first minutes of a meeting, so the server can
/// learn each app's wording. Everything goes only to the home server Mac, like the audio.
final class SpeakerWatcher {
    private let q = DispatchQueue(label: "speakerwatch", qos: .utility)
    private var timer: DispatchSourceTimer?
    private var bundle = ""
    private var startedAt = Date()
    private var lastNames: [String] = []
    private var events: [(Date, [String])] = []          // only when the set of speakers changes
    private var probes: [[String: Any]] = []
    private var probeTimes: [TimeInterval] = [15, 60, 150]
    private var sawIndicator = false
    private let lock = NSLock()

    static var trusted: Bool { AXIsProcessTrusted() }
    static func requestTrust() {
        let key = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
        _ = AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
    }

    func start(bundle: String) {
        stop()
        self.bundle = bundle
        startedAt = Date()
        lock.withLock { events.removeAll(); probes.removeAll(); lastNames = [] }
        probeTimes = [15, 60, 150]
        sawIndicator = false
        guard Self.trusted else { Log.write("speaker names: Accessibility not granted — skipping"); return }
        let t = DispatchSource.makeTimerSource(queue: q)
        t.schedule(deadline: .now() + 2, repeating: 1.0)
        t.setEventHandler { [weak self] in self?.tick() }
        t.resume()
        timer = t
        Log.write("speaker names: watching \(bundle)")
    }

    func stop() { timer?.cancel(); timer = nil }

    /// Timeline for one audio chunk: [[offset_seconds, [names]], …] relative to `from`, plus any pending probes.
    func take(from: Date, to: Date) -> [String: Any] {
        lock.lock(); defer { lock.unlock() }
        var out: [[Any]] = []
        let before = events.last(where: { $0.0 <= from })          // who was speaking when the chunk began
        if let b = before { out.append([0.0, b.1]) }
        for (t, names) in events where t > from && t <= to {
            out.append([round(t.timeIntervalSince(from) * 10) / 10, names])
        }
        var meta: [String: Any] = ["speaker_timeline": out, "speaker_source": bundle, "ax_trusted": Self.trusted]
        if !probes.isEmpty { meta["ui_probe"] = probes; probes.removeAll() }
        return meta
    }

    // MARK: - sampling
    private func tick() {
        guard let app = targetApp() else { return }
        let el = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 0.3)
        // Chromium/Electron (Brave, Chrome, Edge, Teams web views) only build their accessibility tree when asked
        AXUIElementSetAttributeValue(el, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(el, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        let labels = collect(el, budget: 0.35, maxNodes: 5000)
        let names = Self.speakers(in: labels)
        if !names.isEmpty { sawIndicator = true }
        lock.withLock {
            if names != lastNames {
                events.append((Date(), names)); lastNames = names
                if events.count > 5000 { events.removeFirst(1000) }
            }
            let age = Date().timeIntervalSince(startedAt)
            if let next = probeTimes.first, age >= next {
                probeTimes.removeFirst()
                probes.append(["t": Int(age), "app": app.bundleIdentifier ?? bundle, "found": names,
                               "labels": Array(labels.prefix(500))])
            }
        }
    }

    /// The meeting's main app process (the detector may report a helper, e.g. com.brave.Browser.helper).
    private func targetApp() -> NSRunningApplication? {
        let apps = NSWorkspace.shared.runningApplications
        if let exact = apps.first(where: { $0.bundleIdentifier == bundle && $0.activationPolicy == .regular }) { return exact }
        return apps.filter { a in
            guard let b = a.bundleIdentifier, a.activationPolicy == .regular else { return false }
            return bundle.hasPrefix(b) || b.hasPrefix(bundle.components(separatedBy: ".").prefix(3).joined(separator: "."))
        }.max(by: { ($0.bundleIdentifier ?? "").count < ($1.bundleIdentifier ?? "").count })
    }

    /// Breadth-first walk over the app's windows, collecting "role: label" strings within a time budget.
    private func collect(_ app: AXUIElement, budget: TimeInterval, maxNodes: Int) -> [String] {
        let deadline = Date().addingTimeInterval(budget)
        var queue: [AXUIElement] = []
        var seen = Set<String>(), out: [String] = []
        if let wins = attr(app, kAXWindowsAttribute) as? [AXUIElement] { queue = wins }
        var i = 0
        while i < queue.count && i < maxNodes && Date() < deadline {
            let e = queue[i]; i += 1
            let role = attr(e, kAXRoleAttribute) as? String ?? ""
            for key in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXHelpAttribute] {
                if let s = attr(e, key) as? String {
                    let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
                    if t.count >= 2, t.count <= 160, seen.insert(t).inserted { out.append("\(role.replacingOccurrences(of: "AX", with: "")): \(t)") }
                }
            }
            if let kids = attr(e, kAXChildrenAttribute) as? [AXUIElement] { queue.append(contentsOf: kids) }
        }
        return out
    }

    private func attr(_ e: AXUIElement, _ key: String) -> AnyObject? {
        var v: AnyObject?
        return AXUIElementCopyAttributeValue(e, key as CFString, &v) == .success ? v : nil
    }

    // MARK: - parsing
    private static let patterns: [NSRegularExpression] = [
        #"^(?:[A-Za-z]+: )?(.{2,60}?)[,\s\-–—]+(?:is\s+)?(?:speaking|talking)\b"#,          // "Alex Sharma, speaking"
        #"(?:active speaker|speaking now|currently speaking|now speaking)[:,\s\-–—]+(.{2,60})$"#, // "Active speaker: Alex"
        #"^(?:[A-Za-z]+: )?(.{2,60}?)\s+(?:is\s+)?(?:presenting and speaking)\b"#,
    ].compactMap { try? NSRegularExpression(pattern: $0, options: [.caseInsensitive]) }

    static func speakers(in labels: [String]) -> [String] {
        var names = Set<String>()
        for raw in labels {
            let low = raw.lowercased()
            if low.contains("not speaking") || low.contains("stopped speaking") || low.contains("no one is speaking") { continue }
            for re in patterns {
                let r = NSRange(raw.startIndex..., in: raw)
                guard let m = re.firstMatch(in: raw, range: r), m.numberOfRanges > 1, let g = Range(m.range(at: 1), in: raw) else { continue }
                var n = String(raw[g]).trimmingCharacters(in: .whitespaces)
                for junk in [" (Guest)", " (Organizer)", " (Presenter)", " (External)", " (Host)", " (Co-host)", ", muted", ", unmuted", " - muted"] {
                    n = n.replacingOccurrences(of: junk, with: "", options: .caseInsensitive)
                }
                if n.lowercased().hasSuffix("(you)") || n.lowercased() == "you" || n.lowercased() == "me" { n = "Me" }
                if n.count >= 2, n.count <= 50, !n.lowercased().hasPrefix("mic"), !n.lowercased().contains("microphone") {
                    names.insert(n)
                }
                break
            }
        }
        return names.sorted()
    }
}
