"""Placeholders and slide assembly (layout, placeholders, objects, stacking order).

A slide starts as ``slide_from_layout``; the YAML records only how the slide differs.
``title``, ``body``, ``slide_number`` and each ``placeholders`` value is:

- plain text (``title``: a string, ``body``: a nested list, a tagged placeholder: a
  string or nested list), written the way ``keydeck build`` always wrote it;
- a mapping ``{text: rich text, x, y, width, height, hidden: true, ...}`` holding only
  the keys that differ from the layout's placeholder (``hidden: false`` shows a
  placeholder the layout hides; on a tagged placeholder ``hidden: true`` removes it);
- for ``slide_number`` also ``true`` or ``false`` (shown or hidden).

``order`` lists the slide's contents back to front when they are not in the default
order (layout contents, then ``objects``): ``title``, ``body``, ``slide_number``, a tag,
``layout N`` for the Nth layout object, or an object number (1-based).
"""

from __future__ import annotations

import copy
from typing import Any

from creator_studio_doc_format.authoring import set_slide_placeholder_text, slide_from_layout
from creator_studio_doc_format.core import (
    CanvasObject,
    PlaceholderDefinition,
    Slide,
    SlideBackground,
    SlideObject,
    SourceKind,
)

from . import objects as O
from . import text as T
from .obj_line import link_anchors, raw_id
from .values import FmtError, decode_fill, encode_fill, error_text, located, same, strip

DEFINED = {"title": "TITLE", "body": "BODY", "slide_number": "SLIDE_NUMBER", "object": "OBJECT"}
SLIDE_KEYS = ("title", "body", "slide_number")
GEOMETRY_RESET = {"angle": 0, "flip": False, "auto_width": False, "auto_height": False}
_OMIT = object()


def placeholder_name(so: SlideObject) -> str | None:
    info = so.placeholder_info
    if info is None:
        return None
    if info.defined is not None:
        return info.defined.kind.value
    return info.tagged


def is_visible(so: SlideObject) -> bool:
    info = so.placeholder_info
    if info is not None and info.defined is not None:
        return so.source_kind == SourceKind.PLACEHOLDER and info.defined.is_visible
    return True


def set_visible(so: SlideObject, on: bool) -> None:
    info = so.placeholder_info
    if info is None or info.defined is None:
        return
    if on:
        info.defined = PlaceholderDefinition(kind=info.defined.kind)
        so.source_kind = SourceKind.PLACEHOLDER
    else:
        info.defined = PlaceholderDefinition(kind=info.defined.kind, is_visible=False)
        so.source_kind = None


def _payload(so: SlideObject, index) -> tuple[str, dict]:
    cj = index.canon(so.object.model_dump(mode="json", context=index.context))
    case = next(k for k in cj if k != "preset_identifier")
    return case, cj[case]


def _sans_id(p: dict) -> dict:
    return {k: v for k, v in p.items() if k != "identifier"}


def _setter_name(name: str) -> str:
    return DEFINED.get(name, name)


def _lines(text_json: dict | None) -> tuple[list[str], list[int]] | None:
    """Plain lines and list levels of canonical text, or None when it has inline objects."""
    lines, levels = [], []
    for p in (text_json or {}).get("paragraphs") or []:
        parts = []
        for c in p.get("contents") or []:
            if "run" not in c:
                return None
            parts.append(c["run"].get("string", ""))
        lines.append("".join(parts))
        levels.append(p.get("list_level") or 0)
    return lines, levels


def _plain_value(name: str, lines: list[str], levels: list[int]) -> Any:
    from ..deckyaml import nest_body

    if name == "title":
        return lines[0] if len(lines) == 1 else _OMIT
    if name == "body":
        return nest_body(lines, levels)
    if any(levels) or any("\n" in x for x in lines):
        return nest_body(lines, levels)
    return "\n".join(lines)


