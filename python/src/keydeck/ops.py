"""Live-document operations used by the CLI and by ``keydeck serve``.

Each function returns a JSON-able dict. Functions that change a deck hold its lock.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import re
import shutil
from pathlib import Path

from . import deckyaml, keynote, latex
from .deck import Deck, KeydeckError, deck_for_document, deck_lock
from .equations import EqContext, listing


def require_open(deck: Deck) -> Path:
    """deck.key, which must exist and be open in Keynote."""
    key = deck.key_path
    if not key.exists():
        raise KeydeckError("deck.key does not exist yet; run `keydeck build` first")
    if not keynote.is_running() or not keynote.is_open(key):
        raise KeydeckError("deck.key is not open in Keynote; run `keydeck open` first")
    return key.resolve()


APPLY_LOCK_TIMEOUT = 10.0


@contextlib.contextmanager
def _lock(deck: Deck | None, timeout: float | None = None):
    if deck is None:
        yield
        return
    try:
        cm = deck_lock(deck, timeout=timeout)
        cm.__enter__()
    except TimeoutError:
        raise KeydeckError("deck busy, try again") from None
    try:
        yield
    finally:
        cm.__exit__(None, None, None)


GROUP_MSG = "equations inside groups can't be edited yet; ungroup first"


def _taken_ids(ctx: EqContext, tag_ids: set[str]) -> set[str]:
    return ctx.ids() | set(ctx.index()) | tag_ids


def _onslide_text(ctx: EqContext, tag: latex.Tag) -> str | None:
    """The .tex text that the image on the slide was compiled from, if known."""
    if tag.valid:
        return latex.normalize(tag.source)
    if ctx.eq_dir is not None:
        return ctx.read_text(tag.id)
    return latex.normalize(tag.source) or None


def _replace(
    doc: Path,
    ctx: EqContext,
    slide: int,
    index: int,
    img: dict,
    eq_id: str,
    text: str,
    comp: latex.Compiled,
    *,
    exact_size: bool,
    select: bool,
) -> dict:
    """Replaces image ``index`` on ``slide`` keeping its left edge and baseline."""
    src = ctx.parse(text)
    scale = src.size / 10
    tag = latex.parse_description(img.get("desc"))
    old_text = _onslide_text(ctx, tag) if tag else None
    baseline = img["y"] + img["h"]
    if old_text:
        try:
            g = ctx.geometry_for(old_text)
            k_old = img["w"] / g["width"] if g["width"] else scale
            baseline = img["y"] + img["h"] - g["depth"] * k_old
            if not exact_size:
                old_scale = ctx.parse(old_text).size / 10
                ratio = k_old / old_scale if old_scale else 1
                if abs(ratio - 1) > 0.02:  # hand-resized: keep the user's factor
                    scale *= ratio
        except latex.LatexError:
            pass
    x, y, w, h = latex.placed_rect(comp.width, comp.height, comp.depth, scale, img["x"], baseline)
    placed = keynote.place_image(
        doc,
        slide,
        comp.pdf,
        x,
        y,
        w,
        h,
        latex.make_description(eq_id, text),
        replace_index=index,
        rotation=int(img.get("rot") or 0),
        opacity=int(img.get("opacity", 100) if img.get("opacity") is not None else 100),
        locked=bool(img.get("locked")),
        select=select,
    )
    ctx.index_add(eq_id, latex.sha8(text))
    return placed


def _place_new(
    doc: Path,
    ctx: EqContext,
    slide: int,
    eq_id: str,
    text: str,
    comp: latex.Compiled,
    x,
    y,
    W: float,
    H: float,
    select: bool,
) -> dict:
    src = ctx.parse(text)
    w, h = comp.placed(src.size)
    x = (W - w) / 2 if x is None else float(x)
    y = (H - h) / 2 if y is None else float(y)
    placed = keynote.place_image(
        doc, slide, comp.pdf, x, y, w, h, latex.make_description(eq_id, text), select=select
    )
    ctx.index_add(eq_id, latex.sha8(text))
    return placed


def _images_with_id(doc: Path, doc_data: dict, eq_id: str) -> list[tuple[int, int, dict]]:
    out = []
    for si, s in enumerate(doc_data["slides"], 1):
        for ii, im in enumerate(s["images"], 1):
            t = latex.parse_description(im.get("desc"))
            if t and t.id == eq_id:
                out.append((si, ii, keynote.image_at(doc, si, ii)))
    return out


def _desc_order(items):
    # Replace higher indices first: deleting image i shifts only indices above i, and
    # the replacement is appended at the end of the slide's images.
    return sorted(items, key=lambda t: (t[0], -t[1]))


def eq_palette(deck: Deck | None) -> dict:
    ctx = EqContext.for_optional_deck(deck)
    return {"ok": True, "palette": ctx.palette_list(), "defaults": ctx.cfg.defaults()}


def _source_from_payload(ctx: EqContext, payload: dict) -> latex.EqSource:
    body = payload.get("body")
    if body is None:
        raise KeydeckError("missing body")
    size = payload.get("size")
    return ctx.make_source(
        str(body),
        size=float(size) if size not in (None, "") else None,
        color=payload.get("color") if payload.get("color") is not None else None,
        mode=payload.get("mode") or None,
    )


def payload_deck(payload: dict) -> Deck | None:
    d = payload.get("deck")
    if not d:
        return None
    return Deck.load(Path(d))


def eq_preview(payload: dict) -> dict:
    """Never touches Keynote."""
    deck = payload_deck(payload)
    ctx = EqContext.for_optional_deck(deck)
    try:
        src = _source_from_payload(ctx, payload)
        return ctx.preview(src)
    except latex.LatexError as e:
        return e.to_json()


def eq_selection(deck: Deck | None) -> dict:
    """The selected item of the front (or given) document, classified for the editor."""
    if not keynote.is_running():
        return {"ok": False, "keynote_running": False, "error": "Keynote is not running."}
    try:
        sel = keynote.selection(deck.key_path if deck else None)
    except keynote.KeynoteError as e:
        return {"ok": False, "keynote_running": True, "error": str(e)}
    doc = sel.get("document")
    deck = deck or deck_for_document(doc)
    ctx = EqContext.for_optional_deck(deck)
    out = {
        "ok": True,
        "keynote_running": True,
        "document": doc,
        "deck": str(deck.root) if deck else None,
        "slide": sel["slide"],
        "kind": "none",
        "id": None,
        "body": "",
        **ctx.cfg.defaults(),
        "duplicates": 0,
        "stale": False,
        "target": None,
        "slide_width": sel.get("width"),
        "slide_height": sel.get("height"),
    }
    items = sel["items"]
    if not items or (len(items) == 1 and items[0]["kind"] != "image"):
        return out
    if len(items) > 1:
        out["kind"] = "other"
        return out
    img = items[0]
    tag = latex.parse_description(img.get("desc"))
    if tag is None:
        out["kind"] = "other"
        return out
    if not img.get("index"):
        # Keynote reports images inside a group with no slide-level index.
        out.update(kind="other", message=GROUP_MSG)
        return out
    kind = ctx.classify(tag)
    stale = kind == "stale"
    # For stale and corrupt images the .tex file wins; otherwise the description does.
    text = ctx.read_text(tag.id) if kind in ("stale", "corrupt") else latex.normalize(tag.source)
    src = ctx.parse(text or "")
    size = src.size
    onslide = _onslide_text(ctx, tag)
    if onslide:
        try:
            g = ctx.geometry_for(onslide)
            expected = g["width"] * ctx.parse(onslide).size / 10
            if expected and abs(img["w"] / expected - 1) > 0.02:
                size = round(ctx.parse(onslide).size * img["w"] / expected * 2) / 2
        except latex.LatexError:
            pass
    dups = sum(
        1 for t in sel["tags"] if (m := latex.TAG_RE.match(t.strip())) and m.group(1) == tag.id
    )
    out.update(
        kind="equation",
        id=tag.id,
        body=src.body,
        size=int(size) if float(size).is_integer() else size,
        color=src.color,
        mode=src.mode,
        duplicates=dups,
        stale=stale,
        target={
            "slide": sel["slide"],
            "index": img["index"],
            "x": img["x"],
            "y": img["y"],
            "sha": tag.sha,
        },
    )
    return out


def eq_apply(payload: dict) -> dict:
    """Applies an edit from the editor. Does not save the document."""
    if not keynote.is_running():
        raise KeydeckError("Keynote is not running.")
    deck = payload_deck(payload)
    target = payload.get("target", "selection")
    expect = payload.get("expect")
    if isinstance(target, dict):
        expect, target = target, "selection"
    if target not in ("selection", "new"):
        raise KeydeckError('target must be "selection" or "new"')
    sel = keynote.selection(deck.key_path if deck else None)
    doc = sel["document"]
    if not doc:
        raise KeydeckError("the document has never been saved; save it first")
    deck = deck or deck_for_document(doc)
    with _lock(deck, timeout=APPLY_LOCK_TIMEOUT):
        ctx = EqContext.for_optional_deck(deck)
        src = _source_from_payload(ctx, payload)
        tag_ids = {m.group(1) for t in sel["tags"] if (m := latex.TAG_RE.match(t.strip()))}
        if target == "new":
            taken = _taken_ids(ctx, tag_ids)
            eq_id = payload.get("id")
            if not eq_id or eq_id in taken:  # never overwrite an existing equation
                eq_id = latex.next_free_id(taken)
            latex.validate_id(eq_id)
            text = src.text()
            comp = ctx.pdf_for_text(text, eq_id)  # compile first: no .tex on error
            if deck:
                ctx.write_text(eq_id, text)
            placed = _place_new(
                Path(doc),
                ctx,
                sel["slide"],
                eq_id,
                text,
                comp,
                None,
                None,
                sel["width"],
                sel["height"],
                select=True,
            )
            return {"ok": True, "id": eq_id, "slide": placed["slide"], "replaced": False}
        items = sel["items"]
        if len(items) != 1 or items[0]["kind"] != "image":
            if expect:
                return {
                    "ok": False,
                    "error": "selection changed",
                    "detail": f"{len(items)} item(s) selected",
                }
            raise KeydeckError("select one equation first")
        img = items[0]
        tag = latex.parse_description(img.get("desc"))
        if tag is None:
            raise KeydeckError("the selected image is not a keydeck equation")
        if not img.get("index"):
            raise KeydeckError(GROUP_MSG)
        if expect:
            ok = (
                int(expect.get("slide", -1)) == sel["slide"]
                and int(expect.get("index", -1)) == img["index"]
                and abs(float(expect.get("x", 1e9)) - img["x"]) < 0.5
                and abs(float(expect.get("y", 1e9)) - img["y"]) < 0.5
                and (expect.get("sha") or None) == (tag.sha or None)
            )
            if not ok:
                now = {
                    "slide": sel["slide"],
                    "index": img["index"],
                    "x": img["x"],
                    "y": img["y"],
                    "sha": tag.sha,
                }
                return {"ok": False, "error": "selection changed", "detail": now}
        dups = sum(
            1 for t in sel["tags"] if (m := latex.TAG_RE.match(t.strip())) and m.group(1) == tag.id
        )
        taken = _taken_ids(ctx, tag_ids)
        eq_id = payload.get("id") or tag.id
        if eq_id != tag.id and eq_id in taken:
            eq_id = latex.next_free_id(taken)  # never overwrite another equation
        elif eq_id == tag.id and (dups > 1 or ctx.classify(tag) == "foreign"):
            # copy-on-write for duplicates; a foreign paste must not overwrite this
            # deck's file of the same id
            eq_id = latex.next_free_id(taken)
        latex.validate_id(eq_id)
        text = src.text()
        comp = ctx.pdf_for_text(text, eq_id)  # compile first: no .tex on error
        if deck:
            ctx.write_text(eq_id, text)
        placed = _replace(
            Path(doc),
            ctx,
            sel["slide"],
            img["index"],
            img,
            eq_id,
            text,
            comp,
            exact_size=True,
            select=True,
        )
        return {"ok": True, "id": eq_id, "slide": placed["slide"], "replaced": True}


def eq_new(
    deck: Deck,
    slide: int,
    body: str,
    eq_id: str | None = None,
    x: float | None = None,
    y: float | None = None,
    size: float | None = None,
    color: str | None = None,
    mode: str | None = None,
) -> dict:
    """Compiles a new equation and places it on ``slide`` of the open deck."""
    with deck_lock(deck):
        doc = require_open(deck)
        ctx = EqContext.for_deck(deck)
        info = keynote.layouts(doc)
        if not 1 <= slide <= info["slides"]:
            raise KeydeckError(f"slide {slide} out of range (1-{info['slides']})")
        if eq_id:
            latex.validate_id(eq_id)
            if eq_id in ctx.ids():
                raise KeydeckError(f"equation {eq_id} already exists; use `keydeck eq set`")
        else:
            eq_id = latex.next_free_id(ctx.ids() | set(ctx.index()))
        src = ctx.make_source(body, size=size, color=color, mode=mode)
        text = src.text()
        comp = ctx.pdf_for_text(text, eq_id)  # compile first: no .tex on error
        ctx.write_text(eq_id, text)
        placed = _place_new(
            doc, ctx, slide, eq_id, text, comp, x, y, info["width"], info["height"], select=False
        )
        keynote.save(doc)
        return {
            "ok": True,
            "id": eq_id,
            "slide": slide,
            "x": placed["x"],
            "y": placed["y"],
            "width": placed["w"],
            "height": placed["h"],
        }


class _ForeignShas:
    """``sha in obj`` is True for shas that are foreign to an id's history (only when
    the id has a history at all, as in EqContext.classify)."""

    def __init__(self, hist: list[str]):
        self.hist = set(hist)

    def __contains__(self, sha) -> bool:
        return bool(self.hist) and sha not in self.hist


def eq_set(
    deck: Deck,
    eq_id: str,
    size: float | None = None,
    color: str | None = None,
    mode: str | None = None,
    body: str | None = None,
) -> dict:
    """Edits an equation's source and replaces every placed copy of it."""
    with deck_lock(deck):
        ctx = EqContext.for_deck(deck)
        old = ctx.source(eq_id)
        new = latex.EqSource(
            body=latex.normalize(body).strip("\n") if body is not None else old.body,
            size=float(size) if size is not None else old.size,
            color=color if color is not None else old.color,
            mode=mode or old.mode,
        )
        ctx.make_source(new.body, new.size, new.color, new.mode)  # validate
        hist = ctx.index().get(eq_id, [])
        # shas this id never had in this deck: images carrying them are foreign
        foreign_shas = _ForeignShas(hist)
        text = new.text()
        comp = ctx.pdf_for_text(text, eq_id)  # compile before touching the file
        ctx.write_text(eq_id, text)
        replaced: list[int] = []
        retagged: list[dict] = []
        if deck.key_path.exists() and keynote.is_running() and keynote.is_open(deck.key_path):
            doc = deck.key_path.resolve()
            data = keynote.read_document(doc)
            memo: dict = {}
            for si, ii, im in _desc_order(_images_with_id(doc, data, eq_id)):
                tag = latex.parse_description(im["desc"])
                if tag and tag.valid and tag.sha in foreign_shas:
                    # a paste from another deck that shares the id: retag it instead
                    new_id = ctx.adopt_foreign(tag, set(), memo)
                    keynote.set_description(
                        doc, si, ii, latex.make_description(new_id, latex.normalize(tag.source))
                    )
                    retagged.append({"slide": si, "from": eq_id, "to": new_id})
                    continue
                _replace(
                    doc,
                    ctx,
                    si,
                    ii,
                    im,
                    eq_id,
                    text,
                    comp,
                    exact_size=size is not None,
                    select=False,
                )
                replaced.append(si)
            if replaced or retagged:
                keynote.save(doc)
        return {
            "ok": True,
            "id": eq_id,
            "replaced": len(replaced),
            "slides": sorted(set(replaced)),
            "retagged": retagged,
        }


