"""Tables: ``{table: {...}, x, y, width, height, description, lock_aspect}``.

The ``table`` mapping:

- ``rows``: a list of rows, each a list of cells, top to bottom and left to right. A
  cell is ``null`` (empty), a string or a list of paragraphs (rich text, as in
  ``text.py``), a number, or a mapping with ``text`` (rich text), ``number``, ``value``
  (the displayed string; alone it makes a cell without typed value), ``unformatted``
  (another typed value, library form), ``format`` (a format type such as ``number``,
  or the library mapping), ``cell`` (fill, valign, padding, wrap), ``paragraph`` (the
  cell's paragraph defaults, paragraph and character keys of ``text.py`` plus
  ``style``; ``applies_to_text: true`` means every paragraph of the cell's text also
  carries these values), ``strokes`` (``top``, ``bottom``, ``left``, ``right``),
  ``formula`` (``"=A1+B1"``, or ``{expression, references}`` with ``cell: A1`` or
  ``A1:B2`` references), ``conditional_style`` (an index into
  ``conditional_styles``), plus the object-level text keys and character keys
  (``font``, ``size``, ``color``, ``bold``, ``italic``, ...) for every run.
- ``header_rows``, ``header_columns``, ``footer_rows``: region sizes.
- ``column_count``: only when the rows and widths do not give the column count.
- ``column_width`` / ``row_height``: the table defaults (without them and without
  per-column widths or per-row heights, the object's width and height are split
  evenly); ``column_widths`` / ``row_heights``: one entry per column or row, ``null``
  for the default.
- ``hidden_rows``, ``hidden_columns``, ``filtered_rows``: 0-based indexes.
- ``merges``: ``[row, column, rows, columns]`` per merged range (0-based).
- ``cell_defaults``: cell keys shared by every cell (import lifts them).
- ``style``: the theme table style slot, ``table-N`` (``table-0`` is the default and
  omitted, ``null`` means no table style).
- ``overall``, ``body``, ``header_row``, ``header_column``, ``footer_row``: region
  overrides. A region holds ``cell``, ``text`` and ``strokes`` mappings; each mapping
  lists only what differs from the table style, plus ``style`` when it adopts another
  root (``null`` for none). ``null`` for the whole mapping means the region has no
  such properties. ``all_regions`` holds a ``cell`` or ``text`` mapping that every
  region shares.
- ``column_props`` / ``row_props``: ``{index: {cell, paragraph, format, title, ...}}``
  for column and row defaults.
- ``conditional_styles``: a list of ``{rules: [{predicate, cell, text, preset_kind}]}``.
- ``title`` / ``caption``: a string, or ``{string|text, visible, paragraph, ...box}``.

Row, column and conditional style identifiers are generated at build (``R0``, ``C0``,
``S0``) and never appear in YAML; merges and formulas use positions instead.
"""

from __future__ import annotations

import datetime
import math
import re
import struct
from typing import Any

from creator_studio_doc_format.core import Table
from creator_studio_doc_format.core.models import FormatType

from ..deckyaml import FlowList
from . import text as T
from .obj_text import decode_layout, encode_layout
from .objects import Codec, DecodeCtx, EncodeCtx, decode_common, encode_common
from .values import (
    FmtError,
    decode_fill,
    decode_stroke,
    encode_fill,
    encode_stroke,
    num,
    same,
    strip,
)

REGIONS = ("body", "header_row", "header_column", "footer_row")
_CAMEL = {
    "body": "body",
    "header_row": "headerRow",
    "header_column": "headerColumn",
    "footer_row": "footerRow",
}
_BAGS = (("cell", "cell"), ("text", "text"), ("strokes", "stroke"))
_FORMULA_IDS = (
    "start_row_identifier",
    "start_column_identifier",
    "end_row_identifier",
    "end_column_identifier",
)
TABLE_KEYS = {
    "rows",
    "header_rows",
    "header_columns",
    "footer_rows",
    "column_count",
    "column_width",
    "column_widths",
    "row_height",
    "row_heights",
    "hidden_rows",
    "hidden_columns",
    "filtered_rows",
    "merges",
    "cell_defaults",
    "style",
    "overall",
    *REGIONS,
    "all_regions",
    "column_props",
    "row_props",
    "title",
    "caption",
    "title_border",
    "conditional_styles",
    "custom_formats",
    "transformation",
    "preset",
}
# Character keys a cell may carry for all of its runs (font, size and color are
# object-level text keys already).
CELL_CHAR_KEYS = frozenset(T.PARA_CHAR_KEYS) - set(T.OBJECT_TEXT_KEYS)
CELL_KEYS = (
    {
        "text",
        "number",
        "value",
        "unformatted",
        "format",
        "cell",
        "paragraph",
        "strokes",
        "formula",
        "spill",
        "anchored_objects",
        "conditional_style",
    }
    | set(T.OBJECT_TEXT_KEYS)
    | CELL_CHAR_KEYS
)
OBJECT_KEYS = {
    "table",
    "id",
    "x",
    "y",
    "width",
    "height",
    "angle",
    "flip",
    "auto_width",
    "auto_height",
    "lock_aspect",
    "description",
}
_HANDLED = frozenset(Table.model_fields) - {
    "identifier",
    "geometry",
    "aspect_ratio_locked",
    "description",
}
_DEFAULT_COLUMN_WIDTH = 98
_DEFAULT_ROW_HEIGHT = 20
FORMAT_TYPES = tuple(e.value for e in FormatType)
FORMAT_ALIASES = {
    "percent": "percentage",
    "date": "date_time",
    "time": "date_time",
    "datetime": "date_time",
    "bool": "boolean",
    "numeral": "base",
}
VALIGN = {"top": "top", "center": "center", "middle": "center", "bottom": "bottom"}
CELL_PROP_KEYS = ("fill", "valign", "padding", "wrap")
_SHARE_FLAG = "applies_to_text"


# --- A1 notation -------------------------------------------------------------------------


def column_name(c: int) -> str:
    s = ""
    c += 1
    while c:
        c, rem = divmod(c - 1, 26)
        s = chr(65 + rem) + s
    return s


def a1(r: int, c: int) -> str:
    return f"{column_name(c)}{r + 1}"


_A1_RE = re.compile(r"^([A-Z]+)(\d+)$")


def parse_a1(s: Any) -> tuple[int, int]:
    m = _A1_RE.match(str(s).strip().upper())
    if not m or int(m.group(2)) < 1:
        raise FmtError(f"cell reference {s!r} is not in A1 notation (column letters, row from 1)")
    c = 0
    for ch in m.group(1):
        c = c * 26 + ord(ch) - 64
    return int(m.group(2)) - 1, c - 1


def _range_a1(r0: int, c0: int, r1: int | None, c1: int | None) -> str:
    if r1 is None or c1 is None or (r1, c1) == (r0, c0):
        return a1(r0, c0)
    return f"{a1(r0, c0)}:{a1(r1, c1)}"


def parse_range(s: Any, size: tuple[int, int] | None = None) -> tuple[int, int, int, int]:
    """``A1`` or ``A1:B2`` -> (row0, col0, row1, col1), checked against ``size``."""
    if not isinstance(s, str):
        raise FmtError(f"cell range must be text such as A1 or A1:B2, not {s!r}")
    a, _, b = s.partition(":")
    r0, c0 = parse_a1(a)
    r1, c1 = parse_a1(b) if b else (r0, c0)
    if r1 < r0 or c1 < c0:
        raise FmtError(f"cell range {s!r} must go from top left to bottom right")
    if size is not None and (r1 >= size[0] or c1 >= size[1]):
        last = a1(size[0] - 1, size[1] - 1)
        raise FmtError(f"cell range {s!r} is outside the table (A1:{last})")
    return r0, c0, r1, c1


