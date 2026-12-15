"""Rich text: canonical ``Text`` JSON <-> deck.yaml text.

``text:`` is a string (paragraphs split on newlines) or a list of paragraphs. A
paragraph is a string or a mapping with ``runs`` (or ``text`` for a single run), a
paragraph ``style`` (display name), paragraph overrides, character overrides that apply
to every run of the paragraph, and ``list``. A run is a string, ``{text, ...character
overrides, style, link}``, or an inline object (``{image: PATH, ...}``).

Object-level keys ``font``, ``size``, ``color``, ``style``, ``align`` and ``list`` apply
to every paragraph that does not set them. The decoder lifts a value to the paragraph
or object level only when every run or paragraph below shares it, so lifting never
changes the result.
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import CharacterProperties, ListProperties, ParagraphProperties

from .values import (
    FmtError,
    decode_color,
    decode_fill,
    decode_shadow,
    encode_color,
    encode_fill,
    encode_shadow,
    is_color_value,
    num,
    same,
    strip,
)

CHAR_NULL = "character-style-null"
_MISSING = object()

CHAR_FIELDS = frozenset(CharacterProperties.model_fields) - {"preset_identifier"}
PARA_FIELDS = frozenset(ParagraphProperties.model_fields) - {"preset_identifier"}
LIST_FIELDS = frozenset(ListProperties.model_fields) - {"preset_identifier"}

CHAR_ALIASES = {
    "font": "font_name",
    "size": "font_size",
    "caps": "capitalization",
    "strike": "strikethrough",
}
_CHAR_JSON_ALIAS = {v: k for k, v in CHAR_ALIASES.items()}
CHAR_KEYS = (CHAR_FIELDS - set(CHAR_ALIASES.values())) | set(CHAR_ALIASES) | {"color"}
# Character keys a paragraph mapping can carry (writing_direction belongs to Paragraph).
PARA_CHAR_KEYS = CHAR_KEYS - {"writing_direction"}

PARA_ALIASES = {"align": "alignment"}
PARA_JSON_ALIAS = {v: k for k, v in PARA_ALIASES.items()}
_INDENT = {"first": "first_line_indent", "left": "left_indent", "right": "right_indent"}
_SPACING = {
    "exact": "exact",
    "at_least": "minimum",
    "at_most": "maximum",
    "between": "between",
}
_SPACING_KIND = {v: k for k, v in _SPACING.items()}
PARA_STYLE_KEYS = (PARA_FIELDS - {"alignment", *_INDENT.values()}) | set(PARA_ALIASES) | {"indent"}
PARAGRAPH_KEYS = {"list_start", "writing_direction", "break_type"}
PARA_STRUCT = {"runs", "text", "style", "list"} | PARAGRAPH_KEYS
OBJECT_TEXT_KEYS = ("font", "size", "color", "style", "align", "list", "every_paragraph")
_LIFT_TO_OBJECT = ("font", "size", "color")


# --- character properties ------------------------------------------------------------


def _admits_none(cls: Any, key: str) -> bool:
    """True when the string ``none`` is a real value of the field (an enum member)."""
    f = cls.model_fields.get(key)
    return f is not None and "none" in _literal_values(f.annotation)


def _literal_values(ann: Any, depth: int = 0) -> set:
    import enum
    import typing

    if depth > 5:
        return set()
    if isinstance(ann, type) and issubclass(ann, enum.Enum):
        return {m.value for m in ann}
    if typing.get_origin(ann) is typing.Literal:
        return set(typing.get_args(ann))
    out: set = set()
    for a in typing.get_args(ann):
        out |= _literal_values(a, depth + 1)
    return out


def _null(cls: Any, key: str) -> Any:
    """YAML for a cleared bag property: ``none``, or null where ``none`` is a value."""
    return None if _admits_none(cls, key) else "none"


def _is_clear(cls: Any, key: str, v: Any) -> bool:
    return v is None or (v == "none" and not _admits_none(cls, key))


def decode_chars(cov: dict) -> dict:
    out: dict[str, Any] = {}
    for k, v in cov.items():
        if v is None:
            alias = "color" if k == "character_fill" else _CHAR_JSON_ALIAS.get(k, k)
            out[alias] = _null(CharacterProperties, k)
            continue
        if k == "character_fill":
            fill = decode_fill(v)
            if is_color_value(fill):
                out["color"] = fill
            else:
                out["character_fill"] = fill
        elif k in ("background_color", "underline_color", "strikethrough_color"):
            out[k] = decode_color(v)
        elif k == "shadow":
            out[k] = decode_shadow(v)
        elif k == "stroke" and strip(v) == {"stroke": "empty"}:
            out[k] = "empty"
        else:
            out[_CHAR_JSON_ALIAS.get(k, k)] = num(strip(v))
    return out


def encode_chars(d: dict, palette=None) -> dict:
    out: dict[str, Any] = {}
    for k, v in d.items():
        jk = "character_fill" if k == "color" else CHAR_ALIASES.get(k, k)
        if jk in CHAR_FIELDS and _is_clear(CharacterProperties, jk, v):
            out[jk] = None
            continue
        if k == "color":
            out["character_fill"] = encode_fill(v, palette)
        elif k == "character_fill":
            out[k] = encode_fill(v, palette)
        elif k in ("background_color", "underline_color", "strikethrough_color"):
            out[k] = encode_color(v, palette)
        elif k == "shadow":
            out[k] = encode_shadow(v, palette)
        elif k == "stroke" and v == "empty":
            out[k] = {"stroke": "empty"}
        elif k in CHAR_ALIASES:
            out[CHAR_ALIASES[k]] = v
        elif k in CHAR_FIELDS:
            out[k] = v
        else:
            raise FmtError(f"unknown character property {k!r}")
    return out


# --- paragraph properties --------------------------------------------------------------


def decode_para(pov: dict, index=None) -> dict:
    out: dict[str, Any] = {}
    indent: dict[str, Any] = {}
    for k, v in pov.items():
        if v is None and k not in _INDENT.values():
            out[PARA_JSON_ALIAS.get(k, k)] = _null(ParagraphProperties, k)
            continue
        if v is None:
            indent[next(a for a, b in _INDENT.items() if b == k)] = "none"
            continue
        if k == "alignment":
            out["align"] = v
        elif k in _INDENT.values():
            indent[next(a for a, b in _INDENT.items() if b == k)] = num(v)
        elif k == "line_spacing" and isinstance(v, dict):
            ls = strip(v)
            kind = ls.get("kind")
            if set(ls) == {"kind", "value"} and kind == "relative":
                out[k] = num(ls["value"])
            elif set(ls) == {"kind", "value"} and kind in _SPACING_KIND:
                out[k] = {_SPACING_KIND[kind]: num(ls["value"])}
            else:
                out[k] = ls
        elif k == "fill":
            out[k] = decode_color(v)
        elif k == "character_properties" and isinstance(v, dict):
            out[k] = decode_chars(strip(v))
        elif k == "list_style" and isinstance(v, str) and index is not None:
            out[k] = _decode_list_ref(v, index)
        elif k == "borders" and isinstance(v, dict):
            b = num(strip(v))
            if b.get("stroke") == {"stroke": "empty"}:
                b["stroke"] = "empty"
            out[k] = b
        else:
            out[k] = num(strip(v))
    if indent:
        out["indent"] = indent
    return out


def encode_para(d: dict, palette=None, index=None) -> dict:
    out: dict[str, Any] = {}
    for k, v in d.items():
        jk = PARA_ALIASES.get(k, k)
        if jk in PARA_FIELDS and _is_clear(ParagraphProperties, jk, v):
            out[jk] = None
            continue
        if k == "align":
            out["alignment"] = v
        elif k == "indent":
            if not isinstance(v, dict) or set(v) - set(_INDENT):
                raise FmtError(f"indent must be a mapping of first, left, right, not {v!r}")
            for a, x in v.items():
                out[_INDENT[a]] = None if x == "none" else x
        elif k == "line_spacing":
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = {"kind": "relative", "value": float(v)}
            elif isinstance(v, dict) and len(v) == 1 and next(iter(v)) in _SPACING:
                a, x = next(iter(v.items()))
                if not isinstance(x, int | float) or isinstance(x, bool):
                    raise FmtError(f"line_spacing {a} must be a number, not {x!r}")
                out[k] = {"kind": _SPACING[a], "value": float(x)}
            elif isinstance(v, dict) and "value" in v:
                out[k] = v
            else:
                raise FmtError(
                    "line_spacing must be a number, {exact: PT}, {at_least: PT}, "
                    f"{{at_most: PT}} or {{between: PT}}, not {v!r}"
                )
        elif k == "fill":
            out[k] = encode_color(v, palette)
        elif k == "character_properties":
            if not isinstance(v, dict):
                raise FmtError("character_properties must be a mapping")
            out[k] = encode_chars(v, palette)
        elif k == "list_style" and index is not None:
            out[k] = _encode_list_ref(v, index, palette)
        elif k == "borders" and isinstance(v, dict) and v.get("stroke") == "empty":
            out[k] = {**v, "stroke": {"stroke": "empty"}}
        elif k in PARA_FIELDS:
            out[k] = v
        else:
            raise FmtError(f"unknown paragraph property {k!r}")
    return out


# --- list properties ---------------------------------------------------------------------


def _decode_list_ref(pid: str, index) -> Any:
    """A paragraph style's list style reference -> list style name, or a mapping of the
    name and how the referenced preset differs from it."""
    root = index.root(pid)
    lov = index.diff(index.flat_preset(pid), index.flat_preset(root), ListProperties)
    name = index.text_style_name("list", root)
    if not lov:
        return name
    return {"style": name, **_decode_list_props(lov, root, index)}


def _encode_list_ref(v: Any, index, palette) -> str:
    if isinstance(v, str):
        return index.text_style_id("list", v)
    if not isinstance(v, dict) or "style" not in v:
        raise FmtError(f"list_style must be a list style name or a mapping with style, not {v!r}")
    root = index.text_style_id("list", str(v["style"]))
    props = _encode_list_props({k: x for k, x in v.items() if k != "style"}, root, index, palette)
    return index.anon_preset(root, props, "list")


def _decode_list_props(lov: dict, root: str | None, index) -> dict:
    out: dict[str, Any] = {}
    for k, v in lov.items():
        if k == "preset_identifier":
            continue
        if v is None:
            out[k] = _null(ListProperties, k)
        elif k == "font_color":
            out[k] = decode_color(v)
        elif k == "levels":
            out[k] = _decode_levels(v, index.flat_preset(root).get("levels") if root else None)
        else:
            out[k] = num(strip(v))
    return out


def _encode_list_props(lov: dict, root: str | None, index, palette) -> dict:
    out: dict[str, Any] = {}
    for k, x in lov.items():
        if k not in LIST_FIELDS:
            raise FmtError(f"unknown list property {k!r}")
        if _is_clear(ListProperties, k, x):
            out[k] = None
        elif k == "font_color":
            out[k] = encode_color(x, palette)
        elif k == "levels" and isinstance(x, dict):
            base = index.flat_preset(root).get("levels") if root else None
            out[k] = _encode_levels(x, base)
        else:
            out[k] = x
    return out


def _decode_levels(levels: Any, base: Any) -> Any:
    """List levels -> {level number: changed keys} against the style's own levels."""
    levels = strip(levels)
    if not isinstance(levels, list) or not isinstance(base, list) or len(levels) != len(base):
        return levels
    out: dict[int, dict] = {}
    for i, (a, b) in enumerate(zip(levels, strip(base), strict=True)):
        if not isinstance(a, dict) or not isinstance(b, dict):
            return levels
        d = {k: v for k, v in a.items() if k not in b or not same(v, b[k])}
        d.update({k: None for k in b if k not in a})
        if d:
            out[i] = _small(d)
    return _columns(out, levels) or out


