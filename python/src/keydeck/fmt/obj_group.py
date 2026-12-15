"""Groups: ``{group: [objects...], angle, flip, ...}``.

Children are any objects, back to front, including nested groups; a group needs at
least two (Keynote ungroups a group of one). Lines inside a group anchor to their
siblings in the same group, and child ids need to be unique only within the group.

Keynote takes a group's position and size from the box around its children, so ``x``,
``y``, ``width`` and ``height`` are optional: build computes them from the children,
and import writes them only when they differ from that box.
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import Group

from .obj_line import link_anchors, raw_id, scope_ids
from .obj_shape import parse_path
from .objects import (
    COMMON_KEYS,
    Codec,
    DecodeCtx,
    EncodeCtx,
    Unsupported,
    decode_canvas,
    decode_common,
    encode_common,
    encode_object,
)
from .values import FmtError, coord, strip

GROUP_FIELDS = set(Group.model_fields) - {"preset_identifier", "identifier", "children"}
BOX = ("x", "y", "width", "height")


def _points(payload: dict) -> list[tuple[float, float]]:
    """Corners of an object's box, or its path or end points when it has none."""
    g = payload.get("geometry")
    if isinstance(g, dict) and g.get("position") and g.get("size"):
        x, y = g["position"].get("x", 0), g["position"].get("y", 0)
        w, h = g["size"].get("width", 0), g["size"].get("height", 0)
        return [(x, y), (x + w, y + h)]
    pts: list[tuple[float, float]] = []
    path = ((payload.get("path") or {}).get("bezier") or {}).get("path")
    if isinstance(path, str):
        try:
            for c, xs in parse_path(path):
                if c in "MLCSQT":
                    pts += list(zip(xs[0::2], xs[1::2], strict=False))
        except FmtError:
            pass
    for end in ("tail", "head"):
        e = payload.get(end)
        p = e.get("end_point") if isinstance(e, dict) else None
        if p:
            pts.append((p.get("x", 0), p.get("y", 0)))
    return pts


def children_box(children: list[dict]) -> dict | None:
    """The box around child CanvasObject JSONs as {x, y, width, height}."""
    pts: list[tuple[float, float]] = []
    for cj in children:
        for k, v in cj.items():
            if k != "preset_identifier" and isinstance(v, dict):
                pts += _points(strip(v))
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return {"x": min(xs), "y": min(ys), "width": max(xs) - min(xs), "height": max(ys) - min(ys)}


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    children, ids = [], []
    for cj in payload.get("children") or []:
        try:
            children.append(decode_canvas(cj, ctx))
        except Unsupported as e:
            kind = e.kind if e.kind.startswith("group with ") else f"group with {e.kind}"
            raise Unsupported(kind) from None
        ids.append(raw_id(cj))
    link_anchors(children, ids)
    out: dict[str, Any] = {"group": children}
    decode_common(payload, ctx, out, Group, skip={"children"})
    box = children_box(payload.get("children") or [])
    if box and all(k in out for k in BOX) and all(abs(out[k] - box[k]) <= 1e-3 for k in BOX):
        for k in BOX:
            del out[k]
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    kids = obj["group"]
    if not isinstance(kids, list) or len(kids) < 2:
        raise FmtError(
            f"{where}: a group needs two or more objects (Keynote ungroups a group of one)"
        )
    for j, c in enumerate(kids, 1):
        if not isinstance(c, dict):
            raise FmtError(f"{where} child {j}: must be a mapping, not {c!r}")
    kids = scope_ids(kids, where, "child")
    payload: dict[str, Any] = {
        "children": [encode_object(c, ctx, f"{where} child {j}") for j, c in enumerate(kids, 1)]
    }
    if not all(k in obj for k in BOX):
        box = children_box(payload["children"])
        if box is None:
            raise FmtError(f"{where}: give the group x, y, width and height")
        obj = {**{k: coord(v) for k, v in box.items()}, **obj}
    encode_common(obj, ctx, payload, Group, skip={"group"}, where=where)
    return payload


def _keys(kind: str) -> set[str]:
    return (COMMON_KEYS - {"fill", "stroke", "opacity", "shadow", "reflection", "style"}) | (
        GROUP_FIELDS | {"group"}
    )


CODEC = Codec(case="group", kinds=("group",), decode=_decode, encode=_encode, keys=_keys)
