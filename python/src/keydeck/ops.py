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
from .equations import EqContext, descriptions_by_version, identify, listing, versions_on_slides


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


GROUP_MSG = (
    "This equation is inside a group, and TeXKey cannot edit grouped equations yet. "
    "Ungroup it in Keynote (Arrange > Ungroup), edit it, then group it again."
)


def _taken_ids(ctx: EqContext, tag_ids: set[str]) -> set[str]:
    return ctx.ids() | set(ctx.index()) | tag_ids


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
    ident = identify(ctx, img.get("desc"), img.get("file"))
    old_text = None
    if ident:
        old_text = ident.text or (ctx.read_text(ident.id) if ctx.eq_dir is not None else None)
    baseline = img["y"] + img["h"]
    if old_text:
        try:
            g = ctx.geometry_for(old_text, ident.id)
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
    with ctx.pending(eq_id, text), ctx.placing(eq_id, text, comp) as placed_file:
        placed = keynote.place_image(
            doc,
            slide,
            placed_file,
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
            expect_file=img.get("file") or "",
            expect_tag=latex.tag_line(img.get("desc")),
        )
    if ctx.read_text(eq_id) == latex.normalize(text):
        ctx.mark_written(eq_id, latex.sha8(text))  # placed: the slide and file agree
    if ident and ident.sha and ident.id == eq_id and ident.sha != latex.sha8(text):
        if old_text is not None and latex.sha8(old_text) == ident.sha:
            ctx.remember(eq_id, old_text)
        ctx.record_edit(eq_id, ident.sha, latex.sha8(text))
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
    with ctx.pending(eq_id, text), ctx.placing(eq_id, text, comp) as placed_file:
        placed = keynote.place_image(
            doc, slide, placed_file, x, y, w, h, latex.make_description(eq_id, text), select=select
        )
    if ctx.read_text(eq_id) == latex.normalize(text):
        ctx.mark_written(eq_id, latex.sha8(text))
    return placed


def _images_with_id(
    doc: Path, doc_data: dict, eq_id: str, ctx: EqContext
) -> list[tuple[int, int, dict]]:
    out = []
    for si, s in enumerate(doc_data["slides"], 1):
        for ii, im in enumerate(s["images"], 1):
            if _cheap_ident(ctx, im.get("desc") or "", im.get("file") or "") != eq_id:
                continue
            ident = identify(ctx, im.get("desc"), im.get("file"))
            if ident and ident.id == eq_id:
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


RECOVERED_MSG = (
    "This copy of {id} has lost its keydeck description (Keynote's Undo does that); "
    "keydeck recognised it from its file name. Apply restores the description."
)
NO_SOURCE_MSG = (
    "This image is equation {id}, but keydeck has no source for the version it shows. "
    "Select another copy of it, or create a new equation."
)


def _doc_ids(ctx: EqContext, st: dict) -> list[tuple[int, int, str]]:
    """(slide, index, id) of every equation image in a state read (keynote.selection).
    Images inside groups count with slide and index 0."""
    out = []
    for si, (descs, files) in enumerate(zip(st["desc_rows"], st["file_rows"], strict=False), 1):
        for ii, (desc, file) in enumerate(zip(descs, files, strict=False), 1):
            if not desc and not file:
                continue
            ident = _cheap_ident(ctx, desc, file)
            if ident:
                out.append((si, ii, ident))
    for g in st.get("grouped") or []:
        ident = _cheap_ident(ctx, g.get("desc") or "", g.get("file") or "")
        if ident:
            out.append((0, 0, ident))
    return out


def _dup_count(ids: list[str], eq_id: str, st: dict) -> int:
    """Copies of ``eq_id`` in the document; at least 2 when the images inside groups
    could not all be read, so apply stays conservative (copy-on-write)."""
    n = ids.count(eq_id)
    return n if st.get("grouped_ok", True) else max(n, 2)


def _cheap_ident(ctx: EqContext, desc: str, file: str) -> str | None:
    """The equation id of an image, as for duplicate counts (no source lookups)."""
    m = latex.TAG_RE.match(latex.tag_line(desc).strip())
    if m:
        return m.group(1)
    fn = latex.parse_eq_file_name(file)
    if fn:
        return fn[0]
    if ctx.eq_dir is not None and file.endswith(".pdf") and file[:-4] in ctx.ids():
        return file[:-4]
    return None


def _source_json(ctx: EqContext, text: str) -> dict:
    src = ctx.parse(text)
    return {**src.to_json(), "sha": latex.sha8(text)}