def _columns(diff: dict, levels: list) -> dict | None:
    """``{key: [value per level]}`` when every change is a plain value of a key that
    every level has (``label_indent: [0, 36, 72, ...]``)."""
    from ..deckyaml import FlowList

    keys = {k for d in diff.values() for k in d}
    if not keys or any(
        v is None or isinstance(v, dict | list) for d in diff.values() for v in d.values()
    ):
        return None
    if not all(k in lv for k in keys for lv in levels):
        return None
    return {k: FlowList(num(lv[k]) for lv in levels) for k in sorted(keys)}


def _small(d: dict) -> dict:
    from ..deckyaml import FlowDict

    if len(d) <= 3 and all(not isinstance(v, dict | list) for v in d.values()):
        return FlowDict(d)
    return d


def _encode_levels(diff: dict, base: Any) -> list:
    if not isinstance(base, list):
        raise FmtError("levels as changes need a list style with levels")
    out = [dict(strip(b)) for b in base]
    if diff and all(isinstance(k, str) for k in diff):  # column form
        for k, col in diff.items():
            if not isinstance(col, list) or len(col) != len(out):
                raise FmtError(f"levels: {k} needs one value per level ({len(out)})")
            for lv, v in zip(out, col, strict=True):
                lv[k] = v
        return out
    for i, d in diff.items():
        if not isinstance(i, int) or not 0 <= i < len(out) or not isinstance(d, dict):
            raise FmtError(f"levels: {i!r} is not a level of this list style")
        for k, v in d.items():
            if v is None:
                out[i].pop(k, None)
            else:
                out[i][k] = v
    return out


