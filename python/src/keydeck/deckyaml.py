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


def validate(data: object) -> dict:
    """Checks the deck.yaml structure and returns it as a dict."""
    if not isinstance(data, dict):
        raise KeydeckError("deck.yaml: top level must be a mapping")
    if data.get("version", 1) != 1:
        raise KeydeckError(f"deck.yaml: unsupported version {data.get('version')!r}")
    src = data.get("source", "build")
    if src not in ("build", "sync"):
        raise KeydeckError(f"deck.yaml: source must be build or sync, not {src!r}")
    slides = data.get("slides")
    if not isinstance(slides, list) or not slides:
        raise KeydeckError("deck.yaml: slides must be a non-empty list")
    for i, s in enumerate(slides, 1):
        where = f"deck.yaml slide {i}"
        if not isinstance(s, dict):
            raise KeydeckError(f"{where}: must be a mapping")
        extra = set(s) - SLIDE_KEYS
        if extra:
            raise KeydeckError(f"{where}: unknown keys {sorted(extra)}")
        if not isinstance(s.get("layout"), str) or not s["layout"]:
            raise KeydeckError(f"{where}: layout (a Keynote layout name) is required")
        for k in ("title", "subtitle", "notes"):
            if k in s:
                s[k] = _str(s[k], where, k)
        if "body" in s:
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
        objs = s.get("objects", [])
        if objs is None:
            s["objects"] = objs = []
        if not isinstance(objs, list):
            raise KeydeckError(f"{where}: objects must be a list")
        for j, o in enumerate(objs, 1):
            ow = f"{where} object {j}"
            if not isinstance(o, dict):
                raise KeydeckError(f"{ow}: must be a mapping")
            kinds = [k for k in OBJ_KEYS if k in o]
            if len(kinds) != 1:
                raise KeydeckError(f"{ow}: needs exactly one of equation, image, text")
            kind = kinds[0]
            extra = set(o) - OBJ_KEYS[kind]
            if extra:
                raise KeydeckError(f"{ow}: unknown keys {sorted(extra)} for {kind}")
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
