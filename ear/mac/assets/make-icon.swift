import AppKit
// Renders the AIOS Ear app icon (1024 px): warm gold squircle, navy ear glyph.
let size = 1024.0
let img = NSImage(size: NSSize(width: size, height: size))
img.lockFocus()
let r = NSRect(x: 100, y: 100, width: 824, height: 824)
let path = NSBezierPath(roundedRect: r, xRadius: 185, yRadius: 185)
NSGradient(starting: NSColor(red: 0.93, green: 0.79, blue: 0.47, alpha: 1), ending: NSColor(red: 0.78, green: 0.60, blue: 0.24, alpha: 1))!
    .draw(in: path, angle: -90)
let cfg = NSImage.SymbolConfiguration(pointSize: 470, weight: .semibold).applying(.init(paletteColors: [NSColor(red: 0.04, green: 0.06, blue: 0.12, alpha: 1)]))
if let sym = NSImage(systemSymbolName: "ear", accessibilityDescription: nil)?.withSymbolConfiguration(cfg) {
    let s = sym.size
    sym.draw(in: NSRect(x: (size - s.width) / 2, y: (size - s.height) / 2, width: s.width, height: s.height))
}
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
