# TeXKey developer notes

TeXKey is the macOS menu-bar app of keydeck. It provides the equation editor, the hotkey
in Keynote and the deck watcher. All Keynote and LaTeX work happens in the `keydeck` CLI,
which TeXKey runs as a subprocess. Install and usage instructions are in the root README.

## Build

```sh
scripts/build.sh [--prefix DIR] [--skip-sign]
```

The script compiles `Sources/*.swift` with `swiftc` (no SwiftPM, no Xcode project) into a
universal binary for arm64 and x86_64. It needs the Command Line Tools and macOS 26 or
later, because Keynote 16 requires macOS 26. It installs `TeXKey.app` into `DIR` (default
`~/Applications`) and signs it ad hoc unless `--skip-sign` is given. A running
TeXKey is quit before the bundle is replaced and relaunched afterwards. The version comes
from `VERSION`, and the bundle id is `io.github.mlsdpk.texkey`.

Ad-hoc signing gives each build a new code identity, so macOS may ask again for permission
to control Keynote. If keydeck reports error -1743 after a rebuild, reset the old grant.

```sh
tccutil reset AppleEvents io.github.mlsdpk.texkey
```

## Test

```sh
TEXKEY_KEYDECK=$PWD/tests/fake-keydeck.py build/TeXKey --selftest
```

The selftest covers hotkey parsing, `\textcolor` wrapping, preview scaling, protocol
parsing, the `keydeck serve` client (seq matching, crash and restart, timeouts) and the
FSEvents watcher. It runs against `tests/fake-keydeck.py`, a stand-in CLI that answers
with canned data and compiles previews with the real pdflatex. The selftest refuses to
run against the real CLI because it sends `apply`. The fake's environment variables are
listed at the top of the file. Run `build/TeXKey --version` to print the version.

## Architecture

- `KeydeckClient` keeps one `keydeck serve` process and exchanges JSON lines
  `{"seq", "cmd", ...}` with it for `selection`, `palette`, `preview` and `apply`. It
  restarts serve with backoff when it dies and runs one-shot commands such as `list` and
  `sync`.
- `AppDelegate` owns the status item and asks for the selection when the hotkey or the
  menu item fires. It then opens `EditorController` (`EditorPanel.swift`), whose state and
  pure helpers live in `EditorModel.swift`.
- `Hotkey` registers the Carbon hotkey only while Keynote (`com.apple.Keynote`) is
  frontmost.
- `Watcher` watches registered deck folders with FSEvents and runs `keydeck sync` a few
  seconds after `deck.key` changes.
- `Config` reads `~/.config/keydeck/texkey.json` and finds `keydeck` (env
  `TEXKEY_KEYDECK`, config, `~/.local/bin`, `/opt/homebrew/bin`, then `PATH`). `Log`
  writes `~/Library/Logs/keydeck/texkey.log`.
- The editor and message windows are non-activating panels. They take the keyboard
  while Keynote stays active, and they appear over full-screen Keynote.
