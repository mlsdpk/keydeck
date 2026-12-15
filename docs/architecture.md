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
reverted (the file holds the version keydeck last wrote, recorded in
`equations/.history/written.json`, and the slide shows an earlier placed version, after
Undo in Keynote), stale (any other difference: the file was edited by hand), missing (the
file is absent), or foreign (a version the deck never placed under that id, pasted from
another deck).
A foreign equation receives a new id instead of overwriting the deck's own file, also
when keydeck has no source for it.
After the first build, `deck.key` wins over keydeck's own last write.
When every copy of an id, inside groups too, shows the same earlier version, sync and
`keydeck eq refresh` write that version to the `.tex` file instead of placing the undone
edit again.
A hand edit of the `.tex` file wins over the slide until `keydeck eq refresh` places it.
A pasted copy without a description whose source keydeck has never seen is not adopted.
Sync mirrors it as a plain image and leaves it untouched, and the editor explains why it
cannot open it.

The PDF an equation is placed from is named `<id>.<sha>.texkey.pdf`, and Keynote reports
that name as the image's file name, keeps it through save and reopen, and carries it with
copies.
Keynote records each property of a new image as a separate undo step, so Undo and Redo
can leave an image without its description, at its natural size, or next to the old
version it replaced.
In each of these states the file name still names the equation and its version.
Every placed version's source is kept in `equations/.history/<id>.<sha>.tex` and, by
hash, in keydeck's cache folder, so such an image opens in the editor and the next apply
writes its description again.
Apply records the version it is about to place before calling Keynote.
A definite failure takes the record back; a time-out keeps it, since Keynote may still
place the image, which then counts as this deck's own version.
Each apply also appends the edit (id, version before, version after) to
`equations/.history/edits.json`.
Revert to Previous offers the version that the last edit to the version on the slide
replaced; a revert is an edit too, so reverting twice returns to where it started.

Apply edits the image the editor was opened on.
It finds the image by slide, index, file name and tag line, and when the image has moved,
by its id and version; the image selected in Keynote only breaks ties.
When the id has another copy anywhere in the document, inside groups too, the edit gets
a new id (copy-on-write).
keydeck reads the images inside groups with a few bulk Apple events per nesting level,
up to six levels.
When groups nest deeper or the read fails, it logs this and treats every equation as
possibly duplicated, so apply copies on write and sync adopts nothing.
A copy counts under the id of its description, and under the id of its file name only
when it has no description.
Keynote stores identical image data once and reports the first name it saw for it, so
the PDF metadata carries the id and the source, which keeps the bytes of different ids
and versions apart.
A valid description takes precedence over the file name.

The compiler wraps the body in a `standalone` document at 10 pt with the deck's palette
and `preamble.tex`, and measures the depth below the baseline.
An equation of size S is placed at S/10 times its natural size, so equations of equal
size match each other and text of the same point size.
Replacing an equation keeps its left edge and its baseline.
AppleScript cannot change an image's file or its stacking order, so a replaced equation
is a new image on top of the slide and loses its builds.

## Sync

TeXKey watches the deck folders listed in `~/.config/keydeck/decks.json` with FSEvents.
`keydeck new` and `keydeck import` add a deck unless it is in a temporary folder, and
`keydeck watch DIR` adds one explicitly.
Changes to the list take a lock (on file systems without locks, the write is still
atomic), and reading it never writes it.
`keydeck import --force` swaps the deck folder while holding that lock.
A deck leaves the list on the next change only when its folder is gone and the folder
that held it still exists; a missing `keydeck.toml`, a renamed parent folder or a volume
that is not mounted keeps it.
`keydeck forget DIR`, `keydeck forget --missing`, `keydeck forget --temp` and Stop
Watching in the TeXKey menu remove decks.
When `deck.key` changes, it waits until the file stops changing and runs `keydeck sync`.
Sync takes the deck lock, queries the open document, rewrites `deck.yaml`, extracts new
images from the `deck.key` archive, restores missing equation sources, and commits.
A sync commit made within ten minutes of the previous one, and not yet on any remote
branch, is amended instead of added.

All commands that touch a deck hold an exclusive `flock` on `.keydeck/lock`.
The equation index and history files have their own `.lock` files, which the deck's
`.gitignore` and sync's staging both leave out of git.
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
| `selection` | none | the selected equation, its source and settings, the previous version, and a `target` describing the image (or, with nothing selected, the document) |
| `preview` | `deck`, `body`, `size`, `color`, `mode` | a PDF path and the placed size, or a LaTeX error with its line |
| `apply` | the preview fields, `id`, `target` | the equation id and slide |

`apply` edits the equation the editor was opened on, whatever is selected at the time.
In the common case one script checks that the image at the target's slide and index still
has the target's file name and description, checks that no other image uses the id, and
replaces it, keeping its left edge, baseline, rotation, opacity and lock.
When the image has moved in the z-order, was replaced, or shares its id, apply reads the
document, finds the equation by id and version, and gives the edited copy a new id when
the id is used more than once.
When the equation is gone, apply answers `gone`, and the editor's next Apply places the
edit as a new equation in the same document.
Apply reuses the PDF the live preview compiled from the same source.
Each command is also available as `keydeck eq <command> --json` for debugging.

## Tests

`pytest -m "not keynote"` runs the tests that need neither Keynote nor macOS, and CI runs
them on Linux.
`pytest -m keynote` controls Keynote 16 with scratch documents.
`TeXKey --selftest` checks the app against `app/tests/fake-keydeck.py`.
