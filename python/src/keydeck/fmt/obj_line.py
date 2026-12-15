"""Connection lines: ``{line: [[x1, y1], [x2, y2]], from: ID, to: ID, curve: [x, y], ...}``.

``line`` holds the end points, from the tail (first) to the head (last). ``curve: [x,
y]`` bends the line through a point, ``corner: [x, y]`` routes it with right angles,
``straight: true`` records an explicit straight route. ``start`` and ``end`` are the
line ends (``filled_arrow``, ``open_arrow``, ...), ``start_outset`` and ``end_outset``
the gaps to anchored objects. ``from`` and ``to`` attach an end to the sibling object
whose ``id`` they name, or on a slide to a placeholder by name (``title``), which
Keynote leaves unconnected; ``{id, magnet}`` gives a magnet other than the centre.

Keynote resolves anchors among siblings only, so an ``id`` needs to be unique only
among its siblings (the objects of a slide, or the children of one group). Import names
anchored objects by position among their siblings (``o2`` is the second object), and
drops an anchor whose object is not a sibling. Build gives each object with an ``id`` a
Keynote identifier derived from its place in the deck, so copied slides never clash.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from creator_studio_doc_format.core import ConnectionLine

from ..deckyaml import FlowList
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
from .values import FmtError, coord, need_num, num, strip

LINE_FIELDS = set(ConnectionLine.model_fields) - {"preset_identifier", "identifier"}
ENDS = (("tail", "start", "from"), ("head", "end", "to"))
ROUTES = ("curve", "corner", "straight")
_ROUTE_CASE = {"curve": "curved", "corner": "corner", "straight": "straight"}
MISSING = object()
_NS = uuid.UUID("6f1d3c2e-5b7a-4e0c-9a51-0c4b9d8e7f10")
_PLACEHOLDER = "\x00placeholder"


class Ref:
    """An anchor target before ids are assigned: a raw identifier, then a position."""

    def __init__(self, raw: str | None):
        self.raw = raw
        self.pos: int | None = None


def _point(p: Any) -> list | None:
    if p is None:
        return None
    return FlowList([coord(p.get("x", 0)), coord(p.get("y", 0))])


def _decode_end(ej: dict, out: dict, start: str, frm: str, tail: str) -> None:
    ej = strip(ej or {})
    extra = set(ej) - {"end_point", "line_end", "outset", "anchor", "preset_identifier"}
    if extra:
        out[tail] = ej
        return
    if ej.get("line_end") not in (None, "none"):
        out[start] = ej["line_end"]
    if ej.get("outset"):
        out[f"{start}_outset"] = num(ej["outset"])
    a = ej.get("anchor")
    if a is not None:
        ref = Ref(a.get("object_id"))
        magnet = a.get("magnet", "center")
        out[frm] = ref if magnet == "center" else {"id": ref, "magnet": magnet}


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    tail, head = payload.get("tail") or {}, payload.get("head") or {}
    pts = [_point(tail.get("end_point")), _point(head.get("end_point"))]
    out: dict[str, Any] = {"line": FlowList(pts)}
    lt = payload.get("line_type", MISSING)
    if lt is None:
        out["line_type"] = None
    elif lt is not MISSING:
        lt = strip(lt)
        cases = [k for k in lt if k != "preset_identifier"]
        if cases == ["curved"]:
            out["curve"] = _point(lt["curved"])
        elif cases == ["corner"]:
            out["corner"] = _point(lt["corner"])
        elif cases == ["straight"]:
            out["straight"] = True
        else:
            out["line_type"] = lt
    ends: dict[str, Any] = {}
    for key, start, frm in ENDS:
        if key in payload:
            _decode_end(payload[key], ends, start, frm, key)
    order = ("from", "to", "start", "end", "start_outset", "end_outset", "tail", "head")
    out.update({k: ends[k] for k in order if k in ends})
    style_out: dict[str, Any] = {}
    object_style(payload, "line", ctx.index, style_out)
    decode_common(payload, ctx, out, ConnectionLine, skip={"line_type", "tail", "head"})
    out.update(style_out)
    return out


def _encode_point(p: Any, what: str) -> dict:
    if not isinstance(p, list) or len(p) != 2:
        raise FmtError(f"{what} must be [x, y], not {p!r}")
    return {"x": need_num(p[0], what), "y": need_num(p[1], what)}


def _encode_end(obj: dict, point: Any, start: str, frm: str, where: str) -> dict:
    end: dict[str, Any] = {}
    if point is not None:
        end["end_point"] = _encode_point(point, f"{where}: line point")
    if start in obj:
        end["line_end"] = obj[start]
    if f"{start}_outset" in obj:
        end["outset"] = need_num(obj[f"{start}_outset"], f"{start}_outset")
    if frm in obj:
        a = obj[frm]
        magnet: Any = "center"
        if isinstance(a, dict):
            extra = set(a) - {"id", "magnet"}
            if extra:
                raise FmtError(f"{where}: {frm} has unknown keys {sorted(extra)}")
            magnet = a.get("magnet", "center")
            target = a.get("id")
        else:
            target = a
        if target is None:
            raise FmtError(f"{where}: {frm} needs an object id")
        end["anchor"] = {"object_id": str(target), "magnet": magnet}
    return end


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    payload: dict[str, Any] = {}
    root = style_root(obj, "line", ctx.index)
    if root is not None:
        payload["preset_identifier"] = root
    pts = obj["line"]
    if not isinstance(pts, list) or len(pts) != 2:
        raise FmtError(f"{where}: line must be [[x1, y1], [x2, y2]]")
    routes = [k for k in (*ROUTES, "line_type") if k in obj]
    if len(routes) > 1:
        raise FmtError(f"{where}: give one of curve, corner, straight")
    if routes:
        r = routes[0]
        if r == "line_type":
            payload["line_type"] = obj[r]
        elif r == "straight":
            if obj[r] is not True:
                raise FmtError(
                    f"{where}: straight must be true (use curve or corner for another route)"
                )
            payload["line_type"] = {"straight": True}
        else:
            payload["line_type"] = {_ROUTE_CASE[r]: _encode_point(obj[r], f"{where}: {r}")}
    for (key, start, frm), point in zip(ENDS, pts, strict=True):
        if key in obj:
            payload[key] = obj[key]
        else:
            payload[key] = _encode_end(obj, point, start, frm, where)
    skip = {"line", *ROUTES, "line_type", "tail", "head"}
    for _k, start, frm in ENDS:
        skip |= {start, f"{start}_outset", frm}
    encode_common(obj, ctx, payload, ConnectionLine, skip=skip, where=where)
    return payload


def _keys(kind: str) -> set[str]:
    keys = COMMON_KEYS | {"line", *ROUTES, "line_type", "tail", "head"} | LINE_FIELDS
    for _k, start, frm in ENDS:
        keys |= {start, f"{start}_outset", frm}
    return keys - {"fill"}


CODEC = Codec(case="connectionLine", kinds=("line",), decode=_decode, encode=_encode, keys=_keys)


# --- anchors among siblings -----------------------------------------------------------------


def raw_id(cj: dict) -> str | None:
    """The identifier of a canonical CanvasObject JSON."""
    for k, v in cj.items():
        if k != "preset_identifier" and isinstance(v, dict):
            return v.get("identifier")
    return None


def _refs(o: dict):
    """(key, Ref) of every unresolved anchor of a decoded line."""
    if "line" not in o:
        return
    for _k, _s, frm in ENDS:
        v = o.get(frm)
        if isinstance(v, Ref):
            yield frm, v
        elif isinstance(v, dict) and isinstance(v.get("id"), Ref):
            yield frm, v["id"]


def link_anchors(
    objs: list[dict], ids: list[str | None], placeholders: dict[str, str] | None = None
) -> None:
    """Points the anchors of decoded sibling lines at their targets. A target object
    gets ``id: oN`` (its position); a placeholder target is named (``title``); an
    anchor to anything else is dropped, as Keynote leaves that end unconnected."""
    pos = {r: k for k, r in enumerate(ids, 1) if r}
    for o in objs:
        for frm, ref in list(_refs(o)):
            k = pos.get(ref.raw)
            if k is not None:
                name = f"o{k}"
                _set_id(objs[k - 1], name)
            elif placeholders and ref.raw in placeholders:
                name = placeholders[ref.raw]
            else:
                del o[frm]
                continue
            if isinstance(o[frm], dict):
                o[frm]["id"] = name
            else:
                o[frm] = name


def _set_id(target: dict, name: str) -> None:
    """Adds ``id`` after the kind key (before the children of a group)."""
    if target.get("id") == name:
        return
    items = [(a, b) for a, b in target.items() if a != "id"]
    target.clear()
    if items and items[0][0] == "group":
        target["id"] = name
        target.update(items)
        return
    target[items[0][0]] = items[0][1]
    target["id"] = name
    target.update(items[1:])


def identifier(where: str, name: str) -> str:
    """The Keynote identifier for YAML ``id`` ``name`` among the siblings at ``where``."""
    return str(uuid.uuid5(_NS, f"{where}\x00{name}")).upper()


def scope_ids(objs: list, where: str, label: str, placeholders: bool = False) -> list:
    """Sibling objects with every ``id`` and anchor rewritten to Keynote identifiers.

    ``where`` names the siblings (``deck.yaml slide 3`` or ``... object 2``) and
    ``label`` each of them (``object`` or ``child``). An anchor naming no sibling is an
    error, unless ``placeholders`` allows it to name a placeholder of the slide, which
    ``link_placeholders`` resolves once the slide exists."""
    ids: dict[str, int] = {}
    for k, o in enumerate(objs, 1):
        if isinstance(o, dict) and o.get("id") is not None:
            name = str(o["id"])
            if name in ids:
                raise FmtError(
                    f"{where} {label} {k}: id {name!r} is already used by {label} {ids[name]}"
                )
            ids[name] = k
    out = []
    for k, o in enumerate(objs, 1):
        if not isinstance(o, dict):
            out.append(o)
            continue
        o = dict(o)
        if o.get("id") is not None:
            o["id"] = identifier(where, str(o["id"]))
        if "line" in o:
            ow = f"{where} {label} {k}"
            for _k, _s, frm in ENDS:
                if frm not in o:
                    continue
                v = o[frm]
                if isinstance(v, dict) and set(v) - {"id", "magnet"}:
                    raise FmtError(
                        f"{ow}: {frm} has unknown keys {sorted(set(v) - {'id', 'magnet'})}"
                    )
                name = v.get("id") if isinstance(v, dict) else v
                if name is None:
                    raise FmtError(f"{ow}: {frm} needs an object id")
                name = str(name)
                if name in ids:
                    ref = identifier(where, name)
                elif placeholders:
                    ref = _PLACEHOLDER + json.dumps([name, ow, frm, sorted(ids)])
                else:
                    raise FmtError(f"{ow}: {frm} {name!r} {_no_target(ids, None)}")
                o[frm] = {**v, "id": ref} if isinstance(v, dict) else ref
        out.append(o)
    return out


def _no_target(ids, placeholders) -> str:
    """The end of an error for an anchor whose name matches nothing."""
    have = ", ".join(sorted(ids)) or "none"
    if placeholders is None:
        return f"names no object in this group (ids: {have})"
    return (
        f"names no object or placeholder on this slide (ids: {have}; placeholders: "
        f"{', '.join(placeholders) or 'none'}). Anchors reach only objects beside the line,"
        " not inside a group"
    )


def link_placeholders(slide, where: str) -> None:
    """Points anchors that ``scope_ids`` left on placeholder names at the placeholders
    of the built slide."""
    from .obj_placeholder import placeholder_name

    by_name: dict[str, Any] = {}
    seen: dict[str, int] = {}
    for so in slide.contents or []:
        n = placeholder_name(so)
        if n is not None:
            seen[n] = seen.get(n, 0) + 1
            by_name[n if seen[n] == 1 else f"{n}#{seen[n]}"] = so
    for so in slide.contents or []:
        line = so.object.connectionLine
        if line is None:
            continue
        for end in (line.tail, line.head):
            a = getattr(end, "anchor", None)
            if a is None or not str(a.object_id).startswith(_PLACEHOLDER):
                continue
            name, ow, frm, ids = json.loads(a.object_id[len(_PLACEHOLDER) :])
            target = by_name.get(name)
            if target is None:
                raise FmtError(f"{ow}: {frm} {name!r} " + _no_target(ids, list(by_name)))
            obj = target.object.union_primary()[1]
            if not getattr(obj, "identifier", None):
                obj.identifier = identifier(where, f"placeholder {name}")
            a.object_id = obj.identifier
