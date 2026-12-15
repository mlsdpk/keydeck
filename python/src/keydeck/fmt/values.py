"""Value codecs between the .keyx JSON (envelope stripped) and deck.yaml values.

Every ``decode_*`` takes the JSON value a model dumps (without ``type_identifier`` and
``version``) and returns a plain YAML value; every ``encode_*`` is its inverse and
raises ``FmtError`` on a value it cannot read.
"""

from __future__ import annotations

import math
import re
import struct
from typing import Any

ENVELOPE = frozenset({"type_identifier", "version"})


class FmtError(ValueError):
    """A deck.yaml value that cannot be encoded; the message names the problem."""


def strip(v: Any) -> Any:
    """Removes ``type_identifier`` and ``version`` everywhere in a JSON value."""
    if isinstance(v, dict):
        return {k: strip(x) for k, x in v.items() if k not in ENVELOPE}
    if isinstance(v, list):
        return [strip(x) for x in v]
    return v


def same(a: Any, b: Any) -> bool:
    """JSON equality that keeps booleans and numbers apart and ignores the envelope."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        ka = {k for k in a if k not in ENVELOPE}
        kb = {k for k in b if k not in ENVELOPE}
        return ka == kb and all(same(a[k], b[k]) for k in ka)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and a == b


def num(v: Any) -> Any:
    """A number as YAML shows it: integral floats become ints, others stay exact."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    return v


def coord(v: float) -> Any:
    """A geometry value exactly as stored: an int when whole, else the same double
    (Keynote draws from the double, so no rounding)."""
    from ..deckyaml import Exact

    f = float(v)
    return int(f) if f.is_integer() and abs(f) < 1e15 else Exact(f)


def is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def need_num(v: Any, what: str) -> float:
    if not is_num(v) or not math.isfinite(v):
        raise FmtError(f"{what} must be a number, not {v!r}")
    return float(v)


# --- colour ---------------------------------------------------------------------------

_HEX_RE = re.compile(r"^(?:(p3):)?#([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?$")
_RGBA_DEFAULTS = {
    "red": 0.0,
    "green": 0.0,
    "blue": 0.0,
    "alpha": 1.0,
    "color_space": "srgb",
    "headroom": 1.0,
}


def _f32(x: float) -> float:
    return struct.unpack("f", struct.pack("f", x))[0]


def _byte(v: float) -> int | None:
    """n when ``v`` is n/255 within 1e-6 after float32 rounding, else None."""
    n = round(v * 255)
    if 0 <= n <= 255 and abs(_f32(v) - _f32(n / 255)) <= 1e-6:
        return n
    return None


def decode_color(cj: Any) -> Any:
    """Color JSON -> ``"#RRGGBB[AA]"``, ``"p3:#..."`` or ``{r, g, b, a, space, headroom}``."""
    if cj is None:
        return None
    cj = strip(cj)
    if not isinstance(cj, dict) or set(cj) - {"rgba", "preset_identifier"}:
        return {"color": cj}
    rgba = {**_RGBA_DEFAULTS, **(cj.get("rgba") or {})}
    chans = [rgba["red"], rgba["green"], rgba["blue"]]
    alpha = rgba["alpha"]
    space = rgba["color_space"]
    headroom = rgba["headroom"]
    bytes_ = [_byte(c) for c in chans]
    abyte = _byte(alpha)
    if (
        all(b is not None for b in bytes_)
        and abyte is not None
        and headroom == 1
        and space in ("srgb", "p3")
    ):
        s = "#" + "".join(f"{b:02X}" for b in bytes_)
        if alpha != 1:
            s += f"{abyte:02X}"
        return ("p3:" if space == "p3" else "") + s
    out: dict[str, Any] = {
        "r": num(rgba["red"]),
        "g": num(rgba["green"]),
        "b": num(rgba["blue"]),
    }
    if alpha != 1:
        out["a"] = num(alpha)
    if space != "srgb":
        out["space"] = space
    if headroom != 1:
        out["headroom"] = num(headroom)
    return _flow(out)


