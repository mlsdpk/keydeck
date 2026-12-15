# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `keydeck` command to create deck folders, build Keynote decks from `deck.yaml`, edit slides and sync saved decks to git
- LaTeX equations that keep their source inside Keynote and keep their position when edited
- TeXKey menu-bar app to edit the selected equation with ⌥⌘E and a live preview
- Claude Code skill for the keydeck workflow
- Install and uninstall scripts
- `keydeck import` to create a deck folder from a Keynote X export, with fonts, sizes, positions, shapes, lines, groups, tables and media that `keydeck build` recreates exactly
- Reference files in the Claude Code skill for the deck format, equations and setup
- Revert to Previous in the TeXKey editor, `keydeck watch`, `keydeck forget` (with `--missing` and `--temp`), and Stop Watching in the TeXKey menu

### Fixed
- Messages name the Keynote menu item File > Export To > Keynote X
- Equations stay recognised and editable in every state Keynote's Undo and Redo leave them in
- Apply finds the equation the editor was opened on after it moved, and no longer fails with "selection changed"
- Apply takes under a second; it reuses the preview's PDF and runs one AppleScript
- Test and scratch decks no longer enter the list of decks TeXKey watches, and deleted decks leave it
- `keydeck build` no longer hangs when Keynote does not finish opening or saving, reports a failure within two and a half minutes, and closes the unsaved import document, also one that opens late
- Apply edits the copy the editor was opened on, gives pasted equations from other decks a new id, and keeps the baseline of equations whose source keydeck does not have
- After Undo in Keynote, the editor, sync and `keydeck eq refresh` keep the version on the slide instead of placing the undone edit again, while a hand edit of a `.tex` file still wins until refresh
- Sync no longer gives an empty source to a pasted equation it has no source for
- Imports recognise equations that lost their description by their file name