def _shown_text(ctx: EqContext, ident, kind: str) -> str | None:
    """The source the editor opens for an image: what the slide shows, except that a
    .tex file edited by hand (stale) or a damaged description (corrupt) gives the
    file. A damaged description with no file still gives its own copy of the source."""
    if kind in ("stale", "corrupt"):
        text = ctx.read_text(ident.id)
        if text is not None:
            return text
    if ident.text is not None:
        return ident.text
    if kind == "foreign":
        return None  # another deck's equation whose source keydeck does not have
    if ident.tag.source.strip():
        return latex.normalize(ident.tag.source)
    return ctx.read_text(ident.id)


def _geometry10(ctx: EqContext, text: str | None, eq_id: str) -> dict | None:
    if not text:
        return None
    try:
        return ctx.geometry_for(text, eq_id)
    except latex.LatexError:
        return None


def eq_selection(deck: Deck | None) -> dict:
    """The selected item of the front (or given) document, classified for the editor."""
    if not keynote.is_running():
        return {"ok": False, "keynote_running": False, "error": "Keynote is not running."}
    try:
        st = keynote.selection(deck.key_path if deck else None)
    except keynote.KeynoteError as e:
        return {"ok": False, "keynote_running": True, "error": str(e)}
    doc = st.get("document")
    deck = deck or deck_for_document(doc)
    ctx = EqContext.for_optional_deck(deck)
    out = {
        "ok": True,
        "keynote_running": True,
        "document": doc,
        "deck": str(deck.root) if deck else None,
        "slide": st["slide"],
        "kind": "none",
        "id": None,
        "body": "",
        **ctx.cfg.defaults(),
        "duplicates": 0,
        "stale": False,
        "previous": None,
        "message": None,
        # where a new equation goes: the document the editor was opened on
        "target": {"new": True, "doc_id": st["doc_id"], "document": doc},
        "slide_width": st.get("width"),
        "slide_height": st.get("height"),
    }
    items = st["items"]
    if not items or (len(items) == 1 and items[0]["kind"] != "image"):
        return out
    out["target"] = None
    if len(items) > 1:
        out["kind"] = "other"
        return out
    img = items[0]
    extra = descriptions_by_version(d for row in st["desc_rows"] for d in row)
    ident = identify(ctx, img.get("desc"), img.get("file"), extra)
    if ident is None:
        out["kind"] = "other"
        return out
    if not img.get("index"):
        # Keynote reports images inside a group with no slide-level index.
        out.update(kind="other", message=GROUP_MSG)
        return out
    kind = ctx.classify(ident.tag)
    text = _shown_text(ctx, ident, kind)
    if text is None:
        out.update(kind="other", message=NO_SOURCE_MSG.format(id=ident.id))
        return out
    src = ctx.parse(text)
    size = src.size
    # The version on the slide, for its size and baseline. When keydeck does not know it,
    # the source shown is the best estimate.
    onslide = ident.text
    g = _geometry10(ctx, onslide or text, ident.id)
    if g:
        geo_src = ctx.parse(onslide or text)
        expected = g["width"] * geo_src.size / 10
        if expected and abs(img["w"] / expected - 1) > 0.02:
            # resized in Keynote: the editor shows the size the image has now
            size = round(geo_src.size * img["w"] / expected * 2) / 2
    dups = _dup_count([i for _, _, i in _doc_ids(ctx, st)], ident.id, st)
    prev = None
    pv = ctx.previous_version(ident.id, ident.sha) if ident.text is not None else None
    if pv:
        prev = _source_json(ctx, pv[1])
    out.update(
        kind="equation",
        id=ident.id,
        body=src.body,
        size=int(size) if float(size).is_integer() else size,
        color=src.color,
        mode=src.mode,
        duplicates=dups,
        stale=kind == "stale",
        previous=prev,
        message=RECOVERED_MSG.format(id=ident.id) if ident.retag else None,
        target={
            "doc_id": st["doc_id"],
            "document": doc,
            "slide": img["slide"] or st["slide"],
            "index": img["index"],
            "file": img.get("file") or "",
            "tag": latex.tag_line(img.get("desc")),
            "id": ident.id,
            "sha": ident.sha,
            # the version on the slide (None when unknown) and its size at 10 pt, so
            # apply keeps the baseline and recognises a foreign paste
            "text": onslide,
            "w10": g["width"] if g else None,
            "d10": g["depth"] if g else None,
            "x": img.get("x"),
            "y": img.get("y"),
        },
    )
    return out


