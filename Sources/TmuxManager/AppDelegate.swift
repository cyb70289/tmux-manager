import AppKit
import TmuxManagerCore

enum Debug {
    /// Enabled with `--debug` or by creating the flag file; also turns on the
    /// distributed-notification test hook.
    static var enabled = false

    static var flagPath: URL {
        Paths.default.supportDir.appendingPathComponent("debug")
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuItemValidation {
    private var model: AppModel!
    private var debugHook: DebugHook?
    private var originTimer: Timer?
    private var lastSeenOrigin: NSPoint?
    /// Corner the bar is pinned to. Only a real move changes it; content changes and
    /// clamping keep it, so resizing can never walk the bar across the screen.
    private var anchor: BarAnchor?
    /// Set while the app moves the bar itself, so the resulting move is not read back
    /// as a user placement.
    private var applyingFrame = false
    /// False until the first placement is done, so early repaints cannot save a bogus origin.
    private var ready = false
    private var barWindow: BarWindow!
    private var barView: BarView!

    // MARK: - Lifecycle

    func applicationDidFinishLaunching(_ notification: Notification) {
        Debug.enabled = CommandLine.arguments.contains("--debug")
            || FileManager.default.fileExists(atPath: Debug.flagPath.path)
        NSApp.mainMenu = MainMenu.build()

        model = AppModel()
        model.onChange = { [weak self] in self?.modelChanged() }

        barView = BarView(model: model)
        barView.onAddRequested = { [weak self] in self?.addEntry() }

        barWindow = BarWindow(contentRect: NSRect(origin: .zero, size: barView.preferredSize),
                              styleMask: [.borderless],
                              backing: .buffered,
                              defer: false)
        barWindow.contentView = barView
        barWindow.isOpaque = false
        barWindow.backgroundColor = .clear
        barWindow.hasShadow = true
        barWindow.level = .floating
        barWindow.isMovableByWindowBackground = true
        barWindow.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        barWindow.delegate = self
        barWindow.isReleasedWhenClosed = false

        model.start()
        if Debug.enabled {
            debugHook = DebugHook(model: model)
        }
        refreshBar(initial: true)
        barWindow.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)

        ready = true
        lastSeenOrigin = barWindow.frame.origin
        let timer = Timer(timeInterval: 1, repeats: true) { [weak self] _ in
            self?.sampleBarOrigin()
        }
        RunLoop.main.add(timer, forMode: .common)
        originTimer = timer

        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged),
                                              name: NSApplication.didChangeScreenParametersNotification,
                                              object: nil)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        model?.shutdown()
        return .terminateNow
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showBar()
        return true
    }

    func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool { true }

    // MARK: - Actions

    @objc func showBar() {
        barWindow.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc func toggleBarLayout() {
        model.toggleBarLayout()
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        if menuItem.action == #selector(toggleBarLayout) {
            menuItem.state = model?.config.ui.barLayout == .column ? .on : .off
        }
        return true
    }

    @objc func addEntry() {
        showBar()
        EntryEditor.present(entry: nil, model: model, near: barWindow)
    }

    // MARK: - Bar geometry

    private func modelChanged() {
        guard ready else { return }
        refreshBar(initial: false)
    }

    private func refreshBar(initial: Bool) {
        let switching = barView.layoutMode != model.config.ui.barLayout
        barView.reload()
        if initial { anchor = model.config.ui.barAnchor }
        let pinnedScreen = anchor.flatMap { pin in
            NSScreen.screens.first { $0.frame.contains(NSPoint(x: pin.right - 1, y: pin.top - 1)) }
        }
        let legacyOrigin = model.config.ui.barOrigin
        let legacyScreen = legacyOrigin.flatMap { origin in
            NSScreen.screens.first { $0.frame.contains(NSPoint(x: origin.x, y: origin.y)) }
        }
        guard let screen = pinnedScreen ?? legacyScreen ?? barWindow.screen ?? NSScreen.main else { return }
        let visible = screen.visibleFrame
        // A side Dock reserves its entire strip, even above and below its icons.
        // Allow the floating bar there, but keep the menu bar off limits.
        let placement = ScreenRect(x: screen.frame.minX, y: visible.minY,
                                   w: screen.frame.width, h: visible.height)
        let size = barView.preferredSize
        let width = min(size.width, placement.w - 40)
        let height = min(size.height, placement.h - 40)
        if initial && anchor == nil, let origin = legacyOrigin {
            anchor = BarAnchor(right: origin.x + width, top: origin.y + height)
        }
        if anchor == nil {
            anchor = BarAnchor(right: visible.maxX - 20, top: visible.maxY - 20)
        }
        guard let anchor else { return }
        if switching { model.setBarAnchor(anchor) }
        let placed = BarPlacement.frame(width: width, height: height, anchor: anchor, visible: placement)
        let frame = NSRect(x: placed.x, y: placed.y, width: placed.w, height: placed.h)
        setBarFrame(frame)
        if Debug.enabled {
            Log.shared.write("bar set=\(frame) anchor=\(anchorText) actual=\(barWindow.frame)")
        }
    }

    /// Right/top of the pin, for the debug log.
    private var anchorText: String {
        guard let anchor else { return "none" }
        return "\(anchor.right),\(anchor.top)"
    }

    /// Moves the bar without recording the move as the user's placement.
    private func setBarFrame(_ frame: NSRect) {
        applyingFrame = true
        barWindow.setFrame(frame, display: true)
        applyingFrame = false
        lastSeenOrigin = barWindow.frame.origin
    }

    func applyDebugFrame(_ frame: NSRect) {
        setBarFrame(frame)
        anchor = BarAnchor(topRightOf: ScreenRect(x: barWindow.frame.minX, y: barWindow.frame.minY,
                                                  w: barWindow.frame.width, h: barWindow.frame.height))
        Log.shared.write("debug frame set=\(frame) actual=\(barWindow.frame)")
    }

    @objc private func screensChanged() {
        refreshBar(initial: false)
    }
}

