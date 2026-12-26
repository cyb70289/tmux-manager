import AppKit
import TmuxManagerCore

/// One session in the bar: gray when the console is closed, green when it is open.
final class EntryButton: NSControl {
    private static let labelFont = NSFont.systemFont(ofSize: 12, weight: .bold)
    /// Longer names are cut, never ellipsized.
    private static let labelCharLimit = 10
    private(set) var entry: Entry
    var isColumn = false
    var isActive: Bool = false { didSet { applyState() } }
    var isBusy: Bool = false { didSet { applyState() } }
    var isReconnecting: Bool = false { didSet { applyState() } }

    var onOpen: ((Entry) -> Void)?
    var onReconnect: ((Entry) -> Void)?
    var onClose: ((Entry) -> Void)?
    var onEdit: ((Entry) -> Void)?
    var onRemove: ((Entry) -> Void)?
    var onPlainSSH: ((Entry) -> Void)?

    private let title = NSTextField(labelWithString: "")
    private let spinner = NSProgressIndicator()
    private let reconnectButton = ReconnectButton()
    private var hovered = false
    private var tracking: NSTrackingArea?
    private var hoverTimer: Timer?

    static let height: CGFloat = 24
    private var horizontalPadding: CGFloat { isColumn ? 3 : 4 }
    private let iconSize: CGFloat = 12
    private var iconGap: CGFloat { isColumn ? 2 : 3 }
    private let iconHitPadding: CGFloat = 3

    private var titleHeight: CGFloat {
        let font = title.font ?? Self.labelFont
        return ceil(font.ascender - font.descender + font.leading)
    }

    init(entry: Entry) {
        self.entry = entry
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 4
        layer?.borderWidth = 1

        title.font = Self.labelFont
        title.alignment = .center
        title.lineBreakMode = .byClipping
        title.textColor = NSColor.labelColor
        title.isEditable = false
        title.isBordered = false
        title.drawsBackground = false
        addSubview(title)

        spinner.style = .spinning
        spinner.controlSize = .mini
        spinner.isDisplayedWhenStopped = false
        addSubview(spinner)

        reconnectButton.target = self
        reconnectButton.action = #selector(reconnectClicked)
        reconnectButton.toolTip = "Force reconnect (ssh is restarted, the window stays)"
        addSubview(reconnectButton)

        toolTip = Self.tooltip(for: entry)
        applyState()
    }

    required init?(coder: NSCoder) { fatalError("not supported") }

    deinit { hoverTimer?.invalidate() }

    func update(entry: Entry) {
        self.entry = entry
        toolTip = Self.tooltip(for: entry)
        applyState()
        invalidateIntrinsicContentSize()
        needsLayout = true
    }

    private static func tooltip(for entry: Entry) -> String {
        entry.displayName == entry.address ? entry.address : "\(entry.displayName) — \(entry.address)"
    }

    // MARK: - Sizing

    /// Measured directly instead of via the label's intrinsic size, which is stale
    /// before the first layout pass.
    private var labelText: String {
        String(entry.displayName.prefix(Self.labelCharLimit))
    }

    private var measuredTextWidth: CGFloat {
        let font = title.font ?? Self.labelFont
        return ceil((labelText as NSString).size(withAttributes: [.font: font]).width)
    }

    // In a column, the spinner and reconnect icon share one reserved slot.
    private var showsReconnectSpinner: Bool { isActive && (isReconnecting || (isColumn && isBusy)) }
    private var showsOpeningSpinner: Bool { isBusy && !showsReconnectSpinner }

    private var iconStride: CGFloat { iconSize + iconGap }
    private var trailingWidth: CGFloat {
        if isColumn { return iconStride }
        return (isActive ? iconStride : 0) + (showsOpeningSpinner ? iconStride : 0)
    }

    override var intrinsicContentSize: NSSize {
        NSSize(width: horizontalPadding * 2 + measuredTextWidth + trailingWidth, height: Self.height)
    }

