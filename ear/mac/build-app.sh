#!/bin/zsh
# Builds a universal, ad-hoc-signed "AIOS Ear.app" into mac/dist/.
set -e
cd "${0:A:h}"
VER=${1:-1.0.0}
swift build -c release --arch arm64 --arch x86_64 >/dev/null
APP="release/AIOS Ear.app"   # not dist/: an old login item on the home server Mac points at dist
rm -rf release && mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp .build/out/Products/Release/AIOSEarMac "$APP/Contents/MacOS/AIOSEarMac"    # universal (arm64 + x86_64)
cp assets/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>dev.aios.ear.mac</string>
  <key>CFBundleName</key><string>AIOS Ear</string>
  <key>CFBundleDisplayName</key><string>AIOS Ear</string>
  <key>CFBundleExecutable</key><string>AIOSEarMac</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VER</string>
  <key>CFBundleVersion</key><string>$VER</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><false/>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>NSHumanReadableCopyright</key><string>Private — the owner</string>
  <key>NSMicrophoneUsageDescription</key><string>AIOS Ear records your side of meetings and sends it privately to your home server Mac over Tailscale.</string>
  <key>NSCalendarsFullAccessUsageDescription</key><string>AIOS Ear sends upcoming meeting titles and attendees to your home server Mac so it can brief you 15 minutes before.</string>
  <key>NSCalendarsUsageDescription</key><string>AIOS Ear sends upcoming meeting titles and attendees to your home server Mac so it can brief you 15 minutes before.</string>
  <key>NSAudioCaptureUsageDescription</key><string>AIOS Ear records meeting audio (the other participants) and sends it privately to your home server Mac.</string>
</dict></plist>
PL
# Stable local identity (self-signed "AIOS Ear Signing", backed up in Capture-Private/keys): macOS privacy permissions
# (mic, screen & system audio) are tied to it, so they survive app updates. Ad-hoc ("-") changed identity every build.
SIGN_ID=$(security find-identity -p codesigning ~/Library/Keychains/login.keychain-db | awk '/AIOS Ear Signing/{print $2; exit}')
codesign --force --deep --sign "${SIGN_ID:--}" --options runtime --entitlements /dev/stdin "$APP" <<ENT
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>com.apple.security.device.audio-input</key><true/><key>com.apple.security.personal-information.calendars</key><true/></dict></plist>
ENT
codesign -d -r- "$APP" 2>&1 | grep designated
codesign --verify --deep "$APP" && lipo -archs "$APP/Contents/MacOS/AIOSEarMac"
