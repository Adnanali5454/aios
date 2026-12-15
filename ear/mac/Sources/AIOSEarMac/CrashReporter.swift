import Foundation

/// Sends this app's macOS crash reports (~/Library/Logs/DiagnosticReports/AIOSEarMac*.ips) to the home server Mac once,
/// so a crash on the laptop can be diagnosed without anyone copying logs by hand.
enum CrashReporter {
    static func post(_ cfg: Config, name: String, text: String) -> Bool {
        for base in [cfg.base, cfg.fallback] where !base.isEmpty {
            var req = URLRequest(url: URL(string: base + "/v1/crash")!, timeoutInterval: 30)
            req.httpMethod = "POST"
            req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["name": name, "report": String(text.prefix(400_000))])
            let sem = DispatchSemaphore(value: 0); var ok = false
            URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
            sem.wait()
            if ok { return true }
        }
        return false
    }
    static func uploadPending() {
        DispatchQueue.global(qos: .utility).async {
            guard let cfg = Config.load() else { return }
            let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/DiagnosticReports")
            let sentFile = Config.dir.appendingPathComponent("crashes-sent.txt")
            var sent = Set(((try? String(contentsOf: sentFile, encoding: .utf8)) ?? "").split(separator: "\n").map(String.init))
            let files = ((try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [])
                .filter { $0.lastPathComponent.hasPrefix("AIOSEarMac") && !sent.contains($0.lastPathComponent) }
                .sorted { $0.lastPathComponent > $1.lastPathComponent }.prefix(5)
            for f in files {
                guard let text = try? String(contentsOf: f, encoding: .utf8) else { continue }
                for base in [cfg.base, cfg.fallback] where !base.isEmpty {
                    var req = URLRequest(url: URL(string: base + "/v1/crash")!, timeoutInterval: 30)
                    req.httpMethod = "POST"
                    req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
                    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    req.httpBody = try? JSONSerialization.data(withJSONObject: ["name": f.lastPathComponent, "report": String(text.prefix(400_000))])
                    let sem = DispatchSemaphore(value: 0); var ok = false
                    URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
                    sem.wait()
                    if ok { sent.insert(f.lastPathComponent); break }
                }
            }
            try? sent.joined(separator: "\n").write(to: sentFile, atomically: true, encoding: .utf8)
            // our own crash note (macOS throttles .ips for repeated crashes) + the app log tail for context
            let note = Config.dir.appendingPathComponent("last-crash.txt")
            if let t = try? String(contentsOf: note, encoding: .utf8), !t.isEmpty {
                let logTail = ((try? String(contentsOf: Config.logURL, encoding: .utf8)) ?? "").split(separator: "\n").suffix(150).joined(separator: "\n")
                if post(cfg, name: "selfreport-\(Int(Date().timeIntervalSince1970)).txt", text: t + "\n\n--- app log tail ---\n" + logTail) {
                    try? FileManager.default.removeItem(at: note)
                }
            }
        }
    }
}
