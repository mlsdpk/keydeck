import AppKit
import PDFKit

/// `TeXKey --selftest` with TEXKEY_KEYDECK pointing at tests/fake-keydeck.py. It refuses to
/// run without it, because the client checks send `apply`, which the real CLI would perform
/// on the open Keynote document.
enum SelfTest {
    private static var failures = 0
    private static var passes = 0
    private static var skips = 0

    private static func skip(_ name: String, _ reason: String) {
        skips += 1
        print("SKIP \(name): \(reason)")
    }

    /// Mirrors the fake: FAKE_KEYDECK_PDFLATEX, else pdflatex on the subprocess PATH.
    private static func pdflatexAvailable() -> Bool {
        let fm = FileManager.default
        let env = Config.subprocessEnvironment()
        if let p = env["FAKE_KEYDECK_PDFLATEX"] { return fm.isExecutableFile(atPath: p) }
        return (env["PATH"] ?? "").split(separator: ":").contains { fm.isExecutableFile(atPath: "\($0)/pdflatex") }
    }

    private static func check(_ name: String, _ cond: Bool, _ detail: @autoclosure () -> String = "") {
        if cond {
            passes += 1
            print("PASS \(name)")
        } else {
            failures += 1
            let d = detail()
            print("FAIL \(name)\(d.isEmpty ? "" : ": " + d)")
        }
    }

