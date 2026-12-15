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

Write a deck as plain files, build a real Keynote document, and keep editing it in Keynote.

- **`keydeck`** builds and edits Keynote decks from a YAML file and keeps each deck in a git-tracked folder.
- **TeXKey** is a menu-bar app. Select an equation in Keynote and press ⌥⌘E to edit its LaTeX.

## Install

You need macOS 26, Keynote 16, [uv](https://docs.astral.sh/uv/), the Xcode Command Line Tools and a TeX distribution such as [MacTeX](https://www.tug.org/mactex/).

```sh
git clone https://github.com/mlsdpk/keydeck.git
cd keydeck
./install.sh
open ~/Applications/TeXKey.app     # allow it to control Keynote when asked
```

Run `keydeck doctor` to check the setup.

## Quick start

```sh
keydeck new fourier --title "Fourier series"
cd fourier
```

Write the slides in `deck.yaml` and each equation in `equations/`.

```yaml
slides:
  - layout: Title
    title: Fourier series
  - layout: Title & Bullets
    title: Periodic functions
    body:
      - Any periodic signal is a sum of sines and cosines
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
```

After the first build, edit the deck in Keynote. Each save is synced back to the folder and committed.

To start from a deck you already have, export it from Keynote with File > Export To > Keynote X, then run `keydeck import talk.keyx talk`.

## Equations

Select an equation in Keynote and press ⌥⌘E. TeXKey opens its LaTeX with a live preview and controls for size, colour and mode. Apply replaces the equation in place, and Revert to Previous loads the version before your last edit.

| Header field | Values | Default |
|---|---|---|
| `size` | font size in points | `40` |
| `color` | palette name, `#RRGGBB` or empty | black |
| `mode` | `display`, `inline` or `text` | `display` |

## Commands

| Command | Description |
|---|---|
| `keydeck new NAME` | Create a deck folder |
| `keydeck build` | Build `deck.key` from `deck.yaml` |
| `keydeck import FILE.keyx NAME` | Create a deck folder from a Keynote export |
| `keydeck sync` | Mirror the open deck into the folder and commit |
| `keydeck render` | Export slide previews as PNG |
| `keydeck slide`, `image`, `eq` | Edit slides, images and equations in the open deck |
| `keydeck list`, `watch`, `forget` | Manage the decks TeXKey watches |
| `keydeck doctor` | Check the installation |

Run `keydeck COMMAND --help` for the options of each command.

## Claude Code

The installer adds a Claude Code skill. Ask Claude Code to start or change a talk, and it writes, builds and checks the slides with `keydeck`.

## Limitations

- Commands that change a deck need the deck open in Keynote.
- Transitions and builds are not supported.
- Updating an equation moves it to the top of the slide and removes its builds.

## Uninstall

Run `./uninstall.sh`. Your decks and template are kept.

## License

[MIT](LICENSE)