def _row_id(r: int) -> str:
    return f"R{r}"


def _col_id(c: int) -> str:
    return f"C{c}"


def _set_id(i: int) -> str:
    return f"S{i}"


# --- numbers -------------------------------------------------------------------------------


def _f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


def _exact_size(v: Any) -> Any:
    """A column width or row height exactly as stored (geometry is never rounded)."""
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    from .values import coord

    return coord(v)


def short(v: Any) -> Any:
    """A size as YAML shows it: the shortest decimal with the same float32 value."""
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    if not math.isfinite(v) or _f32(v) != v:
        return num(v)
    for d in range(0, 10):
        r = round(v, d)
        if _f32(r) == _f32(v):
            return num(r)
    return num(v)


# --- property bags -----------------------------------------------------------------------


def _stroke_in(v: Any) -> Any:
    if isinstance(v, str):
        v = {v: True}
    return decode_stroke(v)


def _decode_cellprops(ov: dict, ctx: DecodeCtx) -> dict:
    out: dict[str, Any] = {}
    for k, v in ov.items():
        if k == "fill":
            out["fill"] = decode_fill(v, lambda r: ctx.media(r, "images"))
        elif k == "vertical_alignment":
            out["valign"] = v
        elif k == "padding" and isinstance(v, dict):
            out["padding"] = decode_layout({"padding": v})["padding"]
        elif k == "text_wrap":
            out["wrap"] = v
        else:
            out[k] = num(strip(v))
    return out


def _encode_cellprops(d: dict, ctx: EncodeCtx, where: str) -> dict:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k == "fill":
            out["fill"] = encode_fill(v, ctx.palette, lambda p: ctx.media(p, where))
        elif k in ("valign", "vertical_alignment"):
            if v not in VALIGN:
                raise FmtError(f"valign must be top, center or bottom, not {v!r}")
            out["vertical_alignment"] = VALIGN[v]
        elif k == "padding":
            out["padding"] = encode_layout({"padding": v})["padding"]
        elif k in ("wrap", "text_wrap"):
            if not isinstance(v, bool):
                raise FmtError(f"wrap must be true or false, not {v!r}")
            out["text_wrap"] = v
        else:
            raise FmtError(
                f"unknown cell property {k!r} (cell properties are {', '.join(CELL_PROP_KEYS)}; "
                "text keys such as color go on the cell itself or in paragraph)"
            )
    return out


def _decode_strokeprops(ov: dict) -> dict:
    return {k: (_stroke_in(v) if k.endswith("_stroke") else num(strip(v))) for k, v in ov.items()}


def _encode_strokeprops(d: dict, ctx: EncodeCtx) -> dict:
    return {
        k: (encode_stroke(v, ctx.palette) if k.endswith("_stroke") else v) for k, v in d.items()
    }


def _decode_overall(ov: dict, ctx: DecodeCtx) -> dict:
    out: dict[str, Any] = {}
    for k, v in ov.items():
        if k == "stroke_presets":
            continue  # choices offered in Keynote's border menu, not drawn strokes
        if k == "has_alternating_rows":
            out["alternating_rows"] = v
        elif k == "alternating_rows_fill":
            out["alternating_fill"] = decode_fill(v, lambda r: ctx.media(r, "images"))
        else:
            out[k] = num(strip(v))
    return out


def _encode_overall(d: dict, ctx: EncodeCtx, where: str) -> dict:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k == "alternating_rows":
            out["has_alternating_rows"] = v
        elif k == "alternating_fill":
            out["alternating_rows_fill"] = encode_fill(
                v, ctx.palette, lambda p: ctx.media(p, where)
            )
        else:
            out[k] = v
    return out


def flat_chars(y: dict) -> dict:
    """Moves a paragraph bag's ``character_properties`` to its top level when no key
    collides, so ``{bold: true}`` reads like a rich text paragraph."""
    cp = y.get("character_properties")
    if not isinstance(cp, dict) or not cp:
        return y
    rest = {k: v for k, v in y.items() if k != "character_properties"}
    if set(cp) & set(rest) or not set(cp) <= T.CHAR_KEYS or set(cp) & T.PARA_STYLE_KEYS:
        return y
    return {**rest, **cp}


def nest_chars(d: dict) -> dict:
    """Inverse of ``flat_chars``: character keys go into ``character_properties``."""
    chars = {k: v for k, v in d.items() if k in T.CHAR_KEYS and k not in T.PARA_STYLE_KEYS}
    if not chars:
        return d
    out = {k: v for k, v in d.items() if k not in chars}
    cp = out.get("character_properties") or {}
    if not isinstance(cp, dict):
        raise FmtError("character_properties must be a mapping")
    out["character_properties"] = {**cp, **chars}
    return out


def _bag_root_name(kind: str, root: str | None, index) -> Any:
    if root is None:
        return None
    if kind == "text":
        return index.text_style_name("paragraph", root)
    return root


def _bag_root_id(kind: str, name: Any, index) -> str | None:
    if name is None:
        return None
    if kind == "text":
        return index.text_style_id("paragraph", str(name))
    return index.object_style_id(str(name))


def _decode_props(kind: str, ov: dict, ctx: DecodeCtx) -> dict:
    if kind == "cell":
        return _decode_cellprops(ov, ctx)
    if kind == "text":
        return T.decode_para(ov, ctx.index)
    if kind == "stroke":
        return _decode_strokeprops(ov)
    return _decode_overall(ov, ctx)


def _encode_props(kind: str, d: dict, ctx: EncodeCtx, where: str) -> dict:
    if kind == "cell":
        return _encode_cellprops(d, ctx, where)
    if kind == "text":
        return T.encode_para(nest_chars(d), ctx.palette, ctx.index)
    if kind == "stroke":
        return _encode_strokeprops(d, ctx)
    return _encode_overall(d, ctx, where)


def _decode_bag(
    bj: dict, kind: str, ctx: DecodeCtx, default_root: str | None, nested: bool = False
) -> dict:
    """A bag as YAML: overrides plus ``style`` when its root is not ``default_root``.
    Text bags show character keys at the top level unless ``nested``."""
    root = bj.get("preset_identifier")
    out: dict[str, Any] = {}
    if root != default_root:
        out["style"] = _bag_root_name(kind, root, ctx.index)
    out.update(_decode_props(kind, {k: v for k, v in bj.items() if k != "preset_identifier"}, ctx))
    return out if nested or kind != "text" else flat_chars(out)


def _encode_bag(d: Any, kind: str, ctx: EncodeCtx, default_root: str | None, where: str) -> dict:
    if not isinstance(d, dict):
        raise FmtError(f"{where}: must be a mapping, not {d!r}")
    d = {k: v for k, v in d.items() if k != _SHARE_FLAG}
    root = _bag_root_id(kind, d.pop("style"), ctx.index) if "style" in d else default_root
    out: dict[str, Any] = {}
    if root is not None:
        out["preset_identifier"] = root
    try:
        out.update(_encode_props(kind, d, ctx, where))
    except FmtError as e:
        raise FmtError(f"{where}: {e}") from None
    return out


# --- table style slots ------------------------------------------------------------------