def _apply_plain(so: SlideObject, name: str, value: Any, where: str) -> None:
    from ..deckyaml import flatten_body

    set_visible(so, True)
    slide = Slide(contents=[so])
    if name == "title":
        lines, levels = [str(value)], None
    elif isinstance(value, list):
        lines, levels = flatten_body(value, where)
    elif value is None:
        lines, levels = None, None
    else:
        lines, levels = str(value).split("\n"), None
    try:
        set_slide_placeholder_text(slide, _setter_name(name), lines, list_levels=levels)
    except (KeyError, TypeError, ValueError) as e:
        raise FmtError(f"{where}: placeholder {name}: {e}") from None


def _text_keys(y: dict, index) -> dict:
    out = {k: y[k] for k in T.OBJECT_TEXT_KEYS if k in y and k != "style"}
    if (
        "style" in y
        and y["style"] is not None
        and not index.is_object_style(str(y["style"]), "textbox")
    ):
        out["style"] = y["style"]
    return out


def _root_yaml(case: str, root: str | None, ctx: O.DecodeCtx) -> dict:
    if root is None:
        return {}
    codec = O.BY_CASE[case]
    cls = _case_class(case)
    props = {
        k: v for k, v in ctx.index.flat_preset(root).items() if cls is None or k in cls.model_fields
    }
    try:
        return codec.decode(
            {"preset_identifier": root, **{k: ctx.index.canon(v) for k, v in props.items()}}, ctx
        )
    except Exception:
        return {}


def _case_class(case: str):
    import typing

    f = CanvasObject.model_fields.get(case)
    args = [a for a in typing.get_args(f.annotation) if a is not type(None)] if f else []
    return args[0] if args else None


def decode_placeholder(name: str, a: SlideObject | None, b: SlideObject, ctx: O.DecodeCtx) -> Any:
    """The YAML value of one placeholder, or _OMIT when the slide keeps the layout's."""
    tagged = name not in DEFINED
    if a is None:
        return {"hidden": True} if tagged else {"removed": True}
    va, vb = is_visible(a), is_visible(b)
    case_a, pa = _payload(a, ctx.index)
    case_b, pb = _payload(b, ctx.index)
    if case_a != case_b:
        raise O.Unsupported(f"{case_a} placeholder")
    if same(_sans_id(pa), _sans_id(pb)):
        if va == vb:
            return _OMIT
        if name == "slide_number":
            return va
        return {"hidden": not va}
    if va and name != "slide_number":
        ln = _lines(pa.get("text"))
        if ln is not None and ln[0]:
            value = _plain_value(name, *ln)
            if value is not _OMIT:
                sim = copy.deepcopy(b)
                try:
                    _apply_plain(sim, name, value, "import")
                    _, ps = _payload(sim, ctx.index)
                    if same(_sans_id(ps), _sans_id(pa)):
                        return value
                except FmtError:
                    pass
    O._load()
    if case_a not in O.BY_CASE:
        raise O.Unsupported(f"{case_a} placeholder")
    codec = O.BY_CASE[case_a]
    ya, yb = codec.decode(pa, ctx), codec.decode(pb, ctx)
    out: dict[str, Any] = {}
    tk_a = _text_keys(ya, ctx.index)
    tk_b = _text_keys(yb, ctx.index)
    if not same(pa.get("text"), pb.get("text")):
        if "text" in ya:
            out["text"] = ya["text"]
        else:  # the codec's default text (a shape's single empty paragraph)
            from .obj_shape import EMPTY_TEXT

            out["text"] = copy.deepcopy(EMPTY_TEXT) if case_a == "shape" else None
        out.update(tk_a)
    root_y = None
    for k in [*ya, *[k for k in yb if k not in ya]]:
        if k == "text" or k in tk_a or k in tk_b:
            continue
        if k in ya and k in yb and same(ya[k], yb[k]):
            continue
        if k in ya:
            out[k] = ya[k]
        elif k in GEOMETRY_RESET:
            out[k] = GEOMETRY_RESET[k]
        elif k == "style":
            root = ctx.index.default_object_root(case_a)
            out[k] = ctx.index.object_style_name(case_a, root) if root else None
        else:
            if root_y is None:
                root_y = _root_yaml(case_a, pa.get("preset_identifier"), ctx)
            out[k] = root_y.get(k)
    if not out:  # differences below the YAML precision (float32 noise)
        if va == vb:
            return _OMIT
        return va if name == "slide_number" else {"hidden": not va}
    if not va:
        out = {"hidden": True, **out}
    elif not vb:
        out = {"hidden": False, **out}
    return out


