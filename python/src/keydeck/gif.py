"""GIF frame counting without dependencies (Keynote places an animated GIF as a movie)."""

from __future__ import annotations


def _blocks_end(data: bytes, i: int) -> int:
    """Index after a run of data sub-blocks starting at ``i``; -1 when truncated."""
    while i < len(data):
        n = data[i]
        if n == 0:
            return i + 1
        i += n + 1
    return -1


def gif_frames(data: bytes, stop: int = 2) -> int:
    """Number of complete frames in GIF bytes (counting stops at ``stop``); 0 when not
    a GIF. A frame counts only once its image data terminator is found, as ImageIO does."""
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        return 0
    i = 13
    if data[10] & 0x80:
        i += 3 * (2 << (data[10] & 7))
    frames = 0
    while 0 <= i < len(data) and frames < stop:
        b = data[i]
        if b == 0x3B:  # trailer
            break
        if b == 0x21:  # extension: label, then sub-blocks
            i = _blocks_end(data, i + 2)
        elif b == 0x2C:  # image descriptor
            if i + 10 > len(data):
                break
            flags = data[i + 9]
            i += 10
            if flags & 0x80:
                i += 3 * (2 << (flags & 7))
            i = _blocks_end(data, i + 1)  # LZW minimum code size, then data
            if i < 0:
                break
            frames += 1
        else:
            break
    return frames


def is_animated_gif(data: bytes) -> bool:
    return gif_frames(data) > 1
