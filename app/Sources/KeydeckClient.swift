import Foundation

typealias JSON = [String: Any]

/// One long-running `keydeck serve` (JSON lines, `{"seq", "cmd", ...}` answered by
/// `{"seq", ...}`) plus one-shot `keydeck` runs. Use from the main thread only; callbacks
/// arrive on the main thread.
final class KeydeckClient {
    let path: String?

    private var process: Process?
    private var stdinHandle: FileHandle?
    private var buffer = Data()
    private var nextSeq = 1
    private var pending: [Int: (JSON) -> Void] = [:]
    private var startedAt = Date.distantPast
    private var restartDelay: TimeInterval = 1
    private var restartScheduled = false
    private var stopped = false

    init(path: String?) {
        self.path = path
    }

    var isRunning: Bool { process?.isRunning ?? false }
    var pid: Int32? { process?.processIdentifier }


    func start() {
        guard process == nil, !stopped else { return }
        guard let path else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = ["serve"]
        p.environment = Config.subprocessEnvironment()
        let inPipe = Pipe(), outPipe = Pipe(), errPipe = Pipe()
        p.standardInput = inPipe
        p.standardOutput = outPipe
        p.standardError = errPipe
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            DispatchQueue.main.async { self?.received(data, from: p) }
        }
        errPipe.fileHandleForReading.readabilityHandler = { h in
            let data = h.availableData
            guard !data.isEmpty, let s = String(data: data, encoding: .utf8) else { return }
            for line in s.split(separator: "\n") { Log.write("serve stderr: \(line)") }
        }
        p.terminationHandler = { [weak self] proc in
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            // Keep serve's last responses. The main queue is serial, so this chunk is handled
            // after the ones the readability handler already queued.
            let rest = KeydeckClient.drain(outPipe.fileHandleForReading)
            try? outPipe.fileHandleForReading.close()
            try? errPipe.fileHandleForReading.close()
            DispatchQueue.main.async {
                self?.received(rest, from: proc)
                self?.terminated(proc)
            }
        }
        do {
            try p.run()
        } catch {
            Log.write("serve: cannot launch \(path): \(error.localizedDescription)")
            failAll("cannot launch keydeck at \(path): \(error.localizedDescription)")
            scheduleRestart()
            return
        }
        process = p
        stdinHandle = inPipe.fileHandleForWriting
        buffer = Data()
        startedAt = Date()
        Log.write("serve: started \(path) serve (pid \(p.processIdentifier))")
    }

    func stop() {
        stopped = true
        if let p = process, p.isRunning { p.terminate() }
        try? stdinHandle?.close()
        process = nil
        stdinHandle = nil
    }

    /// Returns the request's seq. Timeouts and a dying serve complete with `ok: false`.
    @discardableResult
    func send(_ cmd: String, _ args: JSON = [:], timeout: TimeInterval? = 60,
              completion: @escaping (JSON) -> Void) -> Int {
        let seq = nextSeq
        nextSeq += 1
        guard path != nil else {
            DispatchQueue.main.async {
                completion(["ok": false, "seq": seq, "error": "keydeck not found. Set \"keydeck\" in \(Config.fileURL.path)."])
            }
            return seq
        }
        if process == nil {
            if restartScheduled {
                // Respawning here would bypass the backoff for a serve that keeps crashing.
                DispatchQueue.main.async {
                    completion(["ok": false, "seq": seq, "error": "keydeck serve exited and is restarting; try again in a moment (see the log)"])
                }
                return seq
            }
            start()
        }
        guard let handle = stdinHandle else {
            DispatchQueue.main.async { completion(["ok": false, "seq": seq, "error": "keydeck serve is not running"]) }
            return seq
        }
        var req = args
        req["seq"] = seq
        req["cmd"] = cmd
        guard var data = try? JSONSerialization.data(withJSONObject: req, options: [.sortedKeys]) else {
            DispatchQueue.main.async { completion(["ok": false, "seq": seq, "error": "cannot encode request"]) }
            return seq
        }
        data.append(0x0A)
        pending[seq] = completion
        do {
            try handle.write(contentsOf: data)
        } catch {
            pending[seq] = nil
            DispatchQueue.main.async { completion(["ok": false, "seq": seq, "error": "keydeck serve write failed: \(error.localizedDescription)"]) }
            return seq
        }
        guard let timeout else { return seq }
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout) { [weak self] in
            guard let self, let cb = self.pending.removeValue(forKey: seq) else { return }
            Log.write("serve: seq \(seq) (\(cmd)) timed out after \(Int(timeout)) s")
            cb(["ok": false, "seq": seq, "error": "keydeck did not answer within \(Int(timeout)) s"])
        }
        return seq
    }

    private func received(_ data: Data, from p: Process) {
        guard p === process, !data.isEmpty else { return }
        buffer.append(data)
        while let nl = buffer.firstIndex(of: 0x0A) {
            let line = buffer.subdata(in: buffer.startIndex..<nl)
            buffer.removeSubrange(buffer.startIndex...nl)
            handleLine(line)
        }
    }

    private func handleLine(_ line: Data) {
        guard !line.allSatisfy({ $0 == 0x20 || $0 == 0x0D }) else { return }
        guard let obj = (try? JSONSerialization.jsonObject(with: line)) as? JSON else {
            Log.write("serve: non-JSON output: \(String(data: line, encoding: .utf8) ?? "<binary>")")
            return
        }
        guard let seq = (obj["seq"] as? NSNumber)?.intValue else {
            Log.write("serve: response without seq: \(String(data: line, encoding: .utf8) ?? "")")
            return
        }
        pending.removeValue(forKey: seq)?(obj)
    }

    private func terminated(_ p: Process) {
        guard p === process else { return }
        Log.write("serve: exited with status \(p.terminationStatus)")
        if !buffer.isEmpty {
            let line = buffer
            buffer = Data()
            handleLine(line)
        }
        process = nil
        try? stdinHandle?.close()
        stdinHandle = nil
        failAll("keydeck serve exited (status \(p.terminationStatus)); see the log")
        scheduleRestart()
    }

    private func failAll(_ message: String) {
        let cbs = pending
        pending.removeAll()
        for (seq, cb) in cbs.sorted(by: { $0.key < $1.key }) {
            cb(["ok": false, "seq": seq, "error": message])
        }
    }

    /// Backoff doubles from 1 s to 60 s and resets once a serve has lived for 30 s.
    private func scheduleRestart() {
        guard !stopped, !restartScheduled else { return }
        if Date().timeIntervalSince(startedAt) > 30 { restartDelay = 1 }
        let delay = restartDelay
        restartDelay = min(restartDelay * 2, 60)
        restartScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self else { return }
            self.restartScheduled = false
            if self.process == nil { self.start() }
        }
    }


    struct Result {
        var status: Int32
        var stdout: String
        var stderr: String
    }

    func runOnce(_ args: [String], timeout: TimeInterval = 300, completion: @escaping (Result) -> Void) {
        guard let path else {
            completion(Result(status: -1, stdout: "", stderr: "keydeck not found"))
            return
        }
        DispatchQueue.global(qos: .utility).async {
            let r = KeydeckClient.runBlocking(path: path, args: args, timeout: timeout)
            DispatchQueue.main.async { completion(r) }
        }
    }

    static func runBlocking(path: String, args: [String], timeout: TimeInterval) -> Result {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        p.environment = Config.subprocessEnvironment()
        let outPipe = Pipe(), errPipe = Pipe()
        p.standardOutput = outPipe
        p.standardError = errPipe
        p.standardInput = FileHandle.nullDevice
        let lock = NSLock()
        var out = Data(), err = Data()
        func collect(_ h: FileHandle, _ append: @escaping (Data) -> Void) {
            h.readabilityHandler = { h in
                let d = h.availableData
                if d.isEmpty { h.readabilityHandler = nil; return }
                lock.lock(); append(d); lock.unlock()
            }
        }
        collect(outPipe.fileHandleForReading) { out.append($0) }
        collect(errPipe.fileHandleForReading) { err.append($0) }
        let done = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in done.signal() }
        do { try p.run() } catch {
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            return Result(status: -1, stdout: "", stderr: "cannot launch \(path): \(error.localizedDescription)")
        }
        var timedOut = false
        if done.wait(timeout: .now() + timeout) == .timedOut {
            timedOut = true
            p.terminate()
            _ = done.wait(timeout: .now() + 5)
        }
        outPipe.fileHandleForReading.readabilityHandler = nil
        errPipe.fileHandleForReading.readabilityHandler = nil
        if !timedOut {
            let restOut = KeydeckClient.drain(outPipe.fileHandleForReading)
            let restErr = KeydeckClient.drain(errPipe.fileHandleForReading)
            lock.lock(); out.append(restOut); err.append(restErr); lock.unlock()
        }
        try? outPipe.fileHandleForReading.close()
        try? errPipe.fileHandleForReading.close()
        lock.lock()
        defer { lock.unlock() }
        if timedOut {
            return Result(status: -2, stdout: String(decoding: out, as: UTF8.self),
                          stderr: String(decoding: err, as: UTF8.self) + "timed out after \(Int(timeout)) s")
        }
        return Result(status: p.terminationStatus, stdout: String(decoding: out, as: UTF8.self),
                      stderr: String(decoding: err, as: UTF8.self))
    }

    /// Non-blocking, because a grandchild process may still hold the write end open and
    /// readDataToEndOfFile would then hang.
    static func drain(_ h: FileHandle) -> Data {
        let fd = h.fileDescriptor
        let flags = fcntl(fd, F_GETFL)
        _ = fcntl(fd, F_SETFL, flags | O_NONBLOCK)
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = read(fd, &buf, buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
        }
        return data
    }

    /// `keydeck list --json` prints `{"ok": true, "decks": [{"path": ..., "title": ...}]}`.
    static func parseDeckList(_ text: String) -> [String]? {
        guard let data = text.data(using: .utf8),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? JSON, obj.ok,
              let decks = obj["decks"] as? [JSON] else { return nil }
        return decks.compactMap { $0.string("path") }
    }
}

extension Dictionary where Key == String, Value == Any {
    var ok: Bool { (self["ok"] as? Bool) ?? false }
    var errorMessage: String { (self["error"] as? String) ?? "unknown error" }
    func string(_ k: String) -> String? { self[k] as? String }
    func double(_ k: String) -> Double? { (self[k] as? NSNumber)?.doubleValue }
    func int(_ k: String) -> Int? { (self[k] as? NSNumber)?.intValue }
}