def encode_placeholder(
    name: str, value: Any, so: SlideObject, ctx: O.EncodeCtx, where: str
) -> bool:
    """Applies a placeholder value to ``so`` in place. Returns False when the
    placeholder is removed from the slide."""
    if isinstance(value, bool):
        set_visible(so, value)
        return True
    if not isinstance(value, dict):
        _apply_plain(so, name, value, where)
        return True
    if value.get("removed") or (value.get("hidden") and name not in DEFINED):
        return False
    set_visible(so, not value.get("hidden", False))
    changes = {k: v for k, v in value.items() if k not in ("hidden", "removed")}
    if not changes:
        return True
    case, pb = _payload(so, ctx.index)
    O._load()
    codec = O.BY_CASE.get(case)
    if codec is None:
        raise FmtError(f"{where}: placeholder {name} holds a {case}, which keydeck cannot edit yet")
    dctx = O.DecodeCtx(index=ctx.index, media=_no_media, palette=ctx.palette)
    yb = codec.decode(pb, dctx)
    tk_b = _text_keys(yb, ctx.index)
    tk_c = _text_keys(changes, ctx.index)
    if tk_c and "text" not in changes:
        changes = {**changes, "text": yb.get("text")}
        tk_c = {**tk_b, **tk_c}
    merged = {k: v for k, v in yb.items() if k != "text" and k not in tk_b}
    merged.update({k: v for k, v in changes.items() if k != "text" and k not in tk_c})
    merged["text"] = None
    payload = codec.encode(codec.kinds[-1], merged, ctx, f"{where} {name}")
    if "text" in changes:
        from .obj_text import default_paragraph_style

        s0 = default_paragraph_style(ctx.index, payload.get("preset_identifier"))
        payload["text"] = T.encode_text(changes["text"], tk_c, ctx, s0, f"{where} {name}")
    elif pb.get("text") is not None:
        payload["text"] = pb["text"]
    if pb.get("identifier"):
        payload["identifier"] = pb["identifier"]
    cj = ctx.index.keep_clears({case: payload}, CanvasObject)
    so.object = CanvasObject.model_validate(cj, context=ctx.index.context)
    return True


def _no_media(r: dict, where: str) -> str:
    return (r.get("indirect") or {}).get("filename", "")


# --- slides ---------------------------------------------------------------------------


def _tokens(contents: list[SlideObject], base_layout_ids: dict[str, int]) -> list[Any]:
    """A token per slide object: placeholder name, ``layout N`` or None (user object)."""
    out: list[Any] = []
    seen: dict[str, int] = {}
    for so in contents:
        name = placeholder_name(so)
        if name is not None:
            seen[name] = seen.get(name, 0) + 1
            out.append(name if seen[name] == 1 else f"{name}#{seen[name]}")
            continue
        if so.source_kind == SourceKind.LAYOUT:
            ident = getattr(so.object.union_primary()[1], "identifier", None)
            n = base_layout_ids.get(ident)
            out.append(f"layout {n}" if n else None)
            continue
        out.append(None)
    return out


def _layout_ids(base: list[SlideObject]) -> dict[str, int]:
    ids: dict[str, int] = {}
    for so in base:
        if so.source_kind == SourceKind.LAYOUT and placeholder_name(so) is None:
            ident = getattr(so.object.union_primary()[1], "identifier", None)
            if ident:
                ids[ident] = len(ids) + 1
    return ids


def _default_order(btok: list, sos: dict, removed: set, n: int) -> list:
    """Layout contents in layout order, then the objects, then hidden placeholders."""
    toks = [t for t in btok if t is not None and t not in removed]
    shown = [t for t in toks if t.startswith("layout ") or is_visible(sos[t])]
    hidden = [t for t in toks if t not in shown]
    return [*shown, *range(1, n + 1), *hidden]


