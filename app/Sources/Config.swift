import Foundation

/// `~/.config/keydeck/texkey.json`, all keys optional:
/// `{"hotkey": "opt+cmd+e", "keydeck": "/path/to/keydeck"}`.
struct Config {
    static let defaultHotkey = "opt+cmd+e"
    static let keynoteBundleID = "com.apple.Keynote"
    static let fileURL = home.appendingPathComponent(".config/keydeck/texkey.json")

    var hotkey = defaultHotkey
    var keydeck: String?

    private static var home: URL { FileManager.default.homeDirectoryForCurrentUser }

    static func load() -> Config {
        var config = Config()
        guard let data = try? Data(contentsOf: fileURL) else { return config }
        guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? JSON else {
            Log.write("config: cannot parse \(fileURL.path), using defaults")
            return config
        }
        if let h = obj.string("hotkey"), !h.isEmpty { config.hotkey = h }
        if let k = obj.string("keydeck"), !k.isEmpty { config.keydeck = (k as NSString).expandingTildeInPath }
        return config
    }

    /// GUI apps start with a minimal PATH, and keydeck needs TeX and git.
    static func subprocessEnvironment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let current = (env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin").split(separator: ":").map(String.init)
        let extra = ["\(home.path)/.local/bin", "/Library/TeX/texbin", "/opt/homebrew/bin", "/usr/local/bin"]
        env["PATH"] = (extra.filter { !current.contains($0) } + current).joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        return env
    }

    /// Order: env TEXKEY_KEYDECK, config "keydeck", ~/.local/bin, /opt/homebrew/bin, PATH.
    func resolveKeydeck() -> String? {
        if let e = ProcessInfo.processInfo.environment["TEXKEY_KEYDECK"], !e.isEmpty {
            return (e as NSString).expandingTildeInPath
        }
        if let keydeck { return keydeck }
        let fm = FileManager.default
        let candidates = ["\(Config.home.path)/.local/bin/keydeck", "/opt/homebrew/bin/keydeck"]
        if let found = candidates.first(where: fm.isExecutableFile(atPath:)) { return found }
        let path = ProcessInfo.processInfo.environment["PATH"] ?? ""
        return path.split(separator: ":").map { "\($0)/keydeck" }.first(where: fm.isExecutableFile(atPath:))
    }
}