def expected_roots(index, slot: int | None) -> dict[str, str | None]:
    """Visual property field (and ``title``) -> the root the table style slot gives it."""
    if slot is None:
        return {}
    coll = index.table_styles[slot] if slot < len(index.table_styles) else {}

    def pick(ckey: str, fallback: str) -> str | None:
        e = coll.get(ckey) or {}
        pid = (e.get("properties") or {}).get("preset_identifier")
        if pid and pid in index.presets:
            return index.root(pid)
        return fallback if fallback in index.presets else None

    out = {"overall_properties": pick("overall_style", f"table-{slot}-tableStyle")}
    for r in REGIONS:
        c = _CAMEL[r]
        out[f"{r}_cell_properties"] = pick(f"{r}_cell_style", f"tableCell-{slot}-{c}Style")
        out[f"{r}_text_properties"] = pick(f"{r}_text_style", f"tableCellText-{slot}-{c}Style")
        out[f"{r}_stroke_properties"] = pick(
            f"{r}_stroke_style", f"table-{slot}-tableStyle-{c}Strokes"
        )
    out["title"] = pick("table_name_style", f"tableName-{slot}-textStyle")
    return out


def table_slots(index) -> list[int]:
    """Table style slots the base theme has."""
    if index.table_styles:
        return list(range(len(index.table_styles)))
    return sorted(
        int(m.group(1))
        for pid in index.presets
        if (m := re.match(r"^table-(\d+)-tableStyle$", pid))
    )


def _slot_of(vp: dict | None) -> int | None:
    if not vp:
        return None
    ov = vp.get("overall_properties") or {}
    m = re.match(r"^table-(\d+)-tableStyle$", str(ov.get("preset_identifier") or ""))
    if m:
        return int(m.group(1))
    for v in vp.values():
        if isinstance(v, dict) and v.get("preset_identifier"):
            m = re.match(r"^table\w*-(\d+)-", v["preset_identifier"])
            return int(m.group(1)) if m else 0
    return None


def _region_fields(region: str) -> list[tuple[str, str, str]]:
    """(yaml key, bag kind, visual property field) for one region."""
    return [(y, kind, f"{region}_{kind}_properties") for y, kind in _BAGS]


def _region_of(r: int, c: int, nrows: int, hr: int, hc: int, fr: int) -> str:
    # VisualProperties in creator_studio_doc_format says only that each header or
    # footer region overrides the body; it does not say which wins where footer rows
    # cross header columns. This follows semdiff: header rows, then footer rows, then
    # header columns.
    if r < hr:
        return "header_row"
    if r >= nrows - fr:
        return "footer_row"
    if c < hc:
        return "header_column"
    return "body"


def _text_root(vp: dict | None, region: str) -> str | None:
    """The paragraph style root that a region's cells start from."""
    vp = vp or {}
    bag = vp.get(f"{region}_text_properties")
    if not isinstance(bag, dict):
        bag = vp.get("body_text_properties")
    return bag.get("preset_identifier") if isinstance(bag, dict) else None


# --- labels (title, caption) ---------------------------------------------------------------


def _decode_label(lj: dict, ctx: DecodeCtx, expected: str | None) -> Any:
    y: dict[str, Any] = {}
    pp = lj.get("paragraph_properties")
    root = pp.get("preset_identifier") if isinstance(pp, dict) else None
    t = lj.get("text")
    if isinstance(t, dict) and set(t) == {"string"}:
        y["string"] = t["string"]
    elif t is not None:
        tv, tobj = T.decode_text(t, ctx, root)
        y["text"] = tv
        y.update(tobj)
    if lj.get("is_visible") is False:
        y["visible"] = False
    if isinstance(lj.get("layout_properties"), dict):
        lay = decode_layout(lj["layout_properties"])
        y.update(lay if lay else {"layout_properties": {}})
    if isinstance(pp, dict):
        y["paragraph"] = _decode_bag(pp, "text", ctx, expected)
    if set(y) == {"string"}:
        return y["string"]
    return y


def _encode_label(v: Any, ctx: EncodeCtx, expected: str | None, where: str) -> dict:
    if isinstance(v, str):
        return {"text": {"string": v}}
    if not isinstance(v, dict):
        raise FmtError(f"{where}: must be text or a mapping")
    out: dict[str, Any] = {}
    root = None
    if "paragraph" in v:
        pp = _encode_bag(v["paragraph"] or {}, "text", ctx, expected, where)
        root = pp.get("preset_identifier")
        out["paragraph_properties"] = pp
    box: dict[str, Any] = {}
    for k, x in v.items():
        if k in ("string", "text", "visible", "paragraph", *T.OBJECT_TEXT_KEYS):
            continue
        if k == "layout_properties":
            out["layout_properties"] = x
        else:
            box[k] = x
    try:
        if box:
            out["layout_properties"] = encode_layout(box)
        if "string" in v:
            out["text"] = {"string": str(v["string"])}
        elif "text" in v:
            tkeys = {k: v[k] for k in T.OBJECT_TEXT_KEYS if k in v}
            out["text"] = T.encode_text(v["text"], tkeys, ctx, root, where)
    except FmtError as e:
        raise FmtError(f"{where}: {e}") from None
    if "visible" in v:
        out["is_visible"] = bool(v["visible"])
    return out


# --- cells ---------------------------------------------------------------------------------


def plain_text(tj: dict) -> str:
    """The display string Keynote stores next to a rich text value."""
    if "string" in tj and "paragraphs" not in tj:
        return str(tj.get("string") or "")
    lines = []
    for p in tj.get("paragraphs") or []:
        s = ""
        for c in p.get("contents") or []:
            run = c.get("run") or (c.get("hyperlink") or {}).get("run")
            if run:
                s += run.get("string") or ""
        lines.append(s)
    return "\n".join(lines)


def _num_str(n: Any) -> str:
    return str(num(n))


class _Ids:
    """Row, column and conditional style identifiers <-> positions."""

    def __init__(self, rows: dict[str, int], cols: dict[str, int], sets: dict[str, int]):
        self.rows, self.cols, self.sets = rows, cols, sets

    def rng(self, d: dict) -> str | None:
        try:
            r0 = self.rows[d["top_left_row_identifier"]]
            c0 = self.cols[d["top_left_column_identifier"]]
            r1 = self.rows[d["bottom_right_row_identifier"]]
            c1 = self.cols[d["bottom_right_column_identifier"]]
        except KeyError:
            return None
        return _range_a1(r0, c0, r1, c1)


def _range_json(s: str, size: tuple[int, int]) -> dict:
    r0, c0, r1, c1 = parse_range(s, size)
    return {
        "top_left_row_identifier": _row_id(r0),
        "top_left_column_identifier": _col_id(c0),
        "bottom_right_row_identifier": _row_id(r1),
        "bottom_right_column_identifier": _col_id(c1),
    }


def _decode_formula(f: dict, ids: _Ids) -> Any:
    if set(f) == {"display_string"}:
        return f["display_string"]
    if set(f) != {"id_based"}:
        return {"formula": f}
    ib = f["id_based"]
    refs = []
    for ref in ib.get("references") or []:
        try:
            if ref.get("table_identifier") is not None:
                raise KeyError  # another table: kept as written
            r0 = ids.rows[ref["start_row_identifier"]]
            c0 = ids.cols[ref["start_column_identifier"]]
            er, ec = ref.get("end_row_identifier"), ref.get("end_column_identifier")
            r1 = ids.rows[er] if er is not None else None
            c1 = ids.cols[ec] if ec is not None else None
        except KeyError:
            refs.append({"reference": ref})
            continue
        if (r1 is None) != (c1 is None):
            refs.append({"reference": ref})
            continue
        y = {k: v for k, v in ref.items() if k not in _FORMULA_IDS}
        y["cell"] = a1(r0, c0) if r1 is None else f"{a1(r0, c0)}:{a1(r1, c1)}"
        refs.append(y)
    out: dict[str, Any] = {"expression": ib["expression"]}
    if ib.get("references") is not None:
        out["references"] = refs
    return out


