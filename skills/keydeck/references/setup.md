# Setup and troubleshooting

## Deck folder

```
talk/
├── keydeck.toml    deck settings, equation defaults and colour palette
├── deck.key        the Keynote document
├── deck.yaml       slide content, a mirror of deck.key after the first build
├── CLAUDE.md       notes on the talk
├── preamble.tex    LaTeX packages and macros
├── equations/      one .tex source per equation, with version history
├── images/         images and PDFs used in the deck
├── media/          movies, GIFs and audio (imported decks)
└── renders/        slide previews from keydeck render
```

Each save in Keynote triggers `keydeck sync`, which mirrors the deck into the folder and
commits. Sync commits within 10 minutes of each other are combined into one commit until
the deck is pushed.

## keydeck.toml

```toml
[equations]
size = 40
color = ""
mode = "display"
engine = "pdflatex"   # or lualatex, xelatex

[palette]
accent = "#1F6FB2"
highlight = "#C0392B"
muted = "#7F8C8D"
```

## Template and theme

New decks copy `keydeck.toml`, `preamble.tex` and `CLAUDE.md` from the template folder,
`~/.config/keydeck/template` by default. Edit those files to change the defaults of future
decks. To keep the template elsewhere, set `template = "PATH"` in
`~/.config/keydeck/config.toml` and run `keydeck template init`.

New decks use Apple's Tidal theme. To use another theme, the user opens a deck with that
look in Keynote, exports it with File > Export To > Keynote X, and runs
`keydeck template set-base FILE.keyx`.

## Watched decks

TeXKey syncs the decks it watches when the user saves them in Keynote.

| Command | Effect |
|---|---|
| `keydeck list` | List the watched decks |
| `keydeck watch DIR` | Start watching a deck |
| `keydeck forget DIR` | Stop watching a deck |
| `keydeck forget --temp` | Stop watching decks in temporary folders |
| `keydeck forget --missing` | Stop watching decks whose folder is gone |

The TeXKey menu also lists the watched decks, with Stop Watching for each.

## Installation

`./install.sh` installs `keydeck` in `~/.local/bin`, `TeXKey.app` in `~/Applications`,
and this skill. Options are `--login-item` (start TeXKey at login), `--no-app`,
`--no-skill` and `--dev` (editable install). `./uninstall.sh` removes them and keeps
decks and the template.

## Troubleshooting

- Run `keydeck doctor` first. It checks Keynote, LaTeX, git, the template, the watched
  decks and permissions.
- `keydeck` not found: run `uv tool update-shell` and open a new terminal.
- Error -1743: macOS denied control of Keynote. Run
  `tccutil reset AppleEvents io.github.mlsdpk.texkey`, open TeXKey, and allow access.
- After updating keydeck, quit and reopen TeXKey so it loads the new version.
- A build that cannot reach Keynote stops with a clear error. Ask the user to switch to
  Keynote, close any open dialog, and run the build again.
