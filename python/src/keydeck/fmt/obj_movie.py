"""Movies and animated GIFs.

``{movie: PATH, poster: PATH, poster_time, loop: none|repeating|back_and_forth, start,
end, volume, across_slides, x, y, width, height, angle, flip, stroke, shadow,
reflection, opacity, description, title, caption, style, ...}``. Times are in seconds.
Import writes movie files and posters into ``media/``.

Defaults follow what Keynote writes when a file is dragged in. A GIF loops
(``repeating``), any other movie plays once (``none``); playback starts at 0
(``start: null`` means the start time is not set at all); volume is 1.

Without ``width`` and ``height`` a movie takes its natural size (at most 60% of the
slide width, the other side from the aspect ratio) centred on the slide. When the
natural size cannot be read (a video without a poster) and no geometry key is given,
the geometry is left out and Keynote places the movie.

An ``image:`` that names an animated GIF is written as a movie (``image_as_movie``),
because Keynote drops an image whose resource has more than one frame.
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import Movie, PlaybackOptions

from ..gif import gif_frames, is_animated_gif  # noqa: F401  (re-exported)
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
from .values import FmtError, is_num, need_num, num, strip

# Model fields that YAML spells another way (or that would bypass x, y, width, height).
RAW_FIELDS = {"resource", "poster_image", "playback_options", "geometry", "aspect_ratio_locked"}
MOVIE_FIELDS = set(Movie.model_fields) - {"preset_identifier", "identifier"} - RAW_FIELDS
LOOPS = ("none", "repeating", "back_and_forth")
PLAYBACK_KEYS = {"loop", "start", "end", "volume", "across_slides"}
PLAYBACK_FIELDS = set(PlaybackOptions.model_fields) - {"preset_identifier"}
GEO_KEYS = {"x", "y", "width", "height"}


def clean(v: Any) -> Any:
    """A float as YAML shows it, with float32 noise from Keynote rounded away."""
    v = float(v)
    r = round(v, 4)
    return num(r if abs(r - v) <= 1e-6 else v)


def need_bool(v: Any, what: str) -> bool:
    if not isinstance(v, bool):
        raise FmtError(f"{what} must be true or false, not {v!r}")
    return v


def default_loop(path: str) -> str:
    """Keynote loops a GIF it places and plays any other movie once."""
    return "repeating" if str(path).lower().endswith(".gif") else "none"


# --- playback ---------------------------------------------------------------------------


def decode_playback(pj: dict | None, out: dict, loop_default: str = "none") -> None:
    pj = strip(pj or {})
    loop = pj.get("loop_option", "none")
    if loop != loop_default:
        out["loop"] = loop
    if pj.get("start_time") is None:
        out["start"] = None
    else:
        start = _decode_duration(pj["start_time"])
        if start != 0:
            out["start"] = start
    for k, v in pj.items():
        if k in ("loop_option", "start_time"):
            continue
        if k == "end_time":
            if v is not None:
                out["end"] = _decode_duration(v)
        elif k == "volume":
            if v != 1:
                out["volume"] = clean(v)
        elif k == "plays_across_slides":
            if v:
                out["across_slides"] = True
        else:
            out.setdefault("playback", {})[k] = v


def encode_playback(obj: dict, where: str, loop_default: str = "none") -> dict:
    raw = obj.get("playback") or {}
    if not isinstance(raw, dict):
        raise FmtError(f"{where}: playback must be a mapping")
    bad = set(raw) - PLAYBACK_FIELDS
    if bad:
        raise FmtError(f"{where}: playback has unknown keys {sorted(bad)}")
    pj: dict[str, Any] = dict(raw)
    loop = obj.get("loop", loop_default)
    if loop not in LOOPS:
        raise FmtError(f"{where}: loop must be none, repeating or back_and_forth, not {loop!r}")
    if loop != "none":
        pj["loop_option"] = loop
    elif "loop" in obj:
        pj["loop_option"] = "none"
    start = obj.get("start", 0)
    if start is not None:
        pj["start_time"] = _encode_duration(start, f"{where}: start")
    if obj.get("end") is not None:
        pj["end_time"] = _encode_duration(obj["end"], f"{where}: end")
    if "volume" in obj:
        v = need_num(obj["volume"], f"{where}: volume")
        if not 0 <= v <= 1:
            raise FmtError(f"{where}: volume must be between 0 and 1, not {obj['volume']!r}")
        pj["volume"] = v
    if "across_slides" in obj:
        pj["plays_across_slides"] = need_bool(obj["across_slides"], f"{where}: across_slides")
    return pj


def _decode_duration(dj: Any) -> Any:
    if isinstance(dj, dict) and set(dj) == {"seconds"} and is_num(dj["seconds"]):
        return clean(dj["seconds"])
    return {"duration": dj}


def _encode_duration(v: Any, what: str) -> dict:
    if isinstance(v, dict) and set(v) == {"duration"}:
        return v["duration"]
    return {"seconds": need_num(v, what)}


# --- geometry ---------------------------------------------------------------------------


def natural_rect(obj: dict, nat: tuple[float, float], slide: tuple[float, float]) -> dict:
    """``obj`` with a missing size from the natural size ``nat`` (at most 60% of the
    slide width; one given side sets the other by the aspect ratio) and a missing
    position centred on the slide."""
    W, H = slide
    nw, nh = nat
    if obj.get("width") and obj.get("height"):
        w, h = float(obj["width"]), float(obj["height"])
    elif obj.get("width"):
        w = float(obj["width"])
        h = w * nh / nw
    elif obj.get("height"):
        h = float(obj["height"])
        w = h * nw / nh
    else:
        w = min(nw, W * 0.6)
        h = w * nh / nw
    return {"x": (W - w) / 2, "y": (H - h) / 2, **obj, "width": w, "height": h}


def _natural(paths: list[str], ctx: EncodeCtx, where: str) -> tuple[float, float] | None:
    if ctx.image_size is None:
        return None
    for p in paths:
        try:
            return ctx.image_size(p, where)
        except Exception:
            continue
    return None


def _with_geometry(obj: dict, path: str, ctx: EncodeCtx, where: str) -> dict:
    if set(obj) >= GEO_KEYS:
        return obj
    paths = [path] + ([str(obj["poster"])] if obj.get("poster") is not None else [])
    nat = _natural(paths, ctx, where)
    if nat is not None:
        return natural_rect(obj, nat, ctx.slide_size)
    if not GEO_KEYS & set(obj):
        return obj  # Keynote places it at its natural size
    if obj.get("width") and obj.get("height"):
        W, H = ctx.slide_size
        w, h = float(obj["width"]), float(obj["height"])
        return {"x": (W - w) / 2, "y": (H - h) / 2, **obj}
    raise FmtError(f"{where}: give width and height for {path} (its size cannot be read)")


# --- codec ------------------------------------------------------------------------------


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    path = ctx.media(payload["resource"], "media")
    out: dict[str, Any] = {"movie": path}
    if payload.get("poster_image") is not None:
        out["poster"] = ctx.media(payload["poster_image"], "media")
    if "poster_time" in payload:
        pt = _decode_duration(payload["poster_time"])
        if pt != 0:
            out["poster_time"] = pt
    style_out: dict[str, Any] = {}
    object_style(payload, "movie", ctx.index, style_out)
    skip = {"resource", "poster_image", "poster_time", "playback_options"}
    decode_common(payload, ctx, out, Movie, skip=skip)
    decode_playback(payload.get("playback_options"), out, default_loop(path))
    out.update(style_out)
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    payload: dict[str, Any] = {}
    root = style_root(obj, "movie", ctx.index)
    if root is not None:
        payload["preset_identifier"] = root
    path = str(obj["movie"])
    payload["resource"] = ctx.media(path, where)
    if obj.get("poster") is not None:
        payload["poster_image"] = ctx.media(str(obj["poster"]), where)
    if obj.get("poster_time") is not None:
        payload["poster_time"] = _encode_duration(obj["poster_time"], f"{where}: poster_time")
    payload["playback_options"] = encode_playback(obj, where, default_loop(path))
    obj = _with_geometry(obj, path, ctx, where)
    skip = {"movie", "poster", "poster_time", "playback"} | PLAYBACK_KEYS
    encode_common(obj, ctx, payload, Movie, skip=skip, where=where)
    return payload


# Keys an image mapping may keep when it is written as a movie.
_IMAGE_TO_MOVIE = (COMMON_KEYS - {"fill"}) | {"title", "caption", "title_is_positioned_on_top"}


def image_as_movie(obj: dict, ctx: EncodeCtx, where: str) -> dict | None:
    """The movie mapping for an ``image:`` that names an animated GIF, else None."""
    read = getattr(ctx, "read", None)
    if read is None or not isinstance(obj.get("image"), str):
        return None
    if not str(obj["image"]).lower().endswith(".gif"):
        return None
    try:
        data = read(obj["image"], where)
    except Exception:
        return None  # the image codec reports the missing file
    if not is_animated_gif(data):
        return None
    extra = set(obj) - _IMAGE_TO_MOVIE - {"image"}
    if extra:
        raise FmtError(
            f"{where}: {obj['image']} is an animated GIF, which Keynote places as a movie, "
            f"and a movie has no {', '.join(sorted(extra))} (write it as movie:)"
        )
    return {"movie": obj["image"], **{k: v for k, v in obj.items() if k != "image"}}


def _keys(kind: str) -> set[str]:
    return (COMMON_KEYS - {"fill"}) | MOVIE_FIELDS | PLAYBACK_KEYS | {"movie", "poster", "playback"}


CODEC = Codec(case="movie", kinds=("movie",), decode=_decode, encode=_encode, keys=_keys)