def eq_refresh(deck: Deck, ids: list[str] | None = None) -> dict:
    """Recompiles changed sources and replaces their stale copies on slides."""
    with deck_lock(deck):
        doc = require_open(deck)
        ctx = EqContext.for_deck(deck)
        wanted = set(ids) if ids else None
        compiled = []
        for eq_id in sorted(ctx.ids()):
            if (wanted is None or eq_id in wanted) and ctx.is_stale(eq_id):
                ctx.ensure(eq_id)
                compiled.append(eq_id)
        data = keynote.read_document(doc)
        todo = []
        skipped_foreign: list[dict] = []
        for si, s in enumerate(data["slides"], 1):
            for ii, im in enumerate(s["images"], 1):
                t = latex.parse_description(im.get("desc"))
                if not t or (wanted is not None and t.id not in wanted):
                    continue
                text = ctx.read_text(t.id)
                if text is None or latex.sha8(text) == t.sha:
                    continue
                if ctx.classify(t) == "foreign":
                    skipped_foreign.append({"slide": si, "id": t.id})
                    continue  # not this deck's equation: `keydeck sync` gives it an id
                todo.append((si, ii, keynote.image_at(doc, si, ii), t.id, text))
        for si, ii, im, eq_id, text in sorted(todo, key=lambda t: (t[0], -t[1])):
            comp = ctx.pdf_for_text(text, eq_id)
            _replace(doc, ctx, si, ii, im, eq_id, text, comp, exact_size=False, select=False)
        if todo:
            keynote.save(doc)
        return {
            "ok": True,
            "compiled": compiled,
            "replaced": [{"slide": si, "id": eq_id} for si, _, _, eq_id, _ in todo],
            "skipped_foreign": skipped_foreign,
        }