def _encode_formula(v: Any, size: tuple[int, int]) -> dict:
    if isinstance(v, str):
        return {"display_string": v}
    if not isinstance(v, dict):
        raise FmtError(f"formula must be text or a mapping, not {v!r}")
    if set(v) == {"formula"}:
        return v["formula"]
    if "expression" not in v:
        raise FmtError("formula mapping needs expression")
    ib: dict[str, Any] = {"expression": v["expression"]}
    if "references" in v:
        if not isinstance(v["references"], list):
            raise FmtError("formula references must be a list")
        refs = []
        for i, ref in enumerate(v["references"], 1):
            if isinstance(ref, dict) and set(ref) == {"reference"}:
                refs.append(ref["reference"])
                continue
            if not isinstance(ref, dict) or "cell" not in ref:
                raise FmtError(
                    f"formula reference {i} must be a mapping with placeholder and cell "
                    f"(such as {{placeholder: '{{ref0}}', cell: A1}}), not {ref!r}"
                )
            ref = dict(ref)
            r0, c0, r1, c1 = parse_range(ref.pop("cell"), size)
            ref["start_row_identifier"] = _row_id(r0)
            ref["start_column_identifier"] = _col_id(c0)
            if (r1, c1) != (r0, c0):
                ref["end_row_identifier"] = _row_id(r1)
                ref["end_column_identifier"] = _col_id(c1)
            refs.append(ref)
        ib["references"] = refs
    return {"id_based": ib}


def _decode_format(cf: Any) -> Any:
    cf = strip(cf)
    return cf["format_type"] if isinstance(cf, dict) and set(cf) == {"format_type"} else cf


def _encode_format(f: Any) -> dict:
    if isinstance(f, str):
        f = {"format_type": f}
    if not isinstance(f, dict):
        raise FmtError(f"format must be a format name or a mapping, not {f!r}")
    ft = f.get("format_type")
    if ft is not None:
        ft = FORMAT_ALIASES.get(ft, ft)
        if ft not in FORMAT_TYPES:
            raise FmtError(f"format {ft!r} is not one of {', '.join(FORMAT_TYPES)}")
        f = {**f, "format_type": ft}
    return f


def _text_items(tv: Any) -> list | None:
    if isinstance(tv, str):
        return tv.split("\n")
    return list(tv) if isinstance(tv, list) else None


def _join_items(items: list) -> Any:
    items = [_simple_para(p) for p in items]
    if items and all(isinstance(p, str) and "\n" not in p for p in items):
        return "\n".join(items)
    return items


def _simple_para(p: Any) -> Any:
    if isinstance(p, dict) and set(p) == {"text"} and isinstance(p["text"], str):
        return p["text"]
    return p


def _nonempty(p: Any) -> bool:
    if isinstance(p, str):
        return p != ""
    return bool(p.get("runs")) or p.get("text") not in (None, "")


def _share_base(items: list, tobj: dict, base: dict) -> bool:
    """Removes the cell's paragraph values from every paragraph that repeats them.
    Done only when every paragraph has every value (so ``_restore_base`` is exact)."""
    keys = {k: v for k, v in base.items() if k not in tobj and k != "style"}
    if not keys or not set(keys) <= T.PARA_STYLE_KEYS:
        return False
    for p in items:
        if not isinstance(p, dict) or "style" in p:
            return False
        for k, v in keys.items():
            if k not in p:
                return False
            if isinstance(v, dict) and (not isinstance(p[k], dict) or not set(v) <= set(p[k])):
                return False
    for p in items:
        for k, v in keys.items():
            if isinstance(v, dict):
                sub = {kk: vv for kk, vv in p[k].items() if not (kk in v and same(vv, v[kk]))}
                if sub:
                    p[k] = sub
                else:
                    del p[k]
            elif same(p[k], v):
                del p[k]
    return True


def _restore_base(items: list, tkeys: dict, base: dict) -> list:
    out = []
    for p in items:
        p = {"text": p} if isinstance(p, str) else dict(p)
        for k, v in base.items():
            if k in tkeys:
                continue
            if isinstance(v, dict) and isinstance(p.get(k), dict):
                p[k] = {**v, **p[k]}
            elif k not in p:
                p[k] = v
        out.append(p)
    return out


def _lift_chars(items: list) -> dict:
    """Character keys every non-empty paragraph shares move to the cell."""
    full = [p for p in items if _nonempty(p)]
    if not full or not all(isinstance(p, dict) for p in full):
        return {}
    empty = [p for p in items if not _nonempty(p)]
    lifted = {
        k: v
        for k, v in full[0].items()
        if k in CELL_CHAR_KEYS
        and all(k in p and same(p[k], v) for p in full[1:])
        and not any(isinstance(p, dict) and k in p for p in empty)
    }
    for p in full:
        for k in lifted:
            del p[k]
    return lifted


def _push_chars(items: list, chars: dict) -> list:
    out = []
    for p in items:
        if isinstance(p, (int, float)) and not isinstance(p, bool):
            p = str(p)
        if isinstance(p, str):
            p = {"text": p}
        if not isinstance(p, dict):
            raise FmtError(f"a paragraph must be text or a mapping, not {p!r}")
        out.append({**chars, **p})
    return out


def _decode_cell(cj: dict, ctx: DecodeCtx, region_root: str | None, ids: _Ids) -> Any:
    keys = {k for k in cj if k != "column_index"}
    if not keys or (keys == {"value"} and cj["value"] == ""):
        return None
    y: dict[str, Any] = {}
    tp = cj.get("text_properties")
    troot = tp.get("preset_identifier") if isinstance(tp, dict) else None
    default = troot if troot is not None else region_root
    para = _decode_bag(tp, "text", ctx, None, nested=True) if isinstance(tp, dict) else None
    value = cj.get("value", "")
    uv = cj.get("unformatted_value")
    cases = [k for k in (uv or {}) if k != "preset_identifier"]
    if cases == ["rich_text"]:
        tv, tobj = T.decode_text(uv["rich_text"], ctx, default)
        items = _text_items(tv)
        chars: dict = {}
        if items is not None:
            if para and _share_base(items, tobj, para):
                para = {_SHARE_FLAG: True, **para}
            chars = _lift_chars(items)
            tv = _join_items(items)
        y["text"] = tv
        y.update(tobj)
        y.update(chars)
        if value != plain_text(uv["rich_text"]):
            y["value"] = value
    elif cases == ["number"] and not isinstance(uv["number"], bool):
        y["number"] = num(uv["number"])
        if value != _num_str(uv["number"]):
            y["value"] = value
    else:
        if uv is not None:
            y["unformatted"] = strip(uv)
        y["value"] = value
    if cj.get("cell_format") is not None:
        y["format"] = _decode_format(cj["cell_format"])
    if isinstance(cj.get("cell_properties"), dict):
        y["cell"] = _decode_bag(cj["cell_properties"], "cell", ctx, None)
    if para is not None:
        y["paragraph"] = flat_chars(para)
    if isinstance(cj.get("strokes"), dict):
        y["strokes"] = {k: _stroke_in(v) for k, v in strip(cj["strokes"]).items()}
    if cj.get("formula") is not None:
        y["formula"] = _decode_formula(strip(cj["formula"]), ids)
    if cj.get("spill_range") is not None:
        sr = strip(cj["spill_range"])
        y["spill"] = ids.rng(sr) or {"range": sr}
    if cj.get("anchored_objects") is not None:
        y["anchored_objects"] = cj["anchored_objects"]
    sid = cj.get("conditional_style_set_identifier")
    if sid is not None:
        y["conditional_style"] = ids.sets.get(sid, sid)
    return _simplify(y)


