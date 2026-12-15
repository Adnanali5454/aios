import Foundation

/// iPhone lane for Rewind. With Screen Time "Share Across Devices" on, the iPhone's app-focus events sync into this Mac's
/// ~/Library/Biome (App.InFocus/remote/<device>/…). Reading them needs Full Disk Access for AIOS Ear. Every 30 min the
/// changed files (and sync.db, which says which device is the iPhone) are uploaded to the home server Mac, which parses them.
final class ScreenTimeSync {
    private let q = DispatchQueue(label: "screentime", qos: .utility)
    private let base = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Biome")
    private var sent: [String: String] { get { UserDefaults.standard.dictionary(forKey: "stSent") as? [String: String] ?? [:] }
                                         set { UserDefaults.standard.set(newValue, forKey: "stSent") } }
    private(set) var hasAccess = false
    var lastError: String?

    init() {
        q.asyncAfter(deadline: .now() + 20) { self.run() }
        Timer.scheduledTimer(withTimeInterval: 1800, repeats: true) { [weak self] _ in self?.q.async { self?.run() } }
    }

    private func run() {
        let remote = base.appendingPathComponent("streams/restricted/App.InFocus/remote")
        guard let devices = try? FileManager.default.contentsOfDirectory(at: remote, includingPropertiesForKeys: nil) else {
            hasAccess = FileManager.default.isReadableFile(atPath: base.appendingPathComponent("sync/sync.db").path)
            return                                   // no Full Disk Access, or no synced devices yet
        }
        hasAccess = true
        guard let cfg = Config.load() else { return }
        var files: [(URL, String)] = [(base.appendingPathComponent("sync/sync.db"), "sync.db")]
        for d in devices {
            let en = FileManager.default.enumerator(at: d, includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey])
            while let f = en?.nextObject() as? URL {
                if (try? f.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true {
                    files.append((f, "App.InFocus/remote/\(d.lastPathComponent)/" + f.path.replacingOccurrences(of: d.path + "/", with: "")))
                }
            }
        }
        var state = sent
        let changed = files.filter { f, rel in
            let v = try? f.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
            let sig = "\(v?.fileSize ?? 0)-\(v?.contentModificationDate?.timeIntervalSince1970 ?? 0)"
            return state[rel] != sig
        }
        guard !changed.isEmpty else { return }
        for (i, (f, rel)) in changed.enumerated() {
            guard let data = try? Data(contentsOf: f) else { continue }
            let last = i == changed.count - 1
            var ok = false
            for b in [cfg.base, cfg.fallback] where !b.isEmpty && !ok { ok = post(base: b, token: cfg.token, rel: rel, data: data, last: last) }
            if !ok { lastError = "iPhone Screen Time upload failed (will retry)"; sent = state; return }
            let v = try? f.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
            state[rel] = "\(v?.fileSize ?? 0)-\(v?.contentModificationDate?.timeIntervalSince1970 ?? 0)"
        }
        sent = state; lastError = nil
        Log.write("screen time: uploaded \(changed.count) file(s)")
    }

    private func post(base: String, token: String, rel: String, data: Data, last: Bool) -> Bool {
        guard let url = URL(string: base + "/v1/screentime") else { return false }
        let boundary = "ear-" + UUID().uuidString
        var body = Data()
        func field(_ n: String, _ v: String) {
            body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(n)\"\r\n\r\n\(v)\r\n".data(using: .utf8)!)
        }
        field("path", rel); field("last", last ? "1" : "0")
        body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"f\"\r\nContent-Type: application/octet-stream\r\n\r\n".data(using: .utf8)!)
        body.append(data); body.append("\r\n--\(boundary)--\r\n".data(using: .utf8)!)
        var req = URLRequest(url: url, timeoutInterval: 60)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        let sem = DispatchSemaphore(value: 0); var ok = false
        URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
        _ = sem.wait(timeout: .now() + 65)
        return ok
    }
}