    @discardableResult
    private static func wait(_ timeout: TimeInterval, until cond: () -> Bool) -> Bool {
        let end = Date().addingTimeInterval(timeout)
        while !cond() && Date() < end {
            RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.02))
        }
        return cond()
    }

    private static func call(_ client: KeydeckClient, _ cmd: String, _ args: JSON = [:], timeout: TimeInterval = 60) -> JSON? {
        var result: JSON?
        client.send(cmd, args, timeout: timeout) { result = $0 }
        wait(timeout + 1) { result != nil }
        return result
    }

    static func run() -> Int32 {
        let env = ProcessInfo.processInfo.environment
        guard let keydeck = env["TEXKEY_KEYDECK"], keydeck.hasSuffix("fake-keydeck.py") else {
            FileHandle.standardError.write(Data("--selftest needs TEXKEY_KEYDECK=<app>/tests/fake-keydeck.py\n".utf8))
            return 2
        }
        let scratch = FileManager.default.temporaryDirectory.appendingPathComponent("texkey-selftest-\(getpid())")
        try? FileManager.default.createDirectory(at: scratch, withIntermediateDirectories: true)
        if env["TEXKEY_LOG"] == nil { setenv("TEXKEY_LOG", scratch.appendingPathComponent("texkey.log").path, 1) }
        setenv("FAKE_KEYDECK_DIR", scratch.appendingPathComponent("fake").path, 1)
        // never the user's registry, whatever the keydeck behind the client does
        setenv("KEYDECK_CONFIG_DIR", scratch.appendingPathComponent("config").path, 1)
        _ = NSApplication.shared

        testPure()
        let path = Config.load().resolveKeydeck()
        print("keydeck: \(path ?? "not found")")
        let client = KeydeckClient(path: path)
        client.start()
        testClient(client)
        testWatcher(client, scratch: scratch)
        client.stop()

        print("\(passes) passed, \(failures) failed, \(skips) skipped")
        Log.flush()
        try? FileManager.default.removeItem(at: scratch)
        return failures == 0 ? 0 : 1
    }

    private static func testPure() {
        let hk = Hotkey.parse("opt+cmd+e")
        check("hotkey parse opt+cmd+e", hk?.keyCode == 14 && hk?.display == "⌥⌘E", "\(String(describing: hk))")
        check("hotkey parse rejects no-modifier", Hotkey.parse("e") == nil)
        check("hotkey parse rejects two keys", Hotkey.parse("cmd+e+f") == nil)
        check("hotkey parse ctrl+shift+space", Hotkey.parse("ctrl+shift+space")?.keyCode == 49)

        let t = "a+b=c"
        var r = TextColorWrap.wrap(text: t, selection: NSRange(location: 0, length: 3), color: "accent")
        check("wrap palette selection", r.replacement == "\\textcolor{accent}{a+b}"
              && r.newSelection == NSRange(location: 19, length: 3), "\(r)")
        r = TextColorWrap.wrap(text: t, selection: NSRange(location: 5, length: 0), color: "accent")
        check("wrap empty selection inserts with caret inside", r.replacement == "\\textcolor{accent}{}"
              && r.newSelection == NSRange(location: 5 + 19, length: 0), "\(r)")
        r = TextColorWrap.wrap(text: t, selection: NSRange(location: 4, length: 1), color: "#1f6fb2")
        check("wrap custom hex", r.replacement == "\\textcolor[HTML]{1F6FB2}{c}"
              && r.newSelection == NSRange(location: 4 + 25, length: 1), "\(r)")

        let tv = NSTextView(frame: NSRect(x: 0, y: 0, width: 200, height: 50))
        tv.string = "x^2 + y^2"
        tv.setSelectedRange(NSRange(location: 6, length: 3))
        TextColorWrap.apply(to: tv, color: "highlight")
        check("wrap in NSTextView", tv.string == "x^2 + \\textcolor{highlight}{y^2}"
              && tv.selectedRange() == NSRange(location: 6 + 22, length: 3), tv.string)
        tv.setSelectedRange(NSRange(location: 0, length: 0))
        TextColorWrap.apply(to: tv, color: "#00FF00")
        check("insert in NSTextView with caret inside", tv.string.hasPrefix("\\textcolor[HTML]{00FF00}{}x^2")
              && tv.selectedRange() == NSRange(location: 25, length: 0), tv.string)

        // 1920-pt slide fitted to 640 px: scale 1/3. A 40-pt equation 600 pt wide -> 200 px,
        // em 13.3 px < 14 -> enlarged to 14/40.
        var s = PreviewScale.compute(placedWidth: 600, size: 40, pageWidth: 150, viewWidth: 640)
        check("preview scale enlarged to readable", s.enlarged && abs(s.pdfScale - 600 * (14.0 / 40) / 150) < 1e-9, "\(s)")
        s = PreviewScale.compute(placedWidth: 600, size: 80, pageWidth: 75, viewWidth: 640)
        check("preview scale at slide scale", !s.enlarged && !s.shrunk && abs(s.pdfScale - 600.0 / 3 / 75) < 1e-9, "\(s)")
        s = PreviewScale.compute(placedWidth: 1900, size: 200, pageWidth: 95, viewWidth: 640)
        check("preview scale shrinks to fit", s.shrunk && abs(s.pdfScale * 95 - 624) < 1e-6, "\(s)")

        check("deck list", KeydeckClient.parseDeckList(
            "{\"ok\": true, \"decks\": [{\"path\": \"/a\", \"title\": \"A\"}, {\"path\": \"/b\", \"title\": \"B\"}]}") == ["/a", "/b"])
        check("deck list: empty", KeydeckClient.parseDeckList("{\"ok\": true, \"decks\": []}") == [])
        check("deck list: rejects other shapes", KeydeckClient.parseDeckList("[\"/a\"]") == nil
              && KeydeckClient.parseDeckList("{\"ok\": false, \"error\": \"x\"}") == nil
              && KeydeckClient.parseDeckList("nope") == nil)

        let touched = Watcher.decksTouched(paths: ["/private/x/d1/deck.key", "/private/x/d2/deck.yaml",
                                                  "/private/x/d3/deck.key/Data/a.png", "/private/x/d1/deck.keyx"],
                                           watched: ["/private/x/d1": "/x/d1", "/private/x/d2": "/x/d2", "/private/x/d3": "/x/d3"])
        check("watcher maps deck.key events", touched == ["/x/d1", "/x/d3"], "\(touched)")

        check("hex roundtrip", HexColor.string(HexColor.color("#1F6FB2")!) == "#1F6FB2")

        let selEq: JSON = ["ok": true, "kind": "equation", "id": "eq-a", "deck": "/d", "body": "x", "size": 32.5,
                           "color": "accent", "mode": "inline", "target": ["slide": 2, "index": 1, "x": 1, "y": 2, "sha": "abcd1234"]]
        let st = EditorState(selection: selEq, palette: ["defaults": ["size": 40, "color": "", "mode": "display"]])
        let args = st.applyArgs
        check("apply args pass the selection target back", ((args["target"] as? JSON)?["sha"] as? String) == "abcd1234"
              && (args["id"] as? String) == "eq-a" && (args["size"] as? NSNumber)?.doubleValue == 32.5, "\(args)")
        let selNone: JSON = ["ok": true, "kind": "none", "deck": NSNull(), "body": ""]
        let st2 = EditorState(selection: selNone, palette: ["defaults": ["size": 44, "color": "muted", "mode": "text"]])
        let args2 = st2.applyArgs
        check("kind none -> target new with deck defaults", (args2["target"] as? String) == "new" && args2["id"] is NSNull
              && st2.size == 44 && st2.color == "muted" && st2.mode == "text" && args2["deck"] is NSNull, "\(args2)")
        check("protocol: equation without target is an error",
              EditorState.protocolError(selection: ["ok": true, "kind": "equation", "id": "eq-a"]) != nil)
        check("protocol: equation with target is fine", EditorState.protocolError(selection: selEq) == nil)
        check("protocol: none is fine", EditorState.protocolError(selection: selNone) == nil)

        let de = NumberFormatter(); de.numberStyle = .decimal; de.locale = Locale(identifier: "de_DE")
        let us = NumberFormatter(); us.numberStyle = .decimal; us.locale = Locale(identifier: "en_US")
        check("size parse with decimal comma", EditorState.parseSize("32,5", formatter: de) == 32.5)
        check("size parse with decimal point", EditorState.parseSize("32.5", formatter: us) == 32.5)
        check("size parse rejects zero/garbage", EditorState.parseSize("0", formatter: us) == nil
              && EditorState.parseSize("abc", formatter: us) == nil)

        MainMenu.install()
        let editMenu = NSApp.mainMenu?.items.compactMap(\.submenu).first { $0.title == "Edit" }
        let actions = Set(editMenu?.items.compactMap { $0.action.map(NSStringFromSelector) } ?? [])
        check("hidden main menu has edit actions",
              actions.isSuperset(of: ["undo:", "redo:", "cut:", "copy:", "paste:", "selectAll:"]), "\(actions)")

        // A new equation goes into the document the editor was opened on.
        let selNew: JSON = ["ok": true, "kind": "none", "deck": NSNull(), "body": "",
                            "target": ["new": true, "doc_id": "D1", "document": "/x/deck.key"]]
        let st3 = EditorState(selection: selNew, palette: [:])
        let t3 = st3.applyArgs["target"] as? JSON
        check("kind none passes its new-equation target", st3.isNew && (t3?["new"] as? Bool) == true
              && (t3?["doc_id"] as? String) == "D1", "\(String(describing: t3))")

        var st4 = EditorState(selection: selEq.merging(["previous": ["body": "y", "size": 30, "color": "", "mode": "inline"]]) { $1 },
                              palette: [:])
        check("previous version loads into the fields", st4.loadPrevious() && st4.body == "y" && st4.size == 30
              && st4.mode == "inline" && st4.id == "eq-a", "\(st4)")
        var st5 = st
        check("no previous version", !st5.loadPrevious() && st5.body == "x")
        var st6 = st4
        let saved = st6.fields
        st6.body = "typed"
        st6.size = 55
        st6.fields = saved
        check("revert undo restores every field", st6.fields == saved && st6.body == saved.body && st6.size == saved.size)
        st5.becomeNew()
        let t5 = st5.applyArgs["target"] as? JSON
        check("gone equation: next apply inserts a new one", st5.isNew && st5.id == nil
              && (t5?["new"] as? Bool) == true && st5.applyArgs["id"] is NSNull, "\(st5.applyArgs)")
        let logLine = EditorState.applyErrorLog(["ok": false, "error": "The equation changed",
                                                 "detail": ["slide": 2, "index": 1]])
        check("apply errors log keydeck's detail", logLine.contains("The equation changed")
              && logLine.contains("\"index\":1") && logLine.contains("\"slide\":2"), logLine)
        check("apply errors without detail", EditorState.applyErrorLog(["ok": false, "error": "x"]) == "apply: error x")
        check("not an equation: keydeck's reason is shown",
              EditorState.otherMessage(["kind": "other", "message": "No source for eq-1."]) == "No source for eq-1.")
        check("not an equation: generic hint without a reason",
              EditorState.otherMessage(["kind": "other", "message": NSNull()]).hasPrefix("Select a single TeXKey equation"))

        let p = PaletteEntry.parse(["palette": [["name": "accent", "hex": "#1F6FB2"], ["bad": 1]]])
        check("palette parse", p == [PaletteEntry(name: "accent", hex: "#1F6FB2")])
    }

    private static func testClient(_ client: KeydeckClient) {
        guard client.path != nil else {
            check("keydeck resolved", false, "set TEXKEY_KEYDECK")
            return
        }
        let pal = call(client, "palette", ["deck": NSNull()])
        check("serve palette", pal?.ok == true && !PaletteEntry.parse(pal ?? [:]).isEmpty, "\(String(describing: pal))")

        let sel = call(client, "selection")
        check("serve selection", sel?.ok == true && ["equation", "none", "other"].contains(sel?.string("kind") ?? ""),
              "\(String(describing: sel))")

        let good: JSON = ["deck": NSNull(), "body": "E = mc^2 + \\textcolor{accent}{x}", "size": 40, "color": "#C0392B", "mode": "display"]
        if pdflatexAvailable() {
            let prev = call(client, "preview", good)
            var pdfOK = false
            if let path = prev?.string("pdf"), let doc = PDFDocument(url: URL(fileURLWithPath: path)) { pdfOK = doc.pageCount == 1 }
            check("serve preview compiles a real PDF", prev?.ok == true && pdfOK && (prev?.double("width") ?? 0) > 0,
                  "\(String(describing: prev))")

            var bad = good
            bad["body"] = "\\undefinedmacro x"
            let err = call(client, "preview", bad)
            check("serve preview reports LaTeX errors", err?.ok == false && (err?.errorMessage ?? "").contains("Undefined"),
                  "\(String(describing: err))")
        } else {
            skip("serve preview compiles a real PDF", "pdflatex not found")
            skip("serve preview reports LaTeX errors", "pdflatex not found")
        }

        // Several previews in flight: every response carries its own seq; the editor keeps only
        // the latest, so check that seqs map one-to-one and arrive in order.
        var got: [Int: Int] = [:]
        var order: [Int] = []
        var seqs: [Int] = []
        for i in 0..<3 {
            var a = good
            a["body"] = "x_\(i)"
            let s = client.send("preview", a) { r in
                if let rs = r.int("seq") { got[rs] = (got[rs] ?? 0) + 1; order.append(rs) }
            }
            seqs.append(s)
        }
        wait(60) { got.count == 3 }
        check("seq numbers match responses", Set(got.keys) == Set(seqs) && got.values.allSatisfy { $0 == 1 } && order == seqs,
              "sent \(seqs) got \(order)")

        var applyArgs = good
        applyArgs["id"] = "eq-main"
        applyArgs["target"] = ["slide": 3, "index": 0, "x": 200, "y": 400, "sha": "1a2b3c4d"]
        let ap = call(client, "apply", applyArgs)
        check("serve apply", ap?.ok == true, "\(String(describing: ap))")
        let fakeSel = call(client, "selection")
        let selState = EditorState(selection: fakeSel ?? [:], palette: [:])
        check("selection target and previous version reach the editor",
              (selState.target as? JSON)?["doc_id"] as? String == "FAKE-DOC" && selState.previous != nil,
              "\(String(describing: fakeSel))")

        // One-shot timeout.
        let t0 = Date()
        let slow = KeydeckClient.runBlocking(path: client.path!, args: ["sleep", "20"], timeout: 1)
        check("one-shot timeout terminates the process", slow.status == -2 && Date().timeIntervalSince(t0) < 8,
              "status \(slow.status) after \(Date().timeIntervalSince(t0)) s")
        let quick = KeydeckClient.runBlocking(path: client.path!, args: ["list", "--json"], timeout: 30)
        check("one-shot collects stdout", quick.status == 0 && KeydeckClient.parseDeckList(quick.stdout) != nil, quick.stdout)

        // Crash and restart.
        let oldPid = client.pid
        let crash = call(client, "__exit", [:], timeout: 10)
        check("pending request fails when serve dies", crash?.ok == false, "\(String(describing: crash))")
        var during: JSON?
        client.send("palette", ["deck": NSNull()]) { during = $0 }
        wait(2) { during != nil }
        check("request during restart backoff fails fast without spawning",
              during?.ok == false && during?.errorMessage.contains("restarting") == true && !client.isRunning,
              "\(String(describing: during))")
        wait(10) { client.isRunning && client.pid != oldPid }
        let again = call(client, "palette", ["deck": NSNull()])
        check("serve restarts after dying", again?.ok == true && client.pid != oldPid, "\(String(describing: again))")
    }

    private static func testWatcher(_ client: KeydeckClient, scratch: URL) {
        let deck = scratch.appendingPathComponent("decks/talk")
        try? FileManager.default.createDirectory(at: deck, withIntermediateDirectories: true)
        let key = deck.appendingPathComponent("deck.key")
        FileManager.default.createFile(atPath: key.path, contents: Data("v0".utf8))
        let syncLog = scratch.appendingPathComponent("sync.log")
        setenv("FAKE_KEYDECK_DECKS", deck.path, 1)
        setenv("FAKE_KEYDECK_SYNC_LOG", syncLog.path, 1)

        let w = Watcher(client: client, debounce: 1, refreshInterval: 60)
        var finished: [String] = []
        w.onSyncFinished = { d, r in if r.status == 0 { finished.append(d) } }
        w.start()
        wait(10) { w.decks == [deck.path] }
        check("watcher loads decks from keydeck list --json", w.decks == [deck.path], "\(w.decks)")
        wait(1.0) { false } // let the FSEvents stream settle

        // Unrelated file: no sync.
        FileManager.default.createFile(atPath: deck.appendingPathComponent("notes.txt").path, contents: Data("x".utf8))
        wait(2.5) { !finished.isEmpty }
        check("watcher ignores other files", finished.isEmpty, "\(finished)")

        // Three quick saves -> one debounced sync.
        for i in 1...3 {
            try? Data("v\(i)".utf8).write(to: key)
            wait(0.2) { false }
        }
        wait(10) { !finished.isEmpty }
        wait(2.0) { false }
        let lines = (try? String(contentsOf: syncLog, encoding: .utf8))?.split(separator: "\n") ?? []
        check("deck.key change runs one debounced sync", finished == [deck.path] && lines.count == 1,
              "finished \(finished), sync log \(lines)")

        var forgot: Bool?
        w.forget(deck.path) { ok, _ in forgot = ok }
        wait(10) { forgot != nil }
        wait(5) { w.decks.isEmpty }
        check("stop watching removes the deck", forgot == true && w.decks.isEmpty, "\(w.decks)")
        w.stop()
    }
}