def _simplify(y: dict) -> Any:
    if set(y) == {"text"} and isinstance(y["text"], (str, list)):
        return y["text"]
    if set(y) == {"number"}:
        return y["number"]
    return y


def _cell_map(v: Any, where: str = "cell") -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, bool):
        word = "true" if v else "false"
        raise FmtError(f"{where}: {word} is not a cell; quote it ('{word}') to show it as text")
    if isinstance(v, (datetime.date, datetime.time)):
        raise FmtError(f"{where}: YAML read {v} as a date; quote it ('{v}') to show it as text")
    if isinstance(v, (int, float)):
        return {"number": v}
    if isinstance(v, (str, list)):
        return {"text": v}
    raise FmtError(f"{where}: a cell is text, a number, a list of paragraphs or a mapping")


def _encode_cell(
    v: Any,
    ctx: EncodeCtx,
    region_root: str | None,
    defaults: dict,
    where: str,
    size: tuple[int, int],
    nsets: int,
) -> dict:
    y = {**defaults, **_cell_map(v, where)}
    extra = set(y) - CELL_KEYS
    if extra:
        raise FmtError(
            f"{where}: unknown cell keys {sorted(extra)} (a cell takes text, number, value, "
            "format, cell, paragraph, strokes, formula and text keys)"
        )
    out: dict[str, Any] = {}
    try:
        troot = None
        base = None
        if "paragraph" in y:
            pm = y["paragraph"]
            tp = _encode_bag(pm, "text", ctx, None, where)
            troot = tp.get("preset_identifier")
            out["text_properties"] = tp
            if pm.get(_SHARE_FLAG):
                base = nest_chars({k: x for k, x in pm.items() if k not in (_SHARE_FLAG, "style")})
        default = troot if troot is not None else region_root
        if "text" in y:
            tkeys = {k: y[k] for k in T.OBJECT_TEXT_KEYS if k in y}
            chars = {k: y[k] for k in CELL_CHAR_KEYS if k in y}
            tv = y["text"]
            if (chars or base) and tv is not None:
                items = _text_items(tv)
                if items is None:
                    raise FmtError("text must be a string or a list of paragraphs")
                items = _push_chars(items, chars)
                if base:
                    items = _restore_base(items, tkeys, base)
                tv = items
            rich = T.encode_text(tv, tkeys, ctx, default, where)
            out["value"] = str(y["value"]) if "value" in y else plain_text(rich or {})
            if rich is not None:
                out["unformatted_value"] = {"rich_text": rich}
        elif "number" in y:
            n = y["number"]
            if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n):
                raise FmtError(f"number must be a finite number, not {n!r}")
            out["value"] = str(y["value"]) if "value" in y else _num_str(n)
            out["unformatted_value"] = {"number": float(n)}
        else:
            out["value"] = "" if y.get("value") is None else str(y["value"])
            if "unformatted" in y:
                out["unformatted_value"] = y["unformatted"]
        if "format" in y:
            out["cell_format"] = _encode_format(y["format"])
        if "cell" in y:
            out["cell_properties"] = _encode_bag(y["cell"], "cell", ctx, None, where)
        if "strokes" in y:
            s = y["strokes"]
            if not isinstance(s, dict) or set(s) - {"top", "bottom", "left", "right"}:
                raise FmtError("strokes must map top, bottom, left, right to strokes")
            out["strokes"] = {k: encode_stroke(x, ctx.palette) for k, x in s.items()}
        if "formula" in y:
            out["formula"] = _encode_formula(y["formula"], size)
        if "spill" in y:
            sp = y["spill"]
            out["spill_range"] = sp["range"] if isinstance(sp, dict) else _range_json(sp, size)
        if "anchored_objects" in y:
            out["anchored_objects"] = y["anchored_objects"]
        if "conditional_style" in y:
            cs = y["conditional_style"]
            if isinstance(cs, int) and not isinstance(cs, bool):
                if not 0 <= cs < nsets:
                    raise FmtError(
                        f"conditional_style {cs} is not an index into conditional_styles "
                        f"(0 to {nsets - 1})"
                        if nsets
                        else "conditional_style needs a conditional_styles list on the table"
                    )
                cs = _set_id(cs)
            out["conditional_style_set_identifier"] = str(cs)
    except FmtError as e:
        msg = str(e)
        raise FmtError(msg if msg.startswith(where) else f"{where}: {msg}") from None
    return out


def _flow_row(line: list) -> list:
    """A row of short plain cells stays on one line in deck.yaml."""

    def is_short(v: Any) -> bool:
        if v is None or isinstance(v, (int, float)):
            return True
        return isinstance(v, str) and "\n" not in v and len(v) <= 40

    return FlowList(line) if all(is_short(v) for v in line) else line


def _lift_defaults(grid: list[list[Any]], ncols: int) -> dict:
    """Cell keys shared by every cell of a full grid, removed from the cells."""
    cells = [c for row in grid for c in row]
    if len(cells) < 2 or any(len(row) != ncols for row in grid) or any(c is None for c in cells):
        return {}
    maps = [_cell_map(c) for c in cells]
    skip = {
        "text",
        "number",
        "value",
        "unformatted",
        "formula",
        "spill",
        *T.OBJECT_TEXT_KEYS,
        *CELL_CHAR_KEYS,
    }
    lifted = {
        k: v
        for k, v in maps[0].items()
        if k not in skip and all(k in m and same(m[k], v) for m in maps[1:])
    }
    if not lifted:
        return {}
    for row in grid:
        for i, c in enumerate(row):
            m = {k: v for k, v in _cell_map(c).items() if k not in lifted}
            row[i] = _simplify(m)
    return lifted


# --- conditional styles ------------------------------------------------------------------


def _decode_sets(sets: list, ctx: DecodeCtx) -> list:
    out = []
    for s in sets:
        rules = []
        for rule in s.get("rules") or []:
            y: dict[str, Any] = {}
            for k, v in rule.items():
                if k == "cell_style" and isinstance(v, dict):
                    y["cell"] = _decode_bag(v, "cell", ctx, None)
                elif k == "text_style" and isinstance(v, dict):
                    y["text"] = _decode_bag(v, "text", ctx, None)
                else:
                    y[k] = strip(v)
            rules.append(y)
        out.append({"rules": rules})
    return out


def _encode_sets(v: Any, ctx: EncodeCtx, where: str) -> list:
    if not isinstance(v, list):
        raise FmtError(f"{where}: conditional_styles must be a list of {{rules: [...]}}")
    out = []
    for i, s in enumerate(v):
        w = f"{where} conditional style {i}"
        if not isinstance(s, dict) or set(s) != {"rules"} or not isinstance(s["rules"], list):
            raise FmtError(f"{w}: must be {{rules: [...]}}")
        rules = []
        for rule in s["rules"]:
            if not isinstance(rule, dict) or "predicate" not in rule:
                raise FmtError(f"{w}: each rule needs a predicate")
            r: dict[str, Any] = {}
            for k, x in rule.items():
                if k == "cell":
                    r["cell_style"] = _encode_bag(x, "cell", ctx, None, w)
                elif k == "text":
                    r["text_style"] = _encode_bag(x, "text", ctx, None, w)
                elif k in ("predicate", "preset_kind"):
                    r[k] = x
                else:
                    raise FmtError(f"{w}: unknown rule key {k!r}")
            rules.append(r)
        out.append({"identifier": _set_id(i), "rules": rules})
    return out