def eq_list(deck: Deck) -> dict:
    return {"ok": True, "equations": listing(EqContext.for_deck(deck))}


def _check_layout(doc: Path, layout: str | None) -> dict:
    info = keynote.layouts(doc)
    if layout and layout not in info["layouts"]:
        raise KeydeckError(
            f"no layout {layout!r} in this document. Available: "
            + ", ".join(repr(n) for n in info["layouts"])
        )
    return info


def _check_slide(info: dict, n: int) -> None:
    if not 1 <= n <= info["slides"]:
        raise KeydeckError(f"slide {n} out of range (1-{info['slides']})")


FLATTEN_WARNING = (
    "nested body levels were flattened: Keynote's AppleScript cannot set list indent "
    "levels (a leading tab only inserts a tab character). Indent them in Keynote."
)


def _flatten_body(fields: dict) -> list[str]:
    body = fields.get("body")
    if not body or "\n\t" not in "\n" + body:
        return []
    fields["body"] = "\n".join(line.lstrip("\t") for line in body.split("\n"))
    return [FLATTEN_WARNING]


def slide_add(deck: Deck, after: int | None, layout: str | None, fields: dict) -> dict:
    with deck_lock(deck):
        doc = require_open(deck)
        info = _check_layout(doc, layout)
        after = info["slides"] if after is None else after
        if after:
            _check_slide(info, after)
        warnings = _flatten_body(fields)
        r = keynote.slide_add(doc, after, layout or "", fields)
        keynote.save(doc)
        return {"ok": True, **r, "warnings": warnings}