def layout_names(theme) -> list[tuple[str, Any]]:
    """(deck.yaml name, layout) per layout; a repeated name gets ``#2``, ``#3``..."""
    seen: dict[str, int] = {}
    out = []
    for lay in theme.slide_layouts or []:
        n = seen[lay.name] = seen.get(lay.name, 0) + 1
        out.append((lay.name if n == 1 else f"{lay.name}#{n}", lay))
    return out


def resolve_layout(theme, name: str):
    """The layout a deck.yaml layout name means (exact name first), or None."""
    for yname, lay in layout_names(theme):
        if yname == name:
            return lay
    return None


def layout_ref(theme, lay) -> str:
    """What to pass to slide_from_layout so it picks exactly this layout: the name when
    it is unique, else the identifier."""
    same_name = [x for x in theme.slide_layouts or [] if x.name == lay.name]
    return lay.name if len(same_name) == 1 or not lay.identifier else lay.identifier


def decode_slide(slide: Slide, layout, theme, ctx: O.DecodeCtx, on_unsupported) -> dict:
    """Slide model -> deck.yaml slide mapping (without notes and skipped).

    ``on_unsupported(kind)`` is called for each object with no codec; the object is
    then left out (the caller decides whether that is an error)."""
    yname = next((n for n, lay in layout_names(theme) if lay is layout), layout.name)
    spec: dict[str, Any] = {"layout": yname}
    base = slide_from_layout(theme, layout_ref(theme, layout)).contents or []
    lids = _layout_ids(base)
    btok = _tokens(base, lids)
    actual = slide.contents or []
    atok = _tokens(actual, lids)
    by_b = {t: so for t, so in zip(btok, base, strict=True) if t is not None}
    by_a = {t: so for t, so in zip(atok, actual, strict=True) if t is not None}
    placeholders: dict[str, Any] = {}
    dropped: set[str] = set()
    for t in [*by_b, *[t for t in by_a if t not in by_b]]:
        if t.startswith("layout "):
            continue
        b = by_b.get(t)
        if b is None:
            on_unsupported(f"placeholder {t} not in layout")
            dropped.add(t)
            continue
        try:
            v = decode_placeholder(t.split("#")[0], by_a.get(t), b, ctx)
        except O.Unsupported as e:
            on_unsupported(e.kind)
            continue
        if v is _OMIT:
            continue
        if t in SLIDE_KEYS:
            spec[t] = v
        else:
            placeholders[t] = v
    if placeholders:
        spec["placeholders"] = placeholders
    if not slide.background.is_not_set:
        bg = None
        if slide.background.is_value:
            bj = slide.background.get().model_dump(mode="json", context=ctx.index.context)
            bg = strip(bj).get("standard")
        lay_bg = (
            strip(layout.background.model_dump(mode="json", context=ctx.index.context)).get(
                "standard"
            )
            if layout.background is not None
            else None
        )
        if bg is None or not same(bg, lay_bg):
            spec["background"] = (
                decode_fill(ctx.index.canon(bg), lambda r: ctx.media(r, "images"))
                if bg is not None
                else "none"
            )
    if slide.depth not in (None, 1):
        spec["depth"] = slide.depth
    objects: list[dict] = []
    raw_ids: list[str | None] = []
    order: list[Any] = []
    for t, so in zip(atok, actual, strict=True):
        if t is not None:
            if t not in dropped:
                order.append(t)
            continue
        if so.source_kind == SourceKind.LAYOUT:
            on_unsupported("layout object not in layout")
            continue
        cj = ctx.index.canon(so.object.model_dump(mode="json", context=ctx.index.context))
        try:
            objects.append(O.decode_canvas(cj, ctx))
        except O.Unsupported as e:
            on_unsupported(e.kind)
            continue
        raw_ids.append(raw_id(cj))
        order.append(len(objects))
    named = {}
    for t, so in zip(atok, actual, strict=True):
        if t is not None and not t.startswith("layout "):
            named.setdefault(getattr(so.object.union_primary()[1], "identifier", None), t)
    link_anchors(objects, raw_ids, named)
    if objects:
        spec["objects"] = objects
    removed = {
        t
        for t, v in placeholders.items()
        if isinstance(v, dict) and (v.get("hidden") or v.get("removed"))
    }
    removed |= {t for t in SLIDE_KEYS if isinstance(spec.get(t), dict) and spec[t].get("removed")}
    vis = {t: by_a.get(t, by_b.get(t)) for t in by_b}
    if order != _default_order(btok, vis, removed, len(objects)):
        spec["order"] = order
    return spec