# keynote error codes after which apply reads the document and looks for the equation
_RELOCATE = (1011, 1012, 1013, 1001, -1728, -1719)


def _gone(eq_id: str, slide) -> dict:
    return {
        "ok": False,
        "gone": True,
        "error": (
            f"{eq_id} is no longer in the document (deleted, or removed by Undo). "
            "Apply again to place your edit as a new equation on the current slide, "
            "or Cancel."
        ),
        "detail": {"id": eq_id, "slide": slide},
    }


def eq_apply(payload: dict) -> dict:
    """Applies an edit from the editor. Does not save the document.

    ``target`` is the object eq_selection returned: the equation the editor was opened
    on, found again by its slide, index, file name and description (and by its id and
    version when those moved), whatever is selected now. ``"new"`` (or a target with
    ``new``) places a new equation on the current slide. ``"selection"`` edits the
    selected equation, as does a target from an older TeXKey (no ``id``).
    """
    if not keynote.is_running():
        raise KeydeckError("Keynote is not running.")
    deck = payload_deck(payload)
    target = payload.get("target", "selection")
    if target is None:
        target = "new"
    if payload.get("expect") and target == "selection":
        target = payload["expect"]
    if isinstance(target, dict) and target.get("new"):
        return _apply_new(payload, deck, target)
    if target == "new":
        return _apply_new(payload, deck, {})
    if isinstance(target, dict) and not target.get("id"):
        target = "selection"  # an older TeXKey: it edits the selected equation
    if target == "selection":
        return _apply_replace(payload, deck, None)
    if not isinstance(target, dict):
        raise KeydeckError('target must be "selection", "new" or a target from eq selection')
    return _apply_replace(payload, deck, target)


def _target_doc(deck: Deck | None, target: dict) -> str | None:
    if deck:
        return str(deck.key_path)
    return target.get("document")


def _apply_new(payload: dict, deck: Deck | None, target: dict) -> dict:
    path = _target_doc(deck, target)
    if not deck and not path and target.get("doc_id"):
        raise KeydeckError("the document has never been saved; save it first")
    st = keynote.selection(path)
    doc = st["document"]
    if not doc:
        raise KeydeckError("the document has never been saved; save it first")
    deck = deck or deck_for_document(doc)
    with _lock(deck, timeout=APPLY_LOCK_TIMEOUT):
        ctx = EqContext.for_optional_deck(deck)
        src = _source_from_payload(ctx, payload)
        taken = _taken_ids(ctx, {i for _, _, i in _doc_ids(ctx, st)})
        eq_id = payload.get("id")
        if not eq_id or eq_id in taken:  # never overwrite an existing equation
            eq_id = latex.next_free_id(taken)
        latex.validate_id(eq_id)
        text = src.text()
        comp = ctx.compiled(text)  # compile first: nothing changes on error
        w, h = comp.placed(src.size)
        x = (st["width"] - w) / 2
        y = (st["height"] - h) / 2
        with ctx.pending(eq_id, text), ctx.placing(eq_id, text, comp) as placed_file:
            placed = keynote.place_image(
                None,
                st["slide"],
                placed_file,
                x,
                y,
                w,
                h,
                latex.make_description(eq_id, text),
                select=True,
                doc_id=st["doc_id"],
            )
            ctx.commit_version(eq_id, text, placed_file)
        return {"ok": True, "id": eq_id, "slide": placed["slide"], "replaced": False}


def _apply_replace(payload: dict, deck: Deck | None, target: dict | None) -> dict:
    path = _target_doc(deck, target or {})
    if target is not None and not path:
        raise KeydeckError("the document has never been saved; save it first")
    if path is None:
        # the selected equation of the front document: find its deck first, so a deck
        # equation is recorded in the deck and the deck is locked
        path = keynote.selection(None)["document"]
        if not path:
            raise KeydeckError("the document has never been saved; save it first")
    if deck is None:
        deck = deck_for_document(path)
    with _lock(deck, timeout=APPLY_LOCK_TIMEOUT):
        ctx = EqContext.for_optional_deck(deck)
        src = _source_from_payload(ctx, payload)
        text = src.text()
        comp = ctx.compiled(text)  # compile first: nothing changes on error
        if target is not None and target.get("doc_id") and target.get("index"):
            r = _replace_fast(payload, ctx, target, text, src, comp)
            if r is not None:
                return r
        return _replace_located(payload, ctx, target, text, src, comp, path)


