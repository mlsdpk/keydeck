import AppKit
import PDFKit

final class EditorWindow: KeyablePanel {
    override var canBecomeMain: Bool { true }
}

final class LatexTextView: NSTextView {
    var onEscape: (() -> Void)?
    var onCommandReturn: (() -> Void)?

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { onEscape?(); return }
        if (event.keyCode == 36 || event.keyCode == 76), event.modifierFlags.contains(.command) {
            onCommandReturn?()
            return
        }
        super.keyDown(with: event)
    }

    // The hidden main menu is not consulted while TeXKey is inactive (the panel is
    // non-activating), so the standard edit shortcuts are handled here too.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard window?.firstResponder === self else { return super.performKeyEquivalent(with: event) }
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        let key = event.charactersIgnoringModifiers?.lowercased() ?? ""
        if flags == [.command] {
            switch key {
            case "z": undoManager?.undo(); return true
            case "x": cut(nil); return true
            case "c": copy(nil); return true
            case "v": paste(nil); return true
            case "a": selectAll(nil); return true
            default: break
            }
        } else if flags == [.command, .shift], key == "z" {
            undoManager?.redo()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

final class WrapColorWell: NSColorWell {
    var onActivate: (() -> Void)?
    override func activate(_ exclusive: Bool) {
        onActivate?()
        super.activate(exclusive)
    }
}


final class EditorController: NSObject, NSWindowDelegate, NSTextViewDelegate {
    private let client: KeydeckClient
    private let palette: [PaletteEntry]
    private var state: EditorState
    private let onClose: () -> Void

    private var window: EditorWindow!
    private var textView: LatexTextView!
    private let sizeField = NSTextField()
    private let stepper = NSStepper()
    private let colorPopup = NSPopUpButton(frame: .zero, pullsDown: false)
    private let modeControl = NSSegmentedControl(labels: ["Display", "Inline", "Text"], trackingMode: .selectOne,
                                                 target: nil, action: nil)
    private let pdfView = PDFView()
    private let scaleLabel = NSTextField(labelWithString: "")
    private let errorLabel = NSTextField(wrappingLabelWithString: "")
    private let infoLabel = NSTextField(labelWithString: "")
    private let wrapWell = WrapColorWell()
    private var applyButton: NSButton!
    private var cancelButton: NSButton!
    private var revertButton: NSButton!

    private static let modes = ["display", "inline", "text"]
    private static let customMarker = "__custom__"

    private enum ColorPanelMode { case none, whole }
    private var colorPanelMode = ColorPanelMode.none

    private var previewWork: DispatchWorkItem?
    private var latestPreviewSeq = 0
    private var lastPreview: (placedWidth: Double, size: Double)?
    private var applying = false
    private var applySeq = 0
    private var finished = false
    private var baseInfo = ""

    init(client: KeydeckClient, palette: [PaletteEntry], state: EditorState, onClose: @escaping () -> Void) {
        self.client = client
        self.palette = palette
        self.state = state
        self.onClose = onClose
        super.init()
        buildWindow()
        load()
    }


    private func buildWindow() {
        let w = EditorWindow(contentRect: NSRect(x: 0, y: 0, width: 740, height: 620),
                             styleMask: [.titled, .closable, .resizable, .utilityWindow, .nonactivatingPanel],
                             backing: .buffered, defer: false)
        w.isFloatingPanel = true
        w.level = .floating
        w.hidesOnDeactivate = false
        w.becomesKeyOnlyIfNeeded = false
        w.isReleasedWhenClosed = false
        w.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        w.minSize = NSSize(width: 560, height: 460)
        w.delegate = self
        w.onCancel = { [weak self] in self?.cancel() }
        window = w
        updateTitle()

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        scroll.autohidesScrollers = true
        let tv = LatexTextView(frame: NSRect(x: 0, y: 0, width: 700, height: 140))
        tv.minSize = .zero
        tv.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: .greatestFiniteMagnitude)
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        tv.textContainer?.widthTracksTextView = true
        tv.textContainer?.containerSize = NSSize(width: 700, height: CGFloat.greatestFiniteMagnitude)
        tv.isRichText = false
        tv.importsGraphics = false
        tv.allowsUndo = true
        tv.isAutomaticQuoteSubstitutionEnabled = false
        tv.isAutomaticDashSubstitutionEnabled = false
        tv.isAutomaticTextReplacementEnabled = false
        tv.isAutomaticSpellingCorrectionEnabled = false
        tv.isContinuousSpellCheckingEnabled = false
        tv.isGrammarCheckingEnabled = false
        tv.isAutomaticLinkDetectionEnabled = false
        tv.isAutomaticDataDetectionEnabled = false
        tv.isAutomaticTextCompletionEnabled = false
        tv.smartInsertDeleteEnabled = false
        tv.font = NSFont.monospacedSystemFont(ofSize: 14, weight: .regular)
        tv.textContainerInset = NSSize(width: 4, height: 6)
        tv.delegate = self
        tv.onEscape = { [weak self] in self?.cancel() }
        tv.onCommandReturn = { [weak self] in self?.apply() }
        scroll.documentView = tv
        textView = tv

        let sizeLabel = NSTextField(labelWithString: "Size")
        let fmt = NumberFormatter()
        fmt.numberStyle = .decimal
        fmt.minimum = 1
        fmt.maximum = 1000
        fmt.maximumFractionDigits = 1
        sizeField.formatter = fmt
        sizeField.alignment = .right
        sizeField.target = self
        sizeField.action = #selector(sizeFieldChanged(_:))
        sizeField.delegate = self
        stepper.minValue = 1
        stepper.maxValue = 1000
        stepper.increment = 1
        stepper.valueWraps = false
        stepper.target = self
        stepper.action = #selector(stepperChanged(_:))
        let ptLabel = NSTextField(labelWithString: "pt")
        let colorLabel = NSTextField(labelWithString: "Color")
        colorPopup.target = self
        colorPopup.action = #selector(colorPopupChanged(_:))
        modeControl.target = self
        modeControl.action = #selector(modeChanged(_:))
        let row1 = hstack([sizeLabel, sizeField, stepper, ptLabel, spacer(width: 14), colorLabel, colorPopup,
                           flexible(), modeControl])
        sizeField.widthAnchor.constraint(equalToConstant: 56).isActive = true

        let csLabel = NSTextField(labelWithString: "Color selection:")
        var swatchButtons: [NSView] = [csLabel]
        for (i, p) in palette.enumerated() {
            let b = NSButton(title: p.name, target: self, action: #selector(wrapPalette(_:)))
            b.bezelStyle = .rounded
            b.controlSize = .small
            b.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
            b.image = HexColor.swatch(HexColor.color(p.hex) ?? .black, size: 10)
            b.imagePosition = .imageLeading
            b.tag = i
            b.toolTip = "Wrap the selection in \\textcolor{\(p.name)}{...}"
            swatchButtons.append(b)
        }
        wrapWell.color = HexColor.color("#E67E22") ?? .orange
        wrapWell.onActivate = { [weak self] in self?.colorPanelMode = .none }
        wrapWell.widthAnchor.constraint(equalToConstant: 34).isActive = true
        wrapWell.heightAnchor.constraint(equalToConstant: 20).isActive = true
        wrapWell.toolTip = "Custom color for \\textcolor[HTML]{...}"
        let customWrap = NSButton(title: "Custom", target: self, action: #selector(wrapCustom(_:)))
        customWrap.bezelStyle = .rounded
        customWrap.controlSize = .small
        customWrap.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        customWrap.toolTip = "Wrap the selection in \\textcolor[HTML]{RRGGBB}{...} with the color on the left"
        swatchButtons.append(contentsOf: [spacer(width: 6), wrapWell, customWrap, flexible()])
        let row2 = hstack(swatchButtons)

        pdfView.autoScales = false
        pdfView.displayMode = .singlePage
        pdfView.displaysPageBreaks = false
        pdfView.pageShadowsEnabled = false
        pdfView.backgroundColor = .white
        pdfView.displayDirection = .vertical
        let previewBox = NSView()
        previewBox.wantsLayer = true
        previewBox.layer?.backgroundColor = NSColor.white.cgColor
        previewBox.layer?.borderColor = NSColor.separatorColor.cgColor
        previewBox.layer?.borderWidth = 1
        previewBox.layer?.cornerRadius = 4
        pdfView.translatesAutoresizingMaskIntoConstraints = false
        previewBox.addSubview(pdfView)
        NSLayoutConstraint.activate([
            pdfView.leadingAnchor.constraint(equalTo: previewBox.leadingAnchor, constant: 1),
            pdfView.trailingAnchor.constraint(equalTo: previewBox.trailingAnchor, constant: -1),
            pdfView.topAnchor.constraint(equalTo: previewBox.topAnchor, constant: 1),
            pdfView.bottomAnchor.constraint(equalTo: previewBox.bottomAnchor, constant: -1),
        ])
        scaleLabel.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        scaleLabel.textColor = .secondaryLabelColor
        errorLabel.font = NSFont.monospacedSystemFont(ofSize: 11, weight: .regular)
        errorLabel.textColor = .systemRed
        errorLabel.isSelectable = true
        errorLabel.maximumNumberOfLines = 6
        errorLabel.preferredMaxLayoutWidth = 700
        infoLabel.font = NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)
        infoLabel.textColor = .secondaryLabelColor
        infoLabel.lineBreakMode = .byTruncatingMiddle

        cancelButton = NSButton(title: "Cancel", target: self, action: #selector(cancelClicked(_:)))
        cancelButton.keyEquivalent = "\u{1b}"
        applyButton = NSButton(title: "Apply", target: self, action: #selector(applyClicked(_:)))
        applyButton.keyEquivalent = "\r"
        applyButton.keyEquivalentModifierMask = [.command]
        applyButton.toolTip = "Apply (⌘↩)"
        revertButton = NSButton(title: "Revert to Previous", target: self, action: #selector(revertClicked(_:)))
        revertButton.toolTip = "Load the version of this equation from before its last edit; Apply places it"
        let buttons = hstack([infoLabel, flexible(), revertButton, cancelButton, applyButton])

        let stack = NSStackView(views: [scroll, row1, row2, previewBox, scaleLabel, errorLabel, buttons])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        stack.translatesAutoresizingMaskIntoConstraints = false
        let content = NSView()
        content.addSubview(stack)
        w.contentView = content
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            stack.topAnchor.constraint(equalTo: content.topAnchor),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor),
        ])
        for v in [scroll, row1, row2, previewBox, errorLabel, buttons] {
            v.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28).isActive = true
        }
        scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 90).isActive = true
        let pref = scroll.heightAnchor.constraint(equalToConstant: 150)
        pref.priority = NSLayoutConstraint.Priority(260)
        pref.isActive = true
        previewBox.heightAnchor.constraint(greaterThanOrEqualToConstant: 140).isActive = true
        previewBox.setContentHuggingPriority(NSLayoutConstraint.Priority(1), for: .vertical)
        scroll.setContentHuggingPriority(NSLayoutConstraint.Priority(200), for: .vertical)

        w.setFrameAutosaveName("TeXKeyEditor")
        if !w.setFrameUsingName("TeXKeyEditor") { w.center() }
        NotificationCenter.default.addObserver(self, selector: #selector(previewResized(_:)),
                                               name: NSView.frameDidChangeNotification, object: pdfView)
        pdfView.postsFrameChangedNotifications = true
    }

    private func updateTitle() {
        if let id = state.id {
            window.title = "TeXKey: \(id)" + (state.slide.map { " (slide \($0))" } ?? "")
        } else {
            window.title = "TeXKey: New Equation" + (state.slide.map { " (slide \($0))" } ?? "")
        }
    }

    private func hstack(_ views: [NSView]) -> NSStackView {
        let s = NSStackView(views: views)
        s.orientation = .horizontal
        s.alignment = .centerY
        s.spacing = 6
        return s
    }

    private func spacer(width: CGFloat) -> NSView {
        let v = NSView()
        v.widthAnchor.constraint(equalToConstant: width).isActive = true
        return v
    }

    private func flexible() -> NSView {
        let v = NSView()
        v.setContentHuggingPriority(NSLayoutConstraint.Priority(1), for: .horizontal)
        v.setContentCompressionResistancePriority(NSLayoutConstraint.Priority(1), for: .horizontal)
        return v
    }

    private func load() {
        textView.string = state.body
        textView.setSelectedRange(NSRange(location: (state.body as NSString).length, length: 0))
        sizeField.doubleValue = state.size
        stepper.doubleValue = state.size
        modeControl.selectedSegment = EditorController.modes.firstIndex(of: state.mode) ?? 0
        rebuildColorPopup()
        var info: [String] = []
        if let d = state.deck { info.append((d as NSString).lastPathComponent) }
        else if let doc = state.document { info.append("loose: " + (doc as NSString).lastPathComponent) }
        if state.stale { info.append("source file changed since placement; Apply updates the slide") }
        if state.duplicates > 1 { info.append("id used \(state.duplicates)x; Apply gives this copy a new id") }
        if let m = state.message { info.append(m) }
        baseInfo = info.joined(separator: "  ·  ")
        infoLabel.stringValue = baseInfo
        infoLabel.toolTip = baseInfo
        updateRevertButton()
        schedulePreview(delay: 0)
    }

    // App activation is cooperative since macOS 14 and may be refused, so the panel is
    // non-activating (Spotlight-style): it takes the keyboard while Keynote stays active.
    func show() {
        window.makeKeyAndOrderFront(nil)
        window.orderFrontRegardless()
        window.makeFirstResponder(textView)
        DispatchQueue.main.async { [weak self] in
            guard let self, !self.hasTextFocus else { return }
            Log.write("editor: panel did not take focus, retrying")
            self.window.makeKey()
            self.window.makeFirstResponder(self.textView)
        }
    }

    private var hasTextFocus: Bool { window.isKeyWindow && window.firstResponder === textView }


    private func rebuildColorPopup() {
        colorPopup.removeAllItems()
        let menu = colorPopup.menu!
        func add(_ title: String, _ value: String, _ swatch: NSColor?) {
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            item.representedObject = value
            if let swatch { item.image = HexColor.swatch(swatch) }
            menu.addItem(item)
        }
        add("None", "", nil)
        for p in palette { add(p.name, p.name, HexColor.color(p.hex)) }
        let known = state.color.isEmpty || palette.contains { $0.name == state.color }
        if !known {
            add(state.color, state.color, HexColor.color(state.color))
        }
        menu.addItem(.separator())
        add("Custom…", EditorController.customMarker, nil)
        selectColorInPopup()
    }

    private func selectColorInPopup() {
        if let item = colorPopup.itemArray.first(where: { ($0.representedObject as? String) == state.color }) {
            colorPopup.select(item)
        } else {
            colorPopup.selectItem(at: 0)
        }
    }

    @objc private func colorPopupChanged(_ sender: NSPopUpButton) {
        guard let value = sender.selectedItem?.representedObject as? String else { return }
        if value == EditorController.customMarker {
            selectColorInPopup()
            colorPanelMode = .whole
            wrapWell.deactivate()
            let cp = NSColorPanel.shared
            cp.showsAlpha = false
            cp.isContinuous = true
            if let c = HexColor.color(state.color) { cp.color = c }
            cp.setTarget(self)
            cp.setAction(#selector(colorPanelChanged(_:)))
            cp.level = NSWindow.Level(rawValue: window.level.rawValue + 1)
            cp.orderFront(nil)
            return
        }
        state.color = value
        rebuildColorPopup()
        schedulePreview()
    }

    @objc private func colorPanelChanged(_ sender: NSColorPanel) {
        guard colorPanelMode == .whole else { return }
        state.color = HexColor.string(sender.color)
        rebuildColorPopup()
        schedulePreview()
    }


    @objc private func wrapPalette(_ sender: NSButton) {
        guard palette.indices.contains(sender.tag) else { return }
        wrap(with: palette[sender.tag].name)
    }

    @objc private func wrapCustom(_ sender: NSButton) {
        wrap(with: HexColor.string(wrapWell.color))
    }

    private func wrap(with color: String) {
        window.makeFirstResponder(textView)
        TextColorWrap.apply(to: textView, color: color)
    }


    func textDidChange(_ notification: Notification) {
        state.body = textView.string
        schedulePreview()
    }

    @objc private func sizeFieldChanged(_ sender: NSTextField) {
        setSize(sender.doubleValue)
    }

    @objc private func stepperChanged(_ sender: NSStepper) {
        setSize(sender.doubleValue)
    }

    private func setSize(_ v: Double) {
        guard v > 0 else { return }
        state.size = v
        sizeField.doubleValue = v
        stepper.doubleValue = v
        schedulePreview()
    }

    @objc private func modeChanged(_ sender: NSSegmentedControl) {
        state.mode = EditorController.modes[max(0, sender.selectedSegment)]
        schedulePreview()
    }


    private func schedulePreview(delay: TimeInterval = 0.3) {
        previewWork?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.runPreview() }
        previewWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func runPreview() {
        guard !finished else { return }
        if state.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            latestPreviewSeq = Int.max
            pdfView.document = nil
            lastPreview = nil
            scaleLabel.stringValue = "Type LaTeX above to see a preview."
            errorLabel.stringValue = ""
            return
        }
        let size = state.size
        latestPreviewSeq = client.send("preview", state.previewArgs, timeout: 60) { [weak self] resp in
            guard let self, !self.finished else { return }
            guard resp.int("seq") == self.latestPreviewSeq else { return }
            self.showPreview(resp, size: size)
        }
    }

    private func showPreview(_ resp: JSON, size: Double) {
        guard resp.ok else {
            var msg = resp.errorMessage
            if let line = resp.int("line") { msg = "line \(line): " + msg }
            // TeX's own context: "l.N <text up to the error>" and the continuation line.
            if let log = resp.string("log") {
                let lines = log.components(separatedBy: "\n")
                if let i = lines.firstIndex(where: { $0.hasPrefix("l.") }) {
                    msg += "\n" + lines[i..<min(i + 2, lines.count)].joined(separator: "\n")
                }
            }
            errorLabel.stringValue = msg
            return
        }
        guard let path = resp.string("pdf"), let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
              let doc = PDFDocument(data: data) else {
            errorLabel.stringValue = "Cannot read the preview PDF \(resp.string("pdf") ?? "")"
            return
        }
        errorLabel.stringValue = ""
        pdfView.document = doc
        let pageWidth = doc.page(at: 0)?.bounds(for: .mediaBox).width ?? 0
        lastPreview = (resp.double("width") ?? Double(pageWidth) * size / 10, size)
        applyScale()
    }

    @objc private func previewResized(_ note: Notification) { applyScale() }

    private func applyScale() {
        guard let lp = lastPreview, let doc = pdfView.document, let page = doc.page(at: 0) else { return }
        let pageWidth = Double(page.bounds(for: .mediaBox).width)
        let s = PreviewScale.compute(placedWidth: lp.placedWidth, size: lp.size, pageWidth: pageWidth,
                                     viewWidth: Double(pdfView.bounds.width))
        pdfView.minScaleFactor = 0.01
        pdfView.maxScaleFactor = 100
        pdfView.scaleFactor = CGFloat(s.pdfScale)
        var text = String(format: "%.0f × %.0f pt on a 1920-pt slide; preview at %.0f%% of slide scale",
                          lp.placedWidth, (pageWidth > 0 ? Double(page.bounds(for: .mediaBox).height) * lp.placedWidth / pageWidth : 0),
                          100 * s.pdfScale * pageWidth / max(lp.placedWidth, 1) / s.slideScale)
        if s.enlarged { text += " (enlarged to stay readable)" }
        else if s.shrunk { text += " (shrunk to fit)" }
        scaleLabel.stringValue = text
    }


    private func updateRevertButton() {
        revertButton.isHidden = state.isNew
        revertButton.isEnabled = state.previous != nil
        if state.previous == nil {
            revertButton.toolTip = "keydeck has no earlier version of this equation in this deck"
        }
    }

    @objc private func revertClicked(_ sender: Any?) {
        // Loads the previous version into the editor; nothing changes in Keynote until
        // Apply. Body, size, colour and mode change as one undo step (Cmd-Z).
        guard !applying, !finished else { return }
        state.body = textView.string
        if let v = typedSize() { state.size = v }
        let before = state.fields
        guard state.loadPrevious() else { return }
        let after = state.fields
        state.fields = before
        setFields(after, undoName: "Revert to Previous")
        setFooterNote("Loaded the version from before the last edit. Apply to place it, or Cmd-Z to undo.")
        Log.write("revert: id=\(state.id ?? "?") loaded sha=\(state.previous?.string("sha") ?? "?")")
    }

    /// Sets every field as one undoable change; undo and redo restore all of them. The
    /// text goes through the text view, so its own undo stack stays consistent.
    private func setFields(_ new: EditorState.Fields, undoName: String) {
        guard new != state.fields else { return }
        let um = textView.undoManager
        textView.breakUndoCoalescing()
        um?.beginUndoGrouping()
        setSettings(new)
        let all = NSRange(location: 0, length: (textView.string as NSString).length)
        if textView.shouldChangeText(in: all, replacementString: new.body) {
            textView.replaceCharacters(in: all, with: new.body)
            textView.didChangeText()
        }
        state.body = textView.string
        um?.setActionName(undoName)
        um?.endUndoGrouping()
    }

    /// Size, colour and mode, with their own undo (the text has the text view's).
    private func setSettings(_ f: EditorState.Fields) {
        let old = state.fields
        textView.undoManager?.registerUndo(withTarget: self) { target in
            target.setSettings(old)
        }
        state.size = f.size
        state.color = f.color
        state.mode = f.mode
        sizeField.doubleValue = f.size
        stepper.doubleValue = f.size
        modeControl.selectedSegment = EditorController.modes.firstIndex(of: f.mode) ?? 0
        rebuildColorPopup()
        schedulePreview(delay: 0)
    }

    @objc private func applyClicked(_ sender: Any?) { apply() }
    @objc private func cancelClicked(_ sender: Any?) { cancel() }

    private func typedSize() -> Double? {
        guard let f = sizeField.formatter as? NumberFormatter else { return Double(sizeField.stringValue) }
        return EditorState.parseSize(sizeField.stringValue, formatter: f)
    }

    private func setFooterNote(_ note: String?) {
        infoLabel.stringValue = note ?? baseInfo
        infoLabel.textColor = note == nil ? .secondaryLabelColor : .labelColor
    }

    private func apply() {
        guard !applying, !finished else { return }
        state.body = textView.string
        if let v = typedSize() { state.size = v }
        guard !state.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            errorLabel.stringValue = "The equation is empty."
            return
        }
        applying = true
        applyButton.isEnabled = false
        cancelButton.isEnabled = false
        revertButton.isEnabled = false
        applyButton.title = "Applying…"
        errorLabel.stringValue = ""
        let args = state.applyArgs
        Log.write("apply: id=\(state.id ?? "new") deck=\(state.deck ?? "loose")")
        let started = Date()
        // No timeout: retrying after a timeout could insert the equation twice, so Apply stays
        // disabled until keydeck answers this seq or serve dies.
        let seq = client.send("apply", args, timeout: nil) { [weak self] resp in
            guard let self else { return }
            self.applying = false
            self.applyButton.isEnabled = true
            self.cancelButton.isEnabled = true
            self.applyButton.title = "Apply"
            self.setFooterNote(nil)
            if resp.ok {
                let ms = Int(Date().timeIntervalSince(started) * 1000)
                Log.write("apply: ok id=\(resp.string("id") ?? "?") slide=\(resp.int("slide").map(String.init) ?? "?") in \(ms) ms")
                self.finish()
            } else {
                Log.write(EditorState.applyErrorLog(resp))
                if (resp["gone"] as? Bool) == true {
                    // The equation is no longer in the document: keep the edit, and let the
                    // next Apply place it as a new equation.
                    self.state.becomeNew()
                    self.updateTitle()
                }
                self.updateRevertButton()
                self.errorLabel.stringValue = "Apply failed: " + resp.errorMessage
            }
        }
        applySeq = seq
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in
            guard let self, self.applying, self.applySeq == seq else { return }
            self.setFooterNote("Applying… (Keynote may be asking for permission)")
        }
    }

    private func cancel() {
        guard !finished else { return }
        if applying {
            setFooterNote("Applying… wait for Keynote to finish before closing.")
            return
        }
        finish()
    }

    private func finish() {
        guard !finished else { return }
        finished = true
        previewWork?.cancel()
        if NSColorPanel.sharedColorPanelExists, colorPanelMode == .whole { NSColorPanel.shared.orderOut(nil) }
        wrapWell.deactivate()
        window.delegate = nil
        window.orderOut(nil)
        window.close()
        AppDelegate.reactivateKeynote()
        NotificationCenter.default.removeObserver(self)
        let cb = onClose
        DispatchQueue.main.async { cb() } // releasing the controller inside close() would crash
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if applying {
            setFooterNote("Applying… wait for Keynote to finish before closing.")
            return false
        }
        return true
    }

    func windowWillClose(_ notification: Notification) {
        if !finished { finish() }
    }
}

extension EditorController: NSTextFieldDelegate {
    func controlTextDidChange(_ obj: Notification) {
        guard (obj.object as? NSTextField) === sizeField,
              let v = typedSize() else { return }
        state.size = v
        stepper.doubleValue = v
        schedulePreview()
    }
}