def slide_set(deck: Deck, n: int, fields: dict) -> dict:
    with deck_lock(deck):
        doc = require_open(deck)
        info = _check_layout(doc, fields.get("layout"))
        _check_slide(info, n)
        warnings = _flatten_body(fields)
        r = keynote.slide_set(doc, n, fields)
        keynote.save(doc)
        return {"ok": True, **r, "warnings": warnings}


def slide_delete(deck: Deck, n: int) -> dict:
    with deck_lock(deck):
        doc = require_open(deck)
        _check_slide(keynote.layouts(doc), n)
        r = keynote.slide_delete(doc, n)
        keynote.save(doc)
        return {"ok": True, **r}


def slide_move(deck: Deck, n: int, to: int) -> dict:
    with deck_lock(deck):
        doc = require_open(deck)
        info = keynote.layouts(doc)
        _check_slide(info, n)
        _check_slide(info, to)
        r = keynote.slide_move(doc, n, to)
        keynote.save(doc)
        return {"ok": True, **r}


def copy_into_images(deck: Deck, src: Path) -> Path:
    """Copies ``src`` into images/ (same name; -2, -3 ... on a content collision)."""
    deck.images_dir.mkdir(exist_ok=True)
    data = src.read_bytes()
    stem, suf = src.stem, src.suffix
    n = 1
    while True:
        name = f"{stem}{suf}" if n == 1 else f"{stem}-{n}{suf}"
        dest = deck.images_dir / name
        if not dest.exists():
            dest.write_bytes(data)
            return dest
        if dest.read_bytes() == data:
            return dest
        n += 1


