# Architecture

keydeck has two programs.
The Python package in `python/` holds all logic, including deck folders, the `.keyx`
builder, Keynote automation, LaTeX compilation and sync.
The Swift app in `app/` holds only the user interface, which consists of the hotkey, the
equation editor and the file watcher, and calls the Python CLI for everything else.

## Talking to Keynote

keydeck addresses Keynote 16 by its bundle identifier, `com.apple.Keynote`, because older
Keynote versions may be installed under the same name.
Keynote offers two programmatic routes, and keydeck uses both.

- **Keynote Interchange Format (`.keyx`).** Apple's documented JSON format, written with
  Apple's [creator-studio-doc-format](https://github.com/apple/creator-studio-doc-format)
  library. `keydeck build` writes a `.keyx` from `deck.yaml`, opens it in Keynote and
  saves it as `deck.key`. A `.keyx` contains slide layouts only when it was exported from
  Keynote, so every deck keeps a base theme exported by the user in `.keydeck/base.keyx`.
- **AppleScript.** Every edit of an open deck, and every query for sync, goes through
  AppleScript in `keynote.py`. AppleScript cannot export `.keyx`, so sync queries the open
  document object by object, with one Apple event per property across the whole deck.
  Scripts are fixed source text, and all user data travels as arguments or JSON.

Keynote's built-in MCP server requires a paid subscription, so keydeck does not use it.

## Equations

An equation is a PDF image on the slide.
Its accessibility description holds a tag line, `texkey:<id> sha=<hash>`, followed by a
copy of the LaTeX source, and the PDF metadata holds the same source.
The file `equations/<id>.tex` is the canonical source.
Comparing the description's hash with the file and with `equations/.index.json`, which
records every version placed in the deck, classifies each equation image as in sync,
stale (the file changed), missing (the file is absent), or foreign (pasted from another
deck).
A foreign equation receives a new id instead of overwriting the deck's own file.

The compiler wraps the body in a `standalone` document at 10 pt with the deck's palette
and `preamble.tex`, and measures the depth below the baseline.
An equation of size S is placed at S/10 times its natural size, so equations of equal
size match each other and text of the same point size.
Replacing an equation keeps its left edge and its baseline.
AppleScript cannot change an image's file or its stacking order, so a replaced equation
is a new image on top of the slide and loses its builds.

## Sync

TeXKey watches registered deck folders with FSEvents.
When `deck.key` changes, it waits until the file stops changing and runs `keydeck sync`.
Sync takes the deck lock, queries the open document, rewrites `deck.yaml`, extracts new
images from the `deck.key` archive, restores missing equation sources, and commits.
A sync commit made within ten minutes of the previous one, and not yet on any remote
branch, is amended instead of added.

All commands that touch a deck hold an exclusive `flock` on `.keydeck/lock`.
The app's requests time out on a busy deck instead of waiting, so the editor stays
responsive.

## The app protocol

TeXKey keeps one `keydeck serve` process running and exchanges JSON lines with it.
Each request has a sequence number, `{"seq": 7, "cmd": "preview", ...}`, and each
response echoes it.
Previews run on a separate worker from Keynote requests, and the app drops any preview
response older than the latest request.

| Command | Request fields | Response |
|---|---|---|
| `palette` | `deck` | palette entries and equation defaults |
| `selection` | none | the selected equation, its source and settings, and a `target` describing the image |
| `preview` | `deck`, `body`, `size`, `color`, `mode` | a PDF path and the placed size, or a LaTeX error with its line |
| `apply` | the preview fields, `id`, `target` | the equation id and slide |

`apply` checks the image described by `target` again and refuses with `selection changed`
if the user selected something else in the meantime.
Each command is also available as `keydeck eq <command> --json` for debugging.

## Tests

`pytest -m "not keynote"` runs the tests that need neither Keynote nor macOS, and CI runs
them on Linux.
`pytest -m keynote` controls Keynote 16 with scratch documents.
`TeXKey --selftest` checks the app against `app/tests/fake-keydeck.py`.
