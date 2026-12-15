import AppKit
import CoreAudio

/// Detects a live call/meeting: some OTHER process from a meeting app is running microphone input.
/// Uses the macOS 14.2+ Core Audio process objects (kAudioProcessPropertyIsRunningInput). On older macOS it can only
/// see that a meeting app is open, so auto-start is disabled there and the menu offers manual recording.
enum MeetingDetector {
    static let meetingBundles = [
        "us.zoom.xos", "com.microsoft.teams", "com.cisco.webex", "com.webex", "com.apple.FaceTime",
        "com.tinyspeck.slackmacgap", "com.hnc.Discord", "net.whatsapp.WhatsApp", "desktop.WhatsApp",
        "com.google.Chrome", "com.apple.Safari", "com.apple.WebKit", "company.thebrowser", "com.microsoft.edgemac",
        "org.mozilla.firefox", "com.brave.Browser", "com.skype", "com.ringcentral", "com.gotomeeting",
    ]

    static var canAutoDetect: Bool {
        if #available(macOS 14.2, *) { return true }
        return false
    }

    /// Returns the bundle id of a meeting app currently using the mic, or nil.
    static func activeMeetingApp() -> String? {
        guard #available(macOS 14.2, *) else { return nil }
        let me = ProcessInfo.processInfo.processIdentifier
        for obj in processObjects() {
            guard isRunningInput(obj), pid(obj) != me, let bid = bundleID(obj) else { continue }
            if meetingBundles.contains(where: { bid.hasPrefix($0) }) { return bid }
        }
        return nil
    }

    /// Meeting apps that are merely open (older macOS fallback, shown in the menu as a hint).
    static func openMeetingApps() -> [String] {
        NSWorkspace.shared.runningApplications.compactMap { $0.bundleIdentifier }
            .filter { b in ["us.zoom.xos", "com.microsoft.teams", "com.cisco.webex", "com.apple.FaceTime"].contains { b.hasPrefix($0) } }
    }

    // MARK: Core Audio plumbing
    @available(macOS 14.2, *)
    private static func processObjects() -> [AudioObjectID] {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return ids
    }

    @available(macOS 14.2, *)
    private static func isRunningInput(_ obj: AudioObjectID) -> Bool {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyIsRunningInput,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var v: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &v) == noErr && v != 0
    }

    @available(macOS 14.2, *)
    private static func pid(_ obj: AudioObjectID) -> pid_t {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyPID,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var v: pid_t = 0
        var size = UInt32(MemoryLayout<pid_t>.size)
        _ = AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &v)
        return v
    }

    @available(macOS 14.2, *)
    private static func bundleID(_ obj: AudioObjectID) -> String? {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyBundleID,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var ref: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &ref) == noErr, let s = ref?.takeRetainedValue() else { return nil }
        return s as String
    }
}