# --- rows and columns ----------------------------------------------------------------------


def _decode_line_props(d: dict, ctx: DecodeCtx, skip: set[str]) -> dict:
    """Row or column defaults (cell, paragraph, format and library fields)."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k in skip or v is None:
            continue
        if k == "cell_properties":
            out["cell"] = _decode_bag(v, "cell", ctx, None)
        elif k == "text_properties":
            out["paragraph"] = _decode_bag(v, "text", ctx, None)
        elif k == "cell_format":
            out["format"] = _decode_format(v)
        elif k == "kind" and strip(v) in ("body", {"body": True}):
            continue
        else:
            out[k] = strip(v)
    return out


def _encode_line_props(d: Any, ctx: EncodeCtx, where: str) -> dict:
    if not isinstance(d, dict):
        raise FmtError(f"{where}: must be a mapping of cell, paragraph, format, not {d!r}")
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k == "cell":
            out["cell_properties"] = _encode_bag(v, "cell", ctx, None, where)
        elif k == "paragraph":
            out["text_properties"] = _encode_bag(v, "text", ctx, None, where)
        elif k == "format":
            try:
                out["cell_format"] = _encode_format(v)
            except FmtError as e:
                raise FmtError(f"{where}: {e}") from None
        elif k in ("title", "kind"):
            out[k] = v
        else:
            raise FmtError(f"{where}: unknown key {k!r} (use cell, paragraph, format)")
    return out


def _default_title(c: int, hr: int, grid: list[list[dict | None]]) -> str:
    if hr > 0 and grid and c < len(grid[0]) and grid[0][c] is not None:
        v = grid[0][c].get("value", "")
        if v:
            return v
    return f"Column {column_name(c)}"


def _positions(items: list, key: str) -> dict[int, dict]:
    out: dict[int, dict] = {}
    i = 0
    for it in items or []:
        if not isinstance(it, dict):
            continue
        if it.get(key) is not None:
            i = int(it[key])
        out[i] = it
        i += 1
    return out


def _same_f32(a: Any, b: Any) -> bool:
    return _f32(float(a)) == _f32(float(b))


# --- decode --------------------------------------------------------------------------------


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    index = ctx.index
    nrows = int(payload.get("number_of_rows") or 1)
    ncols = int(payload.get("number_of_columns") or 1)
    hr = int(payload.get("number_of_header_rows") or 0)
    hc = int(payload.get("number_of_header_columns") or 0)
    fr = int(payload.get("number_of_footer_rows") or 0)
    vp = payload.get("visual_properties")
    headers = [h for h in payload.get("column_headers") or [] if isinstance(h, dict)]
    rows = _positions(payload.get("content") or [], "row_index")
    sets = [s for s in payload.get("conditional_style_sets") or [] if isinstance(s, dict)]
    ids = _Ids(
        {r.get("row_identifier"): i for i, r in rows.items() if r.get("row_identifier")},
        {
            h.get("column_identifier"): i
            for i, h in enumerate(headers)
            if h.get("column_identifier")
        },
        {s.get("identifier"): i for i, s in enumerate(sets) if s.get("identifier")},
    )
    raw_grid: list[list[dict | None]] = []
    grid: list[list[Any]] = []
    for r in range(nrows):
        cells = _positions((rows.get(r) or {}).get("cells") or [], "column_index")
        raw_grid.append([cells.get(c) for c in range(ncols)])
        line = []
        for c in range(ncols):
            cj = cells.get(c)
            region = _region_of(r, c, nrows, hr, hc, fr)
            line.append(None if cj is None else _decode_cell(cj, ctx, _text_root(vp, region), ids))
        while line and line[-1] is None:
            line.pop()
        grid.append(line)

    t: dict[str, Any] = {"rows": grid}
    for key, n in (("header_rows", hr), ("header_columns", hc), ("footer_rows", fr)):
        if n:
            t[key] = n
    size = (payload.get("geometry") or {}).get("size") or {}
    dcw = payload.get("default_column_width", _DEFAULT_COLUMN_WIDTH)
    drh = payload.get("default_row_height", _DEFAULT_ROW_HEIGHT)
    widths = [
        _exact_size(headers[c]["column_width"])
        if c < len(headers) and headers[c].get("column_width") is not None
        else None
        for c in range(ncols)
    ]
    heights = [_exact_size((rows.get(r) or {}).get("row_height")) for r in range(nrows)]
    explicit_w = any(w is not None for w in widths)
    explicit_h = any(h is not None for h in heights)
    shown_cols = len(widths) if explicit_w else max(map(len, grid))
    if shown_cols != ncols:
        t["column_count"] = ncols
    # Without explicit sizes the build splits the object's size evenly, so the
    # default is written whenever it differs from that split.
    gw, gh = size.get("width"), size.get("height")
    w_inferred = _coord(gw) / ncols if gw and not explicit_w else _DEFAULT_COLUMN_WIDTH
    h_inferred = _coord(gh) / nrows if gh and not explicit_h else _DEFAULT_ROW_HEIGHT
    if dcw != w_inferred:
        t["column_width"] = _exact_size(dcw)
    if explicit_w:
        t["column_widths"] = FlowList(widths)
    if drh != h_inferred:
        t["row_height"] = _exact_size(drh)
    if explicit_h:
        t["row_heights"] = FlowList(heights)
    hidden_rows, filtered = [], []
    for r in range(nrows):
        st = (rows.get(r) or {}).get("visibility_state", "visible")
        if st == "user_hidden":
            hidden_rows.append(r)
        elif st == "filtered":
            filtered.append(r)
    hidden_cols = [
        c for c, h in enumerate(headers) if h.get("visibility_state", "visible") != "visible"
    ]
    if hidden_rows:
        t["hidden_rows"] = FlowList(hidden_rows)
    if hidden_cols:
        t["hidden_columns"] = FlowList(hidden_cols)
    if filtered:
        t["filtered_rows"] = FlowList(filtered)
    merges = []
    for mj in payload.get("merges") or []:
        rng = (mj or {}).get("row_column_id_range")
        s = ids.rng(rng) if isinstance(rng, dict) else None
        if s is None:
            merges.append({"range": strip(mj)})  # names a row or column the table lacks
            continue
        r0, c0, r1, c1 = parse_range(s)
        merges.append(FlowList([r0, c0, r1 - r0 + 1, c1 - c0 + 1]))
    if merges:
        t["merges"] = merges
    lifted = _lift_defaults(grid, ncols)
    if lifted:
        t["cell_defaults"] = lifted
    t["rows"] = [_flow_row(line) for line in grid]

    # Table style and region overrides.
    slot = _slot_of(vp)
    if slot != 0:
        t["style"] = None if slot is None else f"table-{slot}"
    exp = expected_roots(index, slot)
    if isinstance(vp, dict):
        ov = vp.get("overall_properties")
        y = _decode_region_bag(ov, "overall", ctx, exp.get("overall_properties"))
        if y is not _SKIP:
            t["overall"] = y
        for region in REGIONS:
            ry: dict[str, Any] = {}
            for ykey, kind, field in _region_fields(region):
                y = _decode_region_bag(vp.get(field), kind, ctx, exp.get(field))
                if y is not _SKIP:
                    ry[ykey] = y
            if ry:
                t[region] = ry
        _lift_regions(t)

    # Column and row defaults.
    cprops: dict[int, dict] = {}
    for c, h in enumerate(headers):
        y = _decode_line_props(
            h, ctx, {"column_identifier", "column_width", "visibility_state", "title"}
        )
        title = h.get("title")
        if title is not None and title != _default_title(c, hr, raw_grid):
            y = {"title": title, **y}
        if y:
            cprops[c] = y
    if cprops:
        t["column_props"] = cprops
    rprops: dict[int, dict] = {}
    for r, row in rows.items():
        y = _decode_line_props(
            row, ctx, {"row_index", "row_identifier", "row_height", "visibility_state", "cells"}
        )
        if y:
            rprops[r] = y
    if rprops:
        t["row_props"] = rprops
    if sets:
        t["conditional_styles"] = _decode_sets(sets, ctx)

    for key in ("title", "caption"):
        if isinstance(payload.get(key), dict):
            t[key] = _decode_label(payload[key], ctx, exp.get("title"))
    if payload.get("table_name_border_enabled"):
        t["title_border"] = True
    for key in ("custom_formats", "transformation"):
        if payload.get(key) is not None:
            t[key] = strip(payload[key])
    if payload.get("preset_identifier"):
        t["preset"] = payload["preset_identifier"]

    out: dict[str, Any] = {"table": t}
    decode_common(payload, ctx, out, Table, skip=set(_HANDLED))
    return out


def _coord(v: Any) -> float:
    """A geometry size as the YAML carries it (see ``values.decode_geometry``)."""
    from .values import coord

    return float(coord(v))


_SKIP = object()


def _lift_regions(t: dict) -> None:
    """Moves a cell or text mapping that every region shares to ``all_regions``."""
    shared: dict[str, Any] = {}
    for key in ("cell", "text"):
        vals = [(t.get(r) or {}).get(key, _SKIP) for r in REGIONS]
        if vals[0] is not _SKIP and all(v is not _SKIP and same(v, vals[0]) for v in vals[1:]):
            shared[key] = vals[0]
    if not shared:
        return
    for r in REGIONS:
        rest = {k: v for k, v in t[r].items() if k not in shared}
        if rest:
            t[r] = rest
        else:
            del t[r]
    t["all_regions"] = shared
    order = ["overall", "all_regions", *REGIONS]
    moved = {k: t.pop(k) for k in order if k in t}
    t.update(moved)


def _decode_region_bag(bj: Any, kind: str, ctx: DecodeCtx, expected: str | None) -> Any:
    if not isinstance(bj, dict):
        return None if expected is not None else _SKIP
    y = _decode_bag(bj, kind, ctx, expected)
    if not y and expected is not None:
        return _SKIP
    return y


# --- encode --------------------------------------------------------------------------------


def _int(v: Any, what: str, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise FmtError(f"{where}: {what} must be a whole number of 0 or more, not {v!r}")
    return v


def _sizes(v: Any, what: str, where: str) -> list | None:
    if v is None:
        return None
    if not isinstance(v, list):
        raise FmtError(f"{where}: {what} must be a list of numbers (null for the default)")
    for x in v:
        if x is not None and (
            isinstance(x, bool) or not isinstance(x, (int, float)) or not 0 < x < 1e7
        ):
            raise FmtError(f"{where}: {what} entries must be positive numbers or null, not {x!r}")
    return v


def _positive(v: Any, what: str, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 1e7:
        raise FmtError(f"{where}: {what} must be a positive number, not {v!r}")
    return float(v)


def _indexes(v: Any, what: str, n: int, where: str) -> set[int]:
    if v is None:
        return set()
    if isinstance(v, int) and not isinstance(v, bool):
        v = [v]
    if not isinstance(v, list):
        raise FmtError(f"{where}: {what} must be a list of 0-based indexes")
    for x in v:
        if isinstance(x, bool) or not isinstance(x, int) or not 0 <= x < n:
            raise FmtError(f"{where}: {what} entry {x!r} is not an index from 0 to {n - 1}")
    return set(v)


def _index_map(v: Any, what: str, n: int, where: str) -> dict[int, Any]:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise FmtError(f"{where}: {what} must map 0-based indexes to mappings")
    out: dict[int, Any] = {}
    for k, x in v.items():
        i = int(k) if isinstance(k, str) and k.strip().isdigit() else k
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < n:
            raise FmtError(f"{where}: {what} key {k!r} is not an index from 0 to {n - 1}")
        out[i] = x
    return out


def _encode_table(t: dict, ctx: EncodeCtx, where: str, gsize: tuple) -> dict:
    extra = set(t) - TABLE_KEYS
    if extra:
        raise FmtError(f"{where}: unknown table keys {sorted(extra)}")
    rows = t.get("rows")
    rows = [] if rows is None else rows
    if not isinstance(rows, list):
        raise FmtError(f"{where}: rows must be a list of rows, each a list of cells")
    for i, r in enumerate(rows, 1):
        if not isinstance(r, list):
            raise FmtError(f"{where}: row {i} must be a list of cells such as [a, b], not {r!r}")
    widths = _sizes(t.get("column_widths"), "column_widths", where)
    heights = _sizes(t.get("row_heights"), "row_heights", where)
    longest = max([len(r) for r in rows] + [1])
    nrows = max(len(rows), len(heights or []), 1)
    if "column_count" in t:
        ncols = _int(t["column_count"], "column_count", where)
        if ncols < max(longest, len(widths or [])):
            raise FmtError(
                f"{where}: column_count {ncols} is less than the {max(longest, len(widths or []))}"
                " columns the rows or column_widths use"
            )
    else:
        ncols = max(longest, len(widths or []))
    if ncols < 1:
        raise FmtError(f"{where}: a table needs at least one column")
    size = (nrows, ncols)
    hr = _int(t.get("header_rows", 0), "header_rows", where)
    hc = _int(t.get("header_columns", 0), "header_columns", where)
    fr = _int(t.get("footer_rows", 0), "footer_rows", where)
    if hr + fr > nrows:
        raise FmtError(f"{where}: header_rows plus footer_rows ({hr + fr}) exceed the {nrows} rows")
    if hc > ncols:
        raise FmtError(f"{where}: header_columns ({hc}) exceed the {ncols} columns")
    defaults = t.get("cell_defaults") or {}
    if not isinstance(defaults, dict):
        raise FmtError(f"{where}: cell_defaults must be a mapping of cell keys")
    sets_yaml = t.get("conditional_styles")
    nsets = len(sets_yaml) if isinstance(sets_yaml, list) else 0

    p: dict[str, Any] = {}
    if t.get("preset") is not None:
        p["preset_identifier"] = t["preset"]

    # Table style slot.
    style = t.get("style", "table-0")
    if style is None:
        slot = None
    else:
        m = re.match(r"^table-(\d+)$", str(style))
        slots = table_slots(ctx.index)
        if not m or int(m.group(1)) not in slots:
            have = ", ".join(f"table-{s}" for s in slots) or "none"
            raise FmtError(f"{where}: table style {style!r} is not in the base theme (has {have})")
        slot = int(m.group(1))
    exp = expected_roots(ctx.index, slot)

    if "title" in t:
        p["title"] = _encode_label(t["title"], ctx, exp.get("title"), f"{where} title")
    if "caption" in t:
        p["caption"] = _encode_label(t["caption"], ctx, exp.get("title"), f"{where} caption")
    if t.get("title_border"):
        p["table_name_border_enabled"] = True
    p["number_of_columns"] = ncols
    p["number_of_rows"] = nrows
    p["number_of_header_rows"] = hr
    p["number_of_header_columns"] = hc
    p["number_of_footer_rows"] = fr
    gw, gh = gsize
    if "column_width" in t:
        p["default_column_width"] = _positive(t["column_width"], "column_width", where)
    elif gw and not (widths and any(w is not None for w in widths)):
        p["default_column_width"] = float(gw) / ncols
    if "row_height" in t:
        p["default_row_height"] = _positive(t["row_height"], "row_height", where)
    elif gh and not (heights and any(h is not None for h in heights)):
        p["default_row_height"] = float(gh) / nrows

    # Visual properties.
    vp: dict[str, Any] = {}
    shared = t.get("all_regions") or {}
    if not isinstance(shared, dict) or set(shared) - {"cell", "text"}:
        raise FmtError(f"{where}: all_regions must map cell and text")
    specs = [("overall", "overall", "overall_properties")]
    for region in REGIONS:
        specs += [(region, kind, field) for _y, kind, field in _region_fields(region)]
    for src, kind, field in specs:
        if src == "overall":
            has = "overall" in t
            v = t.get("overall")
        else:
            rmap = t.get(src) or {}
            if not isinstance(rmap, dict) or set(rmap) - {"cell", "text", "strokes"}:
                bad = (
                    sorted(set(rmap) - {"cell", "text", "strokes"})
                    if isinstance(rmap, dict)
                    else rmap
                )
                raise FmtError(f"{where}: {src} holds cell, text and strokes mappings, not {bad}")
            rmap = {**shared, **rmap}
            ykey = {"cell": "cell", "text": "text", "stroke": "strokes"}[kind]
            has = ykey in rmap
            v = rmap.get(ykey)
        expected = exp.get(field)
        if not has:
            if expected is not None:
                vp[field] = {"preset_identifier": expected}
            continue
        if v is None:
            continue
        vp[field] = _encode_bag(v, kind, ctx, expected, f"{where} {src}")
    if vp:
        p["visual_properties"] = vp

    # Columns.
    cprops = _index_map(t.get("column_props"), "column_props", ncols, where)
    hidden_cols = _indexes(t.get("hidden_columns"), "hidden_columns", ncols, where)
    first = rows[0] if rows and hr > 0 else []
    headers = []
    for c in range(ncols):
        h: dict[str, Any] = {"column_identifier": _col_id(c)}
        props = cprops.get(c) or {}
        if not isinstance(props, dict):
            raise FmtError(f"{where}: column_props {c} must be a mapping")
        props = dict(props)
        if "title" in props:
            h["title"] = props.pop("title")
        else:
            v = first[c] if c < len(first) else None
            hv = ""
            if v is not None:
                hv = _encode_cell(v, ctx, None, defaults, where, size, nsets).get("value", "")
            h["title"] = hv or f"Column {column_name(c)}"
        if widths and c < len(widths) and widths[c] is not None:
            h["column_width"] = float(widths[c])
        h.update(_encode_line_props(props, ctx, f"{where} column {c}"))
        if c in hidden_cols:
            h["visibility_state"] = "user_hidden"
        headers.append(h)
    p["column_headers"] = headers

    # Rows.
    rprops = _index_map(t.get("row_props"), "row_props", nrows, where)
    hidden = _indexes(t.get("hidden_rows"), "hidden_rows", nrows, where)
    filtered = _indexes(t.get("filtered_rows"), "filtered_rows", nrows, where)
    content = []
    for r in range(nrows):
        row: dict[str, Any] = {"row_identifier": _row_id(r)}
        if heights and r < len(heights) and heights[r] is not None:
            row["row_height"] = float(heights[r])
        row.update(_encode_line_props(rprops.get(r) or {}, ctx, f"{where} row {r}"))
        cells = []
        gap = False
        line = rows[r] if r < len(rows) else []
        for c, v in enumerate(line):
            if v is None:
                gap = True
                continue
            region = _region_of(r, c, nrows, hr, hc, fr)
            cj = _encode_cell(
                v, ctx, _text_root(vp, region), defaults, f"{where} cell {a1(r, c)}", size, nsets
            )
            if gap:
                cj["column_index"] = c
                gap = False
            cells.append(cj)
        row["cells"] = cells
        if r in hidden:
            row["visibility_state"] = "user_hidden"
        elif r in filtered:
            row["visibility_state"] = "filtered"
        content.append(row)
    p["content"] = content

    if "merges" in t:
        p["merges"] = _encode_merges(t["merges"], size, where)
    if sets_yaml is not None:
        p["conditional_style_sets"] = _encode_sets(sets_yaml, ctx, where)
    for key in ("custom_formats", "transformation"):
        if key in t:
            p[key] = t[key]
    return p


def _encode_merges(v: Any, size: tuple[int, int], where: str) -> list:
    if not isinstance(v, list):
        raise FmtError(f"{where}: merges must be a list of [row, column, rows, columns]")
    out = []
    taken: dict[tuple[int, int], int] = {}
    for i, mg in enumerate(v, 1):
        if isinstance(mg, dict) and set(mg) == {"range"}:
            out.append(mg["range"])
            continue
        if not (isinstance(mg, list) and len(mg) == 4):
            raise FmtError(
                f"{where}: merge {i} must be [row, column, rows, columns] (0-based), not {mg!r}"
            )
        r0, c0, nr, nc = (_int(x, f"merge {i} value", where) for x in mg)
        if nr < 1 or nc < 1:
            raise FmtError(f"{where}: merge {i} must span at least 1 row and 1 column")
        if r0 + nr > size[0] or c0 + nc > size[1]:
            raise FmtError(
                f"{where}: merge {i} {mg} reaches past the table ({size[0]} rows, {size[1]} columns)"
            )
        for r in range(r0, r0 + nr):
            for c in range(c0, c0 + nc):
                if (r, c) in taken:
                    raise FmtError(
                        f"{where}: merge {i} overlaps merge {taken[(r, c)]} at {a1(r, c)}"
                    )
                taken[(r, c)] = i
        out.append(
            {
                "row_column_id_range": {
                    "top_left_row_identifier": _row_id(r0),
                    "top_left_column_identifier": _col_id(c0),
                    "bottom_right_row_identifier": _row_id(r0 + nr - 1),
                    "bottom_right_column_identifier": _col_id(c0 + nc - 1),
                }
            }
        )
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    t = obj.get("table")
    if not isinstance(t, dict):
        raise FmtError(f"{where}: table must be a mapping with rows")
    gsize = tuple(
        obj[k]
        if isinstance(obj.get(k), (int, float)) and not isinstance(obj.get(k), bool)
        else None
        for k in ("width", "height")
    )
    try:
        payload = _encode_table(t, ctx, where, gsize)
    except FmtError as e:
        msg = str(e)
        raise FmtError(msg if msg.startswith(where) else f"{where}: {msg}") from None
    encode_common(obj, ctx, payload, Table, skip={"table"}, where=where)
    return payload


def _keys(kind: str) -> set[str]:
    return set(OBJECT_KEYS)


CODEC = Codec(case="table", kinds=("table",), decode=_decode, encode=_encode, keys=_keys)
