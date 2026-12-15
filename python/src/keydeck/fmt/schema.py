"""Validation of the deck.yaml keys added for exact decks (called by deckyaml.validate).

Only structure is checked here; values that need the base theme (style names, colours
from the palette) are checked when the deck is built.
"""

from __future__ import annotations

from typing import Any

from ..deck import KeydeckError
from . import objects as O
from . import text as T
from .obj_text import BOX_KEYS

NEW_SLIDE_KEYS = {"order", "slide_number", "background", "depth"}
PLACEHOLDER_KEYS = (
    O.COMMON_KEYS
    | {"text", "hidden", "removed", "paragraph_properties"}
    | {"shape", "radius", "start", "end"}  # placeholders that are shapes
    | set(T.OBJECT_TEXT_KEYS)
    | BOX_KEYS
)


def _num(v: Any, where: str, name: str) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise KeydeckError(f"{where}: {name} must be a number, not {v!r}")


def _text(v: Any, where: str) -> None:
    if v is None or isinstance(v, (str, int, float)) and not isinstance(v, bool):
        return
    if isinstance(v, dict) and set(v) <= {"string", "text_runs"}:
        return
    if not isinstance(v, list):
        raise KeydeckError(f"{where}: text must be a string or a list of paragraphs")
    for i, p in enumerate(v, 1):
        if isinstance(p, (str, int, float)) and not isinstance(p, bool):
            continue
        if not isinstance(p, dict):
            raise KeydeckError(f"{where} paragraph {i}: must be text or a mapping")
        bad = set(p) - T.PARA_STRUCT - T.PARA_STYLE_KEYS - T.PARA_CHAR_KEYS
        if bad:
            raise KeydeckError(f"{where} paragraph {i}: unknown keys {sorted(bad)}")
        runs = p.get("runs")
        if runs is not None and not isinstance(runs, list):
            raise KeydeckError(f"{where} paragraph {i}: runs must be a list")
        for j, r in enumerate(runs or [], 1):
            if isinstance(r, dict) and "text" in r:
                bad = set(r) - T.CHAR_KEYS - {"text", "style", "link"}
                if bad:
                    raise KeydeckError(f"{where} paragraph {i} run {j}: unknown keys {sorted(bad)}")
            elif isinstance(r, dict):
                validate_object(r, f"{where} paragraph {i} run {j}")
            elif not isinstance(r, (str, int, float)) or isinstance(r, bool):
                raise KeydeckError(f"{where} paragraph {i} run {j}: must be text or a mapping")


def _geometry(o: dict, where: str) -> None:
    for k in ("x", "y", "width", "height", "angle", "size"):
        if k in o and o[k] is not None:
            if k == "size" and o[k] == "none" and "equation" not in o:
                continue  # a cleared font size
            _num(o[k], where, k)


def validate_object(o: dict, where: str) -> dict:
    kind = O.kind_of(o)
    if kind is None:
        raise KeydeckError(f"{where}: needs one of {', '.join(O.kinds())}")
    allowed = O.allowed_keys(kind)
    if allowed is not None:
        extra = set(o) - allowed - {kind}
        if extra:
            raise KeydeckError(f"{where}: unknown keys {sorted(extra)} for {kind}")
    _geometry(o, where)
    if kind == "text" or kind == "shape" and "text" in o:
        _text(o["text"], where)
    elif kind == "group":
        if not isinstance(o["group"], list) or not o["group"]:
            raise KeydeckError(f"{where}: group must be a list of one or more objects")
        for j, c in enumerate(o["group"], 1):
            if not isinstance(c, dict):
                raise KeydeckError(f"{where} child {j}: must be a mapping")
            validate_object(c, f"{where} child {j}")
    elif kind in ("image", "equation", "movie", "audio") and not isinstance(o[kind], str):
        raise KeydeckError(f"{where}: {kind} must be text")
    if kind == "movie" and "poster" in o and not isinstance(o["poster"], (str, type(None))):
        raise KeydeckError(f"{where}: poster must be a file path")
    return o


def validate_placeholder(v: Any, where: str) -> None:
    if not isinstance(v, dict):
        return
    extra = set(v) - PLACEHOLDER_KEYS
    if extra:
        raise KeydeckError(f"{where}: unknown keys {sorted(extra)}")
    _geometry(v, where)
    if "text" in v:
        _text(v["text"], where)


def validate_slide(s: dict, where: str) -> None:
    if "order" in s:
        order = s["order"]
        if not isinstance(order, list) or not all(
            isinstance(t, str) or isinstance(t, int) and not isinstance(t, bool) for t in order
        ):
            raise KeydeckError(f"{where}: order must be a list of placeholder names and numbers")
        dup = sorted({str(t) for t in order if order.count(t) > 1})
        if dup:
            raise KeydeckError(f"{where}: order lists {', '.join(dup)} more than once")
    if "slide_number" in s and not isinstance(s["slide_number"], bool):
        if not isinstance(s["slide_number"], dict):
            raise KeydeckError(f"{where}: slide_number must be true, false or a mapping")
        validate_placeholder(s["slide_number"], f"{where} slide_number")
    if "depth" in s and (
        not isinstance(s["depth"], int) or isinstance(s["depth"], bool) or not 1 <= s["depth"] <= 6
    ):
        raise KeydeckError(f"{where}: depth must be 1 to 6")
    if "background" in s and not isinstance(s["background"], (str, dict)):
        raise KeydeckError(f"{where}: background must be a color, a fill mapping or none")
    for k in ("title", "subtitle", "body"):
        if isinstance(s.get(k), dict):
            validate_placeholder(s[k], f"{where} {k}")
    for name, v in (s.get("placeholders") or {}).items():
        validate_placeholder(v, f"{where} placeholder {name}")
