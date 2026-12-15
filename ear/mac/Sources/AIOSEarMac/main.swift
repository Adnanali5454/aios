import AppKit
import AVFoundation
import ServiceManagement
import ObjCShim

/// AIOS Ear for Mac — menu-bar app. Records online meetings (mic + system audio) and ships them to the home server Mac.
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var item: NSStatusItem!
    private let recorder = Recorder()
    private let speakers = SpeakerWatcher()
    private let uploader = Uploader()
    private var autoDetect = UserDefaults.standard.object(forKey: "autoDetect") as? Bool ?? true
    private var pausedUntil: Date?
    private var autoStarted = false
    private var lastMeetingSeen = Date.distantPast
    private var currentApp: String?
    private var lastError: String?
    private let mainWindow = MainWindow()
    private var serverAllows = true
    private var activity: ActivityTracker?
    private var calendar: CalendarSync?
    private var screenMemory: ScreenMemory?
    private var screenTime: ScreenTimeSync?
    private var retryAfter = Date.distantPast        // back-off after a failed start (never hammer the audio stack)

    func applicationDidFinishLaunching(_ n: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        recorder.onChunk = { [weak self] url, s, e, meta in
            guard let self else { return }
            var m = meta
            for (k, v) in self.speakers.take(from: s, to: e) { m[k] = v }    // who the meeting app showed as speaking
            self.uploader.enqueue(url, start: s, end: e, meta: m)
        }
        recorder.onError = { [weak self] msg in
            DispatchQueue.main.async { self?.lastError = msg; self?.refresh() }
            Task { await self?.stopRecording() }
        }
        uploader.onChange = { [weak self] in self?.refresh() }
        uploader.onServerPolicy = { [weak self] enabled in
            guard let self else { return }
            if self.serverAllows != enabled { Log.write("server set mac_capture_enabled=\(enabled)") }
            self.serverAllows = enabled
            if !enabled, self.recorder.running { Task { await self.stopRecording() } }
            self.refresh()
        }
        requestPermissions()
        if UserDefaults.standard.object(forKey: "loginItemSet") == nil {
            try? SMAppService.mainApp.register(); UserDefaults.standard.set(true, forKey: "loginItemSet")
        }
        Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.tick() }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.beat() }
        Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in self?.uploader.drain() }
        uploader.drain()
        CrashReporter.uploadPending()
        beat()
        refresh()
        buildMainMenu()
        mainWindow.show()
        activity = ActivityTracker()
        calendar = CalendarSync()
        screenMemory = ScreenMemory()
        screenTime = ScreenTimeSync()
        Log.write("started; autoDetect=\(autoDetect) canAutoDetect=\(MeetingDetector.canAutoDetect) paired=\(Config.load() != nil)")
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        mainWindow.show(); return true
    }

    /// Standard app + Edit menus (copy/paste in the web view needs the Edit menu's responder actions).
    private func buildMainMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About AIOS Ear", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide AIOS Ear", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit AIOS Ear", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        let viewItem = NSMenuItem(); main.addItem(viewItem)
        let vm = NSMenu(title: "View")
        vm.addItem(withTitle: "Reload", action: #selector(reloadUI), keyEquivalent: "r").target = self
        viewItem.submenu = vm
        let winItem = NSMenuItem(); main.addItem(winItem)
        let wm = NSMenu(title: "Window")
        wm.addItem(withTitle: "Open AIOS Ear", action: #selector(openWindow), keyEquivalent: "1").target = self
        wm.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        wm.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = wm
        NSApp.mainMenu = main
    }
    @objc private func openWindow() { mainWindow.show() }
    @objc private func reloadUI() { mainWindow.reload() }

    private func requestPermissions() {
        AVCaptureDevice.requestAccess(for: .audio) { ok in if !ok { Log.write("microphone permission denied") } }
        // Ask once only. Re-asking on every launch re-triggers the system "Quit & Reopen" flow.
        if !CGPreflightScreenCaptureAccess() && !UserDefaults.standard.bool(forKey: "askedScreen") {
            UserDefaults.standard.set(true, forKey: "askedScreen")
            CGRequestScreenCaptureAccess()
        }
    }

    // Auto start/stop around meetings
    private func tick() {
        let meeting = MeetingDetector.activeMeetingApp()
        if meeting != nil { lastMeetingSeen = Date() }
        let paused = (pausedUntil ?? .distantPast) > Date()
        if serverAllows, autoDetect, !paused, !recorder.running, let app = meeting, Config.load() != nil,
           Date() > retryAfter, CGPreflightScreenCaptureAccess() {
            autoStarted = true
            Task { await self.startRecording(app: app) }
        } else if recorder.running, autoStarted, Date().timeIntervalSince(lastMeetingSeen) > 20 {
            Task { await self.stopRecording() }                 // meeting over (mic released for 20 s)
        } else if recorder.running, paused {
            Task { await self.stopRecording() }
        }
    }

    private func startRecording(app: String) async {
        do {
            try await recorder.start(app: app)
            currentApp = app; lastError = nil
            speakers.start(bundle: app)
        } catch {
            lastError = "Can't record: \(error.localizedDescription). Check System Settings → Privacy → Microphone and Screen & System Audio Recording."
            Log.write("start failed: \(error)")
            autoStarted = false
            retryAfter = Date().addingTimeInterval(120)
        }
        await MainActor.run { refresh(); beat() }
    }

    private func stopRecording() async {
        await recorder.stop()
        speakers.stop()
        autoStarted = false; currentApp = nil
        await MainActor.run { refresh(); beat() }
    }

    private func beat() {
        let state = recorder.running ? "recording" : ((pausedUntil ?? .distantPast) > Date() ? "paused" : (Config.load() == nil ? "unpaired" : "idle"))
        uploader.heartbeat(state: state, extra: ["kind": "desktop", "meeting_app": currentApp ?? "",
                                                  "auto_detect": autoDetect, "can_auto_detect": MeetingDetector.canAutoDetect,
                                                  "screen_permission": CGPreflightScreenCaptureAccess(),
                                                  "accessibility_permission": SpeakerWatcher.trusted,
                                                  "screen_memory": screenMemory?.enabled ?? false,
                                                  "screen_time_access": screenTime?.hasAccess ?? false,
                                                  "screen_queue": screenMemory?.queueDepth ?? 0,
                                                  "voice_processing": recorder.voiceProcessing])
    }

    // MARK: menu
    private func refresh() {
        let rec = recorder.running
        item.button?.image = NSImage(systemSymbolName: rec ? "record.circle.fill" : "ear", accessibilityDescription: "AIOS Ear")
        item.button?.contentTintColor = rec ? .systemRed : nil
        let m = NSMenu()
        func info(_ s: String) { let i = NSMenuItem(title: s, action: nil, keyEquivalent: ""); i.isEnabled = false; m.addItem(i) }
        if Config.load() == nil { info("⚠️ Not paired — run install.command from the pairing bundle") }
        if !serverAllows { info("⏸ Capture disabled from the home server Mac") }
        info(rec ? "● Recording \(currentApp ?? "")" : ((pausedUntil ?? .distantPast) > Date() ? "Paused" : "Idle — waiting for a meeting"))
        info("Queue: \(uploader.queueDepth) · last sync: \(uploader.lastSync.map { DateFormatter.localizedString(from: $0, dateStyle: .none, timeStyle: .short) } ?? "—")")
        if let e = lastError ?? uploader.lastError { info("⚠️ \(e.prefix(80))") }
        if !MeetingDetector.canAutoDetect { info("Auto-detect needs macOS 14.2+ — use Start recording") }
        if !CGPreflightScreenCaptureAccess() { info("⚠️ Grant Screen & System Audio Recording for meeting audio") }
        if !SpeakerWatcher.trusted {
            m.addItem(withTitle: "Allow reading speaker names from meetings…", action: #selector(allowNames), keyEquivalent: "").target = self
        }
        m.addItem(.separator())
        m.addItem(withTitle: "Open AIOS Ear…", action: #selector(openWindow), keyEquivalent: "o").target = self
        m.addItem(withTitle: rec ? "Stop recording" : "Start recording now", action: #selector(toggle), keyEquivalent: "r").target = self
        let a = m.addItem(withTitle: "Auto-record meetings", action: #selector(toggleAuto), keyEquivalent: "")
        a.target = self; a.state = autoDetect ? .on : .off
        let t = m.addItem(withTitle: "Track app activity (titles only)", action: #selector(toggleActivity), keyEquivalent: "")
        t.target = self; t.state = (activity?.enabled ?? true) ? .on : .off
        let sm = m.addItem(withTitle: "Screen memory (Rewind)", action: #selector(toggleScreen), keyEquivalent: "")
        sm.target = self; sm.state = (screenMemory?.enabled ?? true) ? .on : .off
        if (screenMemory?.pausedUntil ?? .distantPast) > Date() {
            m.addItem(withTitle: "Resume screen memory", action: #selector(resumeScreen), keyEquivalent: "").target = self
        } else {
            m.addItem(withTitle: "Pause screen memory 1 hour", action: #selector(pauseScreen), keyEquivalent: "").target = self
        }
        if let e = screenMemory?.lastError { info("⚠️ \(e.prefix(70))") }
        if !(screenTime?.hasAccess ?? false) {
            m.addItem(withTitle: "Allow iPhone Screen Time (Full Disk Access)…", action: #selector(allowDisk), keyEquivalent: "").target = self
        }
        for mins in [30, 60, 120] {
            m.addItem(withTitle: "Pause \(mins) min", action: #selector(pause(_:)), keyEquivalent: "").target = self
            m.items.last?.tag = mins
        }
        if (pausedUntil ?? .distantPast) > Date() { m.addItem(withTitle: "Resume", action: #selector(resume), keyEquivalent: "").target = self }
        m.addItem(.separator())
        m.addItem(withTitle: "Sync now", action: #selector(sync), keyEquivalent: "").target = self
        m.addItem(withTitle: "Open log", action: #selector(openLog), keyEquivalent: "").target = self
        m.addItem(withTitle: "Privacy settings…", action: #selector(openPrivacy), keyEquivalent: "").target = self
        m.addItem(.separator())
        m.addItem(withTitle: "Quit AIOS Ear", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = m
    }

    @objc private func toggle() {
        if recorder.running { Task { await stopRecording() } }
        else if serverAllows { autoStarted = false; Task { await startRecording(app: MeetingDetector.activeMeetingApp() ?? "manual") } }
    }
    @objc private func toggleScreen() {
        UserDefaults.standard.set(!(screenMemory?.enabled ?? true), forKey: "screenMemory"); refresh()
    }
    @objc private func pauseScreen() { screenMemory?.pausedUntil = Date().addingTimeInterval(3600); refresh() }
    @objc private func resumeScreen() { screenMemory?.pausedUntil = nil; refresh() }
    @objc private func toggleActivity() {
        UserDefaults.standard.set(!(activity?.enabled ?? true), forKey: "trackActivity"); refresh()
    }
    @objc private func toggleAuto() { autoDetect.toggle(); UserDefaults.standard.set(autoDetect, forKey: "autoDetect"); refresh() }
    @objc private func pause(_ s: NSMenuItem) { pausedUntil = Date().addingTimeInterval(Double(s.tag) * 60); tick(); refresh(); beat() }
    @objc private func resume() { pausedUntil = nil; refresh(); beat() }
    @objc private func sync() { uploader.drain(); activity?.flush(); calendar?.push() }
    @objc private func openLog() { NSWorkspace.shared.open(Config.logURL) }
    @objc private func allowDisk() {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!)
    }
    @objc private func allowNames() {
        SpeakerWatcher.requestTrust()
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")!)
    }
    @objc private func openPrivacy() {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!)
    }
}

EarInstallCrashHandlers(Config.dir.appendingPathComponent("last-crash.txt").path)
Log.write("launch \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?")")
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