def _decode_list(p: dict, index) -> Any:
    out: dict[str, Any] = {}
    if p.get("list_style"):  # absent or null: no list (Keynote rule 7)
        lst = p["list_style"]
        root = lst.get("preset_identifier")
        out["style"] = index.text_style_name("list", root) if root else None
        out.update(_decode_list_props(lst, root, index))
    if p.get("list_level") is not None:
        out["level"] = p["list_level"]
    if not out:
        return _MISSING
    if set(out) == {"style"} and isinstance(out["style"], str):
        return out["style"]
    return out


def _encode_list(v: Any, index, palette) -> dict:
    """List YAML -> {list_style?, list_level?} paragraph keys."""
    if v is None or v is _MISSING:
        return {}
    if isinstance(v, str):
        v = {"style": v}
    if not isinstance(v, dict):
        raise FmtError(f"list must be a list style name or a mapping, not {v!r}")
    out: dict[str, Any] = {}
    lov = {k: x for k, x in v.items() if k not in ("style", "level")}
    if "style" in v or lov:
        lst: dict[str, Any] = {}
        root = None
        if v.get("style") is not None:
            root = index.text_style_id("list", str(v["style"]))
            lst["preset_identifier"] = root
        lst.update(_encode_list_props(lov, root, index, palette))
        if "preset_identifier" not in lst and not lst.get("levels"):
            # Keynote drops the whole text box for a list with neither (rule 7).
            raise FmtError("a list needs a list style or levels")
        out["list_style"] = lst
    if "level" in v:
        lvl = v["level"]
        if not isinstance(lvl, int) or isinstance(lvl, bool) or not 0 <= lvl <= 8:
            raise FmtError(f"list level must be 0 to 8, not {lvl!r}")
        out["list_level"] = lvl
    return out