def _target_old(ctx: EqContext, target: dict, sha: str | None) -> str | None:
    """The source of version ``sha`` of the target's id: the editor's copy, else the
    history."""
    if not sha:
        return None
    t = target.get("text")
    if isinstance(t, str) and latex.sha8(t) == sha:
        return latex.normalize(t)
    return ctx.version_text(target["id"], sha)


def _old_geometry(
    ctx: EqContext, eq_id: str, old_text: str | None, target: dict | None = None
) -> tuple[float, float]:
    """(width, depth) at 10 pt of the version on the slide: from its source, else from
    the size eq_selection measured, else (0, 0) (keeps the bottom edge)."""
    g = _geometry10(ctx, old_text, eq_id)
    if g:
        return float(g["width"]), float(g["depth"])
    if target and target.get("w10"):
        return float(target["w10"]), float(target.get("d10") or 0)
    return 0.0, 0.0


def _place_version(
    ctx: EqContext,
    doc_id: str,
    slide: int,
    index: int,
    file: str,
    tag: str,
    check_id: str,
    eq_id: str,
    text: str,
    src: latex.EqSource,
    comp: latex.Compiled,
    old: tuple[str | None, str | None],
    geometry: tuple[float, float],
) -> dict:
    """Replaces one image and, once Keynote placed it, records the version and the
    edit from ``old`` ((sha, text) of the version it replaced)."""
    scale = src.size / 10
    gw, gd = geometry
    with ctx.pending(eq_id, text), ctx.placing(eq_id, text, comp) as placed_file:
        placed = keynote.replace_equation(
            doc_id,
            slide,
            index,
            file,
            tag,
            check_id,
            placed_file,
            latex.make_description(eq_id, text),
            comp.width * scale,
            comp.height * scale,
            comp.depth * scale,
            gw,
            gd,
        )
        ctx.commit_version(eq_id, text, placed_file, old=old if old[0] else None)
    return placed


def _replace_fast(payload, ctx, target, text, src, comp) -> dict | None:
    """The common case in one script: the image is where the editor found it and its
    id is used once. None when the document must be read (keynote error 1011/1012), or
    when the edit needs a new id."""
    t_id, t_sha = target.get("id"), target.get("sha")
    if not t_id or (payload.get("id") or t_id) != t_id:
        return None
    old_text = _target_old(ctx, target, t_sha)
    if ctx.classify(latex.Tag(t_id, t_sha, old_text or "")) == "foreign":
        return None  # needs a new id: read the document for the ids in use
    try:
        placed = _place_version(
            ctx,
            target["doc_id"],
            int(target["slide"]),
            int(target["index"]),
            target.get("file") or "",
            target.get("tag") or "",
            t_id,
            t_id,
            text,
            src,
            comp,
            (t_sha, old_text),
            _old_geometry(ctx, t_id, old_text, target),
        )
    except keynote.KeynoteError as e:
        if e.code in _RELOCATE:
            return None
        raise
    return {"ok": True, "id": t_id, "slide": placed["slide"], "replaced": True}


