import AppKit
import CoreGraphics

/// Mac activity timeline: which app + window title is in front, sampled every 15 s. Titles only — never screenshots
/// or window contents. Idle (no input for 5 min) and a locked screen are not recorded. Spans are queued on disk and
/// uploaded every 5 minutes, so nothing is lost while offline.
final class ActivityTracker {
    struct Span: Codable { var app: String; var title: String; var start: Double; var end: Double }
    private var current: Span?
    private var pending: [Span] = []
    private let file = Config.dir.appendingPathComponent("activity-queue.json")
    var enabled: Bool { UserDefaults.standard.object(forKey: "trackActivity") as? Bool ?? true }

    init() {
        if let d = try? Data(contentsOf: file), let p = try? JSONDecoder().decode([Span].self, from: d) { pending = p }
        Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.sample() }
        Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in self?.flush() }
    }

    private func frontTitle(pid: pid_t) -> String {
        guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return "" }
        for w in list where (w[kCGWindowOwnerPID as String] as? pid_t) == pid && (w[kCGWindowLayer as String] as? Int) == 0 {
            if let name = w[kCGWindowName as String] as? String, !name.isEmpty { return name }
        }
        return ""
    }

    private func sample() {
        let now = Date().timeIntervalSince1970
        let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!)
        guard enabled, idle < 300, let app = NSWorkspace.shared.frontmostApplication, let name = app.localizedName,
              CGSessionCopyCurrentDictionary().map({ ($0 as NSDictionary)["CGSSessionScreenIsLocked"] as? Bool ?? false }) != true
        else { close(at: now); return }
        let title = String(frontTitle(pid: app.processIdentifier).prefix(200))
        if var c = current, c.app == name, c.title == title, now - c.end < 60 {
            c.end = now; current = c
        } else {
            close(at: now)
            current = Span(app: name, title: title, start: now, end: now)
        }
    }

    private func close(at t: Double) {
        guard let c = current else { return }
        current = nil
        if c.end - c.start >= 5 { pending.append(c); persist() }
    }

    private func persist() {
        if pending.count > 5000 { pending.removeFirst(pending.count - 5000) }
        if let d = try? JSONEncoder().encode(pending) { try? d.write(to: file) }
    }

    func flush() {
        if let c = current, c.end - c.start >= 5 { pending.append(c); current = Span(app: c.app, title: c.title, start: c.end, end: c.end) }
        guard !pending.isEmpty, let cfg = Config.load() else { persist(); return }
        let batch = Array(pending.prefix(500))
        let body = try? JSONSerialization.data(withJSONObject: ["items": batch.map { ["app": $0.app, "title": $0.title, "start": $0.start, "end": $0.end] }])
        for base in [cfg.base, cfg.fallback] where !base.isEmpty {
            var req = URLRequest(url: URL(string: base + "/v1/activity")!, timeoutInterval: 30)
            req.httpMethod = "POST"
            req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = body
            let sem = DispatchSemaphore(value: 0); var ok = false
            URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
            _ = sem.wait(timeout: .now() + 35)
            if ok { pending.removeFirst(batch.count); break }
        }
        persist()
    }
}
