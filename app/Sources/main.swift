import AppKit

// Writing to a `keydeck serve` that just died must fail with EPIPE, not kill the app.
signal(SIGPIPE, SIG_IGN)

let arguments = CommandLine.arguments
if arguments.contains("--version") {
    print("TeXKey \(AppInfo.version)")
    exit(0)
}
if arguments.contains("--selftest") {
    exit(SelfTest.run())
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
