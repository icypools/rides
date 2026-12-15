// Rides: a native window for the ridelog web app.
// Starts `ride.py serve` (local server + Garmin sync), shows the app in a WebKit window,
// and stops the server when you close the window or quit.
import Cocoa
import WebKit

let projectDir = Bundle.main.object(forInfoDictionaryKey: "RidelogProjectDir") as! String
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
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1400, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Rides"
        window.contentView = web
        window.delegate = self
        window.setFrameAutosaveName("RidesMain")
        if !window.setFrameUsingName("RidesMain") { window.center() }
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
        appMenu.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Rides", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        NSApp.mainMenu = main
    }

    @objc func reload() { web.reload() }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ note: Notification) {
        if let s = server, s.isRunning {
            s.terminate()
            s.waitUntilExit()
        }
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
