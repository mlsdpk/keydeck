"""All Keynote automation. The only module that talks to Keynote.

Every script is a fixed AppleScript source passed to ``osascript -`` on stdin. User
data travels only as argv, and results come back as JSON built with
NSJSONSerialization. Keynote is addressed by bundle id ``com.apple.Keynote`` and never
by name, so an older Keynote installed alongside is never launched.

Keynote constraints the code works around:
- JXA fails with "Can't convert types" (-1700) on ``iWork item`` specifiers and on
  ``make new image`` with properties, so every script is AppleScript.
- Every Apple event costs about 50 ms, so reads fetch one property for the whole
  document at a time, and geometry is read only when it is needed.
- ``make new image at before ...`` ignores the position: new images always go on top
  of the z-order. ``move`` of an image fails and can drop it.
- An image ``description`` round-trips at least 16k characters unchanged, so it holds
  the full equation source.
- ``properties of`` an image or shape fails, so single properties are read instead.
- Leading tabs in body text insert literal tabs, and indent levels are not scriptable,
  so live slide commands write flat bullets. Only ``build`` (through .keyx) nests.
- ``every text item`` also lists the title and body placeholders, so read_document
  skips text items equal to the title or body text.
- AppleScript case-folds record keys to the first spelling of the identifier in a
  script, so _json lower-cases every key.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .deck import KeydeckError

BUNDLE_ID = "com.apple.Keynote"

PERMISSION_MSG = (
    "keydeck is not allowed to control Keynote. Allow it in System Settings > "
    "Privacy & Security > Automation."
)


class KeynoteError(KeydeckError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


PRELUDE = r"""
use AppleScript version "2.4"
use framework "Foundation"
use scripting additions