# --- decode --------------------------------------------------------------------------------


def _decode_run_json(run: dict, ctx) -> dict:
    out: dict[str, Any] = {"text": run.get("string", "")}
    st = run.get("style")
    if st:
        root = st.get("preset_identifier")
        if root and root != CHAR_NULL:
            out["style"] = ctx.index.text_style_name("character", root)
        out.update(decode_chars({k: v for k, v in st.items() if k != "preset_identifier"}))
    return out


def _decode_constituent(c: dict, ctx) -> dict:
    if "run" in c:
        return _decode_run_json(c["run"], ctx)
    if "hyperlink" in c:
        h = c["hyperlink"]
        out = _decode_run_json(h.get("run") or {}, ctx)
        target = strip(h.get("target") or {})
        out["link"] = target["url"] if set(target) == {"url"} else target
        return out
    if "inline_object" in c:
        return ctx.decode_inline(c["inline_object"])
    raise FmtError(f"unknown paragraph content {sorted(c)}")


def _same_val(a: Any, b: Any) -> bool:
    from .values import same

    return same(a, b)


def _lift_runs(runs: list) -> dict:
    """Moves character keys shared by every text run of a paragraph to the paragraph."""
    texts = [r for r in runs if isinstance(r, dict) and "text" in r]
    if not texts:
        return {}
    lifted: dict[str, Any] = {}
    for k, v in texts[0].items():
        if k not in PARA_CHAR_KEYS:
            continue
        if all(k in r and _same_val(r[k], v) for r in texts[1:]):
            lifted[k] = v
    for r in texts:
        for k in lifted:
            del r[k]
    return lifted