def encode_color(v: Any, palette: dict[str, str] | None = None) -> Any:
    """Inverse of ``decode_color``; a palette name resolves through ``palette``."""
    if v is None or v == "none":
        return None
    if isinstance(v, dict) and set(v) == {"color"}:
        return v["color"]
    if isinstance(v, str):
        s = (palette or {}).get(v, v)
        m = _HEX_RE.match(s)
        if not m:
            raise FmtError(f"color {v!r} is not a palette name, #RRGGBB, #RRGGBBAA or p3:#RRGGBB")
        h = m.group(2)
        rgba: dict[str, Any] = {
            "red": int(h[0:2], 16) / 255,
            "green": int(h[2:4], 16) / 255,
            "blue": int(h[4:6], 16) / 255,
        }
        if m.group(3):
            rgba["alpha"] = int(m.group(3), 16) / 255
        if m.group(1):
            rgba["color_space"] = "p3"
        return {"rgba": rgba}
    if isinstance(v, dict):
        extra = set(v) - {"r", "g", "b", "a", "space", "headroom"}
        if extra or not {"r", "g", "b"} <= set(v):
            raise FmtError(f"color mapping needs r, g, b (and optional a, space, headroom): {v!r}")
        rgba = {
            "red": need_num(v["r"], "color r"),
            "green": need_num(v["g"], "color g"),
            "blue": need_num(v["b"], "color b"),
        }
        if "a" in v:
            rgba["alpha"] = need_num(v["a"], "color a")
        if "space" in v:
            if v["space"] not in ("srgb", "p3"):
                raise FmtError(f"color space must be srgb or p3, not {v['space']!r}")
            rgba["color_space"] = v["space"]
        if "headroom" in v:
            rgba["headroom"] = need_num(v["headroom"], "color headroom")
        return {"rgba": rgba}
    raise FmtError(f"color must be text or a mapping, not {v!r}")


def is_color_value(v: Any) -> bool:
    return isinstance(v, str) or (isinstance(v, dict) and {"r", "g", "b"} <= set(v))


# --- fill -----------------------------------------------------------------------------


def decode_fill(fj: Any, media=None) -> Any:
    """Fill JSON -> colour, ``{gradient: ...}``, ``{image: PATH, mode, scale, tint}``,
    or ``none`` for a cleared fill. ``media`` maps a resource JSON to a deck path."""
    if fj is None:
        return "none"
    fj = strip(fj)
    cases = [k for k in fj if k != "preset_identifier"]
    if cases == ["color"]:
        return decode_color(fj["color"])
    if cases == ["gradient"]:
        g = dict(fj["gradient"])
        g["stops"] = [
            {**s, "color": decode_color(s["color"])} if "color" in s else s
            for s in g.get("stops", [])
        ]
        return {"gradient": g}
    if cases == ["image"] and media is not None:
        im = fj["image"]
        out: dict[str, Any] = {"image": media(im["resource"])}
        out["mode"] = im["technique"]
        if "scale_percent" in im:
            out["scale"] = num(im["scale_percent"])
        if "tint_color" in im:
            out["tint"] = decode_color(im["tint_color"])
        return out
    return {"fill": fj}


def encode_fill(v: Any, palette=None, media=None) -> Any:
    if v == "none" or v is None:
        return None
    if is_color_value(v):
        return {"color": encode_color(v, palette)}
    if isinstance(v, dict) and set(v) == {"fill"}:
        return v["fill"]
    if isinstance(v, dict) and set(v) == {"gradient"}:
        if not isinstance(v["gradient"], dict) or not isinstance(
            v["gradient"].get("stops", []), list
        ):
            raise FmtError("gradient must be a mapping with a list of stops")
        g = dict(v["gradient"])
        g["stops"] = [
            {**s, "color": encode_color(s["color"], palette)} if "color" in s else s
            for s in g.get("stops", [])
        ]
        return {"gradient": g}
    if isinstance(v, dict) and "image" in v:
        extra = set(v) - {"image", "mode", "scale", "tint"}
        if extra:
            raise FmtError(f"image fill has unknown keys {sorted(extra)}")
        if media is None:
            raise FmtError("image fills are not supported here")
        im: dict[str, Any] = {
            "resource": media(v["image"]),
            "technique": v.get("mode", "scale_to_fill"),
        }
        if "scale" in v:
            im["scale_percent"] = need_num(v["scale"], "fill scale")
        if "tint" in v:
            im["tint_color"] = encode_color(v["tint"], palette)
        return {"image": im}
    raise FmtError(f"fill must be a color, none, {{gradient}} or {{image}}, not {v!r}")


