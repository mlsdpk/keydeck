# deck.yaml

A deck file lists slides in order. Each slide names a layout of the deck's theme
(`keydeck status` lists them) and may fill its placeholders and add objects. After the
first build, `deck.yaml` is a mirror of `deck.key` written by `keydeck sync`.

## Plain decks

Use this form for new decks.

```yaml
version: 1
slides:
  - layout: Title & Bullets
    title: Periodic functions
    body:
      - Any periodic signal is a sum of sines and cosines
      - - the coefficients measure each frequency    # nested list = sub-bullets
    notes: Start from a square wave.
    skipped: false
    objects:
      - equation: eq-series          # equations/eq-series.tex
        x: 160
        y: 640
        size: 44                     # optional, overrides the header size
      - image: images/plot.pdf
        x: 900
        y: 300
        width: 800                   # height follows the aspect ratio
      - text: A short label
        x: 160
        y: 900
        width: 600
        size: 28
        color: accent                # palette name or #RRGGBB
```

Slide keys are `layout`, `title`, `subtitle`, `body`, `notes`, `skipped`, `objects` and
`placeholders` (text for other placeholders, by name). Coordinates are slide points from
the top left. Objects are stacked in the order listed.

## Imported decks

`keydeck import` writes `exact: true` at the top and describes every object fully, so
`keydeck build` recreates the original document. Hand edits use the same keys. Read an
imported `deck.yaml` for complete examples.

### Values

- **Colour**: palette name, `"#RRGGBB"`, `"#RRGGBBAA"`, `"p3:#RRGGBB"`, or
  `{r, g, b, a}` with channels from 0 to 1.
- **Geometry** on every object: `x`, `y`, `width`, `height`, `angle` (degrees),
  `flip: true`. Import writes positions exactly as Keynote stores them.
- **Fill**: a colour, `{gradient: ...}`, `{image: PATH}` or `none`.
- **Stroke**: `none` or `{color, width, pattern}`.
- **Shadow**, **reflection** and **opacity** (0 to 1) use the names Keynote's format uses.

### Text

`text:` is a string (one paragraph per line) or a list of paragraphs. A paragraph is a
string or a mapping.

```yaml
text:
  - Plain paragraph
  - runs:
      - "Shorter and "
      - {text: lower-energy, bold: true, color: accent}
    style: Subtitle            # a paragraph style of the theme
    align: center
    space_before: 20
    list: {style: Bullet, level: 1}
font: HelveticaNeue            # applies to every paragraph
size: 36
every_paragraph: {space_after: 12}
```

Character keys are `font` (PostScript name), `size`, `bold`, `italic`, `color`,
`underline`, `strike`, `caps`, `tracking` and `baseline`. Box keys are `padding`,
`valign`, `columns`, `shrink` and `auto_height`.

### Objects

| Object | Main keys |
|---|---|
| `text` | text, box and character keys |
| `shape` | `rect`, `rounded`, `oval` or a path string, `radius`, `fill`, `stroke`, `text` |
| `line` | `[[x1, y1], [x2, y2]]`, `curve` or `corner`, `from`/`to` anchors, `start`/`end` arrow heads |
| `image` | path, `mask`, `stroke`, `shadow`, `description` |
| `movie` | path, `poster`, `loop`, `start`, `end`, `volume` |
| `audio` | path, `loop`, `volume` |
| `group` | list of objects, optional geometry |
| `table` | `rows`, header and footer counts, sizes, merges, styles |
| `equation` | id, `x`, `y`, `size` |

An `id:` names an object for line anchors and must be unique among its siblings. An
animated GIF given as `image:` is placed as a looping movie, as Keynote does.

### Slides

- `background:` sets the slide fill.
- `title`, `subtitle`, `body` and the other placeholders take plain text or a mapping
  with `text`, geometry and style keys. `hidden: true` hides a placeholder.
- `slide_number: false` hides the slide number.
- `order:` records the stacking order when placeholders are not at their layout position.

### Tables

```yaml
- table:
    rows:
      - [Method, Time, {text: Success, bold: true}]
      - [Ours, {number: 1.5, format: number}, 0.9]
    header_rows: 1
    column_widths: [200, 120, 120]
    merges: [[0, 0, 1, 2]]        # row, column, rows, columns
    style: table-1                # a table style of the theme
  x: 200
  y: 300
  width: 440
  height: 60
```

A cell is empty (`null`), text, a number, or a mapping with `text`, `number`, `format`,
`formula`, `cell` (fill, alignment, padding) and character keys.