extension AppDelegate: NSWindowDelegate {
    func windowDidMove(_ notification: Notification) {
        sampleBarOrigin()
    }

    /// Delegate notifications are not reliable for every kind of move, so the origin
    /// is also sampled once a second.
    private func sampleBarOrigin() {
        guard ready, let model, let barWindow, !applyingFrame else { return }
        let origin = barWindow.frame.origin
        guard origin != lastSeenOrigin else { return }
        lastSeenOrigin = origin
        let pin = BarAnchor(right: barWindow.frame.maxX, top: barWindow.frame.maxY)
        anchor = pin
        if Debug.enabled { Log.shared.write("bar moved to \(origin) anchor=\(anchorText)") }
        model.setBarAnchor(pin)
    }
}

enum MainMenu {
    static func build() -> NSMenu {
        let main = NSMenu()

        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About TmuxManager",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Vertical Bar", action: #selector(AppDelegate.toggleBarLayout), keyEquivalent: "")
        let add = NSMenuItem(title: "Add Host:Session…", action: #selector(AppDelegate.addEntry), keyEquivalent: "n")
        appMenu.addItem(add)
        let show = NSMenuItem(title: "Show Bar", action: #selector(AppDelegate.showBar), keyEquivalent: "0")
        appMenu.addItem(show)
        let openConfig = NSMenuItem(title: "Open config.json", action: #selector(Actions.openConfig), keyEquivalent: "")
        openConfig.target = Actions.shared
        appMenu.addItem(openConfig)
        let openLog = NSMenuItem(title: "Open Log", action: #selector(Actions.openLog), keyEquivalent: "")
        openLog.target = Actions.shared
        appMenu.addItem(openLog)
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide TmuxManager",
                        action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit TmuxManager",
                        action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        main.addItem(editItem)

        return main
    }
}

final class Actions: NSObject {
    static let shared = Actions()

    @objc func openConfig() {
        NSWorkspace.shared.open(Paths.default.configURL)
    }

    @objc func openLog() {
        let url = Paths.default.logURL
        if FileManager.default.fileExists(atPath: url.path) {
            NSWorkspace.shared.open(url)
        }
    }
}