def image_add(
    deck: Deck,
    path: Path,
    slide: int,
    x: float | None = None,
    y: float | None = None,
    width: float | None = None,
) -> dict:
    """Copies an image into images/ and places it on ``slide`` (an animated GIF as a
    movie)."""
    if not path.is_file():
        raise KeydeckError(f"{path} not found")
    with deck_lock(deck):
        doc = require_open(deck)
        info = keynote.layouts(doc)
        _check_slide(info, slide)
        from .build import image_size  # lazy: the doc-format library is slow to import

        local = copy_into_images(deck, path)
        nw, nh = image_size(local)
        w = float(width) if width else min(nw, info["width"] * 0.6)
        h = w * nh / nw
        x = (info["width"] - w) / 2 if x is None else float(x)
        y = (info["height"] - h) / 2 if y is None else float(y)
        from .gif import is_animated_gif

        # Keynote places an animated GIF as a looping movie, not an image.
        movie = local.suffix.lower() == ".gif" and is_animated_gif(local.read_bytes())
        if movie:
            placed = keynote.place_movie(doc, slide, local, x, y, w, h)
        else:
            placed = keynote.place_image(doc, slide, local, x, y, w, h)
        keynote.save(doc)
        return {
            "ok": True,
            "image": str(local.relative_to(deck.root)),
            "kind": "movie" if movie else "image",
            "slide": slide,
            "x": placed["x"],
            "y": placed["y"],
            "width": placed["w"],
            "height": placed["h"],
        }