def build_slide(
    spec: dict, theme, ctx: O.EncodeCtx, where: str, extra_placeholder=None, make_object=None
) -> Slide:
    """deck.yaml slide mapping -> Slide model (layout, placeholders, objects, order)."""
    lay = resolve_layout(theme, spec["layout"])
    if lay is None:
        raise FmtError(f"{where}: no layout {spec['layout']!r} in the base theme")
    slide = slide_from_layout(theme, layout_ref(theme, lay))
    base = slide.contents or []
    lids = _layout_ids(base)
    btok = _tokens(base, lids)
    by_tok = {t: so for t, so in zip(btok, base, strict=True) if t is not None}
    values: dict[str, Any] = {}
    for k in SLIDE_KEYS:
        if k in spec:
            values[k] = spec[k]
    for k, v in (spec.get("placeholders") or {}).items():
        values[{v2: k2 for k2, v2 in DEFINED.items()}.get(k, k)] = v
    if extra_placeholder:
        values.update(extra_placeholder)
    removed: set[str] = set()
    for t, v in values.items():
        so = by_tok.get(t)
        if so is None:
            raise FmtError(
                f"{where}: layout {spec['layout']!r} has no placeholder {t!r} "
                f"(has {', '.join(x for x in by_tok if not x.startswith('layout '))})"
            )
        try:
            kept = encode_placeholder(t.split("#")[0], v, so, ctx, where)
        except FmtError as e:
            raise located(e, f"{where} {t}") from None
        except (ValueError, TypeError) as e:
            raise FmtError(f"{where} {t}: {error_text(e)}") from None
        if not kept:
            removed.add(t)
    objs = []
    for j, o in enumerate(spec.get("objects") or [], 1):
        ow = f"{where} object {j}"
        if make_object is not None:
            objs.append(make_object(o, ow))
            continue
        try:
            co = CanvasObject.model_validate(O.encode_object(o, ctx, ow), context=ctx.index.context)
        except FmtError:
            raise
        except (ValueError, TypeError) as e:  # pydantic validation of a long-tail value
            raise FmtError(f"{ow}: {error_text(e)}") from None
        objs.append(SlideObject(object=co, source_kind=SourceKind.USER))
    order = spec.get("order")
    if order is None:
        order = _default_order(btok, by_tok, removed, len(objs))
    contents = []
    seen: set = set()
    for t in order:
        if t in seen:
            raise FmtError(f"{where}: order lists {t!r} twice")
        seen.add(t)
        if isinstance(t, int) and not isinstance(t, bool):
            if not 1 <= t <= len(objs):
                raise FmtError(f"{where}: order names object {t}, but there are {len(objs)}")
            contents.append(objs[t - 1])
        elif t in removed:
            raise FmtError(f"{where}: order names {t!r}, which this slide removes")
        elif t in by_tok:
            contents.append(by_tok[t])
        else:
            raise FmtError(f"{where}: order names {t!r}, which is not on this slide")
    # Anything order leaves out goes on top, placeholders first, then objects.
    contents += [so for t, so in by_tok.items() if t not in seen and t not in removed]
    contents += [o for j, o in enumerate(objs, 1) if j not in seen]
    slide.contents = contents
    if "background" in spec:
        bg = spec["background"]
        if bg == "none" or bg is None:
            slide.background = None
        else:
            try:
                fill = encode_fill(bg, ctx.palette, lambda p: ctx.media(p, where))
                slide.background = SlideBackground.model_validate(
                    {"standard": fill}, context=ctx.index.context
                )
            except FmtError as e:
                raise located(e, f"{where} background") from None
            except (ValueError, TypeError) as e:
                raise FmtError(f"{where} background: {error_text(e)}") from None
    if "depth" in spec:
        slide.depth = spec["depth"]
    return slide
