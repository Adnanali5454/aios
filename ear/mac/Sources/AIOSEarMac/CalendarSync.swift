import EventKit
import Foundation

/// Sends upcoming calendar events (all calendars configured on this Mac, e.g. Google via Internet Accounts) to the
/// home server Mac every 15 minutes, so it can send a pre-meeting brief. Titles, times and attendee names only.
final class CalendarSync {
    private let store = EKEventStore()
    private var granted = false

    init() {
        let done: (Bool, Error?) -> Void = { [weak self] ok, _ in
            self?.granted = ok
            Log.write("calendar access: \(ok)")
            if ok { self?.push() }
        }
        if #available(macOS 14.0, *) { store.requestFullAccessToEvents(completion: done) }
        else { store.requestAccess(to: .event, completion: done) }
        Timer.scheduledTimer(withTimeInterval: 900, repeats: true) { [weak self] _ in self?.push() }
    }

    func push() {
        guard granted, let cfg = Config.load() else { return }
        let from = Date().addingTimeInterval(-3600), to = Date().addingTimeInterval(48 * 3600)
        let events = store.events(matching: store.predicateForEvents(withStart: from, end: to, calendars: nil))
            .filter { !$0.isAllDay }
            .prefix(200)
            .map { e -> [String: Any] in
                ["id": "\(e.calendarItemIdentifier)@\(Int(e.startDate.timeIntervalSince1970))", "title": e.title ?? "",
                 "start": e.startDate.timeIntervalSince1970, "end": e.endDate.timeIntervalSince1970, "location": e.location ?? "",
                 "attendees": (e.attendees ?? []).compactMap { $0.name ?? $0.url.absoluteString.replacingOccurrences(of: "mailto:", with: "") }]
            }
        guard let body = try? JSONSerialization.data(withJSONObject: ["events": Array(events)]) else { return }
        for base in [cfg.base, cfg.fallback] where !base.isEmpty {
            var req = URLRequest(url: URL(string: base + "/v1/calendar")!, timeoutInterval: 30)
            req.httpMethod = "POST"
            req.setValue("Bearer \(cfg.token)", forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = body
            let sem = DispatchSemaphore(value: 0); var ok = false
            URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
            _ = sem.wait(timeout: .now() + 35)
            if ok { return }
        }
    }
}
