"""Audio.

``{audio: PATH, x, y, width, height, loop, start, end, volume, across_slides, recorded,
description, style}``. Keynote shows audio as a fixed-size icon and uses only the
position; the stored size is kept as it is and defaults to 64 x 64 when ``x`` and
``y`` are given without it. Without any of them Keynote places the audio itself.
``recorded: true`` marks audio recorded in Keynote. Playback keys and defaults are
the movie ones (audio plays once by default).
"""

from __future__ import annotations

from typing import Any

from creator_studio_doc_format.core import Audio

from .obj_movie import PLAYBACK_KEYS, decode_playback, encode_playback, need_bool
from .objects import (
    Codec,
    DecodeCtx,
    EncodeCtx,
    decode_common,
    encode_common,
    object_style,
    style_root,
)
from .values import GEOMETRY_KEYS, FmtError

AUDIO_KEYS = {"id", "lock_aspect", "description", "recorded", "playback", "style"}
AUDIO_KEYS |= set(GEOMETRY_KEYS)
ICON_SIZE = 64.0


def _decode(payload: dict, ctx: DecodeCtx) -> dict:
    out: dict[str, Any] = {"audio": ctx.media(payload["resource"], "media")}
    style_out: dict[str, Any] = {}
    object_style(payload, "audio", ctx.index, style_out)
    skip = {"resource", "playback_options", "native_audio_recording"}
    decode_common(payload, ctx, out, Audio, skip=skip)
    if payload.get("native_audio_recording"):
        out["recorded"] = True
    decode_playback(payload.get("playback_options"), out)
    out.update(style_out)
    return out


def _encode(kind: str, obj: dict, ctx: EncodeCtx, where: str) -> dict:
    payload: dict[str, Any] = {}
    root = style_root(obj, "audio", ctx.index)
    if root is not None:
        payload["preset_identifier"] = root
    payload["resource"] = ctx.media(str(obj["audio"]), where)
    payload["playback_options"] = encode_playback(obj, where)
    if "recorded" in obj:
        payload["native_audio_recording"] = need_bool(obj["recorded"], f"{where}: recorded")
    if set(GEOMETRY_KEYS) & set(obj):
        if "x" not in obj or "y" not in obj:
            raise FmtError(f"{where}: audio needs both x and y")
        obj = {"width": ICON_SIZE, "height": ICON_SIZE, **obj}
    skip = {"audio", "recorded", "playback"} | PLAYBACK_KEYS
    encode_common(obj, ctx, payload, Audio, skip=skip, where=where)
    return payload


def _keys(kind: str) -> set[str]:
    return AUDIO_KEYS | PLAYBACK_KEYS | {"audio"}


CODEC = Codec(case="audio", kinds=("audio",), decode=_decode, encode=_encode, keys=_keys)
