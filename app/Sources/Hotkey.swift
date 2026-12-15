import AppKit
import Carbon

/// Registered only while `bundleID` is frontmost, so the shortcut stays free in other apps.
/// Carbon hotkeys need no Accessibility or Input Monitoring permission.
final class Hotkey {
    struct Spec: Equatable {
        var keyCode: UInt32
        var carbonModifiers: UInt32
        var keyEquivalent: String
        var modifierFlags: NSEvent.ModifierFlags

        var display: String {
            var s = ""
            if modifierFlags.contains(.control) { s += "⌃" }
            if modifierFlags.contains(.option) { s += "⌥" }
            if modifierFlags.contains(.shift) { s += "⇧" }
            if modifierFlags.contains(.command) { s += "⌘" }
            return s + keyEquivalent.uppercased()
        }
    }

    private static let keyCodes: [String: UInt32] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
        "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
        "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28,
        "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
        "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
        "`": 50, "space": 49,
    ]

    /// "opt+cmd+e" style. At least one modifier and exactly one key.
    static func parse(_ text: String) -> Spec? {
        var mods: UInt32 = 0
        var flags: NSEvent.ModifierFlags = []
        var key: String?
        for raw in text.lowercased().split(separator: "+").map({ $0.trimmingCharacters(in: .whitespaces) }) {
            switch raw {
            case "cmd", "command", "⌘": mods |= UInt32(cmdKey); flags.insert(.command)
            case "opt", "option", "alt", "⌥": mods |= UInt32(optionKey); flags.insert(.option)
            case "ctrl", "control", "⌃": mods |= UInt32(controlKey); flags.insert(.control)
            case "shift", "⇧": mods |= UInt32(shiftKey); flags.insert(.shift)
            default:
                guard key == nil, keyCodes[raw] != nil else { return nil }
                key = raw
            }
        }
        guard let key, mods != 0, let code = keyCodes[key] else { return nil }
        return Spec(keyCode: code, carbonModifiers: mods, keyEquivalent: key == "space" ? " " : key,
                    modifierFlags: flags)
    }

    let spec: Spec
    let bundleID: String
    private let onPress: () -> Void
    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?
    private var observer: NSObjectProtocol?

    private static weak var current: Hotkey?
    private static let signature: OSType = 0x5458_4B59 // 'TXKY'

    init(spec: Spec, bundleID: String, onPress: @escaping () -> Void) {
        self.spec = spec
        self.bundleID = bundleID
        self.onPress = onPress
    }

    var isRegistered: Bool { hotKeyRef != nil }

    func start() {
        Hotkey.current = self
        var eventType = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            var hkID = EventHotKeyID()
            let err = GetEventParameter(event, EventParamName(kEventParamDirectObject),
                                        EventParamType(typeEventHotKeyID), nil,
                                        MemoryLayout<EventHotKeyID>.size, nil, &hkID)
            if err == noErr, hkID.signature == Hotkey.signature {
                DispatchQueue.main.async { Hotkey.current?.onPress() }
            }
            return noErr
        }, 1, &eventType, nil, &handlerRef)
        if status != noErr { Log.write("hotkey: InstallEventHandler failed (\(status))") }

        observer = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            self?.update(frontmost: app?.bundleIdentifier)
        }
        update(frontmost: NSWorkspace.shared.frontmostApplication?.bundleIdentifier)
    }

    func stop() {
        unregister()
        if let observer { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        if let handlerRef { RemoveEventHandler(handlerRef) }
        handlerRef = nil
    }

    private func update(frontmost: String?) {
        if frontmost == bundleID { register() } else { unregister() }
    }

    private func register() {
        guard hotKeyRef == nil else { return }
        let id = EventHotKeyID(signature: Hotkey.signature, id: 1)
        let status = RegisterEventHotKey(spec.keyCode, spec.carbonModifiers, id, GetApplicationEventTarget(), 0, &hotKeyRef)
        if status != noErr {
            Log.write("hotkey: RegisterEventHotKey \(spec.display) failed (\(status))")
            hotKeyRef = nil
        }
    }

    private func unregister() {
        if let hotKeyRef { UnregisterEventHotKey(hotKeyRef) }
        hotKeyRef = nil
    }
}
