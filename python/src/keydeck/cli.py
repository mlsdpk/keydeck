"""keydeck command line."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

from . import __version__
from .deck import (
    Deck,
    KeydeckError,
    new_deck,
    register,
    registry,
    resolve_deck,
    template_init,
    unregister,
    user_template_dir,
)


class Out:
    def __init__(self, as_json: bool):
        self.as_json = as_json

    def note(self, text: str) -> None:
        print(text, file=sys.stderr)

    def result(self, data: dict, human: str | None = None) -> None:
        if self.as_json:
            print(json.dumps(data, ensure_ascii=False))
        elif human is not None:
            print(human)
        else:
            print(json.dumps(data, indent=2, ensure_ascii=False))


def _read_body(arg: str | None) -> str | None:
    if arg == "-":
        return sys.stdin.read()
    return arg


def _read_stdin_json() -> dict:
    raw = sys.stdin.read()
    try:
        data = json.loads(raw or "{}")
    except ValueError as e:
        raise KeydeckError(f"stdin is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise KeydeckError("stdin JSON must be an object")
    return data


def _deck(args: argparse.Namespace) -> Deck:
    return resolve_deck(args.deck)


def _opt_deck(args) -> Deck | None:
    return resolve_deck(args.deck) if args.deck else None


def _fields(args) -> dict:
    from .deckyaml import body_to_text

    f = {}
    if getattr(args, "layout", None):
        f["layout"] = args.layout
    if args.title is not None:
        f["title"] = args.title
    body = None
    if getattr(args, "body_file", None):
        p = Path(args.body_file)
        if p.suffix in (".yaml", ".yml", ".json"):
            import yaml

            body = body_to_text(yaml.safe_load(p.read_text()))
        else:
            body = p.read_text().rstrip("\n")
    elif args.body is not None:
        body = _read_body(args.body)
        body = body.rstrip("\n") if body is not None else None
    if body is not None:
        f["body"] = body
    if args.notes is not None:
        f["notes"] = args.notes
    return f


def cmd_new(args: argparse.Namespace, out: Out) -> int | None:
    deck, note = new_deck(
        args.name, args.title, Path(args.dir) if args.dir else None, git=not args.no_git
    )
    if note:
        out.note(note)
    out.result({"ok": True, "deck": str(deck.root)}, f"created {deck.root}")


def cmd_import(args: argparse.Namespace, out: Out) -> int | None:
    from .importer import import_keyx

    r = import_keyx(
        Path(args.file).expanduser(),
        args.name,
        Path(args.dir) if args.dir else None,
        title=args.title,
        skipped=args.skipped,
        force=args.force,
        partial=args.partial,
        git=not args.no_git,
        warn=lambda m: out.note(f"warning: {m}"),
    )
    out.result(
        r,
        f"imported {r['slides']} slides into {r['deck']} ({r['media']} media files, "
        f"{r['equations']} equations)",
    )


def cmd_template_init(args: argparse.Namespace, out: Out) -> int | None:
    dest, written, kept, note = template_init(args.force)
    if note:
        out.note(note)
    if written:
        text = f"template {dest}: created {', '.join(written)}"
    else:
        text = f"template {dest}: complete, nothing created"
    if kept and written:
        text += f" (kept {len(kept)} existing, --force overwrites)"
    out.result({"ok": True, "template": str(dest), "written": written, "kept": kept}, text)


def cmd_template_path(args: argparse.Namespace, out: Out) -> int | None:
    dest = user_template_dir()
    out.result({"ok": True, "template": str(dest), "exists": dest.is_dir()}, str(dest))


def cmd_template_set_base(args: argparse.Namespace, out: Out) -> int | None:
    from .build import slim_base

    src = Path(args.file).expanduser()
    if not src.is_file():
        raise KeydeckError(f"{src} not found")
    dest = user_template_dir() / "base.keyx"
    r = slim_base(src, dest)
    out.result(
        {"ok": True, **r},
        f"base theme: {dest} ({r['bytes'] / 1e6:.1f} MB, layouts: "
        f"{', '.join(r['layouts'])}; dropped {len(r['dropped'])} unused media)",
    )


def cmd_list(args: argparse.Namespace, out: Out) -> int | None:
    decks = []
    for path in registry():
        title = ""
        # registry() leaves out deleted decks; an unreadable keydeck.toml leaves no title
        with contextlib.suppress(KeydeckError):
            title = Deck.load(Path(path)).config.title
        decks.append({"path": path, "title": title})
    out.result(
        {"ok": True, "decks": decks},
        "\n".join(f"{d['path']}\t{d['title']}" for d in decks) or "(no decks)",
    )


def cmd_watch(args: argparse.Namespace, out: Out) -> int | None:
    deck = resolve_deck(args.dir)
    register(deck.root, force=True)
    out.result({"ok": True, "deck": str(deck.root)}, f"watching {deck.root}")


def cmd_forget(args: argparse.Namespace, out: Out) -> int | None:
    from .deck import forget_missing, forget_temporary

    if not (args.dirs or args.missing or args.temp):
        raise KeydeckError("name a deck folder, or use --missing or --temp")
    removed = []
    for d in args.dirs:
        p = Path(d).expanduser()
        if unregister(p):
            removed.append(str(p.resolve()))
        elif not (args.missing or args.temp):
            raise KeydeckError(f"{d} is not a watched deck (see keydeck list)")
    if args.missing:
        removed += forget_missing()
    if args.temp:
        removed += forget_temporary()
    out.result(
        {"ok": True, "removed": removed},
        "\n".join(f"no longer watching {r}" for r in removed) or "nothing to remove",
    )


def cmd_status(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.status(_deck(args))
    state = "open in Keynote" if r["open"] else ("exists" if r["key_exists"] else "not built")
    human = (
        f"{r['title']} ({r['deck']})\n  deck.key: {state}\n  slides: {r['slides']}\n"
        f"  equations: {r['equations']}"
        + (f" (stale: {', '.join(r['stale'])})" if r["stale"] else "")
        + f"\n  base: {r['base']}{'' if r['base_exists'] else ' (missing!)'}"
        + f"\n  layouts: {', '.join(r['layouts']) or '-'}"
    )
    out.result(r, human)


def cmd_build(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.build(_deck(args), force=args.force)
    out.result(r, f"built {r['key']} ({r['slides']} slides, {r['width']}x{r['height']})")


def cmd_sync(args: argparse.Namespace, out: Out) -> int | None:
    from . import sync

    r = sync.sync(_deck(args), commit=not args.no_commit, settle=args.settle, warn=out.note)
    if "skipped" in r:
        out.result(r, f"sync skipped: {r['skipped']}")
        return
    human = (
        "synced"
        + ("" if r["open"] else " (deck.key not open: images only)")
        + (f"; {r.get('slides')} slides" if r["open"] else "")
        + (f"; images: {', '.join(r['images_added'])}" if r["images_added"] else "")
        + (
            f"; equations written: {', '.join(r['equations_written'])}"
            if r["equations_written"]
            else ""
        )
        + (f"; {r['commit']}" if r["commit"] else "; nothing to commit")
    )
    out.result(r, human)


def cmd_render(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.render(_deck(args), args.slides)
    if r["skipped"]:
        out.note(f"not rendered (skipped slides): {', '.join(map(str, r['skipped']))}")
    out.result(r, "\n".join(r["renders"]))


def cmd_open(args: argparse.Namespace, out: Out) -> int | None:
    from . import keynote

    deck = _deck(args)
    if not deck.key_path.exists():
        raise KeydeckError("deck.key does not exist yet; run `keydeck build` first")
    r = keynote.open_document(deck.key_path, activate=True)
    out.result({"ok": True, **r}, f"opened {r['path']}")


def cmd_slide_add(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.slide_add(_deck(args), args.after, args.layout, _fields(args))
    for w in r.get("warnings", []):
        out.note(f"warning: {w}")
    out.result(r, f"added slide {r['slide']} ({r['slides']} slides)")


def cmd_slide_set(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    f = _fields(args)
    if not f:
        raise KeydeckError("nothing to set (use --title, --body, --notes, --layout)")
    r = ops.slide_set(_deck(args), args.n, f)
    for w in r.get("warnings", []):
        out.note(f"warning: {w}")
    out.result(r, f"updated slide {args.n}")


def cmd_slide_delete(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.slide_delete(_deck(args), args.n)
    out.result(r, f"deleted slide {args.n} ({r['slides']} slides)")


def cmd_slide_move(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.slide_move(_deck(args), args.n, args.to)
    out.result(r, f"moved slide {args.n} to {args.to}")


def cmd_image_add(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.image_add(
        _deck(args), Path(args.path).expanduser().resolve(), args.slide, args.x, args.y, args.width
    )
    out.result(r, f"added {r['image']} to slide {r['slide']}")


def cmd_eq_new(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_new(
        _deck(args),
        args.slide,
        _read_body(args.body),
        args.id,
        args.x,
        args.y,
        args.size,
        args.color,
        args.mode,
    )
    out.result(r, f"{r['id']} on slide {r['slide']}")


def cmd_eq_set(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_set(_deck(args), args.id, args.size, args.color, args.mode, _read_body(args.body))
    out.result(r, f"{r['id']}: replaced {r['replaced']} image(s)")


def cmd_eq_refresh(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_refresh(_deck(args), args.ids or None)
    out.result(r, f"compiled {len(r['compiled'])}, replaced {len(r['replaced'])}")


def cmd_eq_list(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_list(_deck(args))
    lines = [
        f"{e['id']}\tsize={e['size']} color={e['color']} mode={e['mode']}"
        f"{' STALE' if e['stale'] else ''}\t{e['body'].splitlines()[0] if e['body'] else ''}"
        for e in r["equations"]
    ]
    out.result(r, "\n".join(lines) or "(no equations)")


def cmd_eq_palette(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    out.result(ops.eq_palette(_opt_deck(args)))


def cmd_eq_selection(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_selection(_opt_deck(args))
    out.result(r)
    return 0 if r.get("ok") else 1


def _payload(args) -> dict:
    payload = _read_stdin_json()
    if args.deck and not payload.get("deck"):
        payload["deck"] = str(resolve_deck(args.deck).root)
    return payload


def cmd_eq_preview(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_preview(_payload(args))
    out.result(r)
    return 0 if r.get("ok") else 1


def cmd_eq_apply(args: argparse.Namespace, out: Out) -> int | None:
    from . import ops

    r = ops.eq_apply(_payload(args))
    out.result(r)
    return 0 if r.get("ok") else 1


def cmd_serve(args: argparse.Namespace, out: Out) -> int | None:
    from .serve import serve

    serve(sys.stdin, sys.stdout)


def cmd_doctor(args: argparse.Namespace, out: Out) -> int | None:
    from .doctor import run_checks

    checks = run_checks()
    failed = any(c.status == "fail" for c in checks)
    if out.as_json:
        out.result({"ok": not failed, "checks": [c.to_json() for c in checks]}, "")
    else:
        for c in checks:
            line = f"{c.status:<4}  {c.name}: {c.detail}"
            if c.hint and c.status != "ok":
                line += f"\n      fix: {c.hint}"
            print(line)
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    hidden = argparse.SUPPRESS
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--deck",
        metavar="DIR",
        default=argparse.SUPPRESS,
        help="deck folder (default: search upward from the working directory)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print machine-readable JSON on stdout",
    )

    p = argparse.ArgumentParser(
        prog="keydeck",
        parents=[common],
        description="Build and edit Keynote decks, with LaTeX equations that stay editable.",
    )
    p.add_argument("--version", action="version", version=f"keydeck {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def add(parent, name: str, func, help_: str | None = None) -> argparse.ArgumentParser:
        # argparse lists a subcommand only when it is given help, so hidden ones get none.
        kwargs = {} if help_ in (None, hidden) else {"help": help_, "description": help_}
        sp = parent.add_parser(name, parents=[common], **kwargs)
        sp.set_defaults(func=func)
        return sp

    def group(name: str, help_: str, dest: str) -> argparse._SubParsersAction:
        gp = sub.add_parser(name, help=help_, description=help_)
        return gp.add_subparsers(dest=dest, required=True, metavar="SUBCOMMAND")

    def place_options(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--x", type=float, help="left edge in points (default: centered)")
        sp.add_argument("--y", type=float, help="top edge in points (default: centered)")

    def style_options(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--size", type=float, help="font size in points")
        sp.add_argument("--color", help="palette name or #RRGGBB")
        sp.add_argument(
            "--mode", choices=["display", "inline", "text"], help="LaTeX math or text mode"
        )

    sp = add(sub, "new", cmd_new, "Create a deck folder from the template")
    sp.add_argument("name", help="folder name")
    sp.add_argument("--title", help="deck title (default: the folder name)")
    sp.add_argument("--dir", metavar="PARENT", help="parent folder (default: here)")
    sp.add_argument("--no-git", action="store_true", help="do not create a git repository")

    sp = add(sub, "import", cmd_import, "Create a deck folder from a Keynote Interchange export")
    sp.add_argument("file", metavar="FILE.keyx", help="Keynote Interchange export")
    sp.add_argument("name", help="folder name")
    sp.add_argument("--dir", metavar="PARENT", help="parent folder (default: here)")
    sp.add_argument("--title", help="deck title (default: the folder name)")
    sp.add_argument("--skipped", metavar="LIST", help="slides to mark skipped, such as 10,15-33")
    sp.add_argument(
        "--force", action="store_true", help="replace an existing deck folder of that name"
    )
    sp.add_argument(
        "--partial",
        action="store_true",
        help="leave out objects keydeck cannot import yet instead of failing",
    )
    sp.add_argument("--no-git", action="store_true", help="do not create a git repository")

    tp = group("template", "Manage the template folder", "tcmd")
    sp = add(tp, "init", cmd_template_init, "Create missing template files")
    sp.add_argument("--force", action="store_true", help="overwrite existing files")
    sp = add(tp, "set-base", cmd_template_set_base, "Use an exported .keyx as the base theme")
    sp.add_argument("file", metavar="FILE.keyx", help="Keynote Interchange export")
    add(tp, "path", cmd_template_path, "Print the template folder")

    add(sub, "list", cmd_list, "List the decks TeXKey watches")
    sp = add(sub, "watch", cmd_watch, "Add a deck to the decks TeXKey watches")
    sp.add_argument("dir", metavar="DIR", help="deck folder")
    sp = add(sub, "forget", cmd_forget, "Stop watching decks (their folders are kept)")
    sp.add_argument("dirs", nargs="*", metavar="DIR", help="deck folders")
    sp.add_argument(
        "--missing",
        action="store_true",
        help="also drop decks whose folder or keydeck.toml no longer exists",
    )
    sp.add_argument(
        "--temp", action="store_true", help="also drop decks in temporary folders (tests, scratch)"
    )
    add(sub, "status", cmd_status, "Summarize a deck, including the theme's layouts")
    sp = add(sub, "build", cmd_build, "Build deck.key from deck.yaml and open it in Keynote")
    sp.add_argument(
        "--force", action="store_true", help="rebuild even if deck.key exists (backed up)"
    )
    sp = add(sub, "sync", cmd_sync, "Mirror the open deck into the folder and commit")
    sp.add_argument("--no-commit", action="store_true", help="update files without committing")
    sp.add_argument("--settle", type=float, default=2.0, help=hidden)
    sp = add(sub, "render", cmd_render, "Export slide PNGs into renders/")
    sp.add_argument("--slides", metavar="LIST", help="slides to export, such as 1,3-5")
    add(sub, "open", cmd_open, "Open deck.key in Keynote")

    slp = group("slide", "Edit slides of the open deck", "scmd")
    for name, func, help_ in (
        ("add", cmd_slide_add, "Add a slide"),
        ("set", cmd_slide_set, "Change a slide"),
    ):
        sp = add(slp, name, func, help_)
        if name == "add":
            sp.add_argument("--after", type=int, metavar="N", help="insert after slide N")
        else:
            sp.add_argument("n", type=int, metavar="N", help="slide number")
        sp.add_argument("--layout", metavar="L", help="layout name (see keydeck status)")
        sp.add_argument("--title", metavar="T", help="slide title")
        g = sp.add_mutually_exclusive_group()
        g.add_argument(
            "--body", metavar="T", help="body text, one line per bullet ('-' reads stdin)"
        )
        g.add_argument("--body-file", metavar="F", help="text file, or .yaml/.json nested list")
        sp.add_argument("--notes", metavar="T", help="presenter notes")
    sp = add(slp, "delete", cmd_slide_delete, "Delete a slide")
    sp.add_argument("n", type=int, metavar="N", help="slide number")
    sp = add(slp, "move", cmd_slide_move, "Move a slide")
    sp.add_argument("n", type=int, metavar="N", help="slide number")
    sp.add_argument("--to", type=int, required=True, metavar="M", help="new position")

    ip = group("image", "Place images", "icmd")
    sp = add(ip, "add", cmd_image_add, "Copy an image into images/ and place it")
    sp.add_argument("path", help="image file")
    sp.add_argument("--slide", type=int, required=True, help="slide number")
    place_options(sp)
    sp.add_argument("--width", type=float, help="width in points (keeps the aspect ratio)")

    ep = group("eq", "Create and update equations", "ecmd")
    sp = add(ep, "new", cmd_eq_new, "Place a new equation on a slide")
    sp.add_argument("--slide", type=int, required=True, help="slide number")
    sp.add_argument("--id", help="equation id (default: the next free eq-NNN)")
    place_options(sp)
    style_options(sp)
    sp.add_argument("body", metavar="BODY|-", help="LaTeX source ('-' reads stdin)")
    sp = add(ep, "set", cmd_eq_set, "Edit an equation and replace it on every slide")
    sp.add_argument("id", help="equation id")
    style_options(sp)
    sp.add_argument("--body", metavar="BODY|-", help="new LaTeX source ('-' reads stdin)")
    sp = add(ep, "refresh", cmd_eq_refresh, "Recompile changed sources and replace them")
    sp.add_argument("ids", nargs="*", metavar="ID", help="equation ids (default: all)")
    add(ep, "list", cmd_eq_list, "List equations")
    # Used by the TeXKey app; hidden from help.
    for name, func in (
        ("palette", cmd_eq_palette),
        ("selection", cmd_eq_selection),
        ("preview", cmd_eq_preview),
        ("apply", cmd_eq_apply),
    ):
        add(ep, name, func, hidden)

    add(sub, "serve", cmd_serve, hidden)
    add(sub, "doctor", cmd_doctor, "Check Keynote, LaTeX, git, the template and permissions")
    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    for name, default in (("deck", None), ("json", False)):
        if not hasattr(args, name):
            setattr(args, name, default)
    out = Out(args.json)
    try:
        rc = args.func(args, out)
    except KeydeckError as e:
        if args.json:
            data = e.to_json() if hasattr(e, "to_json") else {"ok": False, "error": str(e)}
            print(json.dumps(data, ensure_ascii=False))
        else:
            print(f"keydeck: {e}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    raise SystemExit(rc or 0)


if __name__ == "__main__":
    main()
