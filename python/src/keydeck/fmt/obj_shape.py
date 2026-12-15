"""Shapes: ``{shape: rect|oval|rounded|PATH|POINTS, radius, fill, stroke, text, ...}``.

``shape`` is ``rect`` (no path, a rectangle the size of the geometry), ``oval`` or
``rounded`` (with ``radius``, in points) when the path is exactly the one Keynote draws
for that shape at the geometry's size, a list of points ``[[x, y], ...]`` for an open
polyline (Keynote's line tool), or an SVG path string. A point list defaults to the
theme's line style (``line-0``) and to an empty text, every other shape to ``shape-0``.

Without ``x``, ``y``, ``width`` and ``height``, a point list or path is in slide
coordinates. With them, Keynote stretches the path's bounding box to that box; a point
list given only ``x`` and ``y`` keeps its own size. ``rect``, ``oval`` and ``rounded``
take a 200 point square in the middle of the slide when they have no geometry, and a
square when only ``width`` or ``height`` is given. A rounded corner's ``radius`` is at
most a third of the shorter side (Keynote draws larger corners another way).

``start`` and ``end`` are the line ends at the first and last point of an open path.
Text, box and common keys work as for text boxes.
"""

from __future__ import annotations

import math
import re
from typing import Any

from creator_studio_doc_format.core import Shape

from ..deckyaml import FlowList
from . import text as T
from .obj_text import BOX_KEYS, decode_box, default_paragraph_style, encode_box
from .objects import COMMON_KEYS, Codec, DecodeCtx, EncodeCtx
from .values import FmtError, coord, need_num, same, strip

SHAPE_FIELDS = set(Shape.model_fields) - {"preset_identifier", "identifier"}
DEFAULT_GEOMETRY = {"x": 860, "y": 440, "width": 200, "height": 200}
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_SEP = re.compile(r"[\s,]*")
_ARGS = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7, "Z": 0}

# Keynote's rounded rectangle corner, as multiples of the corner radius (measured from
# the corner along each edge): the straight edge stops at A, then three cubic curves.
_A = 1.528665
_B = 16.201190946232444 / 15
_C = 12.16392051397191 / 15
_D = 9.472406892464889 / 15
_E = 1.1236708177052412 / 15
_F = 5.592357399386203 / 15
_G = 2.5358933406655515 / 15
_KAPPA = 4 / 3 * (math.sqrt(2) - 1)


# --- paths ------------------------------------------------------------------------------


def parse_path(s: str) -> list[tuple[str, list[float]]]:
    """An SVG path string -> [(command, numbers), ...]. Raises FmtError on a malformed
    path (unknown command, wrong number count, no leading moveto)."""
    out: list[tuple[str, list[float]]] = []
    i, n = 0, len(s)
    while True:
        i = _SEP.match(s, i).end()
        if i >= n:
            break
        ch = s[i]
        if ch.isalpha():
            if ch.upper() not in _ARGS:
                raise FmtError(f"path has an unknown command {ch!r}")
            out.append((ch, []))
            i += 1
            continue
        if not out:
            raise FmtError(f"path must start with M, not {s[:20]!r}")
        xs = out[-1][1]
        if out[-1][0] in "Aa" and len(xs) % 7 in (3, 4):  # arc flags may be run together
            if ch not in "01":
                raise FmtError(f"arc flag must be 0 or 1, not {ch!r}")
            xs.append(float(ch))
            i += 1
            continue
        m = _NUM.match(s, i)
        if not m:
            raise FmtError(f"path has an unexpected {ch!r} at character {i + 1}")
        xs.append(float(m.group()))
        i = m.end()
    if not out or out[0][0] not in "Mm":
        raise FmtError("path must start with M")
    for c, xs in out:
        k = _ARGS[c.upper()]
        if (k == 0 and xs) or (k and (not xs or len(xs) % k)):
            raise FmtError(f"path command {c} takes {k} numbers at a time, not {len(xs)}")
    return out


def format_path(cmds: list[tuple[str, list[float]]]) -> str:
    return " ".join(" ".join([c, *(_fmt(x) for x in xs)]) for c, xs in cmds)


def _fmt(x: float) -> str:
    v = coord(x)
    return str(v)


def _close(a: list, b: list) -> bool:
    if len(a) != len(b):
        return False
    for (ca, xa), (cb, xb) in zip(a, b, strict=True):
        if ca != cb or len(xa) != len(xb):
            return False
        if any(p != q for p, q in zip(xa, xb, strict=True)):  # exact: no drawn change
            return False
    return True