# --- stroke ---------------------------------------------------------------------------


def decode_stroke(sj: Any) -> Any:
    """Stroke JSON -> ``none``, ``{color, width, pattern}`` or ``{frame, scale}``."""
    if sj is None:
        return None
    sj = strip(sj)
    cases = [k for k in sj if k != "preset_identifier"]
    if cases == ["empty"]:
        return "none"
    if cases == ["line"]:
        line = sj["line"]
        out: dict[str, Any] = {}
        if "color" in line:
            out["color"] = decode_color(line["color"])
        if "width" in line:
            out["width"] = num(line["width"])
        if "pattern" in line:
            out["pattern"] = line["pattern"]
        extra = set(line) - {"color", "width", "pattern"}
        if extra:
            return {"stroke": sj}
        return out
    if cases == ["frame"]:
        fr = sj["frame"]
        out = {"frame": fr["name"]}
        if "scale_percent" in fr:
            out["scale"] = num(fr["scale_percent"])
        return out
    return {"stroke": sj}


def encode_stroke(v: Any, palette=None) -> Any:
    if v is None:
        return None
    if v == "none":
        return {"empty": True}
    if not isinstance(v, dict):
        raise FmtError(f"stroke must be none or a mapping, not {v!r}")
    if set(v) == {"stroke"}:
        return v["stroke"]
    if "frame" in v:
        extra = set(v) - {"frame", "scale"}
        if extra:
            raise FmtError(f"picture frame stroke has unknown keys {sorted(extra)}")
        fr: dict[str, Any] = {"name": v["frame"]}
        if "scale" in v:
            fr["scale_percent"] = need_num(v["scale"], "frame scale")
        return {"frame": fr}
    extra = set(v) - {"color", "width", "pattern"}
    if extra:
        raise FmtError(f"stroke has unknown keys {sorted(extra)}")
    line: dict[str, Any] = {}
    if "color" in v:
        line["color"] = encode_color(v["color"], palette)
    if "width" in v:
        line["width"] = need_num(v["width"], "stroke width")
    if "pattern" in v:
        line["pattern"] = v["pattern"]
    return {"line": line}


# --- shadow, reflection -----------------------------------------------------------------

_SHADOW_TYPES = {"dropShadow": "drop", "contactShadow": "contact", "curvedShadow": "curved"}
_SHADOW_CASES = {v: k for k, v in _SHADOW_TYPES.items()}


def decode_shadow(sj: Any) -> Any:
    """Shadow JSON -> ``{type: drop|contact|curved, ...}``; a cleared shadow is ``none``."""
    if sj is None:
        return "none"
    sj = strip(sj)
    cases = [k for k in sj if k != "preset_identifier"]
    if len(cases) == 1 and cases[0] in _SHADOW_TYPES:
        body = sj[cases[0]]
        out: dict[str, Any] = {"type": _SHADOW_TYPES[cases[0]]}
        for k, x in body.items():
            out[k] = decode_color(x) if k == "color" else num(x)
        return out
    return {"shadow": sj}  # the ``none`` case and anything new, kept verbatim


def encode_shadow(v: Any, palette=None) -> Any:
    if v == "none" or v is None:
        return None
    if not isinstance(v, dict):
        raise FmtError(f"shadow must be none or a mapping, not {v!r}")
    if set(v) == {"shadow"}:
        return v["shadow"]
    case = _SHADOW_CASES.get(v.get("type", "drop"))
    if case is None:
        raise FmtError(f"shadow type must be drop, contact or curved, not {v.get('type')!r}")
    body: dict[str, Any] = {}
    for k, x in v.items():
        if k == "type":
            continue
        if k == "color":
            body[k] = encode_color(x, palette)
        elif k in ("angle", "opacity", "offset", "radius", "height", "curve"):
            body[k] = need_num(x, f"shadow {k}")
        else:
            raise FmtError(f"shadow has unknown key {k!r}")
    return {case: body}


