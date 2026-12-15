"""Sync for exact decks: fold what AppleScript reads into the existing deck.yaml.

AppleScript sees only part of a slide: its layout name, title and body text and whether
they show, the presenter notes, the skipped flag, the images (position, size, file,
description) and the text of free text boxes and shapes (position, size). Everything
else in an exact deck.yaml (styles, rich text runs, shapes, groups, tables, placeholder
details, order) is invisible to it, so the merge starts from the previous YAML and
changes only what it read differently.

- Slides are paired by position when the count is unchanged, else by (layout, title).
  A slide only in Keynote is added with what sync can read; a slide only in deck.yaml
  is dropped.
- A changed layout replaces the slide's placeholder details with the plain title and
  body read from Keynote.
- Title and body change only when their plain text changed (rich text then becomes
  plain text) or when they were shown or hidden.
- Images and equations are matched by file or equation id, nearest position first.
  Text boxes and shapes are matched by their plain text, then a text box whose text
  changed is matched by an unchanged position. Matched objects take the position and
  size read from Keynote when they moved by more than a rounding step; their other
  keys stay. Rotated objects and the height of auto-height boxes are left as they are.
- An image or text box that Keynote no longer has is removed. Shapes, groups, tables,
  lines, movies and every other kind AppleScript cannot list are always kept.
- Objects only in Keynote are appended as plain objects (on top, as Keynote puts new
  objects), except text equal to a placeholder's text, which belongs to that
  placeholder.
"""

from __future__ import annotations

import copy
import difflib
import math
from typing import Any

from . import deckyaml

TOL = 1.0  # AppleScript geometry is whole points


def norm(s: str) -> str:
    """Plain text compared without object replacement characters and indentation."""
    s = (s or "").replace("￼", "").replace(" ", "\n").replace("\r", "\n")
    return "\n".join(line.strip("\t ").rstrip() for line in s.split("\n")).strip("\n")


def plain(v: Any) -> str:
    """Plain text of a deck.yaml text value (string, paragraphs, body list, mapping)."""
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, str | int | float):
        return str(v)
    if isinstance(v, dict):
        if v.get("hidden") or v.get("removed"):
            return ""
        if "runs" in v:
            return "".join(plain(r) for r in v["runs"] or [] if not _is_inline(r))
        return plain(v.get("text"))
    if isinstance(v, list):
        return "\n".join(plain(x) for x in v)
    return ""


def _is_inline(r: Any) -> bool:
    return isinstance(r, dict) and "text" not in r


def _shown(v: Any) -> bool:
    return not (isinstance(v, dict) and (v.get("hidden") or v.get("removed")))


def merge(prev: dict, read: list[dict]) -> tuple[dict, list[str]]:
    """Returns the new deck.yaml data and notes about what changed in a lossy way.

    ``read`` holds one mapping per Keynote slide: layout, title, title_showing, body,
    body_showing, notes, skipped and objects (plain image, equation and text objects
    with x, y, width and height)."""
    notes: list[str] = []
    out = {k: copy.deepcopy(v) for k, v in prev.items() if k != "slides"}
    old = prev.get("slides") or []
    slides: list[dict] = []
    for a, b in _pair(old, read):
        if a is None:
            slides.append(_new_slide(read[b]))
        elif b is not None:
            slides.append(_merge_slide(old[a], read[b], notes, b + 1))
    out["slides"] = slides
    return out, notes


def _key(layout: str, title: str) -> tuple[str, str]:
    return (layout.split("#")[0], norm(title))


