# {{title}}

Created {{date}}.

## Talk

- Audience:
- Length:
- Goal (one sentence):
- Venue / date:

## Style

- One idea per slide; titles are full claims.
- Equations: keydeck `eq` commands, palette colors from keydeck.toml.

## Workflow (keydeck)

- Before the first build, write `deck.yaml` and run `keydeck build`.
- After the first build, `deck.key` is the source of truth and `deck.yaml` is a
  read-only mirror. Change slides with `keydeck slide ...`, `keydeck eq ...`,
  `keydeck image add ...`; commit with `keydeck sync` and check slides with
  `keydeck render`.
- Read `git log` to see what the user changed in Keynote.

## Open items

-