def _simple_run(r: Any) -> Any:
    if isinstance(r, dict) and set(r) == {"text"}:
        return r["text"]
    return r


def decode_text(
    tj: Any, ctx, default_style: str | None, lift_style: bool = True, base: dict | None = None
) -> tuple[Any, dict]:
    """Canonical Text JSON -> (text YAML, object-level keys). ``lift_style`` False keeps
    paragraph styles on the paragraphs (the object's ``style`` names its object style)."""
    if tj is None:
        return None, {}
    if "paragraphs" not in tj:
        return {k: strip(v) for k, v in tj.items()}, {}
    index = ctx.index
    paras: list[dict] = []
    for p in tj["paragraphs"] or []:
        st = p.get("style")
        q: dict[str, Any] = {
            "_root": (st or {}).get("preset_identifier") if st is not None else None,
            "_has_style": st is not None,
        }
        pov = {k: v for k, v in (st or {}).items() if k != "preset_identifier"}
        if base is not None and st is not None:
            pov = _relative_to(_resolved(index, q["_root"], pov), base)
        q.update(decode_para(pov, index))
        lst = _decode_list(p, index)
        if lst is not _MISSING:
            q["list"] = lst
        for k in PARAGRAPH_KEYS:
            if p.get(k) is not None:
                q[k] = strip(p[k])
        contents = p.get("contents")
        runs = [_decode_constituent(c, ctx) for c in contents] if contents is not None else None
        q["_runs"] = runs
        if runs:
            q.update(_lift_runs(runs))
        paras.append(q)

    obj: dict[str, Any] = {}
    # Lift font, size and color shared by every paragraph that has text runs.
    with_text = [
        q for q in paras if any(isinstance(r, dict) and "text" in r for r in q["_runs"] or [])
    ]
    if with_text:
        for k in _LIFT_TO_OBJECT:
            v = with_text[0].get(k, _MISSING)
            if v is not _MISSING and all(k in q and _same_val(q[k], v) for q in with_text):
                obj[k] = v
                for q in with_text:
                    del q[k]
    # Paragraph style, alignment and list shared by every paragraph.
    if paras:
        roots = {(q["_has_style"], q["_root"]) for q in paras}
        if len(roots) == 1 and lift_style:
            has, root = next(iter(roots))
            name = index.text_style_name("paragraph", root) if root else None
            if name is not None and index.is_object_style(name, "textbox"):
                has = False  # would read as an object style; keep it per paragraph
            if has and root and root != default_style:
                obj["style"] = name
            if has and root:
                for q in paras:
                    q["_lifted_style"] = True
        for k in ("align", "list"):
            v = paras[0].get(k, _MISSING)
            if v is not _MISSING and all(k in q and _same_val(q[k], v) for q in paras):
                obj[k] = v
                for q in paras:
                    del q[k]
        every = _lift_every(paras, with_text)
        if every:
            obj["every_paragraph"] = every

    out: list[Any] = []
    for q in paras:
        y: dict[str, Any] = {}
        if not q.pop("_lifted_style", False):
            has, root = q["_has_style"], q["_root"]
            if not has or root is None:
                if default_style is not None:
                    y["style"] = None
            elif root != default_style:
                y["style"] = index.text_style_name("paragraph", root)
        runs = q.pop("_runs")
        q.pop("_root")
        q.pop("_has_style")
        y.update(q)
        if runs is None:
            # No contents: "" alone, or text: "" next to other keys.
            if not y:
                out.append("")
                continue
            y["text"] = ""
        else:
            runs = [_simple_run(r) for r in runs]
            if not y and len(runs) == 1 and isinstance(runs[0], str) and runs[0]:
                out.append(runs[0])
                continue
            if len(runs) == 1 and isinstance(runs[0], str) and runs[0]:
                y["text"] = runs[0]
            else:
                y["runs"] = runs
        out.append(_order_para(y))
    if out and all(isinstance(x, str) and "\n" not in x for x in out):
        return "\n".join(out), obj
    return out, obj


