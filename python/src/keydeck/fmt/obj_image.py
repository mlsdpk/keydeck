"""Images and equations.

``{image: PATH, x, y, width, height, mask, stroke, shadow, reflection, opacity,
description, style, ...}``. An image whose description carries keydeck's ``texkey:``
tag is an equation: ``{equation: ID, x, y, size}`` (or width/height when the placed
size is not a plain multiple of the compiled size), with its source in
``equations/<ID>.tex``.

``mask`` is ``{x, y, width, height[, angle, flip], path}``: the visible frame in slide
coordinates, and an optional SVG path string (the frame is a rectangle without one).
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import Image

from .. import latex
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
from .values import FmtError, decode_geometry, encode_geometry, strip

IMAGE_FIELDS = set(Image.model_fields) - {"preset_identifier", "identifier"}


def decode_mask(mj: dict) -> dict:
    mj = strip(mj)
    out: dict[str, Any] = {}
    if "geometry" in mj:
        out.update(decode_geometry(mj["geometry"]))
    if "path" in mj:
        p = mj["path"]
        if isinstance(p, dict) and set(p) == {"bezier"} and set(p["bezier"]) == {"path"}:
            out["path"] = p["bezier"]["path"]
        else:
            out["path"] = p
    extra = set(mj) - {"geometry", "path"}
    for k in extra:
        out[k] = mj[k]
    return out


def encode_mask(v: Any) -> dict:
    if not isinstance(v, dict):
        raise FmtError(f"mask must be a mapping, not {v!r}")
    out: dict[str, Any] = {}
    geo = {k: v[k] for k in ("x", "y", "width", "height", "angle", "flip") if k in v}
    if geo:
        out["geometry"] = encode_geometry(geo)
    if "path" in v:
        p = v["path"]
        out["path"] = {"bezier": {"path": p}} if isinstance(p, str) else p
    extra = set(v) - {"x", "y", "width", "height", "angle", "flip", "path"}
    if extra:
        raise FmtError(f"mask has unknown keys {sorted(extra)}")
    return out


def _resource_name(payload: dict) -> str | None:
    res = payload.get("resource") or {}
    for kind in ("indirect", "base64_encoded"):
        if isinstance(res.get(kind), dict) and res[kind].get("filename"):
            return res[kind]["filename"]
    return None


def _equation_of(payload: dict, ctx: DecodeCtx) -> tuple[str, str] | None:
    """(id, source) when the image is an equation: by its description, or by its file
    name (latex.eq_file_name) when the description is gone."""
    if ctx.equation is None:
        return None
    desc = payload.get("description")
    if ctx.identify is not None:
        return ctx.identify(desc, _resource_name(payload))
    tag = latex.parse_description(desc)
    return (tag.id, tag.source) if tag is not None else None


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    eq = _equation_of(payload, ctx)
    out: dict[str, Any] = {}
    skip = {"resource", "mask"}
    if eq is not None:
        out["equation"] = eq[0]
        skip.add("description")
    else:
        out["image"] = ctx.media(payload["resource"], "images")
    style_out: dict[str, Any] = {}
    object_style(payload, "image", ctx.index, style_out)
    decode_common(payload, ctx, out, Image, skip=skip)
    if "mask" in payload:
        out["mask"] = decode_mask(payload["mask"])
    out.update(style_out)
    if "equation" in out:
        hint = ctx.equation(eq[0], eq[1], payload) or {}
        if "size" in hint:
            out.pop("width", None)
            out.pop("height", None)
            out["size"] = hint["size"]
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    payload: dict[str, Any] = {}
    root = style_root(obj, "image", ctx.index)
    if root is not None:
        payload["preset_identifier"] = root
    W, H = ctx.slide_size
    if kind == "equation":
        if ctx.equation is None:
            raise FmtError(f"{where}: equations are not available here")
        resource, desc, (nw, nh) = ctx.equation(str(obj["equation"]), obj, where)
        w = float(obj.get("width") or nw)
        h = float(obj.get("height") or nh)
        payload["resource"] = resource
        payload["description"] = desc
    else:
        path = str(obj["image"])
        payload["resource"] = ctx.media(path, where)
        nw, nh = ctx.image_size(path, where) if ctx.image_size else (W * 0.6, H * 0.6)
        if obj.get("height") and not obj.get("width"):
            w = float(obj["height"]) * nw / nh  # keep the aspect ratio
        else:
            w = float(obj.get("width") or min(nw, W * 0.6))
        h = float(obj.get("height") or w * nh / nw)
    geo = {"x": (W - w) / 2, "y": (H - h) / 2, "width": w, "height": h}
    obj = {**geo, **obj}
    obj["width"], obj["height"] = w, h
    skip = {"image", "equation", "mask", "size"}
    encode_common(obj, ctx, payload, Image, skip=skip, where=where)
    if "mask" in obj:
        try:
            payload["mask"] = encode_mask(obj["mask"])
        except FmtError as e:
            raise FmtError(f"{where}: {e}") from None
    return payload


def _keys(kind: str) -> set[str]:
    base = COMMON_KEYS | IMAGE_FIELDS | {"mask"}
    if kind == "equation":
        return (base | {"equation", "size"}) - {"resource", "description"}
    return base | {"image"}


CODEC = Codec(case="image", kinds=("image", "equation"), decode=_decode, encode=_encode, keys=_keys)