def decode_reflection(rj: Any) -> Any:
    if rj is None:
        return "none"
    rj = strip(rj)
    out: dict[str, Any] = {}
    for k, x in rj.items():
        if k == "fade_acceleration":
            out["fade"] = num(x)
        elif k == "opacity":
            out["opacity"] = num(x)
        else:
            return {"reflection": rj}
    return out


def encode_reflection(v: Any) -> Any:
    if v == "none" or v is None:
        return None
    if not isinstance(v, dict):
        raise FmtError(f"reflection must be none or {{opacity, fade}}, not {v!r}")
    if set(v) == {"reflection"}:
        return v["reflection"]
    out: dict[str, Any] = {}
    for k, x in v.items():
        if k == "opacity":
            out["opacity"] = need_num(x, "reflection opacity")
        elif k == "fade":
            out["fade_acceleration"] = need_num(x, "reflection fade")
        else:
            raise FmtError(f"reflection has unknown key {k!r}")
    return out


def encode_opacity(v: Any) -> float:
    x = need_num(v, "opacity")
    if not 0 <= x <= 1:
        raise FmtError(f"opacity must be between 0 and 1, not {v!r}")
    return x


# --- geometry -------------------------------------------------------------------------

GEOMETRY_KEYS = ("x", "y", "width", "height", "angle", "flip", "auto_width", "auto_height")


def decode_geometry(gj: dict | None) -> dict:
    """Geometry JSON -> {x, y, width, height[, angle, flip, auto_width, auto_height]}."""
    if gj is None:
        return {}
    gj = strip(gj)
    pos = gj.get("position") or {}
    size = gj.get("size") or {}
    out: dict[str, Any] = {
        "x": coord(pos.get("x", 0)),
        "y": coord(pos.get("y", 0)),
        "width": coord(size.get("width", 0)),
        "height": coord(size.get("height", 0)),
    }
    angle = gj.get("angle", 0)
    if angle:
        out["angle"] = coord(angle)
    if gj.get("flip_horizontally"):
        out["flip"] = True
    if gj.get("width_valid") is False:
        out["auto_width"] = True
    if gj.get("height_valid") is False:
        out["auto_height"] = True
    return out


def encode_geometry(d: dict, defaults: dict | None = None) -> dict:
    """{x, y, width, height, ...} (missing keys from ``defaults``) -> Geometry JSON."""
    g = {**(defaults or {}), **{k: d[k] for k in GEOMETRY_KEYS if k in d}}
    for k in ("x", "y", "width", "height"):
        if k not in g:
            raise FmtError(f"geometry needs {k}")
    out: dict[str, Any] = {
        "position": {"x": need_num(g["x"], "x"), "y": need_num(g["y"], "y")},
        "size": {
            "width": need_num(g["width"], "width"),
            "height": need_num(g["height"], "height"),
        },
    }
    if g.get("angle"):
        out["angle"] = need_num(g["angle"], "angle")
    if g.get("flip"):
        out["flip_horizontally"] = True
    if g.get("auto_width"):
        out["width_valid"] = False
    if g.get("auto_height"):
        out["height_valid"] = False
    return out


def error_text(e: Exception) -> str:
    """A one-line message for a ValueError or TypeError from encoding or validation."""
    errors = getattr(e, "errors", None)
    if callable(errors):
        try:
            first = errors()[0]
            loc = ".".join(str(x) for x in first.get("loc", ()))
            return f"{loc}: {first.get('msg', '')}" if loc else str(first.get("msg", ""))
        except (IndexError, TypeError, AttributeError):
            pass
    return str(e).splitlines()[0] if str(e) else type(e).__name__


def located(e: FmtError, where: str) -> FmtError:
    """``e`` with ``where`` in front unless it already names a deck.yaml location."""
    msg = str(e)
    return e if msg.startswith("deck.yaml") else FmtError(f"{where}: {msg}")


def _flow(d: dict) -> dict:
    from ..deckyaml import FlowDict

    return FlowDict(d)