def _lift_every(paras: list[dict], with_text: list[dict]) -> dict:
    """Moves keys every paragraph shares (character keys: every paragraph with text) to
    one ``every_paragraph`` mapping."""
    if len(paras) < 2:
        return {}
    out: dict[str, Any] = {}
    first = paras[0]
    for k in [k for k in first if not k.startswith("_") and k not in ("list", "align")]:
        if k not in PARA_STYLE_KEYS and k not in PARAGRAPH_KEYS:
            continue
        v = first[k]
        if all(k in q and _same_val(q[k], v) for q in paras):
            out[k] = v
    if with_text and len(with_text) == len(paras):
        for k, v in with_text[0].items():
            if (
                k in PARA_CHAR_KEYS
                and k not in out
                and k not in PARA_STYLE_KEYS
                and all(k in q and _same_val(q[k], v) for q in with_text)
            ):
                out[k] = v
    for q in paras:
        for k in out:
            q.pop(k, None)
    return out


def _resolved(index, root: str | None, pov: dict) -> dict:
    """A paragraph style's properties: its root's chain with ``pov`` on top."""
    from .styles import _merge

    return _merge(index.flat_preset(root) if root else {}, pov)


def _relative_to(full: dict, base: dict) -> dict:
    """Keys of ``full`` that differ from ``base`` (bags key by key); a key only ``base``
    has comes back as null, so applying the result to ``base`` gives ``full`` again."""
    from .styles import BAGS

    out: dict[str, Any] = {}
    for k, v in full.items():
        if k in META_KEYS:
            continue
        b = base.get(k, _MISSING)
        if k in BAGS and isinstance(v, dict) and isinstance(b, dict):
            d = _relative_to(v, b)
            if d:
                out[k] = d
        elif b is _MISSING or not same(strip(v), strip(b)):
            out[k] = v
    for k in base:
        if k not in full and k not in META_KEYS:
            out[k] = None
    return out


def _apply_relative(base: dict, rel: dict) -> dict:
    from .styles import BAGS

    out = {k: v for k, v in base.items() if k not in META_KEYS}
    for k, v in rel.items():
        if k in BAGS and isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _apply_relative(out[k], v)
        else:
            out[k] = v
    return out


META_KEYS = frozenset({"preset_identifier", "type_identifier", "version"})


def _order_para(y: dict) -> dict:
    first = [k for k in ("text", "runs", "style") if k in y]
    return {**{k: y[k] for k in first}, **{k: v for k, v in y.items() if k not in first}}


# --- encode ---------------------------------------------------------------------------


def _split_keys(d: dict, where: str) -> tuple[dict, dict, dict]:
    """A paragraph mapping -> (paragraph overrides, character overrides, other keys)."""
    pov, chars, other = {}, {}, {}
    for k, v in d.items():
        if k in PARA_STRUCT:
            other[k] = v
        elif k in PARA_STYLE_KEYS:
            pov[k] = v
        elif k in PARA_CHAR_KEYS:
            chars[k] = v
        else:
            raise FmtError(f"{where}: unknown paragraph key {k!r}")
    return pov, chars, other


