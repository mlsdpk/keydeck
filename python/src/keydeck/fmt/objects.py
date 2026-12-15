"""Object kinds: one decoder/encoder pair per kind, each in its own module.

A kind module defines ``CODEC = Codec(...)``. To add a kind, write the module and add
its name to ``MODULES``. ``decode_canvas`` turns a canonical ``CanvasObject`` JSON into a
deck.yaml object mapping; ``encode_object`` turns a mapping back into canonical JSON.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .styles import StyleIndex
from .values import FmtError

# Kind modules, in the order their YAML keys are matched ("text" last, because a shape
# can carry text too).
MODULES = (
    "obj_image",
    "obj_movie",
    "obj_audio",
    "obj_shape",
    "obj_line",
    "obj_group",
    "obj_table",
    "obj_text",
)


class Unsupported(FmtError):
    """A canvas object kind that has no codec yet."""

    def __init__(self, kind: str):
        super().__init__(f"unsupported object kind {kind}")
        self.kind = kind


@dataclass
class Codec:
    case: str  # CanvasObject case, such as "textbox"
    kinds: tuple[str, ...]  # deck.yaml keys that name this kind, such as ("text",)
    decode: Callable[[dict, DecodeCtx], dict]
    encode: Callable[[str, dict, EncodeCtx, str], dict]
    keys: Callable[[str], set[str]] | None = None  # allowed YAML keys per kind


BY_CASE: dict[str, Codec] = {}
BY_KIND: dict[str, Codec] = {}
_loaded = False


def _load() -> None:
    global _loaded
    if _loaded:
        return
    for name in MODULES:
        codec: Codec = importlib.import_module(f"{__package__}.{name}").CODEC
        BY_CASE[codec.case] = codec
        for k in codec.kinds:
            BY_KIND[k] = codec
    _loaded = True


def kinds() -> list[str]:
    """YAML kind keys in match order."""
    _load()
    ks = list(BY_KIND)
    return [k for k in ks if k != "text"] + (["text"] if "text" in ks else [])


def kind_of(obj: dict) -> str | None:
    for k in kinds():
        if k in obj:
            return k
    return None


def allowed_keys(kind: str) -> set[str] | None:
    _load()
    c = BY_KIND.get(kind)
    return c.keys(kind) if c and c.keys else None


@dataclass
class DecodeCtx:
    """What a decoder needs from the importer."""

    index: StyleIndex
    media: Callable[[dict, str], str]  # (resource JSON, "images"|"media") -> deck path
    equation: Callable[[str, str, dict], dict | None] | None = None  # (id, source, payload)
    # (description, file name) -> (id, source) of an equation image, also one without
    # its description (equations.identify); None uses the description alone
    identify: Callable[[str | None, str | None], tuple[str, str] | None] | None = None
    palette: dict[str, str] = field(default_factory=dict)

    def decode_inline(self, cj: dict) -> dict:
        """An object inline in text; its position (always 0, 0) is left out."""
        from .obj_line import link_anchors

        out = decode_canvas(cj, self)
        link_anchors([out], [None])  # an inline line has no siblings to anchor to
        if out.get("x") == 0 and out.get("y") == 0:
            del out["x"], out["y"]
        return out


@dataclass
class EncodeCtx:
    """What an encoder needs from the builder."""

    index: StyleIndex
    media: Callable[[str, str], dict]  # (deck path, where) -> resource JSON
    palette: dict[str, str] = field(default_factory=dict)
    slide_size: tuple[float, float] = (1920.0, 1080.0)
    equation: Callable[[str, dict, str], tuple[dict, str]] | None = None
    image_size: Callable[[str, str], tuple[float, float]] | None = None
    read: Callable[[str, str], bytes] | None = None  # (deck path, where) -> file bytes

    def encode_inline(self, obj: dict, where: str) -> dict:
        """An object inline in text: placed at 0, 0 unless it says otherwise, and without
        geometry when its codec leaves it out (Keynote then uses the natural size)."""
        cj = encode_object(obj, self, where)
        payload = next(iter(cj.values()))
        geo = payload.get("geometry") if isinstance(payload, dict) else None
        if geo is not None:
            pos = geo.setdefault("position", {})
            for k in ("x", "y"):
                if k not in obj:
                    pos[k] = 0.0
        return cj


def decode_canvas(cj: dict, ctx: DecodeCtx) -> dict:
    """Canonical CanvasObject JSON -> deck.yaml object mapping."""
    _load()
    cases = [k for k in cj if k != "preset_identifier"]
    if len(cases) != 1:
        raise FmtError(f"canvas object with cases {cases}")
    case = cases[0]
    codec = BY_CASE.get(case)
    if codec is None:
        raise Unsupported(case)
    return codec.decode(cj[case], ctx)


def encode_object(obj: dict, ctx: EncodeCtx, where: str) -> dict:
    """deck.yaml object mapping -> canonical CanvasObject JSON."""
    kind = kind_of(obj)
    if kind is None:
        raise FmtError(f"{where}: needs one of {', '.join(kinds())}")
    if kind == "image" and "movie" in BY_KIND:
        from .obj_movie import image_as_movie

        moved = image_as_movie(obj, ctx, where)  # Keynote drops an animated GIF image
        if moved is not None:
            obj, kind = moved, "movie"
    codec = BY_KIND[kind]
    from creator_studio_doc_format.core import CanvasObject

    return ctx.index.keep_clears({codec.case: codec.encode(kind, obj, ctx, where)}, CanvasObject)


def object_style(payload: dict, kind: str, index: StyleIndex, out: dict) -> str | None:
    """Writes ``style`` into ``out`` unless the payload uses the kind's default root.
    Returns the root (None when the object adopts no preset)."""
    root = payload.get("preset_identifier")
    if root is None:
        out["style"] = None
        return None
    if root != index.default_object_root(kind):
        out["style"] = index.object_style_name(kind, root)
    return root


def style_root(obj: dict, kind: str, index: StyleIndex) -> str | None:
    """The preset root an object mapping names (the kind's default when absent)."""
    if "style" in obj and not (kind in TEXT_CASES and not _is_obj_style(obj["style"], index, kind)):
        name = obj["style"]
        return None if name is None else index.object_style_id(str(name))
    return index.default_object_root(kind)


# Object kinds whose ``style`` may name a paragraph style lifted from the text.
TEXT_CASES = ("textbox", "shape")


def _is_obj_style(name: Any, index: StyleIndex, kind: str = "textbox") -> bool:
    if name is None:
        return True
    return index.is_object_style(str(name), kind)


# --- properties shared by every kind ----------------------------------------------------

COMMON_KEYS = {
    "id",
    "x",
    "y",
    "width",
    "height",
    "angle",
    "flip",
    "auto_width",
    "auto_height",
    "lock_aspect",
    "description",
    "style",
    "fill",
    "stroke",
    "opacity",
    "shadow",
    "reflection",
}


def decode_common(
    payload: dict, ctx: DecodeCtx, out: dict, cls, skip: set[str] = frozenset()
) -> None:
    """Writes geometry, decoration and long-tail fields of ``payload`` into ``out``."""
    from . import values as V

    for k, v in payload.items():
        if k in skip or k in ("preset_identifier", "identifier"):
            continue
        if k == "geometry":
            out.update(V.decode_geometry(v))
        elif k == "aspect_ratio_locked":
            default = cls.model_fields[k].default if cls is not None else None
            if v != default:
                out["lock_aspect"] = v
        elif k == "fill":
            out["fill"] = V.decode_fill(v, lambda r: ctx.media(r, "images"))
        elif k == "stroke":
            out["stroke"] = V.decode_stroke(v)
        elif k == "shadow":
            out["shadow"] = V.decode_shadow(v)
        elif k == "reflection":
            out["reflection"] = V.decode_reflection(v)
        elif k == "opacity":
            out["opacity"] = V.num(v)
        else:
            out[k] = V.num(V.strip(v))


def encode_common(
    obj: dict, ctx: EncodeCtx, payload: dict, cls, skip: set[str] = frozenset(), where: str = ""
) -> None:
    """Inverse of ``decode_common`` for every key not in ``skip``."""
    from . import values as V

    geo = {k: obj[k] for k in V.GEOMETRY_KEYS if k in obj}
    if geo:
        try:
            payload["geometry"] = V.encode_geometry(geo)
        except FmtError as e:
            raise FmtError(f"{where}: {e}") from None
    media = lambda p: ctx.media(p, where)  # noqa: E731
    for k, v in obj.items():
        if k in skip or k in V.GEOMETRY_KEYS or k == "style":
            continue
        try:
            if k == "id":
                payload["identifier"] = str(v)
            elif k == "lock_aspect":
                payload["aspect_ratio_locked"] = bool(v)
            elif k == "fill":
                payload["fill"] = V.encode_fill(v, ctx.palette, media)
            elif k == "stroke":
                payload["stroke"] = V.encode_stroke(v, ctx.palette)
            elif k == "shadow":
                payload["shadow"] = V.encode_shadow(v, ctx.palette)
            elif k == "reflection":
                payload["reflection"] = V.encode_reflection(v)
            elif k == "opacity":
                payload["opacity"] = V.encode_opacity(v)
            elif cls is not None and k in cls.model_fields and k != "preset_identifier":
                payload[k] = v
            else:
                raise FmtError(f"unknown key {k!r}")
        except FmtError as e:
            if where and str(e).startswith(where):
                raise
            raise FmtError(f"{where}: {e}") from None