def oval_path(w: float, h: float) -> list:
    """Keynote's oval: four cubic curves starting at -45 degrees, clockwise."""
    cx, cy, rx, ry = w / 2, h / 2, w / 2, h / 2

    def p(t):
        return (cx + rx * math.cos(t), cy + ry * math.sin(t))

    def d(t):
        return (-rx * math.sin(t), ry * math.cos(t))

    t0 = -math.pi / 4
    start = p(t0)
    cmds: list = [("M", list(start))]
    for i in range(4):
        a, b = t0 + i * math.pi / 2, t0 + (i + 1) * math.pi / 2
        pa, pb, da, db = p(a), p(b), d(a), d(b)
        c1 = (pa[0] + _KAPPA * da[0], pa[1] + _KAPPA * da[1])
        c2 = (pb[0] - _KAPPA * db[0], pb[1] - _KAPPA * db[1])
        cmds.append(("C", [*c1, *c2, *pb]))
    cmds += [("Z", []), ("M", list(start))]
    return cmds


def rounded_path(w: float, h: float, r: float) -> list:
    """Keynote's rounded rectangle with continuous corners of radius ``r``."""
    A, B, C, D, E, F, G = (k * r for k in (_A, _B, _C, _D, _E, _F, _G))

    def corner(pt, ux, uy, vx, vy):
        # Corner point pt; u points back along the incoming edge, v along the outgoing.
        def at(a, b):
            return [pt[0] + a * ux + b * vx, pt[1] + a * uy + b * vy]

        return [
            ("C", [*at(B, 0), *at(C, 0), *at(D, E)]),
            ("C", [*at(F, G), *at(G, F), *at(E, D)]),
            ("C", [*at(0, C), *at(0, B), *at(0, A)]),
        ]

    return [
        ("M", [A, 0]),
        ("L", [w - A, 0]),
        *corner((w, 0), -1, 0, 0, 1),
        ("L", [w, h - A]),
        *corner((w, h), 0, -1, -1, 0),
        ("L", [A, h]),
        *corner((0, h), 1, 0, 0, -1),
        ("L", [0, A]),
        *corner((0, 0), 0, 1, 1, 0),
        ("Z", []),
        ("M", [A, 0]),
    ]


def decode_path(pj: Any, geometry: dict | None) -> tuple[Any, dict]:
    """Path JSON -> (``shape`` value, extra keys such as ``radius``)."""
    if pj is None:
        return "rect", {}
    pj = strip(pj)
    bz = pj.get("bezier") if isinstance(pj, dict) else None
    if set(pj) != {"bezier"} or not isinstance(bz, dict) or set(bz) != {"path"}:
        return {"path": pj}, {}
    s = bz["path"]
    try:
        cmds = parse_path(s)
    except FmtError:
        return s, {}
    size = (geometry or {}).get("size") or {}
    w, h = size.get("width"), size.get("height")
    if w and h:
        if _close(cmds, oval_path(w, h)):
            return "oval", {}
        if cmds and cmds[0][0] == "M" and len(cmds[0][1]) == 2:
            r = coord(cmds[0][1][0] / _A)
            if 0 < r <= max_radius(w, h) + 1e-6 and _close(cmds, rounded_path(w, h, r)):
                return "rounded", {"radius": r}
    if (
        len(cmds) >= 2
        and cmds[0][0] == "M"
        and all(c == "L" for c, _ in cmds[1:])
        and all(len(xs) == 2 for _, xs in cmds)
    ):
        return FlowList([coord(xs[0]), coord(xs[1])] for _, xs in cmds), {}
    return format_path(cmds), {}


def is_points(v: Any) -> bool:
    return (
        isinstance(v, list) and len(v) >= 2 and all(isinstance(p, list) and len(p) == 2 for p in v)
    )


def max_radius(w: float, h: float) -> float:
    return min(w, h) / (2 * _A)


def encode_path(v: Any, obj: dict, where: str) -> dict | None:
    """``shape`` value -> Path JSON (None for ``rect``)."""
    try:
        return _encode_path(v, obj)
    except FmtError as e:
        raise FmtError(f"{where}: {e}") from None


