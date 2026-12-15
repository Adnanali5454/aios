import Foundation

/// ~/Library/Application Support/AIOSEarMac/config.json — written by install.command from the pairing bundle.
struct Config: Codable {
    var base: String
    var fallback: String
    var device_id: String
    var token: String

    static var dir: URL {
        let d = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("AIOSEarMac", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }
    static var queueDir: URL {
        let d = dir.appendingPathComponent("queue", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }
    static var logURL: URL { dir.appendingPathComponent("aios-ear-mac.log") }

    static func load() -> Config? {
        guard let data = try? Data(contentsOf: dir.appendingPathComponent("config.json")) else { return nil }
        return try? JSONDecoder().decode(Config.self, from: data)
    }
}

enum Log {
    private static let q = DispatchQueue(label: "log")
    static func write(_ msg: String) {
        let line = "\(ISO8601DateFormatter().string(from: Date())) \(msg)\n"
        q.async {
            if let h = try? FileHandle(forWritingTo: Config.logURL) { h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); try? h.close() }
            else { try? line.data(using: .utf8)!.write(to: Config.logURL) }
        }
    }
}

let isoOffset: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = TimeZone.current      // keeps +05:30 (F15: trust device time with offset)
    return f
}()
