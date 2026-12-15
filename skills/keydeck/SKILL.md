---
name: keydeck
description: Builds and edits real Keynote decks with the deterministic `keydeck` CLI, including LaTeX equations that stay editable in Keynote through the TeXKey app. Use when the user asks to make, start or set up slides, a talk, a deck or a presentation in Keynote, to change slides in a keydeck folder (one with keydeck.toml), to add or edit equations, images or presenter notes in a Keynote deck, or when working inside a deck folder. Not for HTML or PowerPoint slides.
---

# keydeck

The user presents in Keynote and edits slides by hand after you build them. A deck is a
folder with `keydeck.toml`, `deck.yaml`, `deck.key`, `CLAUDE.md`, `preamble.tex`,
`equations/`, `images/`, `renders/` and its own git history. Run `keydeck --help` or
`keydeck COMMAND --help` when an option is unclear instead of guessing.

Run `keydeck` from inside the deck folder or pass `--deck DIR`. Never script Keynote
yourself. If keydeck lacks a feature, tell the user.

## New deck

1. Ask only for what you can't infer: topic, audience, length, and where decks live if
   the user's instructions don't say.
2. Run `keydeck new NAME --title "..." --dir PARENT`, then fill in the Talk section of the
   deck's `CLAUDE.md`.
3. Write `deck.yaml`. Use the layout names of the user's theme (`keydeck status` lists
   them). Put each equation in `equations/<id>.tex`, with the header line
   `% texkey: size=40 color= mode=display` followed by the LaTeX body, and reference it
   as an `equation:` object. Copy images into `images/` first.
4. Run `keydeck build`, then `keydeck render`, and look at `renders/slide-NNN.png`
   before reporting. Fix overlaps and overflow and rebuild with `build --force`, but
   only while the user has not edited the deck.

## Existing deck

After the first build, `deck.key` is the source of truth and `deck.yaml` is a read-only
mirror written by `keydeck sync`. The user's hand edits, such as animations and styling,
live only in `deck.key`, so never rebuild over it.

1. Run `keydeck status`, read `CLAUDE.md` and `deck.yaml`, and run
   `git log --oneline -15` to see what the user changed since the last session. Look at
   `renders/`, and run `keydeck render` if it is missing or stale.
2. Change the deck through commands. They need the deck open in Keynote
   (`keydeck open`), and they save it when they finish. The commands are
   `keydeck slide add|set|move|delete`, `keydeck image add`,
   `keydeck eq new|set|refresh|list`.
3. To change an equation, edit `equations/<id>.tex` and run `keydeck eq refresh <id>`,
   or use `keydeck eq set`.
4. Check the result with `keydeck render`, then run `keydeck sync` to commit.

## Limits

- Replacing an equation puts it on top of the slide's stacking order and drops its
  builds. Warn the user before refreshing equations on animated slides.
- `slide add` and `slide set` write flat bullets. Only `build` makes nested lists.
- keydeck does not create charts, tables, transitions or builds.

## Equations in Keynote

The user edits equations in Keynote with ⌥⌘E, which opens the TeXKey editor with size,
colour and mode controls and a live preview. Sizes are in slide points, so 40 matches
40 pt text. Colours come from `[palette]` in `keydeck.toml`, and macros go in
`preamble.tex`.
