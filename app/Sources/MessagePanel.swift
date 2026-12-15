import AppKit

/// Used instead of NSAlert, which is app-modal and opens on another Space when Keynote is
/// full screen.
final class MessagePanel: NSObject, NSWindowDelegate {
    private static var open: [MessagePanel] = []
    private let panel: NSPanel
    private let onClose: (() -> Void)?

    static let automationURL = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation")!

    static func isPermissionError(_ message: String) -> Bool {
        message.contains("Automation") || message.contains("-1743")
    }

    @discardableResult
    static func show(title: String, message: String, onClose: (() -> Void)? = nil) -> MessagePanel {
        let m = MessagePanel(title: title, message: message, onClose: onClose)
        open.append(m)
        m.panel.makeKeyAndOrderFront(nil)
        m.panel.orderFrontRegardless()
        return m
    }

    private init(title: String, message: String, onClose: (() -> Void)?) {
        self.onClose = onClose
        panel = KeyablePanel(contentRect: NSRect(x: 0, y: 0, width: 420, height: 140),
                             styleMask: [.titled, .closable, .nonactivatingPanel, .utilityWindow],
                             backing: .buffered, defer: false)
        super.init()
        panel.title = "TeXKey"
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.fullScreenAuxiliary, .moveToActiveSpace]
        panel.delegate = self
        (panel as? KeyablePanel)?.onCancel = { [weak self] in self?.close() }

        let titleLabel = NSTextField(labelWithString: title)
        titleLabel.font = NSFont.boldSystemFont(ofSize: NSFont.systemFontSize)
        let body = NSTextField(wrappingLabelWithString: message)
        body.isSelectable = true
        body.preferredMaxLayoutWidth = 390
        let ok = NSButton(title: "OK", target: self, action: #selector(okClicked(_:)))
        ok.keyEquivalent = "\r"
        var buttons: [NSView] = [NSView()]
        if MessagePanel.isPermissionError(message) {
            buttons.append(NSButton(title: "Open Automation Settings", target: self, action: #selector(openSettings(_:))))
        }
        buttons.append(ok)
        let row = NSStackView(views: buttons)
        row.orientation = .horizontal
        let stack = NSStackView(views: [titleLabel, body, row])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 16, bottom: 14, right: 16)
        stack.translatesAutoresizingMaskIntoConstraints = false
        let content = NSView()
        content.addSubview(stack)
        panel.contentView = content
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            stack.topAnchor.constraint(equalTo: content.topAnchor),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            stack.widthAnchor.constraint(equalToConstant: 420),
            row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -32),
        ])
        panel.layoutIfNeeded()
        panel.setContentSize(stack.fittingSize)
        panel.center()
    }

    @objc private func okClicked(_ sender: Any?) { close() }

    @objc private func openSettings(_ sender: Any?) {
        NSWorkspace.shared.open(MessagePanel.automationURL)
        close()
    }

    func close() {
        panel.delegate = nil
        panel.orderOut(nil)
        panel.close()
        let cb = onClose
        DispatchQueue.main.async {
            MessagePanel.open.removeAll { $0 === self }
            cb?()
        }
    }

    func windowWillClose(_ notification: Notification) { close() }
}

/// A non-activating panel that can still become key, so it takes typing while the app that
/// was frontmost (Keynote) stays active.
class KeyablePanel: NSPanel {
    var onCancel: (() -> Void)?
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { onCancel?() }
}
