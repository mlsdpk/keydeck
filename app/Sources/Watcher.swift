import CoreServices
import Foundation

/// Runs `keydeck sync --deck DIR` when a registered deck's `deck.key` changes. Syncs are
/// debounced, one per deck at a time, and a change during a sync queues one more.
final class Watcher {
    private let client: KeydeckClient
    let debounce: TimeInterval
    let refreshInterval: TimeInterval

    private(set) var decks: [String] = []
    /// Keyed by realpath because FSEvents reports resolved paths (/private/var, not /var).
    private var watched: [String: String] = [:]
    private var stream: FSEventStreamRef?
    private var timer: Timer?
    private var pendingWork: [String: DispatchWorkItem] = [:]
    private var running: Set<String> = []
    private var rerun: Set<String> = []
    /// Missing deck folders already logged, so the minute refresh does not repeat them.
    private var reportedMissing: Set<String> = []

    var onDecksChanged: (() -> Void)?
    var onSyncFinished: ((String, KeydeckClient.Result) -> Void)?

    init(client: KeydeckClient, debounce: TimeInterval = 3, refreshInterval: TimeInterval = 60) {
        self.client = client
        self.debounce = debounce
        self.refreshInterval = refreshInterval
    }

    deinit {
        timer?.invalidate()
        stopStream()
    }

    func start() {
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: refreshInterval, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        stopStream()
    }

    func refresh() {
        client.runOnce(["list", "--json"], timeout: 30) { [weak self] r in
            guard let self else { return }
            guard r.status == 0, let list = KeydeckClient.parseDeckList(r.stdout) else {
                Log.write("watcher: keydeck list --json failed (status \(r.status)): \(r.stderr.trimmingCharacters(in: .whitespacesAndNewlines))")
                return
            }
            self.setDecks(list)
        }
    }

    func setDecks(_ list: [String]) {
        let normalized = list.map { ($0 as NSString).standardizingPath }
        guard normalized != decks else { return }
        decks = normalized
        restartStream()
        Log.write("watcher: watching \(decks.count) deck(s): \(decks.joined(separator: ", "))")
        onDecksChanged?()
    }

    private static func realpath(_ p: String) -> String {
        guard let r = Darwin.realpath(p, nil) else { return p }
        defer { free(r) }
        return String(cString: r)
    }

    private func restartStream() {
        stopStream()
        watched = [:]
        let fm = FileManager.default
        for d in decks {
            var isDir: ObjCBool = false
            if fm.fileExists(atPath: d, isDirectory: &isDir), isDir.boolValue {
                watched[Watcher.realpath(d)] = d
                reportedMissing.remove(d)
            } else if reportedMissing.insert(d).inserted {
                // keydeck list drops deleted decks; this covers an unmounted volume
                Log.write("watcher: deck folder not found, not watching it: \(d)")
            }
        }
        guard !watched.isEmpty else { return }
        var ctx = FSEventStreamContext(version: 0, info: Unmanaged.passUnretained(self).toOpaque(),
                                       retain: nil, release: nil, copyDescription: nil)
        let callback: FSEventStreamCallback = { _, info, count, paths, _, _ in
            guard let info else { return }
            let watcher = Unmanaged<Watcher>.fromOpaque(info).takeUnretainedValue()
            let arr = Unmanaged<CFArray>.fromOpaque(paths).takeUnretainedValue() as NSArray
            let list = (arr as? [String]) ?? []
            watcher.handle(Array(list.prefix(count)))
        }
        let flags = FSEventStreamCreateFlags(kFSEventStreamCreateFlagUseCFTypes | kFSEventStreamCreateFlagFileEvents
            | kFSEventStreamCreateFlagWatchRoot | kFSEventStreamCreateFlagNoDefer)
        guard let s = FSEventStreamCreate(kCFAllocatorDefault, callback, &ctx, Array(watched.keys) as CFArray,
                                          FSEventStreamEventId(kFSEventStreamEventIdSinceNow), 0.5, flags) else {
            Log.write("watcher: FSEventStreamCreate failed")
            return
        }
        FSEventStreamSetDispatchQueue(s, DispatchQueue.main)
        FSEventStreamStart(s)
        stream = s
    }

    private func stopStream() {
        guard let s = stream else { return }
        FSEventStreamStop(s)
        FSEventStreamInvalidate(s)
        FSEventStreamRelease(s)
        stream = nil
    }

    /// Matches files inside deck.key too, in case Keynote saves it as a package.
    static func decksTouched(paths: [String], watched: [String: String]) -> Set<String> {
        var hit = Set<String>()
        for p in paths {
            for (real, deck) in watched {
                let key = real + "/deck.key"
                if p == key || p.hasPrefix(key + "/") { hit.insert(deck) }
            }
        }
        return hit
    }

    private func handle(_ paths: [String]) {
        for deck in Watcher.decksTouched(paths: paths, watched: watched) {
            schedule(deck)
        }
    }

    private func schedule(_ deck: String) {
        pendingWork[deck]?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.pendingWork[deck] = nil
            self?.sync(deck)
        }
        pendingWork[deck] = work
        DispatchQueue.main.asyncAfter(deadline: .now() + debounce, execute: work)
    }

    /// Stops watching a deck: `keydeck forget DIR` removes it from the registry (the
    /// folder is kept).
    func forget(_ deck: String, completion: ((Bool, String) -> Void)? = nil) {
        client.runOnce(["forget", deck], timeout: 30) { [weak self] r in
            let out = (r.stdout + r.stderr).trimmingCharacters(in: .whitespacesAndNewlines)
            Log.write("watcher: keydeck forget \(deck) finished with status \(r.status)\(out.isEmpty ? "" : ": " + out)")
            if r.status == 0, let self {
                self.pendingWork[deck]?.cancel()
                self.pendingWork[deck] = nil
                self.setDecks(self.decks.filter { $0 != deck })
            }
            completion?(r.status == 0, out)
            self?.refresh()
        }
    }

    func sync(_ deck: String) {
        guard FileManager.default.fileExists(atPath: deck) else {
            Log.write("sync: skipped, deck folder not found: \(deck)")
            return
        }
        if running.contains(deck) {
            rerun.insert(deck)
            return
        }
        running.insert(deck)
        Log.write("sync: keydeck sync --deck \(deck)")
        client.runOnce(["sync", "--deck", deck], timeout: 300) { [weak self] r in
            guard let self else { return }
            self.running.remove(deck)
            let out = (r.stdout + r.stderr).trimmingCharacters(in: .whitespacesAndNewlines)
            Log.write("sync: \(deck) finished with status \(r.status)\(out.isEmpty ? "" : "\n" + out)")
            self.onSyncFinished?(deck, r)
            if self.rerun.remove(deck) != nil { self.schedule(deck) }
        }
    }

    func syncAll() {
        for d in decks { sync(d) }
    }
}
