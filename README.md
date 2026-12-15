<div align="center">

# keydeck

**Keynote decks from the command line, with LaTeX equations you can edit in place.**

[![CI](https://github.com/mlsdpk/keydeck/actions/workflows/ci.yml/badge.svg)](https://github.com/mlsdpk/keydeck/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
![macOS 26+](https://img.shields.io/badge/macOS-26%2B-111111?style=flat-square&logo=apple&logoColor=white)
![Keynote 16](https://img.shields.io/badge/Keynote-16-0A84FF?style=flat-square)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![LaTeX](https://img.shields.io/badge/LaTeX-equations-008080?style=flat-square&logo=latex&logoColor=white)
![Claude Code skill](https://img.shields.io/badge/Claude%20Code-skill-D97757?style=flat-square&logo=claude&logoColor=white)

[Install](#install) · [Quick start](#quick-start) · [Equations](#equations) · [Commands](#commands) · [Claude Code](#claude-code)

<img src="docs/demo.gif" alt="keydeck builds a Keynote deck from YAML, then TeXKey edits an equation in place" width="860">

</div>

keydeck writes real Keynote documents from a short YAML file and keeps every equation
editable as LaTeX.
You, or an AI assistant such as Claude Code, draft the deck as plain files, and the
finished slides stay in Keynote for manual editing.

- **`keydeck`** is a command-line tool that creates deck folders, builds and edits Keynote
  documents, compiles equations with your own preamble, and mirrors each saved deck back
  to plain files with git history.
- **TeXKey** is a menu-bar app.
  Select an equation in Keynote, press ⌥⌘E, and edit its LaTeX with a live preview and
  size, colour and mode controls.

Equations are vector PDF images that store their own LaTeX source, so they stay editable
after you copy them to another deck.

## Install

You need macOS 26 or later, Keynote 16 from the App Store (no subscription),
[uv](https://docs.astral.sh/uv/), the Xcode Command Line Tools, and a TeX distribution
with `pdflatex`, such as [MacTeX](https://www.tug.org/mactex/).

```sh
# prerequisites (skip what you already have)
brew install uv
brew install --cask mactex-no-gui
xcode-select --install

git clone https://github.com/mlsdpk/keydeck.git
cd keydeck
./install.sh
open ~/Applications/TeXKey.app     # allow it to control Keynote when macOS asks
```

The installer puts `keydeck` in `~/.local/bin`, builds `~/Applications/TeXKey.app`,
creates the template folder, and installs the Claude Code skill when `~/.claude` exists.
Run `./install.sh --help` for options such as `--login-item`, and `keydeck doctor` to
check the installation.
If `keydeck` is not found, run `uv tool update-shell` and open a new terminal.

New decks use Apple's Tidal sample theme by default.
To use your own theme, open a deck with that look in Keynote, choose
File > Export To > Keynote Interchange, and register the exported file.

```sh
keydeck template set-base ~/Downloads/MyTheme.keyx
```

## Quick start

```sh
keydeck new fourier --title "Fourier series"
cd fourier
```

Describe the slides in `deck.yaml`, with one file per equation.
A list nested inside `body` becomes sub-bullets.

```yaml
slides:
  - layout: Title
    title: Fourier series
    subtitle: Seminar, week 3
  - layout: Title & Bullets
    title: Periodic functions
    body:
      - Any periodic signal is a sum of sines and cosines
      - - the coefficients measure each frequency
    notes: Start from a square wave.
    objects:
      - equation: eq-series
        x: 160
        y: 640
```

```latex
% equations/eq-series.tex
% texkey: size=44 color=accent mode=display
f(x) = \frac{a_0}{2} + \sum_{n=1}^{\infty} \left(a_n \cos nx + b_n \sin nx\right)
```

```sh
keydeck build      # creates deck.key and opens it in Keynote
keydeck render     # writes renders/slide-001.png, ...
```

From here on, edit the deck in Keynote as usual.
Each time you save, TeXKey runs `keydeck sync`, which updates the folder and commits the
change.

## Deck folder

```
fourier/
├── keydeck.toml    deck settings, equation defaults and colour palette
├── deck.key        the Keynote document
├── deck.yaml       slide content, a read-only mirror after the first build
├── CLAUDE.md       notes on the talk for Claude Code
├── preamble.tex    LaTeX packages and macros for the equations
├── equations/      one .tex source and one compiled .pdf per equation
├── images/         images used in the deck
└── renders/        slide previews from keydeck render
```

After the first build, `deck.key` is the source of truth, and `keydeck sync` rewrites
`deck.yaml`, `images/` and `equations/` from it.
Syncs within ten minutes of each other are combined into one commit.

## Equations

An equation file starts with a header line followed by the LaTeX body.

| Field | Values | Default |
|---|---|---|
| `size` | Font size in slide points. Size 40 matches 40 pt text. | `40` |
| `color` | A palette name from `keydeck.toml`, `#RRGGBB`, or empty | empty (black) |
| `mode` | `display`, `inline`, or `text` for environments such as `align*` | `display` |

In TeXKey, the colour buttons wrap the selected LaTeX in `\textcolor{name}{...}`, and the
colour menu sets the colour of the whole equation.
An edited equation keeps its left edge and baseline on the slide, and its size follows
the image when it was resized in Keynote.
Revert to Previous loads the version from before the last edit into the editor, and
Apply places it.
Cmd-Z in the editor brings back the text, size, colour and mode it replaced.
The button is available once an equation has been edited at least once, including
equations that `keydeck build` or `keydeck import` placed.
Undo in Keynote takes back an edit in several steps; every step leaves an equation that
TeXKey can still open, and the next Apply restores its description.
When Undo brings back an earlier version and no copy shows a later one, the slide wins
over the version keydeck last wrote to the `.tex` file.
The editor shows that version, and sync and `keydeck eq refresh` make it the deck's source.
A `.tex` file edited directly (by hand, by Claude, or by a git checkout, also back to an
earlier version) wins over the slide until you run `keydeck eq refresh`, which places it.

## Commands

| Command | Description |
|---|---|
| `keydeck new NAME` | Create a deck folder from the template |
| `keydeck build` | Build `deck.key` from `deck.yaml` |
| `keydeck open` | Open `deck.key` in Keynote |
| `keydeck sync` | Mirror the open deck into the folder and commit |
| `keydeck render [--slides 1,3-5]` | Export slide previews as PNG |
| `keydeck status` | Summarize the deck, its layouts and its equations |
| `keydeck list` | List the decks that TeXKey watches |
| `keydeck watch DIR` / `keydeck forget DIR` | Add a deck to, or remove it from, the decks TeXKey watches |
| `keydeck forget --temp` / `--missing` | Stop watching decks in temporary folders, or decks whose folder is gone |
| `keydeck slide add\|set\|move\|delete` | Edit slides in the open deck |
| `keydeck image add PATH --slide N` | Place an image |
| `keydeck eq new\|set\|refresh\|list` | Create and update equations |
| `keydeck template init\|path\|set-base` | Manage the template folder |
| `keydeck doctor` | Check Keynote, LaTeX, git, the template and permissions |

Every command accepts `--deck DIR` and `--json`, and `keydeck COMMAND --help` lists its
options.

## Configuration

Each deck has a `keydeck.toml`.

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

New decks copy `keydeck.toml`, `preamble.tex` and `CLAUDE.md` from the template folder,
`~/.config/keydeck/template` by default.
Edit those files to change the defaults of future decks.
To keep the template elsewhere, set `template = "~/path/to/template"` in
`~/.config/keydeck/config.toml` and run `keydeck template init`.

## Claude Code

The installer adds a skill that teaches Claude Code the keydeck workflow.
Ask Claude Code to start a talk, and it creates the folder, writes `deck.yaml` and the
equations, builds the deck and checks the rendered slides.
In a later session, Claude Code reads `deck.yaml`, the renders and the git log to see what
you changed in Keynote, then edits the open deck with `keydeck` commands.

## Limitations

- Commands that edit a deck need it open in Keynote, because keydeck controls Keynote
  through AppleScript.
- Updating an equation moves it to the top of the slide's stacking order and removes its
  builds.
- Only `keydeck build` creates nested bullet lists.
- Equations inside groups cannot be edited until you ungroup them.
- keydeck does not create charts, tables, transitions or builds.

## Uninstall

`./uninstall.sh` removes the command, the app and the skill, and keeps your decks and
template.

## License

[MIT](LICENSE)
