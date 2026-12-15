import AppKit
import WebKit

/// The app window: the AIOS Ear UI (served by the home server Mac over Tailscale), signed in with this Mac's token.
final class MainWindow: NSObject, WKNavigationDelegate, NSWindowDelegate {
    private var window: NSWindow?
    private var web: WKWebView?
    private var triedFallback = false

    func show() {
        if window == nil { build() }
        NSApp.setActivationPolicy(.regular)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func reload() { triedFallback = false; load(fallback: false) }

    private func build() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        let w = WKWebView(frame: .zero, configuration: cfg)
        w.navigationDelegate = self
        let win = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1240, height: 840),
                           styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                           backing: .buffered, defer: false)
        win.title = "AIOS Ear"
        win.titlebarAppearsTransparent = true
        win.minSize = NSSize(width: 760, height: 560)
        win.contentView = w
        win.center()
        win.setFrameAutosaveName("AIOSEarMain")
        win.isReleasedWhenClosed = false
        win.delegate = self
        window = win; web = w
        load(fallback: false)
    }

    private func load(fallback: Bool) {
        guard let web else { return }
        guard let cfg = Config.load() else {
            web.loadHTMLString("""
            <body style="font:15px -apple-system;padding:60px;color:#555"><h2>AIOS Ear isn't paired yet</h2>
            <p>Run <b>install.command</b> from the pairing bundle (ask for a new one on the home server Mac: <code>ear-admin pair-mac</code>).</p></body>
            """, baseURL: nil)
            return
        }
        let base = fallback ? cfg.fallback : cfg.base
        let tok = cfg.token.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? cfg.token
        if let u = URL(string: "\(base)/app/#token=\(tok)") { web.load(URLRequest(url: u)) }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { Log.write("window: UI loaded") }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        Log.write("window: web content process terminated — reloading"); reload()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        Log.write("app UI load failed (\(triedFallback ? "fallback" : "primary")): \(error.localizedDescription)")
        if !triedFallback { triedFallback = true; load(fallback: true); return }
        webView.loadHTMLString("""
        <body style="font:15px -apple-system;padding:60px;color:#555"><h2>Can't reach your home server Mac</h2>
        <p>\(error.localizedDescription)</p><p>Check that Tailscale is connected on this laptop, then press ⌘R.</p></body>
        """, baseURL: nil)
    }

    // Links to other sites open in the browser, never inside the app.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.navigationType == .linkActivated, let u = action.request.url, let cfg = Config.load(),
           !(u.absoluteString.hasPrefix(cfg.base) || u.absoluteString.hasPrefix(cfg.fallback)) {
            NSWorkspace.shared.open(u); decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }

    func windowWillClose(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)     // keep recording from the menu bar; no Dock icon when closed
    }
}
