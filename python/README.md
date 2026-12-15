# keydeck (Python package)

keydeck builds and edits Keynote decks from the command line, with LaTeX equations
that stay editable in Keynote. See the [project README](https://github.com/mlsdpk/keydeck#readme)
for installation and usage.

The rest of this file covers development of the `keydeck` command line tool.

## Setup

keydeck needs Python 3.13 to 3.15. The supported editable install runs from the
repository root and uses [uv](https://docs.astral.sh/uv/).

```sh
./install.sh --dev       # editable keydeck on PATH, template folder initialised
cd python
uv sync                  # creates .venv with the runtime and dev dependencies
uv run keydeck --help
```

## Tests

The pure tests need a TeX distribution with the standalone, varwidth, xcolor and
amsmath packages, plus git. They run on macOS and Linux and never start Keynote.

```sh
uv run pytest -m "not keynote"
uv run ruff check && uv run ruff format --check
```

Tests marked `keynote` drive Keynote 16 on macOS. They create, open and close only
their own documents and close them without saving. Run them on their own, with no
other keydeck process talking to Keynote. Set `KEYDECK_TEST_DIR` to keep their decks
in a folder of your choice instead of a pytest temporary folder.

```sh
uv run pytest -m keynote
```

Every test points `KEYDECK_CONFIG_DIR`, `KEYDECK_TEMPLATE_DIR` and `KEYDECK_CACHE_DIR`
at a temporary folder, so your own config, template and decks are never touched.

## Modules

All modules live in `src/keydeck/`.

- `cli.py` parses arguments and prints results as text or JSON.
- `deck.py` finds decks and handles config, the template folder, the registry, the
  deck lock and git commits.
- `deckyaml.py` loads, validates and writes the `deck.yaml` mirror.
- `latex.py` compiles equation sources, measures their baseline and reads and writes
  PDF metadata and the image description tag.
- `equations.py` manages the equation files and index of one deck or loose document.
- `build.py` turns `deck.yaml` into a `.keyx` file from the base theme, without
  Keynote.
- `keynote.py` is the only module that talks to Keynote, through AppleScript.
- `ops.py` implements the commands that edit the open deck.
- `sync.py` mirrors a saved `deck.key` back into the deck folder and commits.
- `serve.py` is the JSON-lines server used by the TeXKey app.
- `doctor.py` checks the tools and permissions keydeck needs.
