// Rides: a native window for the Rides web app.
// Starts `ride.py serve` (local server + Garmin sync), shows the app in a WebKit window,
// and stops the server when you close the window or quit.
import Cocoa
import WebKit

let projectDir = Bundle.main.object(forInfoDictionaryKey: "RidesProjectDir") as! String
let port = 8765

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var server: Process?

    func applicationDidFinishLaunching(_ note: Notification) {
        setUpMenu()
        startServer()

        let config = WKWebViewConfiguration()
        web = WKWebView(frame: .zero, configuration: config)
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true   // two-finger swipe back and forward
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1400, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Rides"
        window.contentView = web
        window.delegate = self
        window.setFrameAutosaveName("RidesMain")
        if !window.setFrameUsingName("RidesMain") { window.center() }
        web.pageZoom = UserDefaults.standard.object(forKey: "zoom") as? CGFloat ?? 1.0
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        load(attempt: 0)
    }

    func startServer() {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: projectDir + "/.venv/bin/python")
        p.arguments = ["-u", "ride.py", "serve"]
        p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
        let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Rides.log")
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        if let log = try? FileHandle(forWritingTo: logURL) {
            log.seekToEndOfFile()
            p.standardOutput = log
            p.standardError = log
        }
        try? p.run()
        server = p
    }

    // Wait for the server to answer, then show the app.
    func load(attempt: Int) {
        let url = URL(string: "http://127.0.0.1:\(port)/api/ping")!
        URLSession.shared.dataTask(with: url) { _, resp, _ in
            DispatchQueue.main.async {
                if (resp as? HTTPURLResponse)?.statusCode == 200 {
                    self.web.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/")!))
                } else if attempt < 100 {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { self.load(attempt: attempt + 1) }
                } else {
                    self.web.loadHTMLString("<p style='font:15px -apple-system;padding:40px'>Rides could not start. See ~/Library/Logs/Rides.log</p>", baseURL: nil)
                }
            }
        }.resume()
    }

    func setUpMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Check Garmin for New Rides", action: #selector(checkForRides), keyEquivalent: "r").target = self
        let full = appMenu.addItem(withTitle: "Reload Page", action: #selector(reloadPage), keyEquivalent: "r"); full.target = self
        full.keyEquivalentModifierMask = [.command, .shift]
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Rides", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        appMenu.insertItem(withTitle: "Save Screenshot of Whole Page", action: #selector(saveScreenshot), keyEquivalent: "s", at: 1)

        let viewItem = NSMenuItem(); main.addItem(viewItem)
        let view = NSMenu(title: "View")
        view.addItem(withTitle: "Actual Size", action: #selector(zoomReset), keyEquivalent: "0")
        view.addItem(withTitle: "Zoom In", action: #selector(zoomIn), keyEquivalent: "=")
        let plus = view.addItem(withTitle: "Zoom In", action: #selector(zoomIn), keyEquivalent: "+")
        plus.isHidden = true; plus.allowsKeyEquivalentWhenHidden = true
        view.addItem(withTitle: "Zoom Out", action: #selector(zoomOut), keyEquivalent: "-")
        viewItem.submenu = view

        let goItem = NSMenuItem(); main.addItem(goItem)
        let go = NSMenu(title: "Go")
        go.addItem(withTitle: "Back", action: #selector(goBack), keyEquivalent: "[")
        go.addItem(withTitle: "Forward", action: #selector(goForward), keyEquivalent: "]")
        goItem.submenu = go

        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        NSApp.mainMenu = main
    }

    // Cmd-R: ask the page to fetch new rides from Garmin and redraw in place (a full reload if the
    // page isn't loaded yet). Cmd-Shift-R reloads the page itself.
    @objc func checkForRides() {
        web.evaluateJavaScript("typeof checkGarmin === 'function' ? (checkGarmin(), true) : false") { r, e in
            if (r as? Bool) != true { self.web.reload() }
        }
    }
    @objc func reloadPage() { web.reload() }
    @objc func goBack() { if web.canGoBack { web.goBack() } }
    @objc func goForward() { if web.canGoForward { web.goForward() } }

    // Cmd+ / Cmd- / Cmd-0, remembered between launches.
    func setZoom(_ z: CGFloat) {
        web.pageZoom = min(3.0, max(0.3, z))
        UserDefaults.standard.set(web.pageZoom, forKey: "zoom")
    }
    @objc func zoomIn() { setZoom(web.pageZoom * 1.1) }
    @objc func zoomOut() { setZoom(web.pageZoom / 1.1) }
    @objc func zoomReset() { setZoom(1.0) }

    // Cmd-S: the whole page (not just what is on screen) as a PNG on the Desktop.
    @objc func saveScreenshot() {
        web.createPDF(configuration: WKPDFConfiguration()) { result in
            guard case .success(let data) = result, let rep = NSPDFImageRep(data: data) else {
                NSSound.beep(); return
            }
            let scale: CGFloat = 2
            let w = Int(rep.bounds.width * scale), h = Int(rep.bounds.height * scale)
            guard let bmp = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h,
                                             bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                             colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return }
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bmp)
            NSColor.white.setFill()
            NSRect(x: 0, y: 0, width: w, height: h).fill()
            rep.draw(in: NSRect(x: 0, y: 0, width: w, height: h))
            NSGraphicsContext.restoreGraphicsState()
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
            let url = FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Desktop/Rides \(f.string(from: Date())).png")
            if let png = bmp.representation(using: .png, properties: [:]), (try? png.write(to: url)) != nil {
                NSWorkspace.shared.activateFileViewerSelecting([url])
            } else {
                NSSound.beep()
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ note: Notification) {
        if let s = server, s.isRunning {
            s.terminate()
            s.waitUntilExit()
        }
    }

    // File pickers on the Import page.
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.urls : nil) }
    }

    // Open external links (e.g. OpenStreetMap attribution) in the default browser.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
