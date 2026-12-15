// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "AIOSEarMac",
    platforms: [.macOS(.v13)],
    targets: [
        .target(name: "ObjCShim", path: "Sources/ObjCShim"),
        .executableTarget(name: "AIOSEarMac", dependencies: ["ObjCShim"], path: "Sources/AIOSEarMac",
                          linkerSettings: [.linkedFramework("ScreenCaptureKit"), .linkedFramework("AVFoundation"),
                                           .linkedFramework("CoreAudio"), .linkedFramework("AppKit"),
                                           .linkedFramework("ServiceManagement"), .linkedFramework("WebKit"), .linkedFramework("EventKit")])
    ]
)