def parse_slide_spec(spec: str | None, n: int) -> list[int]:
    """Slide numbers from a list such as \"1,3-5\" (all slides when empty)."""
    if not spec:
        return list(range(1, n + 1))
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise KeydeckError(f"bad slide list {spec!r} (e.g. 1,3-5)")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if b < a:
            raise KeydeckError(f"bad slide range {part!r} (the first number must be smaller)")
        out += range(a, b + 1)
    bad = [k for k in out if not 1 <= k <= n]
    if bad:
        raise KeydeckError(f"slide {bad[0]} out of range (1-{n})")
    return sorted(set(out))


def render(deck: Deck, spec: str | None) -> dict:
    """Exports PNGs of the chosen shown slides into renders/."""
    with deck_lock(deck):
        key = deck.key_path
        if not key.exists():
            raise KeydeckError("deck.key does not exist yet; run `keydeck build` first")
        if not keynote.is_open(key):
            keynote.open_document(key, activate=False)
        doc = key.resolve()
        info = keynote.layouts(doc)
        n = info["slides"]
        wanted = parse_slide_spec(spec, n)
        tmp = deck.scratch / "render-tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        files = keynote.export_slide_images(doc, tmp)
        shown = [k for k in range(1, n + 1) if not info["skipped"][k - 1]]
        if len(files) != len(shown):
            raise KeydeckError(f"Keynote exported {len(files)} images for {len(shown)} slides")
        by_slide = dict(zip(shown, files, strict=False))
        out_dir = deck.root / "renders"
        out_dir.mkdir(exist_ok=True)
        written, skipped = [], []
        for k in wanted:
            if k not in by_slide:
                skipped.append(k)  # Keynote does not export skipped slides
                continue
            dest = out_dir / f"slide-{k:03d}.png"
            shutil.move(str(by_slide[k]), dest)
            written.append(str(dest))
        shutil.rmtree(tmp, ignore_errors=True)
        return {"ok": True, "renders": written, "skipped": skipped}