    override func layout() {
        super.layout()
        // Let the label's own text insets occupy the button padding.
        let labelWidth = isColumn ? measuredTextWidth + 2 * horizontalPadding : bounds.width - trailingWidth
        title.frame = NSRect(x: 0, y: round(bounds.midY - titleHeight / 2),
                             width: labelWidth, height: titleHeight)
        let iconX = bounds.width - horizontalPadding - iconSize
        if isActive {
            // Keep the click target taller and wider than the symbol.
            reconnectButton.frame = NSRect(x: iconX - iconHitPadding, y: 0,
                                           width: iconSize + 2 * iconHitPadding, height: bounds.height)
        }
        if isBusy {
            let x = isActive && showsOpeningSpinner ? iconX - iconStride : iconX
            spinner.frame = NSRect(x: x, y: bounds.midY - iconSize / 2, width: iconSize, height: iconSize)
        }
    }

    // MARK: - State

    private func applyAppearance() {
        if isActive {
            let backgroundColor = hovered
                ? (NSColor.systemGreen.blended(withFraction: 0.25, of: .black) ?? .systemGreen)
                    .withAlphaComponent(0.70)
                : NSColor.systemGreen.withAlphaComponent(0.26)
            layer?.backgroundColor = backgroundColor.cgColor
            layer?.borderColor = NSColor.systemGreen.withAlphaComponent(0.85).cgColor
        } else {
            layer?.backgroundColor = NSColor.labelColor.withAlphaComponent(hovered ? 0.16 : 0.08).cgColor
            layer?.borderColor = NSColor.labelColor.withAlphaComponent(0.18).cgColor
        }
    }

    private func applyState() {
        title.stringValue = labelText
        applyAppearance()
        reconnectButton.isHidden = !isActive || showsReconnectSpinner
        reconnectButton.isEnabled = !isBusy
        spinner.isHidden = !isBusy
        if isBusy {
            spinner.startAnimation(nil)
        } else {
            spinner.stopAnimation(nil)
        }
        invalidateIntrinsicContentSize()
        needsLayout = true
    }

