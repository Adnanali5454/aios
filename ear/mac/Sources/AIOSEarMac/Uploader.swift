import Foundation
import CryptoKit

/// Uploads queued chunks to the home server Mac (same /v1/ingest as the phone) and sends heartbeats.
/// A chunk and its .json sidecar are deleted only after `202 {sha256_ok: true}`.
final class Uploader {
    private let q = DispatchQueue(label: "uploader")
    private var busy = false
    var lastSync: Date?
    var lastError: String?
    var onChange: (() -> Void)?
    /// Server-side kill switch: the heartbeat reply can disable Mac capture remotely.
    var onServerPolicy: ((Bool) -> Void)?

    func enqueue(_ url: URL, start: Date, end: Date, meta: [String: Any]) {
        var m = meta
        m["start_ts"] = isoOffset.string(from: start)
        m["end_ts"] = isoOffset.string(from: end)
        if let d = try? JSONSerialization.data(withJSONObject: m) { try? d.write(to: url.appendingPathExtension("json")) }
        drain()
    }

    var queueDepth: Int {
        ((try? FileManager.default.contentsOfDirectory(at: Config.queueDir, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension == "m4a" }.count
    }

    func drain() {
        q.async { [self] in
            guard !busy, let cfg = Config.load() else { return }
            busy = true
            defer { busy = false; DispatchQueue.main.async { self.onChange?() } }
            let files = ((try? FileManager.default.contentsOfDirectory(at: Config.queueDir, includingPropertiesForKeys: nil)) ?? [])
                .filter { $0.pathExtension == "m4a" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
            for f in files {
                guard let data = try? Data(contentsOf: f),
                      let side = try? Data(contentsOf: f.appendingPathExtension("json")),
                      let meta = try? JSONSerialization.jsonObject(with: side) as? [String: Any] else { continue }
                switch upload(cfg: cfg, file: f, data: data, meta: meta) {
                case .ok:
                    try? FileManager.default.removeItem(at: f)
                    try? FileManager.default.removeItem(at: f.appendingPathExtension("json"))
                    lastSync = Date(); lastError = nil
                case .retry(let why):
                    lastError = why; Log.write("upload retry: \(why)"); return
                case .fatal(let why):
                    lastError = why; Log.write("upload blocked: \(why)"); return
                }
            }
        }
    }

    enum Result { case ok, retry(String), fatal(String) }

    private func upload(cfg: Config, file: URL, data: Data, meta: [String: Any]) -> Result {
        let sha = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        var fields: [String: String] = ["device_id": cfg.device_id, "source": "meeting", "sha256": sha,
                                        "start_ts": meta["start_ts"] as? String ?? "", "end_ts": meta["end_ts"] as? String ?? "",
                                        "counterparty": meta["app"] as? String ?? "meeting"]
        var m = meta; m.removeValue(forKey: "start_ts"); m.removeValue(forKey: "end_ts")
        if let d = try? JSONSerialization.data(withJSONObject: m) { fields["meta"] = String(data: d, encoding: .utf8) }
        let boundary = UUID().uuidString
        var body = Data()
        for (k, v) in fields {
            body += "--\(boundary)\r\nContent-Disposition: form-data; name=\"\(k)\"\r\n\r\n\(v)\r\n".data(using: .utf8)!
        }
        body += "--\(boundary)\r\nContent-Disposition: form-data; name=\"audio_chunk\"; filename=\"\(file.lastPathComponent)\"\r\nContent-Type: audio/mp4\r\n\r\n".data(using: .utf8)!
        body += data
        body += "\r\n--\(boundary)--\r\n".data(using: .utf8)!

        var lastNet = "no server configured"
        for base in [cfg.base, cfg.fallback] where !base.isEmpty {
            var req = URLRequest(url: URL(string: base + "/v1/ingest")!, timeoutInterval: 300)
            req.httpMethod = "POST"
            req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
            req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
            req.httpBody = body
            guard let (code, text) = Self.send(req) else { lastNet = "network error via \(base)"; continue }
            switch code {
            case 202:
                let ok = (try? JSONSerialization.jsonObject(with: text.data(using: .utf8)!) as? [String: Any])?["sha256_ok"] as? Bool ?? false
                return ok ? .ok : .retry("server says sha256 mismatch")
            case 401, 403: return .fatal("token rejected (\(code)) — re-pair the Mac")
            case 413: return .fatal("chunk too large")
            default: return .retry("HTTP \(code): \(text.prefix(120))")
            }
        }
        return .retry(lastNet)
    }

    func heartbeat(state: String, extra: [String: Any]) {
        q.async { [self] in
            guard let cfg = Config.load() else { return }
            var b: [String: Any] = ["ts": isoOffset.string(from: Date()), "state": state, "queue_depth": queueDepth,
                                    "app_version": "mac-" + (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?"),
                                    "extra": extra]
            if let l = lastSync { b["last_upload_epoch"] = l.timeIntervalSince1970 }
            if let e = lastError { b["last_error"] = e }
            guard let body = try? JSONSerialization.data(withJSONObject: b) else { return }
            for base in [cfg.base, cfg.fallback] where !base.isEmpty {
                var req = URLRequest(url: URL(string: base + "/v1/heartbeat")!, timeoutInterval: 20)
                req.httpMethod = "POST"
                req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                req.httpBody = body
                if let (code, text) = Self.send(req) {
                    if code == 401 || code == 403 { lastError = "token rejected" }
                    if let j = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
                       let enabled = j["mac_capture_enabled"] as? Bool {
                        DispatchQueue.main.async { self.onServerPolicy?(enabled) }
                    }
                    return
                }
            }
        }
    }

    /// Synchronous request on the uploader queue. nil = network failure (try the fallback URL).
    private static func send(_ req: URLRequest) -> (Int, String)? {
        let sem = DispatchSemaphore(value: 0)
        var out: (Int, String)?
        URLSession.shared.dataTask(with: req) { d, r, e in
            if e == nil, let h = r as? HTTPURLResponse { out = (h.statusCode, String(data: d ?? Data(), encoding: .utf8) ?? "") }
            sem.signal()
        }.resume()
        sem.wait()
        return out
    }
}