def _pair(old: list[dict], read: list[dict]) -> list[tuple[int | None, int | None]]:
    if len(old) == len(read):
        return [(i, i) for i in range(len(old))]
    ka = [_key(str(s.get("layout", "")), plain(s.get("title"))) for s in old]
    kb = [_key(r["layout"], r["title"] if r["title_showing"] else "") for r in read]
    pairs: list[tuple[int | None, int | None]] = []
    sm = difflib.SequenceMatcher(None, ka, kb, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
            pairs += list(zip(range(i1, i2), range(j1, j2), strict=True))
        else:
            pairs += [(i, None) for i in range(i1, i2)]
            pairs += [(None, j) for j in range(j1, j2)]
    return pairs


def _new_slide(r: dict) -> dict:
    s: dict[str, Any] = {"layout": r["layout"]}
    if r["title_showing"] and r["title"]:
        s["title"] = r["title"]
    if r["body_showing"] and r["body"]:
        s["body"] = deckyaml.body_from_text(r["body"])
    if r["notes"]:
        s["notes"] = r["notes"]
    if r["skipped"]:
        s["skipped"] = True
    if r["objects"]:
        s["objects"] = [dict(o) for o in r["objects"]]
    return s


def _merge_slide(p: dict, r: dict, notes: list[str], n: int) -> dict:
    s = copy.deepcopy(p)
    if str(p.get("layout", "")).split("#")[0] != r["layout"]:
        for k in ("order", "placeholders", "slide_number", "title", "body", "subtitle"):
            s.pop(k, None)
        s["layout"] = r["layout"]
        if r["title_showing"] and r["title"]:
            s["title"] = r["title"]
        if r["body_showing"] and r["body"]:
            s["body"] = deckyaml.body_from_text(r["body"])
        notes.append(f"slide {n}: layout changed in Keynote; placeholder styling reset")
    else:
        _merge_placeholder(s, "title", r["title"], r["title_showing"], notes, n)
        _merge_placeholder(s, "body", r["body"], r["body_showing"], notes, n)
    if norm(r["notes"]) != norm(p.get("notes") or ""):
        if r["notes"]:
            s["notes"] = r["notes"]
        elif p.get("notes"):
            s.pop("notes")
    if r["skipped"]:
        s["skipped"] = True
    else:
        s.pop("skipped", None)
    _merge_objects(s, r["objects"], _placeholder_texts(s), notes, n)
    return s


def _merge_placeholder(s: dict, key: str, text: str, showing: bool, notes, n: int) -> None:
    v = s.get(key)
    was_shown = key in s and _shown(v) and bool(norm(plain(v)))
    if not showing:
        if was_shown:
            s[key] = {**v, "hidden": True} if isinstance(v, dict) else {"hidden": True}
        return
    if norm(text) == norm(plain(v)) and _shown(v):
        return
    new: Any = text if key == "title" else deckyaml.body_from_text(text)
    if isinstance(v, dict):
        rest = {k: x for k, x in v.items() if k not in ("hidden", "removed", "text")}
        if "text" in v and norm(text) != norm(plain(v.get("text"))):
            notes.append(f"slide {n}: {key} text changed in Keynote; its runs became plain text")
        s[key] = {**rest, "text": text} if "text" in v or text else rest
        if not s[key]:
            s.pop(key)
    else:
        s[key] = new


def _placeholder_texts(s: dict) -> set[str]:
    vals = [s.get("subtitle"), *(s.get("placeholders") or {}).values()]
    return {norm(plain(v)) for v in vals if norm(plain(v))}


def _media_key(o: dict) -> tuple[str, str] | None:
    if "image" in o and isinstance(o["image"], str):
        return ("image", o["image"])
    if "equation" in o:
        return ("equation", str(o["equation"]))
    return None


def _dist(o: dict, r: dict) -> float:
    return math.hypot(float(o.get("x", 0)) - r["x"], float(o.get("y", 0)) - r["y"])


def _merge_objects(s: dict, read: list[dict], ph_texts: set[str], notes, n: int) -> None:
    objs: list[dict] = s.get("objects") or []
    match: dict[int, int] = {}  # read index -> prev index
    used: set[int] = set()
    # Images and equations: an object still where deck.yaml has it first (same file,
    # then any image, since AppleScript reports only a file name, which several images
    # can share), then by file or id, nearest first.
    for same_file in (True, False):
        for j, r in enumerate(read):
            k = _media_key(r)
            if j in match or k is None:
                continue
            for i, o in enumerate(objs):
                if i in used or _media_key(o) is None or not _same_place(o, r):
                    continue
                if (_media_key(o) == k) if same_file else ("image" in o and "image" in r):
                    match[j] = i
                    used.add(i)
                    break
    for j, r in enumerate(read):
        k = _media_key(r)
        if j in match or k is None:
            continue
        cands = [i for i, o in enumerate(objs) if i not in used and _media_key(o) == k]
        if cands:
            i = min(cands, key=lambda i: _dist(objs[i], r))
            match[j] = i
            used.add(i)
    # Text by equal plain text, nearest first.
    texts = {i: norm(plain(o.get("text"))) for i, o in enumerate(objs) if "text" in o}
    for j, r in enumerate(read):
        if "text" not in r or j in match:
            continue
        t = norm(r["text"])
        cands = [i for i, x in texts.items() if i not in used and x == t]
        if cands:
            i = min(cands, key=lambda i: _dist(objs[i], r))
            match[j] = i
            used.add(i)
    # Edited text: an unmatched text box at the same place.
    for j, r in enumerate(read):
        if "text" not in r or j in match:
            continue
        cands = [
            i for i in texts if i not in used and _is_textbox(objs[i]) and _dist(objs[i], r) <= TOL
        ]
        if cands:
            i = cands[0]
            match[j] = i
            used.add(i)
            objs[i]["text"] = r["text"]
            notes.append(f"slide {n}: text of object {i + 1} changed in Keynote; now plain text")
    for j, i in match.items():
        _update_geometry(objs[i], read[j])
    # Objects AppleScript lists but no longer finds were deleted in Keynote.
    seen_text = {norm(r["text"]) for r in read if "text" in r}
    keep: list[int] = []
    for i, o in enumerate(objs):
        if i in used or not _deletable(o, texts.get(i, ""), seen_text):
            keep.append(i)
    added = [
        dict(r)
        for j, r in enumerate(read)
        if j not in match and not ("text" in r and norm(r["text"]) in ph_texts)
    ]
    renum = {i + 1: k + 1 for k, i in enumerate(keep)}
    new_objs = [objs[i] for i in keep] + added
    if "order" in s:
        s["order"] = [
            renum[t] if isinstance(t, int) and not isinstance(t, bool) else t
            for t in s["order"]
            if not (isinstance(t, int) and not isinstance(t, bool)) or t in renum
        ]
    if new_objs:
        s["objects"] = new_objs
    else:
        s.pop("objects", None)


_OTHER_KINDS = ("image", "equation", "shape", "group", "table", "line", "movie", "audio")


def _is_textbox(o: dict) -> bool:
    return "text" in o and not any(k in o for k in _OTHER_KINDS)


def _deletable(o: dict, text: str, seen_text: set[str]) -> bool:
    if _media_key(o) is not None:
        return True
    if _is_textbox(o):
        # Empty boxes and repeated text are not listed by AppleScript.
        return bool(text) and text not in seen_text
    return False


def _round(v: float) -> int:
    """AppleScript reports geometry rounded half up to whole points."""
    return math.floor(float(v) + 0.5)


def moved(yaml_value: Any, read_value: Any) -> bool:
    """True when Keynote's whole-point value disagrees with the YAML value by a point
    or more after the same rounding."""
    return abs(_round(yaml_value) - float(read_value)) >= 1


def _same_place(o: dict, r: dict) -> bool:
    keys = ("x", "y") if "equation" in o else ("x", "y", "width", "height")
    return all(k in o and r.get(k) is not None and not moved(o[k], r[k]) for k in keys)


def _update_geometry(o: dict, r: dict) -> None:
    if o.get("angle"):
        return
    keys = ["x", "y"] if "equation" in o else ["x", "y", "width", "height"]
    if o.get("auto_height"):
        keys = [k for k in keys if k != "height"]
    if o.get("auto_width"):
        keys = [k for k in keys if k != "width"]
    for k in keys:
        v = r.get(k)
        if v is None:
            continue
        if k in o:
            if moved(o[k], v):
                o[k] = v
        elif k in ("x", "y") and moved(0, v):
            o[k] = v