    // MARK: - Events

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        refreshHoverState()
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if tracking == nil {
            let area = NSTrackingArea(rect: .zero,
                                      options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                      owner: self, userInfo: nil)
            addTrackingArea(area)
            tracking = area
        }
        refreshHoverState()
    }

    private func refreshHoverState() {
        // The session stays under tracking even while the spinner hides the icon.
        reconnectButton.rearmIfOutside()
        let isHovered = window.map {
            $0.isVisible && !isHiddenOrHasHiddenAncestor
                && visibleRect.contains(convert($0.convertPoint(fromScreen: NSEvent.mouseLocation), from: nil))
        } ?? false
        guard hovered != isHovered else { return }
        hovered = isHovered
        applyAppearance()
        hoverTimer?.invalidate()
        hoverTimer = nil
        if isHovered {
            // NSButton tracking and reconnect reloads can swallow mouse-exit events.
            let timer = Timer(timeInterval: 0.10, repeats: true) { [weak self] _ in
                self?.refreshHoverState()
            }
            timer.tolerance = 0.01
            RunLoop.main.add(timer, forMode: .common)
            hoverTimer = timer
        }
    }

    override func mouseEntered(with event: NSEvent) { refreshHoverState() }
    override func mouseExited(with event: NSEvent) { refreshHoverState() }

    override func mouseDown(with event: NSEvent) {
        guard !isBusy else { return }
        NSApp.activate(ignoringOtherApps: true)
        onOpen?(entry)
    }

    override func menu(for event: NSEvent) -> NSMenu? {
        let menu = NSMenu()
        let close = NSMenuItem(title: "Close", action: #selector(closeFromMenu), keyEquivalent: "")
        close.target = self
        close.isEnabled = isActive && !isBusy
        menu.addItem(close)

        menu.addItem(.separator())
        // Shortcut only: creates a plain ssh (or local shell) window, nothing tracked.
        let plainSSH = NSMenuItem(title: entry.isLocal ? "Plain Shell" : "Plain SSH",
                                  action: #selector(plainSSHFromMenu), keyEquivalent: "")
        plainSSH.target = self
        menu.addItem(plainSSH)

        menu.addItem(.separator())
        let edit = NSMenuItem(title: "Edit…", action: #selector(editFromMenu), keyEquivalent: "")
        edit.target = self
        menu.addItem(edit)

        let remove = NSMenuItem(title: "Remove…", action: #selector(removeFromMenu), keyEquivalent: "")
        remove.target = self
        menu.addItem(remove)
        return menu
    }

    @objc private func closeFromMenu() { onClose?(entry) }
    @objc private func editFromMenu() { onEdit?(entry) }
    @objc private func removeFromMenu() { onRemove?(entry) }
    @objc private func plainSSHFromMenu() { onPlainSSH?(entry) }

    @objc private func reconnectClicked() {
        guard !isBusy else { return }
        reconnectButton.stopHoverSpin()
        NSApp.activate(ignoringOtherApps: true)
        onReconnect?(entry)
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: .pointingHand)
    }
}

private class HoverIconButton: NSButton {
    override init(frame: NSRect) {
        super.init(frame: frame)
        isBordered = false
        bezelStyle = .inline
        imagePosition = .imageOnly
        contentTintColor = .labelColor
        addTrackingArea(NSTrackingArea(rect: .zero,
                                       options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                       owner: self, userInfo: nil))
    }

    required init?(coder: NSCoder) { fatalError("not supported") }
}

private final class ReconnectButton: HoverIconButton {
    private let icon = NSImageView()
    private var hoverConsumed = false

    init() {
        super.init(frame: .zero)
        icon.image = NSImage(systemSymbolName: "arrow.triangle.2.circlepath",
                             accessibilityDescription: "Reconnect")
        icon.symbolConfiguration = .init(pointSize: 9.5, weight: .regular)
        icon.contentTintColor = .labelColor
        icon.imageScaling = .scaleNone
        addSubview(icon)
        setAccessibilityLabel("Reconnect")
    }

    required init?(coder: NSCoder) { fatalError("not supported") }

    override func layout() {
        super.layout()
        icon.frame = bounds
    }

    // The symbol is decorative; the button owns the entire click target.
    override func hitTest(_ point: NSPoint) -> NSView? {
        super.hitTest(point) == nil ? nil : self
    }

    override var isEnabled: Bool {
        didSet { icon.isEnabled = isEnabled }
    }

    func stopHoverSpin() {
        hoverConsumed = true
        if #available(macOS 15, *) { icon.removeAllSymbolEffects(animated: false) }
    }

    // Hiding or reattaching the button can generate tracking events without
    // pointer movement. Only a real exit from its frame permits another spin.
    func rearmIfOutside() {
        guard hoverConsumed, let window else { return }
        if !bounds.contains(convert(window.mouseLocationOutsideOfEventStream, from: nil)) {
            hoverConsumed = false
        }
    }

    override func mouseExited(with event: NSEvent) { rearmIfOutside() }

    override func mouseEntered(with event: NSEvent) {
        guard isEnabled, !hoverConsumed else { return }
        hoverConsumed = true
        if #available(macOS 15, *), !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            icon.addSymbolEffect(.rotate.clockwise.wholeSymbol, options: .repeat(.periodic(1)).speed(1.5))
        }
    }
}

/// Top-left coordinates keep the first session at the top when scrolling vertically.
private final class BarDocument: NSView {
    override var isFlipped: Bool { true }
}

/// The floating bar itself.
final class BarView: NSVisualEffectView {
    private let scrollView = NSScrollView()
    private let document = BarDocument()
    private let errorLabel = NSTextField(labelWithString: "")
    private let addButton = PlusButton()
    private let dragHandle = BarDragHandle()
    private var entryButtons: [String: EntryButton] = [:]
    private weak var model: AppModel?

    var onAddRequested: (() -> Void)?

    private let spacing: CGFloat = 3
    private var sidePadding: CGFloat { layoutMode == .column ? 3 : 4 }
    private let handleGap: CGFloat = 1
    private(set) var layoutMode: BarLayout = .row
    private var headerHeight: CGFloat { BarDragHandle.thickness + handleGap + addButton.intrinsicContentSize.height }
    private var rowHeight: CGFloat { EntryButton.height + 2 * spacing }

    init(model: AppModel) {
        self.model = model
        super.init(frame: .zero)
        material = .hudWindow
        blendingMode = .behindWindow
        state = .active
        wantsLayer = true
        layer?.cornerRadius = 6
        layer?.masksToBounds = true

        errorLabel.font = .systemFont(ofSize: 10, weight: .medium)
        errorLabel.textColor = .systemRed
        errorLabel.lineBreakMode = .byTruncatingTail
        errorLabel.maximumNumberOfLines = 1
        errorLabel.isHidden = true
        errorLabel.toolTip = "Click to dismiss"
        errorLabel.addGestureRecognizer(NSClickGestureRecognizer(target: self, action: #selector(dismissError)))

        addButton.image = NSImage(systemSymbolName: "plus", accessibilityDescription: "Add entry")?
            .withSymbolConfiguration(.init(pointSize: 10, weight: .medium))
        addButton.toolTip = "Add host:session"
        addButton.target = self
        addButton.action = #selector(addClicked)

        scrollView.drawsBackground = false
        scrollView.hasHorizontalScroller = false
        scrollView.hasVerticalScroller = false
        scrollView.documentView = document
        addSubview(scrollView)

        // Keep the handle reachable even when the sessions scroll.
        dragHandle.toolTip = "Drag to move the bar"
        addSubview(dragHandle)

        reload()
    }

    required init?(coder: NSCoder) { fatalError("not supported") }

    func reload() {
        guard let model else { return }
        let changed = layoutMode != model.config.ui.barLayout
        layoutMode = model.config.ui.barLayout
        let column = layoutMode == .column
        scrollView.verticalScrollElasticity = column ? .automatic : .none
        scrollView.horizontalScrollElasticity = column ? .none : .automatic
        document.subviews.forEach { $0.removeFromSuperview() }
        var live: Set<String> = []

        if let message = model.errorMessage {
            errorLabel.stringValue = Self.shorten(message)
            errorLabel.toolTip = message + " (click to dismiss)"
            errorLabel.isHidden = false
            document.addSubview(errorLabel)
        } else {
            errorLabel.isHidden = true
        }

        for entry in model.config.sortedEntries {
            let button: EntryButton
            if let existing = entryButtons[entry.id] {
                button = existing
                button.update(entry: entry)
            } else {
                button = EntryButton(entry: entry)
                button.onOpen = { [weak self] entry in self?.model?.open(entry) }
                button.onReconnect = { [weak self] entry in self?.model?.reconnect(entry) }
                button.onClose = { [weak self] entry in self?.model?.closeConsole(entry) }
                button.onEdit = { [weak self] entry in self?.editEntry(entry) }
                button.onRemove = { [weak self] entry in self?.removeEntry(entry) }
                button.onPlainSSH = { [weak self] entry in self?.model?.openPlainSSH(entry) }
                entryButtons[entry.id] = button
            }
            button.isColumn = column
            button.isActive = model.isActive(entry)
            button.isReconnecting = model.isReconnecting(entry)
            button.isBusy = model.isBusy(entry)
            live.insert(entry.id)
            document.addSubview(button)
        }
        for (id, button) in entryButtons where !live.contains(id) {
            button.removeFromSuperview()
            entryButtons[id] = nil
        }

        if column {
            if addButton.superview !== self { addSubview(addButton) }
            arrangeColumn()
        } else {
            document.addSubview(addButton)
            arrangeRow()
        }
        if changed { document.scroll(.zero) }
        needsLayout = true
    }

    private func arrangeRow() {
        var x = sidePadding
        for view in document.subviews {
            let size = view.intrinsicContentSize
            view.frame = NSRect(x: x, y: round((rowHeight - size.height) / 2),
                                width: ceil(size.width), height: size.height)
            x = view.frame.maxX + spacing
        }
        document.setFrameSize(NSSize(width: x - spacing + handleGap, height: rowHeight))
    }

    private func arrangeColumn() {
        let widest = entryButtons.values.map { $0.intrinsicContentSize.width }.max() ?? 0
        let width = max(widest, errorLabel.isHidden ? 32 : 80)
        var y = spacing
        for view in document.subviews {
            let height = view.intrinsicContentSize.height
            view.frame = NSRect(x: sidePadding, y: y, width: width, height: height)
            y += height + spacing
        }
        document.setFrameSize(NSSize(width: width + 2 * sidePadding, height: y))
    }

    var preferredSize: NSSize {
        var size = document.frame.size
        if layoutMode == .column { size.height += headerHeight }
        else { size.width += BarDragHandle.thickness }
        return size
    }

    override func layout() {
        super.layout()
        let column = layoutMode == .column
        let (handle, content) = bounds.divided(atDistance: BarDragHandle.thickness,
                                               from: column ? .maxYEdge : .maxXEdge)
        dragHandle.frame = handle
        if column {
            let size = addButton.intrinsicContentSize
            addButton.frame = NSRect(x: floor(bounds.midX - size.width / 2), y: bounds.maxY - headerHeight,
                                     width: size.width, height: size.height)
            scrollView.frame = bounds.divided(atDistance: headerHeight, from: .maxYEdge).remainder
        } else {
            scrollView.frame = content
        }
    }

    private static func shorten(_ message: String, limit: Int = 58) -> String {
        message.count <= limit ? message : String(message.prefix(limit - 1)) + "…"
    }

    @objc private func addClicked() { onAddRequested?() }
    @objc private func dismissError() { model?.dismissError() }

    private func editEntry(_ entry: Entry) {
        guard let model, let window else { return }
        EntryEditor.present(entry: entry, model: model, near: window)
    }

    private func removeEntry(_ entry: Entry) {
        guard let model else { return }
        let alert = NSAlert()
        alert.messageText = "Remove \(entry.displayName)?"
        alert.informativeText = model.isActive(entry)
            ? "The console window for this entry will be closed. The tmux session itself is only killed if you tick the box below."
            : "This only removes the entry from the bar."
        let killBox = NSButton(checkboxWithTitle: "Also kill the remote tmux session (\(entry.session))",
                               target: nil, action: nil)
        killBox.state = .on
        alert.accessoryView = killBox
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            model.remove(entry, killRemoteSession: killBox.state == .on)
        }
    }
}

/// The entire strip accepts drags, not just the visible line.
private final class BarDragHandle: NSView {
    static let thickness: CGFloat = 10
    private var hovered = false { didSet { needsDisplay = true } }

    override init(frame: NSRect) {
        super.init(frame: frame)
        addTrackingArea(NSTrackingArea(rect: .zero,
                                       options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                       owner: self, userInfo: nil))
    }

    required init?(coder: NSCoder) { fatalError("not supported") }

    override func mouseEntered(with event: NSEvent) { hovered = true }
    override func mouseExited(with event: NSEvent) { hovered = false }

    override func draw(_ dirtyRect: NSRect) {
        let horizontal = bounds.width > bounds.height
        let length: CGFloat = hovered ? 18 : 14
        let thickness: CGFloat = hovered ? 4 : 2
        let line = bounds.insetBy(dx: (bounds.width - (horizontal ? length : thickness)) / 2,
                                  dy: (bounds.height - (horizontal ? thickness : length)) / 2)
        (hovered ? NSColor.labelColor : .secondaryLabelColor).setFill()
        let radius = thickness / 2
        NSBezierPath(roundedRect: line, xRadius: radius, yRadius: radius).fill()
    }

    override func resetCursorRects() {
        addCursorRect(bounds, cursor: .openHand)
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        window?.performDrag(with: event)
    }
}

/// Keep AppKit's inline bezel insets from enlarging the borderless button.
private final class PlusButton: HoverIconButton {
    private var hovered = false { didSet { needsDisplay = true } }

    override func mouseEntered(with event: NSEvent) { hovered = true }
    override func mouseExited(with event: NSEvent) { hovered = false }

    override func draw(_ dirtyRect: NSRect) {
        if hovered {
            NSColor.labelColor.withAlphaComponent(0.16).setFill()
            NSBezierPath(roundedRect: bounds, xRadius: 4, yRadius: 4).fill()
        }
        super.draw(dirtyRect)
    }

    override var alignmentRectInsets: NSEdgeInsets { .init() }
    override var intrinsicContentSize: NSSize { NSSize(width: 18, height: 18) }
}

final class BarWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}