def _replace_located(payload, ctx, target, text, src, comp, doc) -> dict:
    """Reads the document, finds the target equation (or the selected one when
    ``target`` is None) and replaces it."""
    st = keynote.selection(doc)
    if not st["document"]:
        raise KeydeckError("the document has never been saved; save it first")
    extra = descriptions_by_version(d for row in st["desc_rows"] for d in row)
    sel = st["items"]
    selected = (
        (sel[0].get("slide"), sel[0].get("index"))
        if len(sel) == 1 and sel[0]["kind"] == "image"
        else None
    )
    if target is None:
        if len(sel) != 1 or sel[0]["kind"] != "image":
            raise KeydeckError("select one equation first")
        img = sel[0]
        ident = identify(ctx, img.get("desc"), img.get("file"), extra)
        if ident is None:
            raise KeydeckError("the selected image is not a keydeck equation")
        if not img.get("index"):
            raise KeydeckError(GROUP_MSG)
        target = {
            "id": ident.id,
            "sha": ident.sha,
            "slide": img["slide"],
            "index": img["index"],
            "file": img.get("file") or "",
            "tag": latex.tag_line(img.get("desc")),
        }
    t_id, t_sha = target["id"], target.get("sha")
    t_slide, t_index = target.get("slide"), target.get("index")
    cands = []
    for si, (descs, files) in enumerate(zip(st["desc_rows"], st["file_rows"], strict=False), 1):
        for ii, (desc, file) in enumerate(zip(descs, files, strict=False), 1):
            if _cheap_ident(ctx, desc, file) != t_id:
                continue
            ident = identify(ctx, desc, file, extra)
            if ident is None or ident.id != t_id:
                continue
            exact = (
                (si, ii) == (t_slide, t_index)
                and file == (target.get("file") or "")
                and latex.tag_line(desc) == (target.get("tag") or "")
            )
            # the copy the editor was opened on wins; the selection only breaks ties
            rank = (exact, (si, ii) == selected, si == t_slide, ident.sha == t_sha, ii == t_index)
            cands.append((rank, si, ii, desc, file, ident))
    if not cands:
        return _gone(t_id, t_slide)
    cands.sort(key=lambda c: c[0], reverse=True)
    if len(cands) > 1 and cands[0][0] == cands[1][0]:
        where = sorted({c[1] for c in cands})
        return {
            "ok": False,
            "error": (
                f"There are {len(cands)} copies of {t_id} (slides "
                f"{', '.join(map(str, where))}) and keydeck cannot tell which one you "
                "opened. Select it in Keynote, then Apply."
            ),
            "detail": {"id": t_id, "slides": where},
        }
    _, si, ii, desc, file, ident = cands[0]
    ids_in_doc = [i for _, _, i in _doc_ids(ctx, st)]
    dups = _dup_count(ids_in_doc, t_id, st)
    taken = _taken_ids(ctx, set(ids_in_doc))
    old_text = ident.text
    if old_text is None and ident.sha == t_sha:
        old_text = _target_old(ctx, target, t_sha) if target.get("text") else None
    kind = ctx.classify(latex.Tag(ident.id, ident.sha, old_text or ident.tag.source))
    eq_id = payload.get("id") or t_id
    if eq_id != t_id and eq_id in taken:
        eq_id = latex.next_free_id(taken)  # never overwrite another equation
    elif eq_id == t_id and (dups > 1 or kind == "foreign"):
        # copy-on-write for duplicates; a foreign paste must not overwrite this
        # deck's file of the same id
        eq_id = latex.next_free_id(taken)
    latex.validate_id(eq_id)
    geo_text = old_text
    if geo_text is None and kind == "corrupt":
        geo_text = ctx.read_text(ident.id)
    try:
        placed = _place_version(
            ctx,
            st["doc_id"],
            si,
            ii,
            file,
            latex.tag_line(desc),
            "",
            eq_id,
            text,
            src,
            comp,
            (ident.sha, old_text),
            _old_geometry(ctx, ident.id, geo_text, target if ident.sha == t_sha else None),
        )
    except keynote.KeynoteError as e:
        if e.code in _RELOCATE:
            return {
                "ok": False,
                "error": "The equation changed in Keynote while keydeck was replacing it. "
                "Apply again.",
                "detail": {"id": t_id, "slide": si, "index": ii, "code": e.code},
            }
        raise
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
            for si, ii, im in _desc_order(_images_with_id(doc, data, eq_id, ctx)):
                ident = identify(ctx, im["desc"], im.get("file"))
                tag = ident.tag if ident else None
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
        extra = descriptions_by_version(im["desc"] for sl in data["slides"] for im in sl["images"])
        shas = versions_on_slides(ctx, data, extra)
        todo = []
        skipped_foreign: list[dict] = []
        adopted: list[str] = []
        for si, s in enumerate(data["slides"], 1):
            for ii, im in enumerate(s["images"], 1):
                ident = identify(ctx, im.get("desc"), im.get("file"), extra)
                t = ident.tag if ident else None
                if not t or (wanted is not None and t.id not in wanted):
                    continue
                text = ctx.read_text(t.id)
                if text is None or latex.sha8(text) == t.sha:
                    continue
                kind = ctx.classify(t)
                if kind == "foreign":
                    skipped_foreign.append({"slide": si, "id": t.id})
                    continue  # not this deck's equation: `keydeck sync` gives it an id
                if kind == "reverted" and ident.text is not None and shas.get(t.id) == {t.sha}:
                    # Undo in Keynote: the slide's version is current; never redo the edit
                    ctx.adopt_version(t.id, ident.text)
                    adopted.append(t.id)
                    continue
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
            "adopted": adopted,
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
            if key.exists():  # a partial result of the failed import
                failed = deck.scratch / "backup"
                failed.mkdir(exist_ok=True)
                shutil.move(str(key), failed / f"{stamp}-failed.key")
            if backup is not None:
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