def _encode_run(r: Any, chars: dict, ctx, where: str) -> dict:
    if isinstance(r, (int, float)) and not isinstance(r, bool):
        r = str(r)
    if isinstance(r, str):
        r = {"text": r}
    if not isinstance(r, dict):
        raise FmtError(f"{where}: a run must be text or a mapping, not {r!r}")
    if "text" not in r:
        return {"inline_object": ctx.encode_inline(r, where)}
    run_chars = {**chars}
    cstyle = None
    link = _MISSING
    for k, v in r.items():
        if k == "text":
            continue
        if k == "style":
            cstyle = v
        elif k == "link":
            link = v
        elif k in CHAR_KEYS:
            run_chars[k] = v
        else:
            raise FmtError(f"{where}: unknown run key {k!r}")
    run: dict[str, Any] = {"string": str(r["text"])}
    if run_chars or cstyle is not None:
        st: dict[str, Any] = {}
        if cstyle is not None:
            st["preset_identifier"] = ctx.index.text_style_id("character", str(cstyle))
        elif CHAR_NULL in ctx.index.presets:
            st["preset_identifier"] = CHAR_NULL
        st.update(encode_chars(run_chars, ctx.palette))
        run["style"] = st
    if link is not _MISSING:
        target = {"url": link} if isinstance(link, str) else link
        return {"hyperlink": {"target": target, "run": run}}
    return {"run": run}


def encode_text(
    v: Any,
    obj: dict,
    ctx,
    default_style: str | None,
    where: str = "text",
    base: dict | None = None,
) -> dict | None:
    """Text YAML plus object-level keys -> canonical Text JSON."""
    if v is None:
        return None
    if isinstance(v, dict) and "paragraphs" not in v and set(v) <= {"string", "text_runs"}:
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    items = v.split("\n") if isinstance(v, str) else v
    if not isinstance(items, list):
        raise FmtError(f"{where}: text must be a string or a list of paragraphs")
    index = ctx.index
    o_pov, o_chars, o_other = _split_keys(
        {k: obj[k] for k in OBJECT_TEXT_KEYS if k in obj and k != "every_paragraph"}, where
    )
    every = obj.get("every_paragraph") or {}
    if not isinstance(every, dict):
        raise FmtError(f"{where}: every_paragraph must be a mapping")
    e_pov, e_chars, e_other = _split_keys(every, f"{where} every_paragraph")
    if set(e_other) & {"text", "runs", "style", "list"}:
        raise FmtError(f"{where}: every_paragraph takes paragraph properties only")
    o_pov, o_chars = {**o_pov, **e_pov}, {**o_chars, **e_chars}
    paragraphs = []
    for i, item in enumerate(items, 1):
        pw = f"{where} paragraph {i}"
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            item = str(item)
        if isinstance(item, str):
            item = {"runs": [item]} if item else {}
        if not isinstance(item, dict):
            raise FmtError(f"{pw}: must be text or a mapping")
        pov, chars, other = _split_keys(item, pw)
        pov = {**o_pov, **pov}
        chars = {**o_chars, **chars}
        if "style" in other:
            sname = other["style"]
        elif "style" in o_other:
            sname = o_other["style"]
        else:
            sname = _MISSING
        p: dict[str, Any] = {}
        if sname is _MISSING:
            root = default_style
        else:
            root = index.text_style_id("paragraph", str(sname)) if sname is not None else None
        if root is not None or pov:
            st: dict[str, Any] = {}
            if root is not None:
                st["preset_identifier"] = root
            ov = encode_para(pov, ctx.palette, index)
            if base is not None:
                full = _apply_relative(base, ov)
                ov = index.diff(full, _resolved(index, root, {}), ParagraphProperties)
            st.update(ov)
            p["style"] = st
        lst = other.get("list", o_other.get("list", _MISSING))
        p.update(_encode_list(lst, index, ctx.palette))
        for k in PARAGRAPH_KEYS:
            if k in other:
                p[k] = other[k]
            elif k in e_other:
                p[k] = e_other[k]
        if "runs" in other and "text" in other:
            raise FmtError(f"{pw}: give runs or text, not both")
        if "runs" in other:
            runs = other["runs"]
            if not isinstance(runs, list):
                raise FmtError(f"{pw}: runs must be a list")
        elif "text" in other:
            runs = [other["text"]] if other["text"] != "" else None
        else:
            runs = None
        if runs is not None:
            p["contents"] = [
                _encode_run(r, chars, ctx, f"{pw} run {j}") for j, r in enumerate(runs, 1)
            ]
        paragraphs.append(p)
    return {"paragraphs": paragraphs}