def build(deck: Deck, force: bool = False, settle: float = 2.0) -> dict:
    """Builds deck.key from deck.yaml, opens it in Keynote and commits."""
    from . import sync as syncmod

    with deck_lock(deck):
        data = deckyaml.load(deck.yaml_path)
        if data.get("source") == "sync" and not force:
            raise KeydeckError(
                "deck.yaml is a mirror written by sync (source: sync); the deck is edited "
                "in Keynote now. Use keydeck slide/eq/image commands, or --force to rebuild"
            )
        key = deck.key_path
        backup = None
        if key.exists():
            if not force:
                raise KeydeckError("deck.key exists; pass --force to rebuild (it is backed up)")
            if keynote.is_running() and keynote.is_open(key):
                raise KeydeckError("deck.key is open in Keynote; close it before rebuilding")
        bdir = deck.scratch / "build"
        bdir.mkdir(exist_ok=True)
        shutil.copyfile(deck.yaml_path, bdir / "deck.input.yaml")
        keyx = bdir / "deck.keyx"
        from .build import build_keyx

        # Build first: a LaTeX or image error must leave the old deck.key in place.
        summary = build_keyx(deck, data, keyx)
        stamp = f"{_dt.datetime.now():%Y%m%d-%H%M%S}"
        if key.exists():
            backup_dir = deck.scratch / "backup"
            backup_dir.mkdir(exist_ok=True)
            backup = backup_dir / f"{stamp}.key"
            shutil.move(str(key), backup)
        try:
            info = keynote.import_keyx(keyx, key, summary["skipped"])
        except BaseException:
            if backup is not None:
                if key.exists():  # a partial result of the failed import
                    shutil.move(str(key), deck.scratch / "backup" / f"{stamp}-failed.key")
                shutil.move(str(backup), key)
            raise
    res = syncmod.sync(
        deck, commit=True, settle=settle, message="feat(deck): build deck.key from deck.yaml"
    )
    return {
        "ok": True,
        "key": str(key),
        "width": info["width"],
        "height": info["height"],
        "slides": info["slides"],
        "equations": summary["equations"],
        "backup": str(backup) if backup else None,
        "commit": res.get("commit"),
    }


def status(deck: Deck) -> dict:
    """Deck summary for `keydeck status`, including the base theme's layout names."""
    ctx = EqContext.for_deck(deck)
    eqs = listing(ctx)
    key = deck.key_path
    is_open = key.exists() and keynote.is_running() and keynote.is_open(key)
    slides = None
    if is_open:
        slides = keynote.layouts(key)["slides"]
    elif deck.yaml_path.exists():
        try:
            slides = len(deckyaml.load(deck.yaml_path)["slides"])
        except KeydeckError:
            slides = None
    base = deck.base_path()
    base_exists = bool(base and base.is_file())
    layout_names: list[str] = []
    if base_exists:
        from .build import base_layouts

        try:
            layout_names = base_layouts(base)
        except KeydeckError:
            layout_names = []
    return {
        "ok": True,
        "deck": str(deck.root),
        "title": deck.config.title,
        "key_exists": key.exists(),
        "open": bool(is_open),
        "slides": slides,
        "equations": len(eqs),
        "stale": [e["id"] for e in eqs if e["stale"]],
        "base": str(base) if base else None,
        "base_exists": base_exists,
        "layouts": layout_names,
    }
