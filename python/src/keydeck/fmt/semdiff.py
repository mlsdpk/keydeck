"""Semantic diff of two Keynote Interchange (.keyx) documents.

The checker works on the raw JSON (``main.json``, ``presets.json`` and ``Data/``) and
resolves every style itself, so it shares no code with the importer or the builder.
``normalize`` turns a document into one plain dict per slide that holds everything that
affects how the slide looks, with every preset chain flattened. ``diff`` compares two
normalized documents: geometry exactly (Keynote's anti-aliasing shows differences
below 5e-5 pt), other floats within tolerances. The first slide also carries a
``document`` entry (theme, locale, custom layouts and stylesheet present, slide size).

Inheritance rules, as Keynote 16 renders them (measured with probe documents; where
the field descriptions in ``creator_studio_doc_format`` disagree, the measurements win):

- A preset is its ``parent_identifier`` chain merged child over parent; an absent key
  inherits. Character, layout, border and list bags merge key by key down a chain, but
  a shape preset's ``paragraph_properties`` replaces its parent's bag whole, and a
  layout ``padding`` is atomic (missing sides are 0).
- An object field takes the inline value when the key is present, else the preset's
  value, else the model default for fields that have one. Keys newer than the version
  an object declares are ignored, as the library's decoder drops them.
- A paragraph bag (an object's ``paragraph_properties``, a shape preset's nested bag,
  ``Paragraph.style``) is its own preset chain with its keys on top, laid over
  Keynote's built-in paragraph style (12 pt Helvetica Neue, black, left). It never
  refines the bag of the object or the shape preset. A bag without a preset, or whose
  preset does not resolve (style names do not), is the built-in style plus its keys.
  A paragraph without ``style`` uses the object's bag. A run style refines the
  paragraph's character properties key by key.
- ``null`` inherits (acts as absent) for scalars, enums and insets. It clears fills,
  colours, shadows and other drawn values and list ``levels``, inline or in a preset;
  the normalized form then holds ``"<cleared>"``. A field with a model default
  (``opacity``, ``Shape.head``) takes the default.
- A paragraph's list is its own ``Paragraph.list_style`` or none: lists never carry to
  the next paragraph and a paragraph style's ``list_style`` is ignored. A list without
  levels, or whose level has label ``none`` and no indents, is no list. A list bag with
  neither preset nor levels makes Keynote drop the whole text box, which normalizes to
  ``{"vanished": ...}``. A cleared bullet colour follows the text, as an absent one
  does. Levels past the end of the array reuse the last level.
- Keynote 16 insets text by ``padding.left`` on both sides, so ``padding.right`` is not
  compared. A hidden placeholder keeps only its words.
- Layout objects (``source_kind: layout``) are taken from the slide's layout. They are
  drawn behind the slide's objects unless the layout sets
  ``slide_objects_layer_with_layout``, in which case the slide's entry places them.
- Media compare by the SHA-256 of their bytes, found by the resource ``identifier``
  (the file name only when the identifier is absent). Identifiers, file names, preset
  ids and wire envelopes are dropped; line anchors become 1-based sibling positions.
- Table row and column ids in merges, spill ranges, formula references and condition
  operands become 0-based positions in their table. A reference into another table also
  names that table by its 0-based order in the document. An id that resolves nowhere
  becomes ``{"unresolved": id}``.
- A union without ``primary_case`` acts on its newest case, as the library reads it.

Not compared, on purpose: ``instructional_text`` and ``is_locked`` (not rendered),
layout placeholder templates (a slide shows only its own placeholder entries), and the
styling of presenter notes (only their text). Known limits: magnets are compared as
written although Keynote ignores them, a group left with one child is not ungrouped,
duplicate predefined placeholders are all kept although Keynote keeps the first, and
table cell text styles still refine their region styles key by key (not yet measured).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import difflib
import hashlib
import json
import math
import os
import re
import sys
import types
import unicodedata
import zipfile
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from creator_studio_doc_format.core import (
    KeyxDocument,
    ObjectModel,
    Override,
    PresetRegistry,
    TaggedUnionModel,
)
from creator_studio_doc_format.core import models as m

__all__ = ["CLEARED", "diff", "load_raw", "main", "normalize", "summarize"]

# A value that a null cleared, as opposed to one that is absent.
CLEARED = "<cleared>"

_META = frozenset({"type_identifier", "version", "preset_identifier"})
# Keys whose dict values are property bags of these classes.
_NESTED_BAGS = {
    "character_properties": m.CharacterProperties,
    "borders": m.BorderStyleType,
    "layout_properties": m.LayoutProperties,
    "paragraph_properties": m.ParagraphProperties,
}
# Bags that merge key by key down a preset chain. A paragraph bag replaces the parent's.
_MERGED_BAGS = frozenset({"character_properties", "borders", "layout_properties"})
_BAG_CLASSES: frozenset[type] = frozenset(
    {
        m.ParagraphProperties,
        m.CharacterProperties,
        m.ListProperties,
        m.LayoutProperties,
        m.CellProperties,
        m.BorderStyleType,
        m.OverallProperties,
        m.BodyStrokeProperties,
        m.HeaderFooterStrokeProperties,
    }
)
# Fields that never affect rendering or only name things inside one document.
_DROP_FIELDS = frozenset({"identifier"})
# Paragraph style keys that only name other styles or affect editing.
_PARA_DROP = frozenset({"following_style", "list_style", "character_properties"})
# Floats under these keys are unitless (colours, opacities, fractions).
_FRACTION_KEYS = frozenset(
    {
        "red",
        "green",
        "blue",
        "alpha",
        "opacity",
        "fraction",
        "inflection",
        "volume",
        "tracking",
        "fade_acceleration",
        "curve",
        "scale",
        "headroom",
    }
)
# Keynote 16's built-in paragraph style: what a paragraph bag without a resolvable
# preset starts from, and what a preset chain leaves unset. Font, size, colour and
# alignment are measured from renders; the rest are Keynote's neutral values.
_KEYNOTE_DEFAULT_PARAGRAPH: dict[str, Any] = {
    "alignment": "left",
    "borders": {"no_borders": True, "offset": {"dx": 6, "dy": 6}, "rounded": False, "width": 1},
    "decimal_tab": ".",
    "fill": None,
    "first_line_indent": 0,
    "keep_with_next": False,
    "left_indent": 0,
    "right_indent": 0,
    "line_spacing": {"kind": "relative", "value": 1},
    "prevent_widow": True,
    "show_in_bookmarks": False,
    "show_in_tocnavigator": False,
    "space_after": 0,
    "space_before": 0,
    "start_on_new_page": False,
    "tabs": [],
    "character_properties": {
        "font_name": "HelveticaNeue",
        "font_size": 12,
        "bold": False,
        "italic": False,
        "character_fill": {
            "color": {
                "rgba": {
                    "red": 0,
                    "green": 0,
                    "blue": 0,
                    "alpha": 1,
                    "color_space": "srgb",
                    "headroom": 1,
                }
            }
        },
        "background_color": None,
        "baseline": "default",
        "baseline_shift": 0,
        "capitalization": "none",
        "character_fill_should_fill_container": False,
        "is_named_point_size": False,
        "shadow": None,
        "strikethrough": "none",
        "strikethrough_color": None,
        "strikethrough_width": 1,
        "stroke": "none",
        "tracking": 0,
        "underline": "none",
        "underline_color": None,
        "word_strikethrough": False,
        "word_underline": False,
        "writing_direction": "natural",
    },
}
# Numbers under these keys place or size something on the slide. Keynote's
# anti-aliasing changes with differences below 5e-5 pt, so they compare exactly.
_GEOMETRY_KEYS = frozenset(
    {"geometry", "path", "end_point", "curved", "slide_size", "column_widths", "row_heights"}
)
_GEOMETRY_REL_TOL = 1e-9
_PATH_TOKEN = re.compile(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ABSENT = object()
# A null that came from a preset; it always clears.
_CLEAR = object()


def _is_null(v: Any) -> bool:
    return v is None or v is _CLEAR


# Raw document access.


class RawDoc:
    """The three JSON parts of a ``.keyx`` and a reader for its resources."""

    def __init__(self, main: dict, presets: list[dict], read_resource, close=None) -> None:
        self.main = main
        self.presets = presets
        self.read_resource = read_resource
        self._close = close

    def close(self) -> None:
        """Releases the archive, if any."""
        if self._close is not None:
            self._close()
            self._close = None


def load_raw(source: str | os.PathLike[str] | KeyxDocument) -> RawDoc:
    """Reads a ``.keyx`` path or an open ``KeyxDocument`` into a ``RawDoc``."""
    if isinstance(source, KeyxDocument):
        registry = PresetRegistry(source.presets)
        main = source.payload.model_dump(mode="json", context={"wire_presets": registry})
        presets = [p.to_dict() for p in source.presets]
        store = source.resources
        by_nfc = {unicodedata.normalize("NFC", k): k for k in store}

        def read_doc(name: str) -> bytes | None:
            key = name if name in store else by_nfc.get(unicodedata.normalize("NFC", name))
            return store[key] if key is not None else None

        return RawDoc(main, presets, read_doc)
    path = os.fspath(source)
    zf = zipfile.ZipFile(path)
    # Names without the UTF-8 flag are often UTF-8 anyway; zipfile reads them as cp437.
    names: dict[str, zipfile.ZipInfo] = {}
    for info in zf.infolist():
        name = info.filename
        if not info.flag_bits & 0x800 and name == info.orig_filename:
            with contextlib.suppress(UnicodeError):
                name = name.encode("cp437").decode("utf-8")
        if not name.endswith("/"):
            names[name] = info
    mains = [n for n in names if n.rsplit("/", 1)[-1] == "main.json" and "__MACOSX" not in n]
    if not mains:
        raise ValueError(f"{path}: no main.json in the archive")
    main_name = min(mains, key=len)
    prefix = main_name[: -len("main.json")]
    main = json.loads(zf.read(names[main_name]))
    presets_name = prefix + "presets.json"
    presets_raw = json.loads(zf.read(names[presets_name])) if presets_name in names else []
    if isinstance(presets_raw, dict):
        presets_raw = presets_raw.get("presets", [])
    data_prefix = prefix + "Data/"
    data = {
        unicodedata.normalize("NFC", n[len(data_prefix) :]): info
        for n, info in names.items()
        if n.startswith(data_prefix)
    }

    def read_zip(name: str) -> bytes | None:
        member = data.get(unicodedata.normalize("NFC", name))
        return zf.read(member) if member is not None else None

    return RawDoc(main, presets_raw, read_zip, zf.close)


# Type helpers.


def _unwrap(ann: Any) -> Any:
    """Strips Optional, Override and Annotated from a field annotation."""
    while True:
        origin = get_origin(ann)
        if origin in (Union, types.UnionType):
            args = [a for a in get_args(ann) if a is not type(None)]
            if len(args) != 1:
                return ann
            ann = args[0]
        elif origin is Override or origin is Annotated:
            ann = get_args(ann)[0]
        else:
            return ann


def _is_model(ann: Any, base: type) -> bool:
    return isinstance(ann, type) and issubclass(ann, base)


_DEFAULTS: dict[tuple[type, str], Any] = {}


def _default_json(cls: type, wk: str) -> Any:
    key = (cls, wk)
    if key not in _DEFAULTS:
        d = cls.model_fields[wk].get_default(call_default_factory=True)
        if isinstance(d, Override):
            d = d.get()
        if hasattr(d, "model_dump"):
            d = d.model_dump(mode="json")
        elif isinstance(d, Enum):
            d = d.value
        _DEFAULTS[key] = d
    return _DEFAULTS[key]


def _version(raw: dict) -> tuple[int, int] | None:
    v = raw.get("version")
    if isinstance(v, str):
        match = re.fullmatch(r"(\d+)(?:\.(\d+))?", v)
        if match:
            return int(match.group(1)), int(match.group(2) or 0)
    elif isinstance(v, dict) and isinstance(v.get("major"), int):
        minor = v.get("minor")
        return v["major"], minor if isinstance(minor, int) else 0
    return None


def _too_new(raw: dict, specs: Any) -> frozenset[str]:
    """Keys added after the version the object declares; the decoder drops them."""
    stamp = _version(raw)
    if stamp is None:
        return frozenset()
    return frozenset(name for name, added, _x in specs if added > stamp)


def _union_cases(raw: dict, cls: type) -> dict[str, Any]:
    """The cases a union dict holds, after version gating; nulls mean no case."""
    cases = {wn: valueless for wn, _a, valueless in cls.__wire_cases__}
    gated = _too_new(raw, cls.__wire_cases__)
    return {
        k: v
        for k, v in raw.items()
        if k in cases and k not in gated and (v is not None or cases[k])
    }


def _primary(raw: dict, cls: type, present: dict) -> str:
    """The designated case, else the newest (the library's ``_newest_case``)."""
    added = {wn: a for wn, a, _v in cls.__wire_cases__}
    primary = raw.get("primary_case")
    if primary in present:
        return primary
    return min(present, key=lambda wn: (-added[wn][0], -added[wn][1], wn))


_PATH_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


def _parse_svg_path(s: str) -> list:
    """SVG path data as absolute ``M``, ``L``, ``C``, ``Q``, ``A`` and ``Z`` commands."""
    toks = _PATH_TOKEN.findall(s)
    out: list[list] = []
    cx = cy = sx = sy = 0.0
    cmd: str | None = None
    prev = ""
    cubic = quad = (0.0, 0.0)
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd.upper() not in _PATH_ARGS:
                out.append(["?", cmd])
                cmd = None
                continue
            if cmd in "Zz":
                out.append(["Z"])
                cx, cy = sx, sy
                prev = "Z"
            continue
        if cmd is None or cmd in "Zz":
            out.append(["?", float(t)])
            i += 1
            continue
        up = cmd.upper()
        n = _PATH_ARGS[up]
        args = toks[i : i + n]
        if len(args) < n or any(a.isalpha() for a in args):
            out.append(["?", *args])
            break
        v = [float(a) for a in args]
        i += n
        ox, oy = (cx, cy) if cmd.islower() else (0.0, 0.0)
        if up == "M":
            cx, cy = sx, sy = v[0] + ox, v[1] + oy
            out.append(["M", cx, cy])
            cmd = "l" if cmd.islower() else "L"
        elif up in "LHV":
            if up == "L":
                cx, cy = v[0] + ox, v[1] + oy
            elif up == "H":
                cx = v[0] + ox
            else:
                cy = v[0] + oy
            out.append(["L", cx, cy])
        elif up in "CS":
            if up == "C":
                x1, y1 = v[0] + ox, v[1] + oy
                rest = v[2:]
            else:
                x1, y1 = (2 * cx - cubic[0], 2 * cy - cubic[1]) if prev in ("C", "S") else (cx, cy)
                rest = v
            x2, y2 = rest[0] + ox, rest[1] + oy
            cx, cy = rest[2] + ox, rest[3] + oy
            cubic = (x2, y2)
            out.append(["C", x1, y1, x2, y2, cx, cy])
        elif up in "QT":
            if up == "Q":
                x1, y1 = v[0] + ox, v[1] + oy
                cx, cy = v[2] + ox, v[3] + oy
            else:
                x1, y1 = (2 * cx - quad[0], 2 * cy - quad[1]) if prev in ("Q", "T") else (cx, cy)
                cx, cy = v[0] + ox, v[1] + oy
            quad = (x1, y1)
            out.append(["Q", x1, y1, cx, cy])
        else:
            cx, cy = v[5] + ox, v[6] + oy
            out.append(["A", *v[:5], cx, cy])
        prev = up
    return out


def _parse_alpha_path(s: str) -> list:
    """An instant alpha path, where a lowercase command reads as absolute."""
    out: list[list] = []
    for tok in _PATH_TOKEN.findall(s):
        if tok.isalpha():
            out.append([tok.upper()])
        elif out:
            out[-1].append(float(tok))
        else:
            out.append(["?", float(tok)])
    return out


def _clears(inner: Any, key: str) -> bool:
    """Whether a null of this field type clears (paints) rather than inherits."""
    if key == "levels":
        return True
    if not (_is_model(inner, ObjectModel) or _is_model(inner, TaggedUnionModel)):
        return False
    return inner is not m.Insets and inner not in _BAG_CLASSES


def _null_table() -> tuple[frozenset[str], frozenset[str]]:
    """Wire keys whose null clears in some model, and keys with a model default."""
    clears, defaults = set(), set()
    for name in dir(m):
        cls = getattr(m, name)
        if not (_is_model(cls, ObjectModel) and hasattr(cls, "__wire_fields__")):
            continue
        for wk, _a, kind in cls.__wire_fields__:
            if _clears(_unwrap(cls.model_fields[wk].annotation), wk):
                clears.add(wk)
            if kind in ("def", "ovrdef"):
                defaults.add(wk)
    return frozenset(clears), frozenset(defaults)


_CLEARS_KEYS, _DEFAULT_KEYS = _null_table()


def _null_counts(cls: type | None, key: str) -> bool:
    """Whether a null for ``key`` stands (clears or resets) instead of being skipped.

    Keynote treats a null as absent for scalars, enums and insets, so they inherit. A
    null fill, colour, shadow or list ``levels`` clears, and a field with a model
    default takes that default.
    """
    if cls is not None and key in getattr(cls, "model_fields", {}):
        kinds = {wk: kind for wk, _a, kind in cls.__wire_fields__}
        if kinds.get(key) in ("def", "ovrdef"):
            return True
        return _clears(_unwrap(cls.model_fields[key].annotation), key)
    return key in _CLEARS_KEYS or key in _DEFAULT_KEYS


def _merge_bag(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if k in _MERGED_BAGS and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_bag(out[k], v)
        else:
            out[k] = v
    return out


# Normalizer.


class _Vanish(Exception):
    """A list bag with neither preset nor levels; Keynote drops the whole text box."""


class _Normalizer:
    def __init__(self, raw: RawDoc) -> None:
        self.raw = raw
        self.main = raw.main
        self.presets = {p["identifier"]: p for p in raw.presets if "identifier" in p}
        self._resolved: dict[str, dict] = {}
        self._hashes: dict[str, dict] = {}
        self.warnings: list[str] = []
        theme = self.main.get("theme") or {}
        self.layouts = theme.get("slide_layouts") or []
        self.slide_index = {
            s.get("identifier"): i + 1
            for i, s in enumerate(self.main.get("slides") or [])
            if s.get("identifier")
        }
        # Table id -> (document order, row ids, column ids), for cell references.
        self.tables: dict[Any, tuple[int, dict, dict]] = {}
        for n, t in enumerate(_find_tables(self.main)):
            if t.get("identifier") is not None:
                self.tables.setdefault(t["identifier"], (n, *_table_ids(t)))
        self._here: tuple[Any, dict, dict] = (None, {}, {})
        self.default_paragraph = self._flatten(
            _KEYNOTE_DEFAULT_PARAGRAPH, m.ParagraphProperties, in_preset=True
        )

    # Presets and property bags.

    def preset(self, pid: Any, _seen: frozenset = frozenset()) -> dict:
        """Returns a preset's properties with its parent chain and nested bags merged."""
        if not pid or not isinstance(pid, str):
            return {}
        if pid in self._resolved:
            return self._resolved[pid]
        if pid in _seen:
            self.warnings.append(f"preset cycle at {pid!r}")
            return {}
        p = self.presets.get(pid)
        if p is None:
            self.warnings.append(f"missing preset {pid!r}")
            self._resolved[pid] = {}
            return {}
        seen = _seen | {pid}
        parent = self.preset(p.get("parent_identifier"), seen)
        own = self._flatten(p.get("properties") or {}, None, in_preset=True, seen=seen)
        out = _merge_bag(parent, own)
        self._resolved[pid] = out
        return out

    def _flatten(
        self, d: dict, cls: type | None, *, in_preset: bool = False, seen: frozenset = frozenset()
    ) -> dict:
        """Resolves a bag's own preset and nested bags into one plain dict.

        A null that counts (see ``_null_counts``) stays, as ``_CLEAR`` in a preset; any
        other null is dropped, so the key inherits.
        """
        gated = _too_new(d, cls.__wire_fields__) if cls else frozenset()
        pid = d.get("preset_identifier")
        base = self.preset(pid, seen) if pid else {}
        own: dict[str, Any] = {}
        for k, v in d.items():
            if k in _META or k in gated:
                continue
            if v is None:
                if not _null_counts(cls, k):
                    continue
                if in_preset:
                    v = _CLEAR
            elif k in _NESTED_BAGS and isinstance(v, dict):
                v = self._flatten(v, _NESTED_BAGS[k], in_preset=in_preset, seen=seen)
            own[k] = v
        return _merge_bag(base, own)

    def flat(self, d: Any, cls: type) -> dict:
        """Flattens an inline bag; a null or missing bag gives an empty dict."""
        return self._flatten(d, cls) if isinstance(d, dict) else {}

    def bag(self, d: dict, cls: type) -> dict:
        """Canonical form of a flattened bag of class ``cls``."""
        if cls is m.ParagraphProperties:
            # Style names and identifiers differ between documents; the list style a
            # paragraph style starts with is applied to the paragraphs themselves.
            d = {k: v for k, v in d.items() if k not in ("following_style", "list_style")}
        elif cls is m.OverallProperties:
            # Stroke presets are choices offered in the UI, not drawn strokes.
            d = {k: v for k, v in d.items() if k != "stroke_presets"}
        out = self.obj(d, cls)
        if cls is m.LayoutProperties and isinstance(out.get("padding"), dict):
            # Keynote 16 insets both sides by ``left`` and ignores ``right``.
            out["padding"].pop("right", None)
        return out

    # Generic canonical forms.

    def value(self, v: Any, ann: Any) -> Any:
        if v is _CLEAR:
            return CLEARED
        if v is None:
            return None
        ann = _unwrap(ann)
        origin = get_origin(ann)
        if origin is list:
            (elem,) = get_args(ann) or (Any,)
            if not isinstance(v, list):
                return v
            return [self.value(x, elem) for x in v]
        if origin is Literal:
            return v
        if _is_model(ann, TaggedUnionModel):
            return self.union(v, ann)
        if _is_model(ann, ObjectModel):
            return self.obj(v, ann)
        if isinstance(v, bool):
            return v
        if isinstance(v, int | float) and ann is float:
            return float(v)
        return v

    def obj(self, raw: Any, cls: type) -> Any:
        if not isinstance(raw, dict):
            return raw
        special = _SPECIAL_OBJ.get(cls)
        if special is not None:
            return special(self, raw)
        return self.fields(raw, cls)

    def fields(self, raw: dict, cls: type, skip: frozenset = frozenset()) -> dict:
        """Resolves every wire field of an object model against its preset."""
        pre = self.preset(raw.get("preset_identifier"))
        gated = _too_new(raw, cls.__wire_fields__)
        out: dict[str, Any] = {}
        for wk, _added, kind in cls.__wire_fields__:
            if wk in _DROP_FIELDS or wk in skip:
                continue
            ann = cls.model_fields[wk].annotation
            inner = _unwrap(ann)
            if wk in gated:
                v = _default_json(cls, wk) if kind in ("def", "ovrdef") else _ABSENT
            elif inner in _BAG_CLASSES:
                v = self.field_bag(raw, pre, wk, inner, kind)
                if v is _ABSENT and kind in ("def", "ovrdef"):
                    v = _default_json(cls, wk)
            elif wk in raw and (raw[wk] is not None or _null_counts(cls, wk)):
                v = raw[wk]
            elif wk in pre:
                v = pre[wk]
            elif kind in ("def", "ovrdef"):
                v = _default_json(cls, wk)
            else:
                v = _ABSENT
            if v is _ABSENT:
                continue
            if _is_null(v) and kind == "def":
                v = _default_json(cls, wk)
            if _is_null(v):
                out[wk] = CLEARED
                continue
            c = self.bag(v, inner) if inner in _BAG_CLASSES else self.value(v, ann)
            if c is not None:
                out[wk] = c
        return out

    def field_bag(self, raw: dict, pre: dict, wk: str, cls: type, kind: str) -> Any:
        """A bag field: the inline bag refines the preset's bag key by key."""
        inline = raw.get(wk, _ABSENT)
        if inline is None and kind == "opt":
            inline = _ABSENT
        base = pre.get(wk, _ABSENT)
        if inline is _ABSENT:
            return base
        if inline is None:
            return None
        return _merge_bag(base if isinstance(base, dict) else {}, self.flat(inline, cls))

    def union(self, raw: Any, cls: type) -> Any:
        valueless = {wn: vl for wn, _a, vl in cls.__wire_cases__}
        if isinstance(raw, str):
            name, payload = raw, True
        elif isinstance(raw, dict):
            present = _union_cases(raw, cls)
            pid = raw.get("preset_identifier")
            if pid:
                pre = self.preset(pid)
                for wn, vl in valueless.items():
                    if wn not in present and not vl and not _is_null(pre.get(wn)):
                        present[wn] = pre[wn]
            if not present:
                return None
            name = _primary(raw, cls, present)
            payload = True if valueless[name] else present[name]
        else:
            return raw
        special = _SPECIAL_UNION.get(cls)
        if special is not None:
            return special(self, name, payload)
        if payload is True and valueless.get(name):
            return name
        ann = cls.model_fields[name].annotation
        return {name: self.value(payload, ann)}

    # Media.

    def resource(self, name: str, payload: Any) -> dict | None:
        if not isinstance(payload, dict):
            return None
        if name == "base64_encoded":
            try:
                data = base64.b64decode(payload.get("string", ""), validate=False)
            except ValueError:
                return {"missing": "undecodable base64"}
            return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        # The identifier names the file; the file name stands in only when it is absent.
        key = payload.get("identifier")
        if key is None:
            key = payload.get("filename") or ""
        if key not in self._hashes:
            data = self.raw.read_resource(key)
            if data is None:
                # Keep the name so a missing file never compares equal to anything.
                self.warnings.append(f"missing resource {key!r}")
                self._hashes[key] = {"missing": key}
            else:
                self._hashes[key] = {
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "bytes": len(data),
                }
        return dict(self._hashes[key])

    # Text.

    def text(self, raw: Any, para_base: dict) -> list[dict]:
        """Paragraphs of runs with effective paragraph, list and character styles."""
        if raw is None:
            return []
        paras = self._raw_paragraphs(raw)
        out = []
        for p in paras:
            # A paragraph style replaces the object's paragraph bag; it never refines it.
            st = p.get("style")
            pp = self.flat(st, m.ParagraphProperties) if isinstance(st, dict) else para_base
            pp = _merge_bag(self.default_paragraph, pp)
            ls = p.get("list_style")
            if isinstance(ls, dict) and ls.get("preset_identifier") is None and "levels" not in ls:
                raise _Vanish
            lst = self._list(self.flat(ls, m.ListProperties), p) if isinstance(ls, dict) else None
            char_base = pp.get("character_properties")
            char_base = char_base if isinstance(char_base, dict) else {}
            items: list[dict] = []
            empty_style: dict | None = None
            for c in p.get("contents") or []:
                item = self._constituent(c, char_base)
                if item is None:
                    continue
                if "text" in item and item["text"] == "":
                    empty_style = {k: v for k, v in item.items() if k != "text"}
                    continue
                prev = items[-1] if items else None
                if (
                    prev is not None
                    and "text" in item
                    and "text" in prev
                    and {k: v for k, v in prev.items() if k != "text"}
                    == {k: v for k, v in item.items() if k != "text"}
                ):
                    prev["text"] += item["text"]
                else:
                    items.append(item)
            para: dict[str, Any] = self.bag(
                {k: v for k, v in pp.items() if k not in _PARA_DROP}, m.ParagraphProperties
            )
            if lst is not None:
                para["list"] = lst
            if p.get("writing_direction") is not None:
                para["paragraph_writing_direction"] = p["writing_direction"]
            brk = p.get("break_type")
            para["break"] = "para" if brk in (None, "none", "para") else brk
            para["runs"] = items
            if not any("text" in it for it in items):
                para["empty_style"] = (
                    empty_style
                    if empty_style is not None
                    else self.bag(char_base, m.CharacterProperties)
                )
            out.append(para)
        return out

    def _raw_paragraphs(self, raw: Any) -> list[dict]:
        if isinstance(raw, str):
            raw = {"string": raw}
        if not isinstance(raw, dict):
            return []
        present = _union_cases(raw, m.Text)
        if not present:
            return []
        name = _primary(raw, m.Text, present)
        if name == "paragraphs":
            return [p for p in present[name] if isinstance(p, dict)]
        if name == "string":
            return [{"contents": [{"run": {"string": s}}]} for s in present[name].split("\n")]
        paras: list[dict] = [{"contents": []}]
        for run in present[name]:
            parts = run.get("string", "").split("\n")
            for j, part in enumerate(parts):
                if j:
                    paras.append({"contents": []})
                paras[-1]["contents"].append({"run": {**run, "string": part}})
        return paras

    def _constituent(self, c: Any, char_base: dict) -> dict | None:
        if not isinstance(c, dict):
            return None
        present = _union_cases(c, m.Constituent)
        if not present:
            return None
        name = _primary(c, m.Constituent, present)
        if name == "run":
            return self._run(present["run"], char_base)
        if name == "hyperlink":
            h = present["hyperlink"]
            item = self._run(h.get("run") or {}, char_base)
            item["link"] = self.union(h.get("target"), m.Hyperlink)
            return item
        obj, _ = self.canvas(present["inline_object"])
        _fix_anchors([obj], [None])
        return {"inline": obj}

    def _run(self, run: dict, char_base: dict) -> dict:
        style = _merge_bag(char_base, self.flat(run.get("style"), m.CharacterProperties))
        return {"text": run.get("string", ""), **self.bag(style, m.CharacterProperties)}

    def _list(self, lst: dict, p: dict) -> dict | None:
        """A paragraph's list, or None when it shows no list."""
        levels = lst.get("levels")
        if not isinstance(levels, list) or not levels:
            return None
        # Levels past the end of a short array reuse its last level.
        level = min(max(p.get("list_level") or 0, 0), len(levels) - 1)
        chosen = self.value(levels[level], m.ListLevelType)
        if (
            isinstance(chosen, dict)
            and chosen.get("label") == "none"
            and not chosen.get("label_indent")
            and not chosen.get("text_indent")
        ):
            return None
        out: dict[str, Any] = {"level": level, "start": p.get("list_start") or 0}
        rest = {k: v for k, v in lst.items() if k != "levels"}
        out.update(self.bag(rest, m.ListProperties))
        if out.get("font_color") == CLEARED:
            # No bullet colour means the text colour, as when it is absent.
            del out["font_color"]
        out["level_def"] = chosen
        return out

    # Objects.

    def canvas(self, raw: Any) -> tuple[dict, str | None]:
        """Normalizes a ``CanvasObject``; returns it with its raw identifier."""
        if not isinstance(raw, dict):
            return {"kind": "unknown"}, None
        present = _union_cases(raw, m.CanvasObject)
        if not present:
            return {"kind": "unknown"}, None
        kind = _primary(raw, m.CanvasObject, present)
        payload = present[kind]
        ident = payload.get("identifier") if isinstance(payload, dict) else None
        cls = _KIND_CLASS[kind]
        if kind in ("shape", "textbox"):
            body = self.text_owner(payload, cls)
        elif kind == "group":
            body = self.group(payload)
        elif kind == "table":
            body = self.table(payload)
        elif _is_model(cls, TaggedUnionModel):
            body = {kind: self.union(payload, cls)}
        else:
            body = self.fields(payload, cls)
        return {"kind": kind, **body}, ident

    def _text_base(self, raw: dict) -> dict:
        """The object's paragraph bag; an inline bag replaces the preset's whole."""
        inline = raw.get("paragraph_properties")
        if isinstance(inline, dict):
            return self.flat(inline, m.ParagraphProperties)
        base = self.preset(raw.get("preset_identifier")).get("paragraph_properties")
        return base if isinstance(base, dict) else {}

    def text_owner(self, raw: dict, cls: type) -> dict:
        out = self.fields(raw, cls, skip=frozenset({"text", "paragraph_properties"}))
        if raw.get("text") is not None:
            try:
                out["text"] = self.text(raw["text"], self._text_base(raw))
            except _Vanish:
                # Keynote draws nothing of the object, fill and text included.
                return {"vanished": "list style without preset or levels"}
        return out

    def label(self, raw: dict) -> dict:
        return self.text_owner(raw, m.Label)

    def objects(self, raws: list[Any]) -> list[dict]:
        """Normalizes sibling objects and resolves line anchors among them."""
        objs, ids = [], []
        for r in raws:
            o, ident = self.canvas(r)
            objs.append(o)
            ids.append(ident)
        _fix_anchors(objs, ids)
        return objs

    def group(self, raw: dict) -> dict:
        out = self.fields(raw, m.Group, skip=frozenset({"children", "geometry"}))
        geo = raw.get("geometry")
        if isinstance(geo, dict):
            g = self.obj(geo, m.Geometry)
            out["geometry"] = {
                "angle": g.get("angle"),
                "flip_horizontally": g.get("flip_horizontally"),
            }
        out["children"] = self.objects(raw.get("children") or [])
        return out

    def table(self, raw: dict) -> dict:
        skip = frozenset(
            {
                "column_headers",
                "content",
                "merges",
                "visual_properties",
                "conditional_style_sets",
                "custom_formats",
                # Folded into the effective column widths and row heights below.
                "default_column_width",
                "default_row_height",
            }
        )
        out = self.fields(raw, m.Table, skip=skip)
        nrows = int(raw.get("number_of_rows") or 1)
        ncols = int(raw.get("number_of_columns") or 1)
        hr = int(raw.get("number_of_header_rows") or 0)
        hc = int(raw.get("number_of_header_columns") or 0)
        fr = int(raw.get("number_of_footer_rows") or 0)
        vp = raw.get("visual_properties")
        vp = vp if isinstance(vp, dict) else {}
        vp_pre = self.preset(vp.get("preset_identifier"))
        regions: dict[str, dict] = {}
        vp_out: dict[str, Any] = {}
        for wk, _a, kind in m.VisualProperties.__wire_fields__:
            cls = _unwrap(m.VisualProperties.model_fields[wk].annotation)
            v = self.field_bag(vp, vp_pre, wk, cls, kind)
            regions[wk] = v if isinstance(v, dict) else {}
            # Region text styles reach the output through each cell's paragraphs.
            if not wk.endswith("_text_properties") and v is not _ABSENT:
                vp_out[wk] = self.bag(v, cls) if isinstance(v, dict) else CLEARED
        out["visual_properties"] = vp_out
        headers = [h for h in (raw.get("column_headers") or []) if isinstance(h, dict)]
        dcw = raw.get("default_column_width")
        if dcw is None:
            dcw = _default_json(m.Table, "default_column_width")
        drh = raw.get("default_row_height")
        if drh is None:
            drh = _default_json(m.Table, "default_row_height")
        rows: dict[int, dict] = {}
        r = 0
        for row in raw.get("content") or []:
            if not isinstance(row, dict):
                continue
            if row.get("row_index") is not None:
                r = int(row["row_index"])
            rows[r] = row
            r += 1
        row_ids, col_ids = _table_ids(raw)
        self._here = (raw.get("identifier"), row_ids, col_ids)
        sets = {
            s.get("identifier"): s
            for s in raw.get("conditional_style_sets") or []
            if isinstance(s, dict)
        }
        out["column_widths"] = [
            (headers[c].get("column_width") if c < len(headers) else None) or dcw
            for c in range(ncols)
        ]
        out["column_hidden"] = [
            c < len(headers) and headers[c].get("visibility_state", "visible") != "visible"
            for c in range(ncols)
        ]
        out["row_heights"] = [(rows.get(i) or {}).get("row_height") or drh for i in range(nrows)]
        out["row_hidden"] = [
            (rows.get(i) or {}).get("visibility_state", "visible") != "visible"
            for i in range(nrows)
        ]
        grid = []
        for ri in range(nrows):
            row = rows.get(ri) or {}
            cells: dict[int, dict] = {}
            c = 0
            for cell in row.get("cells") or []:
                if not isinstance(cell, dict):
                    continue
                if cell.get("column_index") is not None:
                    c = int(cell["column_index"])
                cells[c] = cell
                c += 1
            line = []
            for ci in range(ncols):
                if ri < hr:
                    region = "header_row"
                elif ri >= nrows - fr:
                    region = "footer_row"
                elif ci < hc:
                    region = "header_column"
                else:
                    region = "body"
                header = headers[ci] if ci < len(headers) and region == "body" else {}
                line.append(self.cell(cells.get(ci) or {}, row, header, regions, region, sets))
            grid.append(line)
        out["rows"] = grid
        merges = []
        for mr in raw.get("merges") or []:
            rng = mr.get("row_column_id_range") if isinstance(mr, dict) else None
            if not isinstance(rng, dict):
                continue
            r0 = row_ids.get(rng.get("top_left_row_identifier"))
            c0 = col_ids.get(rng.get("top_left_column_identifier"))
            r1 = row_ids.get(rng.get("bottom_right_row_identifier"))
            c1 = col_ids.get(rng.get("bottom_right_column_identifier"))
            if None in (r0, c0, r1, c1):
                merges.append("unresolved")
            else:
                merges.append([r0, c0, r1 - r0 + 1, c1 - c0 + 1])
        out["merges"] = sorted(merges, key=str)
        return out

    def cell(
        self, cell: dict, row: dict, header: dict, regions: dict, region: str, sets: dict
    ) -> dict:
        props = dict(regions.get("body_cell_properties") or {})
        text = dict(regions.get("body_text_properties") or {})
        if region != "body":
            props = _merge_bag(props, regions.get(f"{region}_cell_properties") or {})
            text = _merge_bag(text, regions.get(f"{region}_text_properties") or {})
        for src in (header, row, cell):
            props = _merge_bag(props, self.flat(src.get("cell_properties"), m.CellProperties))
            text = _merge_bag(text, self.flat(src.get("text_properties"), m.ParagraphProperties))
        out: dict[str, Any] = {"style": self.bag(props, m.CellProperties)}
        uv = cell.get("unformatted_value")
        rich = uv.get("rich_text") if isinstance(uv, dict) else None
        value = cell.get("value") or ""
        out["value"] = value
        out["text"] = self.text(rich if rich is not None else {"string": value}, text)
        if isinstance(uv, dict) and rich is None:
            out["unformatted"] = self.union(uv, m.UnformattedValue)
        fmt = cell.get("cell_format")
        if fmt is None and region == "body":
            fmt = header.get("cell_format")
        if fmt is not None:
            out["cell_format"] = self.value(fmt, m.CellFormat)
        if cell.get("strokes") is not None:
            out["strokes"] = self.value(cell["strokes"], m.Cell.model_fields["strokes"].annotation)
        for key in ("formula", "spill_range"):
            if cell.get(key) is not None:
                v = self.value(cell[key], m.Cell.model_fields[key].annotation)
                out[key] = self.cell_refs(v)
        # A set id that matches no set is ignored, so the cell has no rules.
        rules = sets.get(cell.get("conditional_style_set_identifier"))
        if rules is not None:
            out["conditional"] = self.cell_refs(
                self.value(rules.get("rules") or [], list[m.TableConditionalStyleSetRule])
            )
        return out

    def cell_refs(self, v: Any) -> Any:
        """Replaces row and column ids in a normalized value by table positions."""
        if isinstance(v, list):
            return [self.cell_refs(x) for x in v]
        if not isinstance(v, dict):
            return v
        here, row_ids, col_ids = self._here
        out = {k: self.cell_refs(x) for k, x in v.items()}
        tid = v.get("table_identifier")
        if isinstance(tid, str) and tid != here:
            if tid in self.tables:
                n, row_ids, col_ids = self.tables[tid]
                out["table_identifier"] = n
            else:
                row_ids, col_ids = {}, {}
                out["table_identifier"] = {"unresolved": tid}
        elif tid is not None:
            del out["table_identifier"]
        for k, x in v.items():
            if not isinstance(x, str) or k.startswith("grouping_"):
                continue
            if k.endswith("row_identifier"):
                out[k] = row_ids.get(x, {"unresolved": x})
            elif k.endswith("column_identifier"):
                out[k] = col_ids.get(x, {"unresolved": x})
        return out

    def entry(self, e: dict) -> tuple[dict, str | None]:
        """Normalizes one ``SlideObject`` entry."""
        obj, ident = self.canvas(e.get("object"))
        info = e.get("placeholder_info")
        if isinstance(info, (dict, str)):
            ph = self.union(info, m.PlaceholderInfo)
            if ph is not None:
                obj["placeholder"] = ph
                hidden = isinstance(ph, dict) and any(
                    isinstance(v, dict) and v.get("is_visible") is False for v in ph.values()
                )
                if hidden and isinstance(obj.get("text"), list):
                    # A hidden placeholder draws nothing; only its words are kept.
                    obj["text"] = [
                        "".join(r.get("text", "") for r in p.get("runs", [])) for p in obj["text"]
                    ]
        return obj, ident

    # Slides.

    def layout_for(self, ref: Any) -> dict | None:
        if not self.layouts:
            return None
        for lay in self.layouts:
            if ref is not None and lay.get("identifier") == ref:
                return lay
        for lay in self.layouts:
            if ref is not None and lay.get("name") == ref:
                return lay
        return self.layouts[0]

    def slide(self, s: dict) -> dict:
        lay = self.layout_for(s.get("layout")) or {}
        out: dict[str, Any] = {"layout": lay.get("name")}
        if "background" in s:
            bg = s["background"]
            out["background"] = CLEARED if bg is None else self.union(bg, m.SlideBackground)
        else:
            bg = lay.get("background")
            out["background"] = self.union(bg, m.SlideBackground) if bg is not None else None
        layout_own = [
            e
            for e in lay.get("contents") or []
            if isinstance(e, dict)
            and e.get("placeholder_info") is None
            and e.get("source_kind") != "placeholder"
        ]
        own_by_id = {}
        for e in layout_own:
            payload = _canvas_payload(e.get("object"))
            if payload is not None and payload.get("identifier"):
                own_by_id[payload["identifier"]] = e
        entries: list[dict] = []
        used: set[int] = set()
        # The flag is new in layout version 1.1; an older layout drops it.
        layering = bool(lay.get("slide_objects_layer_with_layout")) and (
            "slide_objects_layer_with_layout" not in _too_new(lay, m.SlideLayout.__wire_fields__)
        )
        for e in s.get("contents") or []:
            if not isinstance(e, dict):
                continue
            if e.get("source_kind") == "layout":
                payload = _canvas_payload(e.get("object")) or {}
                match = own_by_id.get(payload.get("identifier"))
                if match is not None:
                    if layering and id(match) not in used:
                        entries.append(match)
                    used.add(id(match))
                    continue
            entries.append(e)
        behind = [e for e in layout_own if id(e) not in used] if layering else layout_own
        objs, ids = [], []
        for e in behind + entries:
            o, ident = self.entry(e)
            objs.append(o)
            ids.append(ident)
        _fix_anchors(objs, ids)
        out["objects"] = objs
        note = s.get("note")
        out["notes"] = [
            "".join(r["text"] for r in p["runs"] if "text" in r)
            for p in (self.text(note, {}) if note is not None else [])
        ]
        return out

    def document_info(self) -> dict:
        theme = self.main.get("theme")
        theme = theme if isinstance(theme, dict) else {}
        size = self.main.get("slide_size")
        return {
            # The theme by name supplies layouts and styles that the file leaves out.
            "theme_name": theme.get("name"),
            "theme_locale": theme.get("locale"),
            "custom_layouts": theme.get("slide_layouts") is not None,
            "stylesheet": self.main.get("stylesheet") is not None,
            "slide_size": self.obj(size, m.Size) if isinstance(size, dict) else None,
        }

    def document(self) -> list[dict]:
        slides = [self.slide(s) for s in self.main.get("slides") or [] if isinstance(s, dict)]
        if slides:
            slides[0] = {"document": self.document_info(), **slides[0]}
        return slides


def _canvas_payload(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    present = _union_cases(raw, m.CanvasObject)
    if not present:
        return None
    payload = present[_primary(raw, m.CanvasObject, present)]
    return payload if isinstance(payload, dict) else None


def _table_ids(raw: dict) -> tuple[dict, dict]:
    """Returns a table's row and column ids mapped to 0-based positions."""
    rows, r = {}, 0
    for row in raw.get("content") or []:
        if not isinstance(row, dict):
            continue
        if row.get("row_index") is not None:
            r = int(row["row_index"])
        if row.get("row_identifier") is not None:
            rows.setdefault(row["row_identifier"], r)
        r += 1
    cols = {}
    for i, h in enumerate(h for h in raw.get("column_headers") or [] if isinstance(h, dict)):
        if h.get("column_identifier") is not None:
            cols.setdefault(h["column_identifier"], i)
    return rows, cols


def _find_tables(v: Any) -> list[dict]:
    """Returns every table in a raw JSON tree, in document order."""
    found: list[dict] = []
    stack = [v]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if "number_of_rows" in x and "number_of_columns" in x:
                found.append(x)
            stack.extend(reversed(list(x.values())))
        elif isinstance(x, list):
            stack.extend(reversed(x))
    return found


def _fix_anchors(objs: list[dict], ids: list[str | None]) -> None:
    index = {ident: i + 1 for i, ident in enumerate(ids) if ident}
    for o in objs:
        if o.get("kind") != "connectionLine":
            continue
        for end in ("tail", "head"):
            anchor = (o.get(end) or {}).get("anchor")
            if isinstance(anchor, dict) and "_target" in anchor:
                anchor["object"] = index.get(anchor.pop("_target"), "unresolved")


def _anchor(n: _Normalizer, raw: dict) -> dict:
    out = n.fields(raw, m.Anchor, skip=frozenset({"object_id"}))
    out["_target"] = raw.get("object_id")
    return out


def _bezier(n: _Normalizer, raw: dict) -> dict:
    out = n.fields(raw, m.BezierPath, skip=frozenset({"path"}))
    out["path"] = _parse_svg_path(raw.get("path") or "")
    return out


def _alpha_path(n: _Normalizer, raw: dict) -> dict:
    out = n.fields(raw, m.InstantAlphaPath, skip=frozenset({"path"}))
    out["path"] = _parse_alpha_path(raw.get("path") or "")
    return out


_SPECIAL_OBJ = {
    m.Label: _Normalizer.label,
    m.Anchor: _anchor,
    m.BezierPath: _bezier,
    m.InstantAlphaPath: _alpha_path,
    m.Table: _Normalizer.table,
    m.Group: _Normalizer.group,
}


def _u_resource(n: _Normalizer, name: str, payload: Any) -> Any:
    return n.resource(name, payload)


def _u_shadow(n: _Normalizer, name: str, payload: Any) -> Any:
    # The ``none`` case means no shadow, which a null also gives.
    if name == "none":
        return CLEARED
    return {name: n.value(payload, m.Shadow.model_fields[name].annotation)}


def _u_text(n: _Normalizer, name: str, payload: Any) -> Any:
    return n.text({name: payload}, {})


def _u_target(n: _Normalizer, name: str, payload: Any) -> Any:
    if name == "by_identifier":
        return {"slide": n.slide_index.get(payload, "unresolved")}
    return name


def _u_canvas(n: _Normalizer, name: str, payload: Any) -> Any:
    return n.canvas({name: payload})[0]


def _u_background(n: _Normalizer, name: str, payload: Any) -> Any:
    return n.union(payload, m.Fill)


_SPECIAL_UNION = {
    m.Resource: _u_resource,
    m.Shadow: _u_shadow,
    m.Text: _u_text,
    m.SlideTarget: _u_target,
    m.CanvasObject: _u_canvas,
    m.SlideBackground: _u_background,
}

_KIND_CLASS = {
    wn: _unwrap(m.CanvasObject.model_fields[wn].annotation)
    for wn, _a, _v in m.CanvasObject.__wire_cases__
}


def normalize(
    path_or_doc: str | os.PathLike[str] | KeyxDocument | RawDoc,
) -> list[dict]:
    """Returns one plain, JSON-able dict per slide describing how it looks."""
    if isinstance(path_or_doc, RawDoc):
        return _Normalizer(path_or_doc).document()
    raw = load_raw(path_or_doc)
    try:
        return _Normalizer(raw).document()
    finally:
        raw.close()


# Diff.


def _kind_label(o: Any) -> str:
    if isinstance(o, dict) and o.get("kind"):
        ph = o.get("placeholder")
        if isinstance(ph, dict) and isinstance(ph.get("defined"), dict):
            return f"{o['kind']}, {ph['defined'].get('kind')}"
        return str(o["kind"])
    return "?"


_LIST_LABELS = {
    "objects": "object",
    "children": "object",
    "text": "paragraph",
    "runs": "run",
    "rows": "row",
    "cells": "cell",
    "notes": "note",
}
# A list of lists labels its inner lists with this key.
_INNER_KEYS = {"rows": "cells"}


# List keys whose items carry their own label, so the key itself is left out of paths.
_HIDDEN_KEYS = frozenset({"objects", "children", "runs", "rows", "notes"})


def _short(v: Any) -> str:
    s = repr(v)
    return s if len(s) <= 120 else s[:117] + "..."


def _signature(o: Any) -> str:
    if not isinstance(o, dict):
        return repr(o)[:200]
    parts = [str(o.get("kind"))]
    for key in ("resource", "text", "placeholder"):
        if key in o:
            parts.append(json.dumps(o[key], sort_keys=True, default=str)[:400])
    return "|".join(parts)


class _Differ:
    def __init__(self, abs_tol: float, rel_tol: float, limit: int | None) -> None:
        self.abs_tol = abs_tol
        self.rel_tol = rel_tol
        self.limit = limit
        self.out: list[str] = []

    def full(self) -> bool:
        return self.limit is not None and len(self.out) >= self.limit

    def add(self, path: list[str], msg: str) -> None:
        if not self.full():
            self.out.append(" / ".join([*path, msg]))

    def num_equal(self, a: float, b: float, key: str | None, exact: bool = False) -> bool:
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        if exact:
            return abs(a - b) <= _GEOMETRY_REL_TOL * max(abs(a), abs(b))
        if key in _FRACTION_KEYS:
            return abs(a - b) <= self.rel_tol
        return abs(a - b) <= max(self.abs_tol, self.rel_tol * max(abs(a), abs(b)))

    def cmp(
        self, a: Any, b: Any, path: list[str], key: str | None = None, exact: bool = False
    ) -> None:
        if self.full():
            return
        exact = exact or key in _GEOMETRY_KEYS
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b), key=str):
                if k not in a:
                    self.add(path, f"{k}: <absent> != {_short(b[k])}")
                elif k not in b:
                    self.add(path, f"{k}: {_short(a[k])} != <absent>")
                else:
                    nest = _nests(a[k], b[k]) and k not in _HIDDEN_KEYS
                    self.cmp(a[k], b[k], [*path, str(k)] if nest else path, k, exact)
            return
        if isinstance(a, list) and isinstance(b, list):
            self.cmp_list(a, b, path, key, exact)
            return
        if (
            isinstance(a, int | float)
            and isinstance(b, int | float)
            and not isinstance(a, bool)
            and not isinstance(b, bool)
        ):
            if not self.num_equal(float(a), float(b), key, exact):
                self.add(path, f"{key}: {a!r} != {b!r}")
            return
        if type(a) is not type(b) or a != b:
            self.add(path, f"{key}: {_short(a)} != {_short(b)}")

    def cmp_list(
        self, a: list, b: list, path: list[str], key: str | None, exact: bool = False
    ) -> None:
        label = _LIST_LABELS.get(key or "")
        if label is None:
            if len(a) != len(b):
                self.add(path, f"{key}: length {len(a)} != {len(b)}")
                if not all(isinstance(x, dict) for x in a + b):
                    self.add(path, f"{key}: {_short(a)} != {_short(b)}")
                    return
            for i, (x, y) in enumerate(zip(a, b, strict=False)):
                sub = [*path, f"{key}[{i}]"] if _nests(x, y) else path
                self.cmp(x, y, sub, f"{key}[{i}]", exact)
            return

        def name(i: int, o: Any) -> str:
            return (
                f"{label} {i + 1} ({_kind_label(o)})" if label == "object" else f"{label} {i + 1}"
            )

        if len(a) == len(b):
            inner = _INNER_KEYS.get(key or "", key)
            for i, (x, y) in enumerate(zip(a, b, strict=True)):
                self.cmp(x, y, [*path, name(i, x)], inner, exact)
            return
        self.add(path, f"{key}: count {len(a)} != {len(b)}")
        sm = difflib.SequenceMatcher(
            a=[_signature(x) for x in a], b=[_signature(y) for y in b], autojunk=False
        )
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
                for i, j in zip(range(i1, i2), range(j1, j2), strict=True):
                    self.cmp(a[i], b[j], [*path, name(i, a[i])], key, exact)
                continue
            for i in range(i1, i2):
                self.add([*path, name(i, a[i])], "only in A")
            for j in range(j1, j2):
                self.add([*path, name(j, b[j])], "only in B")


def _nests(a: Any, b: Any) -> bool:
    return isinstance(a, dict | list) and isinstance(b, dict | list)


def diff(
    a: list[dict],
    b: list[dict],
    *,
    abs_tol: float = 1e-3,
    rel_tol: float = 1e-5,
    limit: int | None = None,
) -> list[str]:
    """Lists the differences between two normalized documents; empty means equivalent.

    Geometry (positions, sizes, angles and mask geometry under ``geometry``, path
    points, line end and control points, slide size, table column widths and row
    heights) compares exactly, within a relative 1e-9. Other floats compare within
    ``abs_tol`` (points). Unitless values such as colour channels, opacities and
    gradient fractions compare within ``rel_tol``, which also bounds the relative error
    of large values.
    """
    d = _Differ(abs_tol, rel_tol, limit)
    if len(a) != len(b):
        d.add([], f"slide count: {len(a)} != {len(b)}")
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        label = x.get("slide_label") or f"slide {i + 1}"
        d.cmp(
            {k: v for k, v in x.items() if k != "slide_label"},
            {k: v for k, v in y.items() if k != "slide_label"},
            [label],
        )
    return d.out


def summarize(doc: list[dict]) -> dict[str, int]:
    """Counts slides, objects (recursively), paragraphs and runs of a normalized doc."""
    counts = {"slides": len(doc), "objects": 0, "paragraphs": 0, "runs": 0}

    def walk_objects(objs: list) -> None:
        for o in objs:
            if not isinstance(o, dict):
                continue
            counts["objects"] += 1
            walk(o)

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if "runs" in v and "break" in v:
                counts["paragraphs"] += 1
                counts["runs"] += sum(1 for r in v["runs"] if "text" in r)
            for k, x in v.items():
                if k in ("children", "objects") and isinstance(x, list):
                    walk_objects(x)
                elif k == "inline" and isinstance(x, dict):
                    walk_objects([x])
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for s in doc:
        walk_objects(s.get("objects") or [])
    return counts


def _parse_slides(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            out.extend(range(int(lo), int(hi) + 1))
        else:
            out.append(int(part))
    return out


def select_slides(doc: list[dict], spec: str | None) -> list[dict]:
    """Keeps the 1-based slides listed in ``spec`` (``1,3-5``), labelled by number."""
    if not spec:
        return doc
    out = []
    for n in _parse_slides(spec):
        if 1 <= n <= len(doc):
            out.append({**doc[n - 1], "slide_label": f"slide {n}"})
    return out


def compare_files(
    a: str | os.PathLike[str],
    b: str | os.PathLike[str],
    *,
    slides: str | None = None,
    limit: int | None = None,
) -> list[str]:
    """Normalizes two ``.keyx`` files and diffs them."""
    na, nb = normalize(a), normalize(b)
    if slides:
        prefix = [f"slide count: {len(na)} != {len(nb)}"] if len(na) != len(nb) else []
        return prefix + diff(select_slides(na, slides), select_slides(nb, slides), limit=limit)
    return diff(na, nb, limit=limit)


def main(argv: list[str] | None = None) -> int:
    """CLI: print the differences between two ``.keyx`` files; exit 1 when any."""
    ap = argparse.ArgumentParser(prog="python -m keydeck.fmt.semdiff", description=main.__doc__)
    ap.add_argument("a", type=Path)
    ap.add_argument("b", type=Path, nargs="?")
    ap.add_argument("--slides", help="1-based slides to compare, such as 1,3-5")
    ap.add_argument("--max", type=int, default=None, help="stop after N differences")
    ap.add_argument("--json", action="store_true", help="print the normalized form of A instead")
    args = ap.parse_args(argv)
    if args.json:
        doc = select_slides(normalize(args.a), args.slides)
        json.dump(doc, sys.stdout, indent=1, default=str)
        sys.stdout.write("\n")
        return 0
    if args.b is None:
        ap.error("B is required unless --json is given")
    diffs = compare_files(args.a, args.b, slides=args.slides, limit=args.max)
    for line in diffs:
        print(line)
    print(f"{len(diffs)} difference(s)" if diffs else "no differences")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