on toJSON(v)
	set {d, e} to current application's NSJSONSerialization's dataWithJSONObject:v options:0 |error|:(reference)
	if d is missing value then error "keydeck: JSON encoding failed" number 1009
	return (current application's NSString's alloc()'s initWithData:d encoding:4) as text
end toJSON

on docPath(d)
	tell application id "com.apple.Keynote"
		try
			return POSIX path of ((file of d) as alias)
		end try
	end tell
	return missing value
end docPath

on findDoc(i)
	-- Documents are addressed by Keynote's document id. Python matches file paths
	-- (os.path.samefile), which handles case and Unicode normalisation differences.
	tell application id "com.apple.Keynote"
		try
			set d to document id i
			get name of d
			return d
		end try
	end tell
	error "Document is no longer open in Keynote" number 1001
end findDoc

on nz(v)
	if v is missing value then return ""
	return v
end nz
"""


def _run(body: str, *args: str, timeout: float = 120) -> str:
    src = PRELUDE + body
    try:
        r = subprocess.run(
            ["osascript", "-", *[str(a) for a in args]],
            input=src,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise KeynoteError(f"Keynote did not answer within {timeout:g} s") from None
    except FileNotFoundError:
        raise KeynoteError("osascript not found; driving Keynote needs macOS") from None
    if r.returncode != 0:
        err = r.stderr.strip()
        m = re.search(r"\((-?\d+)\)\s*$", err)
        code = int(m.group(1)) if m else None
        if code == -1743 or "Not authorized to send Apple events" in err:
            raise KeynoteError(PERMISSION_MSG, -1743)
        msg = re.sub(r"^.*?execution error:\s*", "", err)
        msg = re.sub(r"\s*\(-?\d+\)\s*$", "", msg)
        raise KeynoteError(msg or "osascript failed", code)
    return r.stdout.rstrip("\n")


def _lower_keys(v):
    # AppleScript identifiers take the case of their first appearance in a script, so
    # a record key |w| can come back as "W" when a variable W exists.
    if isinstance(v, dict):
        return {k.lower(): _lower_keys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_lower_keys(x) for x in v]
    return v


def _json(body: str, *args: str, timeout: float = 120):
    out = _run(body, *args, timeout=timeout)
    return _lower_keys(json.loads(out)) if out else None


def _p(path: Path | str) -> str:
    return str(Path(path).resolve())


def is_running() -> bool:
    """Whether Keynote 16 is running, checked without launching it."""
    if shutil.which("osascript") is None:
        return False
    r = subprocess.run(
        ["osascript", "-e", f'application id "{BUNDLE_ID}" is running'],
        capture_output=True,
        text=True,
    )
    return r.stdout.strip() == "true"


def document_count() -> int:
    """Number of open Keynote documents; a harmless Automation permission probe."""
    out = _run('tell application id "com.apple.Keynote" to return count of documents')
    return int(out or 0)


_DOCS = r"""
on run argv
	set out to {}
	tell application id "com.apple.Keynote"
		repeat with dd in documents
			set end of out to {|name|:(name of dd), |path|:my docPath(contents of dd), |id|:(id of dd)}
		end repeat
	end tell
	return my toJSON(out)
end run
"""


def documents() -> list[dict]:
    if not is_running():
        return []
    return _json(_DOCS) or []


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        try:
            sa, sb = os.stat(a), os.stat(b)
            return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)
        except OSError:
            return False


def find_document(path: Path | str) -> dict | None:
    """The open document whose file is ``path`` (same file, not same string)."""
    p = str(path)
    for d in documents():
        if d.get("path") and _same(d["path"], p):
            return d
    return None


def is_open(path: Path | str) -> bool:
    return find_document(path) is not None


def _d(path: Path | str) -> str:
    """Keynote document id of the open document at ``path``."""
    d = find_document(path)
    if d is None:
        raise KeynoteError(f"Document is not open in Keynote: {path}", 1001)
    return d["id"]


_OPEN = r"""
on run argv
	set f to (POSIX file (item 1 of argv)) as alias
	tell application id "com.apple.Keynote"
		if (item 2 of argv) is "1" then activate
		set d to open f
		return my toJSON({|path|:my docPath(d), |width|:(width of d), |height|:(height of d)})
	end tell
end run
"""


def open_document(path: Path | str, activate: bool = True) -> dict:
    return _json(_OPEN, _p(path), "1" if activate else "0")


_IMPORT = r"""
on run argv
	set f to (POSIX file (item 1 of argv)) as alias
	set target to POSIX file (item 2 of argv)
	tell application id "com.apple.Keynote"
		set d to open f
		set did to id of d
		save d in target
	end tell
	set d to my findDoc(did)
	tell application id "com.apple.Keynote"
		set sk to item 3 of argv
		repeat with i from 1 to length of sk
			if character i of sk is "1" then set skipped of slide i of d to true
		end repeat
		if (count of characters of sk) > 0 and sk contains "1" then save d
		return my toJSON({|path|:my docPath(d), |width|:(width of d), |height|:(height of d), |slides|:(count of slides of d)})
	end tell
end run
"""


def import_keyx(keyx: Path, key_path: Path, skipped: list[bool]) -> dict:
    """Opens a .keyx in Keynote 16 and saves it as ``key_path`` (left open)."""
    sk = "".join("1" if s else "0" for s in skipped)
    key_path = Path(key_path)
    return _json(_IMPORT, _p(keyx), str(key_path.parent.resolve() / key_path.name), sk)


_SAVE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote" to save d
	return "{}"
end run
"""


def save(path: Path | str) -> None:
    _run(_SAVE, _d(path))


_CLOSE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		if (item 2 of argv) is "1" then
			close d saving yes
		else
			close d saving no
		end if
	end tell
	return "{}"
end run
"""


def close(path: Path | str, saving: bool = False) -> None:
    """Closes one document by its file path. Only used on keydeck's own documents."""
    _run(_CLOSE, _d(path), "1" if saving else "0")


_READ = r"""
on hasFree(texts, tts, bts)
	repeat with i from 1 to count of texts
		set tt to item i of tts
		set bt to item i of bts
		repeat with t in item i of texts
			set t to contents of t
			if t is not missing value then
				if t is not "" and t is not (character id 65532) and t is not tt and t is not bt then return true
			end if
		end repeat
	end repeat
	return false
end hasFree

on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		-- One Apple event per property for the whole document; per-item reads are slow.
		set docW to width of d
		set docH to height of d
		set layoutNames to name of every slide layout of d
		set lns to name of base layout of every slide of d
		set tss to title showing of every slide of d
		set bss to body showing of every slide of d
		set sks to skipped of every slide of d
		set nts to presenter notes of every slide of d
		set tts to object text of default title item of every slide of d
		set bts to object text of default body item of every slide of d
		set ids to description of every image of every slide of d
		set ifs to file name of every image of every slide of d
		set tos to object text of every text item of every slide of d
		set sos to object text of every shape of every slide of d
		set ips to position of every image of every slide of d
	end tell
	-- Geometry is costly per item, so it is read only when needed: image sizes when
	-- some image is not an equation, text geometry when some item holds free text.
	set needImg to false
	repeat with sl in ids
		repeat with dv in sl
			set dv to contents of dv
			if dv is missing value then
				set needImg to true
			else if dv does not start with "texkey:" then
				set needImg to true
			end if
		end repeat
	end repeat
	set needTxt to my hasFree(tos, tts, bts)
	set needShp to my hasFree(sos, tts, bts)
	set {iws, ihs, tps, tws, ths, sps, sws, shs} to {{}, {}, {}, {}, {}, {}, {}, {}}
	tell application id "com.apple.Keynote"
		if needImg then
			set iws to width of every image of every slide of d
			set ihs to height of every image of every slide of d
		end if
		if needTxt then
			set tps to position of every text item of every slide of d
			set tws to width of every text item of every slide of d
			set ths to height of every text item of every slide of d
		end if
		if needShp then
			set sps to position of every shape of every slide of d
			set sws to width of every shape of every slide of d
			set shs to height of every shape of every slide of d
		end if
	end tell
	set r to {|width|:docW, |height|:docH, |layouts|:layoutNames, |layout|:lns, |title_showing|:tss, |body_showing|:bss, |skipped|:sks, |notes|:nts, |title|:tts, |body|:bts, |img_pos|:ips, |img_w|:iws, |img_h|:ihs, |img_desc|:ids, |img_file|:ifs, |txt_text|:tos, |txt_pos|:tps, |txt_w|:tws, |txt_h|:ths, |shp_text|:sos, |shp_pos|:sps, |shp_w|:sws, |shp_h|:shs}
	return my toJSON(r)
end run
"""


def read_document(path: Path | str) -> dict:
    """Batch read of every slide: layout, title, body, notes, skipped, images (x, y, w,
    h, desc, file) and free text boxes (text items and shapes whose text is not the
    title/body text). One Apple event per property for the whole document."""
    r = _json(_READ, _d(path), timeout=300)

    def nz(v):
        return "" if v is None else v

    slides = []
    for i, layout in enumerate(r["layout"]):
        title, body = _nl(nz(r["title"][i])), _nl(nz(r["body"][i]))
        n = len(r["img_pos"][i])
        ws = r["img_w"][i] if r["img_w"] else [None] * n
        hs = r["img_h"][i] if r["img_h"] else [None] * n
        imgs = [
            {"x": p[0], "y": p[1], "w": w, "h": h, "desc": _nl(nz(d)), "file": nz(f)}
            for p, w, h, d, f in zip(
                r["img_pos"][i], ws, hs, r["img_desc"][i], r["img_file"][i], strict=False
            )
        ]
        # "every text item" also lists the title and body placeholders, and text boxes
        # created through .keyx are shapes. Keep free text, once each.
        seen = {title, body, "", "\ufffc"}
        texts = []
        for kind in ("txt", "shp"):
            if not r[f"{kind}_pos"]:
                continue  # no free text of this kind anywhere: geometry not read
            for t, p, w, h in zip(
                r[f"{kind}_text"][i],
                r[f"{kind}_pos"][i],
                r[f"{kind}_w"][i],
                r[f"{kind}_h"][i],
                strict=False,
            ):
                t = _nl(nz(t))
                if t in seen:
                    continue
                seen.add(t)
                texts.append({"x": p[0], "y": p[1], "w": w, "h": h, "text": t})
        slides.append(
            {
                "layout": nz(layout),
                "title_showing": r["title_showing"][i],
                "body_showing": r["body_showing"][i],
                "title": title,
                "body": body,
                "notes": _nl(nz(r["notes"][i])),
                "skipped": r["skipped"][i],
                "images": imgs,
                "texts": texts,
            }
        )
    return {"width": r["width"], "height": r["height"], "layouts": r["layouts"], "slides": slides}


def _nl(s):
    return s.replace("\r\n", "\n").replace("\r", "\n") if isinstance(s, str) else s


_LAYOUTS = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		return my toJSON({|layouts|:(name of every slide layout of d), |slides|:(count of slides of d), |width|:(width of d), |height|:(height of d), |skipped|:(skipped of every slide of d)})
	end tell
end run
"""


def layouts(path: Path | str) -> dict:
    """Slide count, layout names of the theme and per-slide layout and skipped state."""
    return _json(_LAYOUTS, _d(path))


_SELECTION = r"""
on run argv
	set p to item 1 of argv
	tell application id "com.apple.Keynote"
		if (count of documents) = 0 then error "No document is open in Keynote." number 1002
		if p is "" then
			set d to front document
		else
			set d to my findDoc(p)
		end if
		set cs to current slide of d
		set sn to slide number of cs
		set sel to selection of d
		set ims to every image of cs
		set itemsOut to {}
		repeat with x in sel
			set c to class of x
			if c is image then
				set idx to 0
				repeat with i from 1 to count of ims
					if item i of ims = contents of x then
						set idx to i
						exit repeat
					end if
				end repeat
				set pp to position of x
				set end of itemsOut to {|kind|:"image", |index|:idx, |x|:(item 1 of pp), |y|:(item 2 of pp), |w|:(width of x), |h|:(height of x), |desc|:my nz(description of x), |file|:my nz(file name of x), |rot|:(rotation of x), |opacity|:(opacity of x), |locked|:(locked of x)}
			else
				set end of itemsOut to {|kind|:(c as text)}
			end if
		end repeat
		-- first line of every image description in the document, for duplicate counts
		set tags to {}
		set allDescs to description of every image of every slide of d
		repeat with sl in allDescs
			repeat with ds in sl
				set dv to contents of ds
				if dv is not missing value and dv starts with "texkey:" then
					set end of tags to paragraph 1 of dv
				end if
			end repeat
		end repeat
		return my toJSON({|document|:my docPath(d), |slide|:sn, |items|:itemsOut, |tags|:tags, |width|:(width of d), |height|:(height of d)})
	end tell
end run
"""


def selection(path: Path | str | None) -> dict:
    """Selection of the document at ``path`` (front document when None)."""
    data = _json(_SELECTION, _d(path) if path else "")
    for it in data["items"]:
        if "desc" in it:
            it["desc"] = _nl(it["desc"])
    return data


_IMAGE_AT = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		set s to slide ((item 2 of argv) as integer) of d
		set x to image ((item 3 of argv) as integer) of s
		set pp to position of x
		return my toJSON({|x|:(item 1 of pp), |y|:(item 2 of pp), |w|:(width of x), |h|:(height of x), |desc|:my nz(description of x), |file|:my nz(file name of x), |rot|:(rotation of x), |opacity|:(opacity of x), |locked|:(locked of x), |count|:(count of images of s)})
	end tell
end run
"""


def image_at(path: Path | str, slide: int, index: int) -> dict:
    d = _json(_IMAGE_AT, _d(path), str(slide), str(index))
    d["desc"] = _nl(d["desc"])
    return d


_PLACE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	set sn to (item 2 of argv) as integer
	set f to (POSIX file (item 3 of argv)) as alias
	set px to (item 4 of argv) as real
	set py to (item 5 of argv) as real
	set pw to (item 6 of argv) as real
	set ph to (item 7 of argv) as real
	set desc to item 8 of argv
	set oldIdx to (item 9 of argv) as integer
	set rot to (item 10 of argv) as integer
	set op to (item 11 of argv) as integer
	set lk to (item 12 of argv) is "1"
	set doSelect to (item 13 of argv) is "1"
	tell application id "com.apple.Keynote"
		set s to slide sn of d
		-- Every scripting command is a separate undo step in Keynote. Delete the old image
		-- first and create the new one with its geometry and description in one command,
		-- so one Undo removes the new image and a second brings the old one back, with no
		-- half-placed image in between.
		if oldIdx > 0 then
			if locked of image oldIdx of s then set locked of image oldIdx of s to false
			delete image oldIdx of s
		end if
		if rot is 0 then
			tell s to make new image with properties {file:f, width:(round pw), height:(round ph), position:{(round px), (round py)}, opacity:op, description:desc}
			set newIdx to count of images of s
		else
			-- rotation set at creation moves the image, so place it in separate steps
			tell s to make new image with properties {file:f, width:(round pw), height:(round ph), opacity:op, description:desc}
			set newIdx to count of images of s
			set rotation of image newIdx of s to rot
			set position of image newIdx of s to {(round px), (round py)}
		end if
		set x to image newIdx of s
		if lk then set locked of x to true
		if doSelect then
			set current slide of d to s
			set selection of d to {x}
		end if
		set pp to position of x
		return my toJSON({|slide|:sn, |index|:newIdx, |x|:(item 1 of pp), |y|:(item 2 of pp), |w|:(width of x), |h|:(height of x)})
	end tell
end run
"""


def place_image(
    path: Path | str,
    slide: int,
    file: Path,
    x: float,
    y: float,
    w: float,
    h: float,
    description: str = "",
    replace_index: int = 0,
    rotation: int = 0,
    opacity: int = 100,
    locked: bool = False,
    select: bool = False,
) -> dict:
    """Adds an image on top of the z-order. When ``replace_index`` > 0, the image at that
    index is deleted first, so the replacement takes two undo steps in Keynote. Geometry
    is rounded to integer points."""
    return _json(
        _PLACE,
        _d(path),
        str(slide),
        str(Path(file).resolve()),
        f"{x:.3f}",
        f"{y:.3f}",
        f"{w:.3f}",
        f"{h:.3f}",
        description,
        str(replace_index),
        str(int(rotation)),
        str(int(opacity)),
        "1" if locked else "0",
        "1" if select else "0",
    )


_PLACE_MOVIE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	set sn to (item 2 of argv) as integer
	set f to (POSIX file (item 3 of argv)) as alias
	set px to (item 4 of argv) as real
	set py to (item 5 of argv) as real
	set pw to (item 6 of argv) as real
	set ph to (item 7 of argv) as real
	set rep to item 8 of argv
	tell application id "com.apple.Keynote"
		set s to slide sn of d
		set nMovies to count of movies of s
		set nImages to count of images of s
		try
			tell s to make new movie with properties {file:f}
		on error
			-- Keynote turns an animated GIF placed as an image into a movie
			try
				tell s to make new image with properties {file:f}
			end try
		end try
		set newIdx to count of movies of s
		if newIdx is not nMovies + 1 then
			-- leave the slide as it was: remove whatever was added
			repeat while (count of images of s) > nImages
				delete image (count of images of s) of s
			end repeat
			repeat while (count of movies of s) > nMovies
				delete movie (count of movies of s) of s
			end repeat
			error "Keynote did not place the file as a movie" number 1010
		end if
		set x to movie newIdx of s
		try
			set width of x to (round pw)
			set height of x to (round ph)
			set position of x to {(round px), (round py)}
			if rep is "loop" then
				set repetition method of x to loop
			else if rep is "loop back and forth" then
				set repetition method of x to loop back and forth
			else
				set repetition method of x to none
			end if
			set pp to position of x
			return my toJSON({|slide|:sn, |index|:newIdx, |x|:(item 1 of pp), |y|:(item 2 of pp), |w|:(width of x), |h|:(height of x)})
		on error errMsg number errNum
			delete movie newIdx of s
			error errMsg number errNum
		end try
	end tell
end run
"""


def place_movie(
    path: Path | str,
    slide: int,
    file: Path,
    x: float,
    y: float,
    w: float,
    h: float,
    loop: str = "loop",
) -> dict:
    """Adds a movie or animated GIF (on top of the z-order). ``loop`` is ``none``,
    ``loop`` or ``loop back and forth``. Geometry is rounded to integer points. A
    failed placement removes what Keynote added before it raises."""
    if loop not in ("none", "loop", "loop back and forth"):
        raise ValueError(f"loop must be none, loop or loop back and forth, not {loop!r}")
    return _json(
        _PLACE_MOVIE,
        _d(path),
        str(slide),
        str(Path(file).resolve()),
        f"{x:.3f}",
        f"{y:.3f}",
        f"{w:.3f}",
        f"{h:.3f}",
        loop,
    )


_SET_DESC = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		set description of image ((item 3 of argv) as integer) of slide ((item 2 of argv) as integer) of d to (item 4 of argv)
	end tell
	return "{}"
end run
"""


def set_description(path: Path | str, slide: int, index: int, desc: str) -> None:
    _run(_SET_DESC, _d(path), str(slide), str(index), desc)


_SELECT = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		set s to slide ((item 2 of argv) as integer) of d
		set current slide of d to s
		set ix to (item 3 of argv) as integer
		if ix > 0 then
			set selection of d to {image ix of s}
		else
			-- an empty selection is refused ("Couldn't select those items")
			try
				set selection of d to {s}
			end try
		end if
	end tell
	return "{}"
end run
"""


def select_image(path: Path | str, slide: int, index: int) -> None:
    """Makes ``slide`` current and selects its image ``index`` (0: clear selection)."""
    _run(_SELECT, _d(path), str(slide), str(index))


_SLIDE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	set op to item 2 of argv
	set n to (item 3 of argv) as integer
	tell application id "com.apple.Keynote"
		set nS to count of slides of d
		if op is "delete" then
			if nS < 2 then error "cannot delete the only slide" number 1003
			delete slide n of d
			return my toJSON({|slides|:(count of slides of d)})
		end if
		if op is "move" then
			set m to (item 4 of argv) as integer
			if m < n then
				move slide n of d to before slide m of d
			else if m > n then
				move slide n of d to after slide m of d
			end if
			return my toJSON({|slide|:m, |slides|:(count of slides of d)})
		end if
		if op is "add" then
			set lname to item 4 of argv
			if n = 0 then
				set refSlide to slide nS of d
			else
				set refSlide to slide n of d
			end if
			if lname is "" then set lname to name of base layout of refSlide
			tell d to set s to make new slide at after refSlide with properties {base layout:slide layout lname}
			set first_kv to 5
		else
			set s to slide n of d
			set first_kv to 4
		end if
		set kvs to items first_kv thru -1 of argv
		repeat with i from 1 to (count of kvs) by 2
			set k to item i of kvs
			set v to item (i + 1) of kvs
			if k is "layout" then
				set base layout of s to slide layout v of d
			else if k is "title" then
				if v is not "" then set title showing of s to true
				set object text of default title item of s to v
			else if k is "body" then
				if v is not "" then set body showing of s to true
				set object text of default body item of s to v
			else if k is "notes" then
				set presenter notes of s to v
			else if k is "skipped" then
				set skipped of s to (v is "1")
			end if
		end repeat
		return my toJSON({|slide|:(slide number of s), |slides|:(count of slides of d)})
	end tell
end run
"""


def _kv(fields: dict) -> list[str]:
    out: list[str] = []
    # layout first: changing it may reset placeholders
    for k in ("layout", "title", "body", "notes", "skipped"):
        if k in fields and fields[k] is not None:
            v = fields[k]
            out += [k, ("1" if v else "0") if k == "skipped" else str(v)]
    return out


def slide_add(path: Path | str, after: int, layout: str, fields: dict) -> dict:
    """Adds a slide after slide ``after`` (0 for first) and fills its placeholders."""
    return _json(_SLIDE, _d(path), "add", str(after), layout or "", *_kv(fields))


def slide_set(path: Path | str, n: int, fields: dict) -> dict:
    """Changes layout, title, body, notes or skipped state of slide ``n``."""
    return _json(_SLIDE, _d(path), "set", str(n), *_kv(fields))


def slide_delete(path: Path | str, n: int) -> dict:
    return _json(_SLIDE, _d(path), "delete", str(n))


def slide_move(path: Path | str, n: int, to: int) -> dict:
    return _json(_SLIDE, _d(path), "move", str(n), str(to))


_EXPORT = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	set outF to POSIX file (item 2 of argv)
	tell application id "com.apple.Keynote"
		export d to outF as slide images with properties {image format:PNG, skipped slides:true}
	end tell
	return "{}"
end run
"""


def export_slide_images(path: Path | str, outdir: Path) -> list[Path]:
    """Exports slides as PNG into ``outdir``; returns the files in slide order.

    Keynote leaves skipped slides out even with ``skipped slides:true``."""
    outdir.mkdir(parents=True, exist_ok=True)
    _run(_EXPORT, _d(path), str(outdir.resolve()), timeout=600)
    return sorted(outdir.glob("*.png"))
