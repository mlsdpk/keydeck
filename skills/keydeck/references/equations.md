# Equations

An equation is a vector PDF image on a slide. Its source lives in `equations/<id>.tex`.
The image also stores a copy of the source in its description, so it stays editable
after it is copied to another deck.

## Source file

The first line is the header, followed by the LaTeX body.

```latex
% texkey: size=40 color=accent mode=display
E = mc^2
```

| Field | Values | Default |
|---|---|---|
| `size` | font size in slide points, 40 matches 40 pt text | `40` |
| `color` | palette name from `keydeck.toml`, `#RRGGBB`, or empty for black | empty |
| `mode` | `display`, `inline`, or `text` for environments such as `align*` | `display` |

Macros and packages go in the deck's `preamble.tex`. Palette colours are defined under
`[palette]` in `keydeck.toml`.

## Commands

| Command | Effect |
|---|---|
| `keydeck eq new` | Place a new equation on a slide |
| `keydeck eq set ID` | Change an equation and replace it on every slide |
| `keydeck eq refresh [ID]` | Recompile edited `.tex` files and replace their images |
| `keydeck eq list` | List the deck's equations and their state |

## TeXKey

The user selects an equation in Keynote and presses ⌥⌘E.

- The editor shows the LaTeX, a live preview, and size, colour and mode controls.
- The colour buttons wrap the selected text in `\textcolor{name}{...}`. The colour menu
  sets the colour of the whole equation.
- Apply replaces the equation where it was opened. It keeps the left edge and the
  baseline, and keeps the size when the image was resized in Keynote.
- Revert to Previous loads the version before the last edit into the editor. Apply
  places it, and Cmd-Z in the editor restores the text, size, colour and mode.
- With nothing selected, ⌥⌘E creates a new equation on the current slide.

## Undo in Keynote

Keynote takes back an Apply in several Cmd-Z steps. After every step, TeXKey still
recognizes the image as an equation. The next Apply restores its description.

## Which version wins

- After Undo brings back an earlier version, the slide wins. The editor, `keydeck sync`
  and `keydeck eq refresh` adopt the version on the slide.
- A `.tex` file edited directly wins over the slide until `keydeck eq refresh` places it.
  This includes a git checkout of an earlier version.

## Copies

- A duplicated equation edited in TeXKey receives a new id, so the other copy keeps its own.
- An equation pasted from another deck receives a new id when this deck already uses its id
  for a different equation.
- TeXKey cannot edit an equation inside a group. Ask the user to ungroup it first.
