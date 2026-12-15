"""Text boxes: ``{text: ..., x, y, width, height, ...box keys}``.

Box keys: ``padding`` (number or ``{top, right, bottom, left}``), ``valign``,
``columns`` (a count, ``{count, gutter}``, or the library form), ``shrink``, plus every
other ``LayoutProperties`` field by its library name. ``paragraph_properties`` holds the
box's own paragraph defaults with the paragraph keys of ``text.py``.
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import LayoutProperties, Textbox

from . import text as T
from .objects import (
    COMMON_KEYS,
    Codec,
    DecodeCtx,
    EncodeCtx,
    decode_common,
    encode_common,
    object_style,
    style_root,
)
from .values import FmtError, need_num, num, strip

LAYOUT_FIELDS = frozenset(LayoutProperties.model_fields) - {"preset_identifier"}
BOX_ALIASES = {"valign": "vertical_alignment", "shrink": "shrink_to_fit"}
BOX_KEYS = (LAYOUT_FIELDS - set(BOX_ALIASES.values())) | set(BOX_ALIASES)
DEFAULT_GEOMETRY = {"x": 100, "y": 100, "width": 800, "height": 80}


def default_paragraph_style(index, root: str | None) -> str | None:
    """The paragraph style a text box's paragraphs use unless they name another: the
    root of the paragraph properties in the box's own style root."""
    if root is None or root not in index.presets:
        return None
    pp = (index.presets[root].properties or {}).get("paragraph_properties") or {}
    pid = pp.get("preset_identifier") if isinstance(pp, dict) else None
    return index.root(pid) if pid else None


def decode_layout(lp: dict) -> dict:
    out: dict[str, Any] = {}
    for k, v in strip(lp).items():
        if k == "padding" and isinstance(v, dict):
            sides = {s: v[s] for s in ("top", "right", "bottom", "left") if s in v}
            vals = set(sides.values())
            out["padding"] = (
                num(next(iter(vals)))
                if len(sides) == 4 and len(vals) == 1
                else {s: num(x) for s, x in sides.items()}
            )
        elif k == "columns":
            if v == "single" or v == {"single": True}:
                out["columns"] = 1
            elif (
                isinstance(v, dict)
                and set(v) == {"equal"}
                and set(v["equal"])
                <= {
                    "count",
                    "gutter_width",
                }
            ):
                eq = v["equal"]
                if set(eq) == {"count"}:
                    out["columns"] = eq["count"]
                else:
                    out["columns"] = {"count": eq["count"], "gutter": num(eq["gutter_width"])}
            else:
                out["columns"] = v
        elif k in BOX_ALIASES.values():
            out[next(a for a, b in BOX_ALIASES.items() if b == k)] = v
        else:
            out[k] = num(v)
    return out


def encode_layout(d: dict) -> dict:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k == "padding":
            if isinstance(v, dict):
                extra = set(v) - {"top", "right", "bottom", "left"}
                if extra:
                    raise FmtError(f"padding has unknown keys {sorted(extra)}")
                out[k] = {s: need_num(x, f"padding {s}") for s, x in v.items()}
            else:
                p = need_num(v, "padding")
                out[k] = {"top": p, "right": p, "bottom": p, "left": p}
        elif k == "columns":
            if v == 1:
                out[k] = "single"
            elif isinstance(v, int) and not isinstance(v, bool) and v > 1:
                out[k] = {"equal": {"count": v}}
            elif isinstance(v, dict) and set(v) <= {"count", "gutter"} and "count" in v:
                eq: dict[str, Any] = {"count": v["count"]}
                if "gutter" in v:
                    eq["gutter_width"] = need_num(v["gutter"], "columns gutter")
                out[k] = {"equal": eq}
            else:
                out[k] = v
        elif k in BOX_ALIASES:
            out[BOX_ALIASES[k]] = v
        elif k in LAYOUT_FIELDS:
            out[k] = v
        else:
            raise FmtError(f"unknown text box key {k!r}")
    return out


def decode_box(payload: dict, ctx: DecodeCtx, out: dict, kind: str, cls) -> None:
    """Text, style, box keys and common keys of a text container into ``out``."""
    style_out: dict[str, Any] = {}
    root = object_style(payload, kind, ctx.index, style_out)
    s0 = default_paragraph_style(ctx.index, root)
    if "text" in payload:
        tv, tobj = T.decode_text(payload["text"], ctx, s0, lift_style=not style_out)
        out["text"] = tv
    else:
        tobj = {}
    decode_common(
        payload, ctx, out, cls, skip={"text", "layout_properties", "paragraph_properties"}
    )
    out.update(style_out)
    out.update(tobj)
    if payload.get("layout_properties"):
        out.update(decode_layout(payload["layout_properties"]))
    if payload.get("paragraph_properties"):
        pp = payload["paragraph_properties"]
        y = T.decode_para({k: v for k, v in pp.items() if k != "preset_identifier"}, ctx.index)
        if pp.get("preset_identifier"):
            y = {"style": ctx.index.text_style_name("paragraph", pp["preset_identifier"]), **y}
        out["paragraph_properties"] = y


def encode_box(obj: dict, ctx: EncodeCtx, kind: str, cls, where: str, skip=frozenset()) -> dict:
    payload: dict[str, Any] = {}
    root = style_root(obj, kind, ctx.index)
    if root is not None:
        payload["preset_identifier"] = root
    s0 = default_paragraph_style(ctx.index, root)
    tkeys = {k: obj[k] for k in T.OBJECT_TEXT_KEYS if k in obj}
    if "style" in tkeys and (
        obj["style"] is None or ctx.index.is_object_style(str(obj["style"]), kind)
    ):
        del tkeys["style"]
    try:
        if obj.get("text") is not None:
            payload["text"] = T.encode_text(obj["text"], tkeys, ctx, s0, where)
        box = {k: obj[k] for k in BOX_KEYS if k in obj}
        if box:
            payload["layout_properties"] = encode_layout(box)
        if "paragraph_properties" in obj:
            if not isinstance(obj["paragraph_properties"], dict | None):
                raise FmtError("paragraph_properties must be a mapping")
            pp = dict(obj["paragraph_properties"] or {})
            enc: dict[str, Any] = {}
            if "style" in pp:
                enc["preset_identifier"] = ctx.index.text_style_id(
                    "paragraph", str(pp.pop("style"))
                )
            enc.update(T.encode_para(pp, ctx.palette, ctx.index))
            payload["paragraph_properties"] = enc
    except FmtError as e:
        raise FmtError(f"{where}: {e}") from None
    done = {"text", "paragraph_properties", *T.OBJECT_TEXT_KEYS, *BOX_KEYS, *skip}
    encode_common(obj, ctx, payload, cls, skip=done, where=where)
    return payload


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    out: dict[str, Any] = {}
    decode_box(payload, ctx, out, "textbox", Textbox)
    if "text" not in out:
        out = {"text": None, **out}
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    obj = {**{k: v for k, v in DEFAULT_GEOMETRY.items() if k not in obj}, **obj}
    return encode_box(obj, ctx, "textbox", Textbox, where)


def _keys(kind: str) -> set[str]:
    return (
        COMMON_KEYS
        | {"text", "paragraph_properties"}
        | set(T.OBJECT_TEXT_KEYS)
        | BOX_KEYS
        | (set(Textbox.model_fields) - {"preset_identifier", "identifier"})
    )


CODEC = Codec(case="textbox", kinds=("text",), decode=_decode, encode=_encode, keys=_keys)
