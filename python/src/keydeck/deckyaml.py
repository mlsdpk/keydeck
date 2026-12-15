"""deck.yaml: load, validate, dump, and body list helpers."""

from __future__ import annotations

from pathlib import Path

import yaml

from .deck import KeydeckError

MIRROR_HEADER = (
    "# Mirror of deck.key written by keydeck sync. Edit the deck with keydeck "
    "commands, not this file.\n"
)

SLIDE_KEYS = {
    "layout",
    "title",
    "subtitle",
    "body",
    "notes",
    "skipped",
    "objects",
    "placeholders",
}
# Slide keys added for exact decks (validated by fmt.schema).
EXACT_SLIDE_KEYS = {"order", "slide_number", "background", "depth"}
OBJ_KEYS = {
    "equation": {"equation", "x", "y", "size"},
    "image": {"image", "x", "y", "width", "height"},
    "text": {"text", "x", "y", "width", "height", "size", "color"},
}


def _num(v, where: str, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise KeydeckError(f"{where}: {name} must be a number, not {v!r}")
    return float(v)


def _str(v, where: str, name: str) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if not isinstance(v, str):
        raise KeydeckError(f"{where}: {name} must be text, not {type(v).__name__}")
    return v


def is_rich_slide(s: dict) -> bool:
    """True for a slide that uses keys only the exact builder understands."""
    if set(s) & EXACT_SLIDE_KEYS:
        return True
    if any(isinstance(s.get(k), dict) for k in ("title", "subtitle", "body")):
        return True
    ph = s.get("placeholders")
    return isinstance(ph, dict) and any(isinstance(v, dict) for v in ph.values())


def is_legacy_object(o: dict) -> bool:
    """True for an object that only uses the keys keydeck has always had (built by the
    simple builders unless the deck sets ``exact: true``)."""
    kinds = [k for k in OBJ_KEYS if k in o]
    if len(kinds) != 1 or set(o) - OBJ_KEYS[kinds[0]]:
        return False
    if o.get("size") == "none" or o.get("color") == "none":
        return False  # a cleared value only the exact builder writes
    return kinds[0] != "text" or isinstance(o["text"], (str, int, float)) or o["text"] is None


def validate(data: object) -> dict:
    """Checks the deck.yaml structure and returns it as a dict."""
    if not isinstance(data, dict):
        raise KeydeckError("deck.yaml: top level must be a mapping")
    if data.get("version", 1) != 1:
        raise KeydeckError(f"deck.yaml: unsupported version {data.get('version')!r}")
    src = data.get("source", "build")
    if src not in ("build", "sync"):
        raise KeydeckError(f"deck.yaml: source must be build or sync, not {src!r}")
    if not isinstance(data.get("exact", False), bool):
        raise KeydeckError("deck.yaml: exact must be true or false")
    slides = data.get("slides")
    if not isinstance(slides, list) or not slides:
        raise KeydeckError("deck.yaml: slides must be a non-empty list")
    for i, s in enumerate(slides, 1):
        where = f"deck.yaml slide {i}"
        if not isinstance(s, dict):
            raise KeydeckError(f"{where}: must be a mapping")
        extra = set(s) - SLIDE_KEYS - EXACT_SLIDE_KEYS
        if extra:
            raise KeydeckError(f"{where}: unknown keys {sorted(extra)}")
        if not isinstance(s.get("layout"), str) or not s["layout"]:
            raise KeydeckError(f"{where}: layout (a Keynote layout name) is required")
        for k in ("title", "subtitle", "notes"):
            if k == "notes" and k in s and s[k] is None:
                continue
            if k in s and not (k != "notes" and isinstance(s[k], dict)):
                s[k] = _str(s[k], where, k)
        if "body" in s and isinstance(s["body"], dict):
            pass
        elif "body" in s:
            b = s["body"]
            if isinstance(b, str):
                s["body"] = [x for x in b.splitlines()] or [""]
            elif not isinstance(b, list):
                raise KeydeckError(f"{where}: body must be text or a list")
            flatten_body(s["body"], where)
        if "skipped" in s and not isinstance(s["skipped"], bool):
            raise KeydeckError(f"{where}: skipped must be true or false")
        ph = s.get("placeholders", {})
        if not isinstance(ph, dict):
            raise KeydeckError(f"{where}: placeholders must map names to text")
        if is_rich_slide(s):
            from .fmt import schema

            schema.validate_slide(s, where)
        objs = s.get("objects", [])
        if objs is None:
            s["objects"] = objs = []
        if not isinstance(objs, list):
            raise KeydeckError(f"{where}: objects must be a list")
        for j, o in enumerate(objs, 1):
            ow = f"{where} object {j}"
            if not isinstance(o, dict):
                raise KeydeckError(f"{ow}: must be a mapping")
            if not is_legacy_object(o):
                from .fmt import schema

                schema.validate_object(o, ow)
                continue
            kind = next(k for k in OBJ_KEYS if k in o)
            for k in ("x", "y", "width", "height", "size"):
                if k in o and o[k] is not None:
                    _num(o[k], ow, k)
            if kind != "text" and not isinstance(o[kind], str):
                raise KeydeckError(f"{ow}: {kind} must be text")
            if kind == "text":
                o["text"] = _str(o["text"], ow, "text")
    return data


def load(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise KeydeckError(f"{path} not found") from None
    except yaml.YAMLError as e:
        raise KeydeckError(f"{path}: invalid YAML: {e}") from e
    return validate(data)


def flatten_body(body: list, where: str = "body", level: int = 0):
    """Nested list -> (lines, levels). Nested lists are one indent level deeper."""
    lines: list[str] = []
    levels: list[int] = []
    if level > 8:
        raise KeydeckError(f"{where}: body nested deeper than 8 levels")
    for item in body:
        if isinstance(item, list):
            l2, v2 = flatten_body(item, where, level + 1)
            lines += l2
            levels += v2
        else:
            lines.append(_str(item, where, "body item"))
            levels.append(level)
    return lines, levels


def nest_body(lines: list[str], levels: list[int]) -> list:
    out: list = []
    for line, lvl in zip(lines, levels, strict=False):
        cur = out
        for _ in range(lvl):
            if not cur or not isinstance(cur[-1], list):
                cur.append([])
            cur = cur[-1]
        cur.append(line)
    return out


def body_from_text(text: str) -> list:
    """Plain body text from Keynote (leading tabs = indent levels) -> nested list."""
    lines, levels = [], []
    for raw in text.split("\n"):
        stripped = raw.lstrip("\t")
        lines.append(stripped)
        levels.append(min(len(raw) - len(stripped), 8))
    return nest_body(lines, levels)


def body_to_text(body) -> str:
    """Nested list (or text) -> Keynote body text, a leading tab per indent level."""
    if isinstance(body, str):
        return body
    lines, levels = flatten_body(body)
    return "\n".join("\t" * lv + ln for ln, lv in zip(lines, levels, strict=False))


class _Dumper(yaml.SafeDumper):
    pass


def _str_rep(dumper, s: str):
    if "\n" in s:
        return dumper.represent_scalar("tag:yaml.org,2002:str", s, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", s)


_Dumper.add_representer(str, _str_rep)


def short_float(v: float) -> float:
    """The shortest decimal for a value Keynote stored as a 32-bit float
    (0.8999999761581421 -> 0.9); other values are returned unchanged."""
    import math
    import struct

    if not math.isfinite(v):
        return v
    try:
        f32 = struct.unpack("f", struct.pack("f", v))[0]
    except OverflowError:
        return v
    if f32 != v:
        return v
    for digits in range(1, 10):
        c = float(f"{v:.{digits}g}")
        if struct.unpack("f", struct.pack("f", c))[0] == f32:
            return c
    return v


def _float_rep(dumper, v: float):
    v = short_float(v)
    if v.is_integer() and abs(v) < 1e15:
        return dumper.represent_int(int(v))
    return dumper.represent_float(v)


_Dumper.add_representer(float, _float_rep)


class Exact(float):
    """A float that deck.yaml writes as the shortest decimal giving back the same double
    (geometry, and every float read back from an existing deck.yaml)."""


def _exact_rep(dumper, v: float):
    f = float(v)
    if f.is_integer() and abs(f) < 1e15:
        return dumper.represent_int(int(f))
    return dumper.represent_float(f)


_Dumper.add_representer(Exact, _exact_rep)


class _RoundTripLoader(yaml.SafeLoader):
    """Loads deck.yaml so that dump() writes it back unchanged: floats keep their exact
    value and flow-style lists and mappings stay on one line."""


def _rt_float(loader, node):
    return Exact(loader.construct_yaml_float(node))


def _rt_seq(loader, node):
    items = loader.construct_sequence(node, deep=True)
    return FlowList(items) if node.flow_style else items


def _rt_map(loader, node):
    loader.flatten_mapping(node)
    d = {
        loader.construct_object(k, deep=True): loader.construct_object(v, deep=True)
        for k, v in node.value
    }
    return FlowDict(d) if node.flow_style else d


_RoundTripLoader.add_constructor("tag:yaml.org,2002:float", _rt_float)
_RoundTripLoader.add_constructor("tag:yaml.org,2002:seq", _rt_seq)
_RoundTripLoader.add_constructor("tag:yaml.org,2002:map", _rt_map)


def load_roundtrip(text: str) -> object:
    """deck.yaml contents for rewriting: dump(load_roundtrip(t), mirror=False) == t for
    a file keydeck wrote."""
    return yaml.load(text, Loader=_RoundTripLoader)


class FlowList(list):
    """A list that deck.yaml writes on one line, such as a table row of short cells."""


_Dumper.add_representer(
    FlowList,
    lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True),
)


class FlowDict(dict):
    """A small mapping that deck.yaml writes on one line, such as an RGB colour."""


_Dumper.add_representer(
    FlowDict,
    lambda d, v: d.represent_mapping("tag:yaml.org,2002:map", v, flow_style=True),
)


def dump(data: dict, mirror: bool = True) -> str:
    text = yaml.dump(
        data,
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=100,
        default_flow_style=False,
    )
    return (MIRROR_HEADER if mirror else "") + text
