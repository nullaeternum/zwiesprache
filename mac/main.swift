// Zwiesprache — native macOS shell.
// Starts the Python engine (library, voices) as a child process and shows the reader in a
// WKWebView. Quitting the app stops the engine.
import Cocoa
import UniformTypeIdentifiers
import WebKit

let appName = "Zwiesprache"
let supportDir = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/\(appName)")

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler, NSWindowDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var backend: Process?
    var outBuffer = Data()
    var baseURL: URL?
    var pendingOpen: [URL] = []
    var terminating = false
    var restarts: [Date] = []
    let token = UUID().uuidString.replacingOccurrences(of: "-", with: "")

    // MARK: launch
    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        config.userContentController.add(self, name: "zw")
        let boot = WKUserScript(source: "window.ZW_NATIVE = true;", injectionTime: .atDocumentStart, forMainFrameOnly: true)
        config.userContentController.addUserScript(boot)

        webView = WKWebView(frame: .zero, configuration: config)
        webView.uiDelegate = self
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        webView.allowsMagnification = false

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false      // closing it quits the app, which still uses it (see applicationShouldTerminate)
        window.title = appName
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.minSize = NSSize(width: 760, height: 560)
        window.delegate = self
        applyTheme("dark")
        window.contentView = webView
        window.center()
        window.setFrameAutosaveName("ZwiespracheMain")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        webView.loadHTMLString(Self.splash, baseURL: nil)
        startBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    // Quit: hide the window at once, let the reader save a move made just now, stop the engine, then exit.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        terminating = true
        guard let p = backend, p.isRunning else { return .terminateNow }
        webView?.evaluateJavaScript("window.dispatchEvent(new Event('pagehide'))", completionHandler: nil)
        window?.orderOut(nil)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { p.terminate() }
        DispatchQueue.global().async {
            let deadline = Date().addingTimeInterval(10)
            while p.isRunning && Date() < deadline { usleep(50_000) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
            DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        terminating = true
        if let p = backend, p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }

    // Finder "Open With" / dropping a book on the Dock icon
    func application(_ application: NSApplication, open urls: [URL]) {
        let books = urls.filter { ["epub", "pdf"].contains($0.pathExtension.lowercased()) }
        if baseURL == nil { pendingOpen += books } else { importFiles(books) }
    }

    // MARK: engine
    func startBackend() {
        let python = supportDir.appendingPathComponent("venv/bin/python")
        guard let res = Bundle.main.resourceURL else { return }
        let app = res.appendingPathComponent("app")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            showError("The Zwiesprache engine is not installed.<br>Run <code>build.sh</code> again to set it up.")
            return
        }
        let p = Process()
        p.executableURL = python
        p.arguments = ["-u", app.appendingPathComponent("run_backend.py").path]
        var env = ProcessInfo.processInfo.environment
        env["ZW_TOKEN"] = token
        env["ZW_WEB"] = app.appendingPathComponent("web").path
        env["ZW_OCR"] = app.appendingPathComponent("bin/zw-ocr").path
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        let out = Pipe()
        p.standardOutput = out
        let logURL = supportDir.appendingPathComponent("logs/engine-stderr.log")
        try? FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        p.standardError = (try? FileHandle(forWritingTo: logURL)) ?? FileHandle.nullDevice
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty { h.readabilityHandler = nil; return }
            DispatchQueue.main.async { self?.consume(data) }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self = self, !self.terminating else { return }
                if self.baseURL == nil {
                    self.showError("The engine stopped while starting (code \(proc.terminationStatus)).<br>See ~/Library/Application Support/Zwiesprache/logs.")
                    return
                }
                // the engine died while reading: restart it (at most 3 times a minute)
                let now = Date()
                self.restarts = self.restarts.filter { now.timeIntervalSince($0) < 60 } + [now]
                self.baseURL = nil
                self.outBuffer = Data()
                if self.restarts.count > 3 {
                    self.showError("The engine keeps stopping.<br>See ~/Library/Application Support/Zwiesprache/logs.")
                } else {
                    self.webView.loadHTMLString(Self.splash.replacingOccurrences(of: "the cathedral doors are opening…", with: "opening the doors again…"), baseURL: nil)
                    self.startBackend()
                }
            }
        }
        do { try p.run() } catch { showError("Could not start the engine: \(error.localizedDescription)"); return }
        backend = p
    }

    func consume(_ data: Data) {
        outBuffer.append(data)
        while let nl = outBuffer.firstIndex(of: 0x0A) {
            let line = String(decoding: outBuffer[outBuffer.startIndex..<nl], as: UTF8.self)
            outBuffer.removeSubrange(outBuffer.startIndex...nl)
            if line.hasPrefix("ZW_READY"), baseURL == nil {
                let parts = line.split(separator: " ")
                if parts.count >= 2, let port = Int(parts[1]) {
                    baseURL = URL(string: "http://127.0.0.1:\(port)/")
                    webView.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/?t=\(token)")!))
                }
            }
        }
    }

    func showError(_ html: String) {
        let page = Self.splash.replacingOccurrences(of: "<p id=\"msg\">the cathedral doors are opening…</p>", with: "<p id=\"msg\">\(html)</p>")
        webView.loadHTMLString(page, baseURL: nil)
    }

    // MARK: importing via the native panel / Finder
    @objc func addBook(_ sender: Any?) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.pdf, .epub]
        panel.message = "Choose EPUB or PDF books to add to your library"
        panel.beginSheetModal(for: window) { [weak self] resp in
            if resp == .OK, let self = self { self.importFiles(panel.urls) }
        }
    }

    func importFiles(_ urls: [URL]) {
        // Copy into our own inbox first: the app was given access to these files, the engine was not.
        let inbox = supportDir.appendingPathComponent("inbox")
        try? FileManager.default.createDirectory(at: inbox, withIntermediateDirectories: true)
        var staged: [String] = [], failed: [String] = []
        for u in urls {
            let dest = inbox.appendingPathComponent(String(UUID().uuidString.prefix(8)) + "-" + u.lastPathComponent)
            do { try FileManager.default.copyItem(at: u, to: dest); staged.append(dest.path) } catch {
                failed.append("“\(u.lastPathComponent)” could not be added: \(error.localizedDescription)")
            }
        }
        if !staged.isEmpty { callJS("importPaths", staged) }
        if !failed.isEmpty { callJS("noticeBox", failed.joined(separator: " ")) }
    }

    /// Call a function of the reader with one value, passed as JSON.
    func callJS(_ function: String, _ value: Any) {
        guard let json = try? JSONSerialization.data(withJSONObject: value, options: .fragmentsAllowed),
              let arg = String(data: json, encoding: .utf8) else { return }
        webView.evaluateJavaScript("\(function)(\(arg))", completionHandler: nil)
    }

    // MARK: web view delegates
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.allowedContentTypes = [.pdf, .epub]
        panel.beginSheetModal(for: window) { resp in completionHandler(resp == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let host = url.host, host != "127.0.0.1", url.scheme?.hasPrefix("http") == true {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if baseURL != nil, !pendingOpen.isEmpty {
            let files = pendingOpen; pendingOpen = []
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { self.importFiles(files) }
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if let u = baseURL { webView.load(URLRequest(url: URL(string: "\(u.absoluteString)?t=\(token)")!)) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = message; a.runModal(); completionHandler()
    }

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any] else { return }
        if let theme = body["theme"] as? String { applyTheme(theme) }
        if let title = body["title"] as? String { window.title = title }
    }

    func applyTheme(_ theme: String) {
        if theme == "light" {
            window.appearance = NSAppearance(named: .aqua)
            window.backgroundColor = NSColor(srgbRed: 0.65, green: 0.66, blue: 0.67, alpha: 1)
        } else {
            window.appearance = NSAppearance(named: .darkAqua)
            window.backgroundColor = NSColor(srgbRed: 0.027, green: 0.031, blue: 0.039, alpha: 1)
        }
    }

    // MARK: menus
    @objc func js(_ sender: NSMenuItem) {
        if let code = sender.representedObject as? String { webView.evaluateJavaScript(code, completionHandler: nil) }
    }

    func item(_ title: String, _ key: String, _ code: String, mods: NSEvent.ModifierFlags = .command) -> NSMenuItem {
        let it = NSMenuItem(title: title, action: #selector(js(_:)), keyEquivalent: key)
        it.keyEquivalentModifierMask = mods
        it.representedObject = code
        it.target = self
        return it
    }

    func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About \(appName)", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(item("Settings…", ",", "openSettings()"))
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide \(appName)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit \(appName)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let fileItem = NSMenuItem(); main.addItem(fileItem)
        let fileMenu = NSMenu(title: "File")
        let add = NSMenuItem(title: "Add Book…", action: #selector(addBook(_:)), keyEquivalent: "o"); add.target = self
        fileMenu.addItem(add)
        fileMenu.addItem(item("Library", "l", "showLibrary()", mods: [.command, .shift]))
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        fileItem.submenu = fileMenu

        let editItem = NSMenuItem(); main.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        let readItem = NSMenuItem(); main.addItem(readItem)
        let readMenu = NSMenu(title: "Reading")
        readMenu.addItem(item("Play / Pause", "p", "togglePlay()"))
        readMenu.addItem(item("Next Paragraph", "]", "stepPara(1)"))
        readMenu.addItem(item("Previous Paragraph", "[", "stepPara(-1)"))
        readMenu.addItem(.separator())
        readMenu.addItem(item("Chapters", "k", "document.querySelector('#tocBtn').click()"))
        readMenu.addItem(item("Interleaved Layout", "1", "setLayout('interleaved')"))
        readMenu.addItem(item("Side by Side Layout", "2", "setLayout('side')"))
        readMenu.addItem(item("Show / Hide Translation", "t", "document.querySelector('#trBtn').click()", mods: [.command, .shift]))
        readMenu.addItem(item("Cathedral / Mist Theme", "d", "setTheme(S.settings.theme === 'dark' ? 'light' : 'dark')", mods: [.command, .shift]))
        readMenu.addItem(.separator())
        readMenu.addItem(item("Bigger Text", "+", "(()=>{const f=document.querySelector('#fontSize');f.value=+f.value+1;f.dispatchEvent(new Event('input'))})()"))
        readMenu.addItem(item("Smaller Text", "-", "(()=>{const f=document.querySelector('#fontSize');f.value=+f.value-1;f.dispatchEvent(new Event('input'))})()"))
        readItem.submenu = readMenu

        let winItem = NSMenuItem(); main.addItem(winItem)
        let winMenu = NSMenu(title: "Window")
        winMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        let fs = winMenu.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fs.keyEquivalentModifierMask = [.command, .control]
        winItem.submenu = winMenu
        NSApp.windowsMenu = winMenu

        NSApp.mainMenu = main
    }

    static let splash = """
    <!doctype html><html><head><meta charset="utf-8"><style>
    html,body{margin:0;height:100%;background:radial-gradient(ellipse 95% 55% at 50% -8%,#22252b,#07080a 72%);color:#b3b0a8;
    font-family:"Iowan Old Style",Georgia,serif;display:grid;place-items:center;overflow:hidden;-webkit-user-select:none}
    .b{text-align:center}.t{font-size:58px;font-style:italic;letter-spacing:.02em;text-shadow:0 0 26px rgba(190,200,215,.16)}
    .o{color:#b5313a;font-size:22px;margin:6px 0 14px}#msg{color:#7f7d79;font-style:italic;font-size:17px;line-height:1.5}
    #msg code{color:#b3b0a8}.o{animation:f 2.4s ease-in-out infinite}@keyframes f{50%{opacity:.35}}
    </style></head><body><div class="b"><div class="o">✠</div><div class="t">Zwiesprache</div>
    <p id="msg">the cathedral doors are opening…</p></div></body></html>
    """
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