def _encode_path(v: Any, obj: dict) -> dict | None:
    if v == "rect":
        if "radius" in obj:
            raise FmtError("radius needs shape: rounded")
        return None
    if v in ("oval", "rounded"):
        if "width" not in obj or "height" not in obj:
            raise FmtError(f"shape {v} needs width and height")
        w = need_num(obj["width"], "width")
        h = need_num(obj["height"], "height")
        if v == "oval":
            cmds = oval_path(w, h)
        else:
            if "radius" not in obj:
                raise FmtError("shape rounded needs radius")
            r = need_num(obj["radius"], "radius")
            top = max_radius(w, h)
            if not 0 < r <= top + 1e-9:
                raise FmtError(
                    f"radius must be above 0 and at most {coord(top)} for a "
                    f"{coord(w)} by {coord(h)} shape, not {obj['radius']!r}"
                )
            cmds = rounded_path(w, h, r)
        return {"bezier": {"path": _raw_path(cmds)}}
    if "radius" in obj:
        raise FmtError("radius needs shape: rounded")
    if is_points(v):
        pts = [[need_num(x, "point"), need_num(y, "point")] for x, y in v]
        cmds = [("M", pts[0]), *(("L", p) for p in pts[1:])]
        return {"bezier": {"path": _raw_path(cmds)}}
    if isinstance(v, str):
        parse_path(v)
        return {"bezier": {"path": v}}
    if isinstance(v, dict) and set(v) == {"path"}:
        return v["path"]
    raise FmtError("shape must be rect, oval, rounded, a list of points or a path")


def _raw_path(cmds: list) -> str:
    return " ".join(" ".join([c, *(repr(float(x)) for x in xs)]) for c, xs in cmds)


# --- codec --------------------------------------------------------------------------------

ENDS = {"start": "tail", "end": "head"}
# A shape without ``text`` has this text, as a shape drawn in Keynote does.
EMPTY_TEXT = [{"text": "", "style": None}]


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    index = ctx.index
    shape, extra = decode_path(payload.get("path"), payload.get("geometry"))
    rest = {k: v for k, v in payload.items() if k not in ("path", "head", "tail")}
    body: dict[str, Any] = {}
    decode_box(rest, ctx, body, "shape", Shape)
    if is_points(shape):
        line_root = index.default_object_root("line")
        root = payload.get("preset_identifier")
        if root is not None and root == line_root:
            body.pop("style", None)
        elif "style" not in body and root is not None:
            body["style"] = index.object_style_name("shape", root)
    # Keynote gives every shape it draws one empty paragraph; that is the default.
    if "text" not in payload:
        body = {"text": None, **body}
    elif _is_empty_text(payload, ctx):
        del body["text"]
    out: dict[str, Any] = {"shape": shape, **extra}
    for y, k in ENDS.items():
        if payload.get(k) not in (None, "none"):
            out[y] = payload[k]
    out.update(body)
    return out


def _is_empty_text(payload: dict, ctx) -> bool:
    """True when the text is the single empty paragraph Keynote gives a new line."""
    s0 = default_paragraph_style(ctx.index, payload.get("preset_identifier"))
    return same(T.encode_text(EMPTY_TEXT, {}, ctx, s0), payload["text"])


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    v = obj["shape"]
    if v in ("rect", "oval", "rounded"):
        if "width" in obj and "height" not in obj:
            obj = {**obj, "height": obj["width"]}
        elif "height" in obj and "width" not in obj:
            obj = {**obj, "width": obj["height"]}
        obj = {**{k: x for k, x in DEFAULT_GEOMETRY.items() if k not in obj}, **obj}
    elif is_points(v) and "x" in obj and "y" in obj and not {"width", "height"} & set(obj):
        try:
            xs = [need_num(p[0], "point") for p in v]
            ys = [need_num(p[1], "point") for p in v]
        except FmtError as e:
            raise FmtError(f"{where}: {e}") from None
        obj = {**obj, "width": max(xs) - min(xs), "height": max(ys) - min(ys)}
    if is_points(v) and "style" not in obj:
        root = ctx.index.default_object_root("line")
        if root is not None:
            obj = {**obj, "style": root}
    if "text" not in obj:
        obj = {**obj, "text": EMPTY_TEXT}
    path = encode_path(v, obj, where)
    skip = {"shape", "radius", *ENDS}
    payload = encode_box(obj, ctx, "shape", Shape, where, skip=skip)
    if path is not None:
        payload["path"] = path
    for y, k in ENDS.items():
        if y in obj:
            payload[k] = obj[y]
    return payload


def _keys(kind: str) -> set[str]:
    return (
        COMMON_KEYS
        | {"shape", "radius", "text", "paragraph_properties", *ENDS}
        | set(T.OBJECT_TEXT_KEYS)
        | BOX_KEYS
        | (SHAPE_FIELDS - {"path", "head", "tail"})
    )


CODEC = Codec(case="shape", kinds=("shape",), decode=_decode, encode=_encode, keys=_keys)
