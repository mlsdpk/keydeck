import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var statusItem: NSStatusItem!
    private var client: KeydeckClient!
    private var hotkey: Hotkey?
    private var watcher: Watcher!
    private var editor: EditorController?
    private var selectionPending = false
    private let decksMenu = NSMenu(title: "Watched Decks")

    func applicationDidFinishLaunching(_ notification: Notification) {
        MainMenu.install()
        let config = Config.load()
        let path = config.resolveKeydeck()
        Log.write("TeXKey \(AppInfo.version) starting, keydeck = \(path ?? "not found")")
        client = KeydeckClient(path: path)
        client.start()

        watcher = Watcher(client: client)
        watcher.onDecksChanged = { [weak self] in self?.rebuildDecksMenu() }
        watcher.start()

        var spec = Hotkey.parse(config.hotkey)
        if spec == nil {
            Log.write("hotkey: cannot parse \"\(config.hotkey)\", using \(Config.defaultHotkey)")
            spec = Hotkey.parse(Config.defaultHotkey)
        }
        if let spec {
            let hk = Hotkey(spec: spec, bundleID: Config.keynoteBundleID) { [weak self] in self?.editEquation() }
            hk.start()
            hotkey = hk
        }
        buildStatusItem()
    }

    func applicationWillTerminate(_ notification: Notification) {
        hotkey?.stop()
        watcher?.stop()
        client?.stop()
        Log.write("TeXKey quitting")
        Log.flush()
    }

    private func buildStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            if let image = NSImage(systemSymbolName: "function", accessibilityDescription: "TeXKey") {
                image.isTemplate = true
                button.image = image
            } else {
                button.title = "TeX"
            }
            button.toolTip = "TeXKey"
        }
        let menu = NSMenu()
        let title = hotkey.map { "Edit Equation (\($0.spec.display))" } ?? "Edit Equation"
        menu.addItem(item(title, #selector(editEquationClicked(_:))))
        let decksItem = NSMenuItem(title: "Watched Decks", action: nil, keyEquivalent: "")
        decksItem.submenu = decksMenu
        decksMenu.delegate = self
        menu.addItem(decksItem)
        rebuildDecksMenu()
        menu.addItem(.separator())
        menu.addItem(item("Open Log", #selector(openLog(_:))))
        menu.addItem(item("About TeXKey", #selector(showAbout(_:))))
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit TeXKey", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))
        statusItem.menu = menu
    }

    private func item(_ title: String, _ action: Selector, _ represented: Any? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        item.representedObject = represented
        return item
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        if menu === decksMenu { rebuildDecksMenu() }
    }

    private func rebuildDecksMenu() {
        decksMenu.removeAllItems()
        let decks = watcher?.decks ?? []
        if decks.isEmpty {
            let none = NSMenuItem(title: "No registered decks", action: nil, keyEquivalent: "")
            none.isEnabled = false
            decksMenu.addItem(none)
        }
        for deck in decks {
            let deckItem = NSMenuItem(title: (deck as NSString).abbreviatingWithTildeInPath, action: nil, keyEquivalent: "")
            let sub = NSMenu()
            sub.addItem(item("Show in Finder", #selector(revealDeck(_:)), deck))
            sub.addItem(item("Open deck.key", #selector(openDeck(_:)), deck))
            sub.addItem(item("Sync Now", #selector(syncDeck(_:)), deck))
            sub.addItem(.separator())
            sub.addItem(item("Stop Watching", #selector(forgetDeck(_:)), deck))
            deckItem.submenu = sub
            decksMenu.addItem(deckItem)
        }
        decksMenu.addItem(.separator())
        decksMenu.addItem(item("Refresh List", #selector(refreshDecks(_:))))
        if !decks.isEmpty {
            decksMenu.addItem(item("Sync All Now", #selector(syncAll(_:))))
        }
    }

    @objc private func revealDeck(_ sender: NSMenuItem) {
        guard let deck = sender.representedObject as? String else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: deck)])
    }

    @objc private func openDeck(_ sender: NSMenuItem) {
        guard let deck = sender.representedObject as? String else { return }
        let file = URL(fileURLWithPath: deck).appendingPathComponent("deck.key")
        // Open by bundle id: an older Keynote (com.apple.iWork.Keynote) may also be installed.
        guard let keynote = NSWorkspace.shared.urlForApplication(withBundleIdentifier: Config.keynoteBundleID) else {
            NSWorkspace.shared.open(file)
            return
        }
        NSWorkspace.shared.open([file], withApplicationAt: keynote, configuration: NSWorkspace.OpenConfiguration())
    }

    @objc private func syncDeck(_ sender: NSMenuItem) {
        guard let deck = sender.representedObject as? String else { return }
        watcher.sync(deck)
    }

    @objc private func forgetDeck(_ sender: NSMenuItem) {
        guard let deck = sender.representedObject as? String else { return }
        watcher.forget(deck) { [weak self] ok, out in
            if !ok {
                self?.showMessage("TeXKey cannot stop watching the deck", out.isEmpty ? deck : out)
            }
        }
    }

    @objc private func syncAll(_ sender: Any?) { watcher.syncAll() }
    @objc private func refreshDecks(_ sender: Any?) { watcher.refresh() }

    @objc private func openLog(_ sender: Any?) {
        Log.flush()
        NSWorkspace.shared.open(Log.url)
    }

    @objc private func showAbout(_ sender: Any?) {
        let keydeck = client.path.map { ($0 as NSString).abbreviatingWithTildeInPath } ?? "not found"
        MessagePanel.show(title: "TeXKey \(AppInfo.version)",
                          message: "Click-to-edit LaTeX equations for Keynote, part of keydeck.\nkeydeck CLI at \(keydeck)\nMIT License")
    }

    @objc private func editEquationClicked(_ sender: Any?) { editEquation() }

    func editEquation() {
        if let editor {
            editor.show()
            return
        }
        guard !selectionPending else { return }
        selectionPending = true
        client.send("selection", [:], timeout: 30) { [weak self] selection in
            guard let self else { return }
            guard selection.ok else {
                self.selectionPending = false
                self.showMessage("TeXKey cannot read the Keynote selection", selection.errorMessage)
                return
            }
            if let problem = EditorState.protocolError(selection: selection) {
                self.selectionPending = false
                self.showMessage("keydeck protocol error", problem)
                return
            }
            if selection.string("kind") == "other" {
                self.selectionPending = false
                self.showMessage("Not a TeXKey equation", EditorState.otherMessage(selection))
                return
            }
            let deck: Any = selection.string("deck") ?? NSNull()
            self.client.send("palette", ["deck": deck], timeout: 30) { [weak self] palette in
                guard let self else { return }
                self.selectionPending = false
                if !palette.ok { Log.write("palette: \(palette.errorMessage)") }
                let response = palette.ok ? palette : [:]
                self.openEditor(state: EditorState(selection: selection, palette: response),
                                palette: PaletteEntry.parse(response))
            }
        }
    }

    private func openEditor(state: EditorState, palette: [PaletteEntry]) {
        let editor = EditorController(client: client, palette: palette, state: state) { [weak self] in
            self?.editor = nil
        }
        self.editor = editor
        editor.show()
    }

    private func showMessage(_ title: String, _ message: String) {
        Log.write("message: \(title): \(message)")
        MessagePanel.show(title: title, message: message)
    }

    static func reactivateKeynote() {
        guard let keynote = NSRunningApplication.runningApplications(withBundleIdentifier: Config.keynoteBundleID).first else {
            return
        }
        NSApp.yieldActivation(to: keynote)
        keynote.activate()
    }
}

/// An accessory app shows no menu bar, but AppKit still matches key equivalents against
/// `NSApp.mainMenu`, so ⌘Z, ⌘C and ⌘V reach text views.
enum MainMenu {
    static func install() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "TeXKey")
        appMenu.addItem(withTitle: "Quit TeXKey", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        func add(_ title: String, _ action: Selector, _ key: String, _ modifiers: NSEvent.ModifierFlags = [.command]) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            item.keyEquivalentModifierMask = modifiers
            edit.addItem(item)
        }
        add("Undo", Selector(("undo:")), "z")
        add("Redo", Selector(("redo:")), "z", [.command, .shift])
        edit.addItem(.separator())
        add("Cut", #selector(NSText.cut(_:)), "x")
        add("Copy", #selector(NSText.copy(_:)), "c")
        add("Paste", #selector(NSText.paste(_:)), "v")
        add("Select All", #selector(NSText.selectAll(_:)), "a")
        editItem.submenu = edit
        main.addItem(editItem)
        NSApp.mainMenu = main
    }
}
