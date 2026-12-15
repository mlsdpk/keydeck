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

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .deck import KeydeckError

BUNDLE_ID = "com.apple.Keynote"

PERMISSION_MSG = (
    "keydeck is not allowed to control Keynote. Allow it in System Settings > "
    "Privacy & Security > Automation."
)


TIMEOUT = -1712  # AppleEvent timed out: Keynote may still finish the command


class KeynoteError(KeydeckError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code

    @property
    def timed_out(self) -> bool:
        """keydeck stopped waiting: the command may still have taken effect."""
        return self.code == TIMEOUT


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

{GROUP_SCAN}"""

GROUP_DEPTH = 6  # nesting levels of groups that keydeck reads images from


def _group_scan_script(depth: int = GROUP_DEPTH) -> str:
    """AppleScript handler groupScan(d) -> {ok, {{file name, description}, ...}} for the
    images inside groups. A few bulk Apple events per nesting level (one for the
    groups, one each for file names and descriptions), stopping at the first level
    without groups; ok is false when a read failed or groups nest deeper than
    ``depth``."""
    out = [
        "on flat(v)",
        "\tif class of v is not list then return {v}",
        "\tset r to {}",
        "\trepeat with x in v",
        "\t\tset r to r & my flat(contents of x)",
        "\tend repeat",
        "\treturn r",
        "end flat",
        "",
        "on leafCount(v, depth)",
        "\t-- items at nesting ``depth`` of a list, without touching them (they are",
        "\t-- Keynote references, and asking their class would be an Apple event each)",
        "\tif depth = 1 then return count of v",
        "\tset c to 0",
        "\trepeat with i from 1 to count of v",
        "\t\tset c to c + (my leafCount(item i of v, depth - 1))",
        "\tend repeat",
        "\treturn c",
        "end leafCount",
        "",
        "on groupScan(d)",
        "\tset out to {}",
        "\ttry",
    ]
    for k in range(1, depth + 2):
        path = "every group of " * k + "every slide of d"
        out += [
            f'\t\ttell application id "com.apple.Keynote" to set gs to {path}',
            f"\t\tif (my leafCount(gs, {k + 1})) = 0 then return {{true, out}}",
        ]
        if k > depth:
            out.append("\t\treturn {false, out}")
            break
        out += [
            f'\t\ttell application id "com.apple.Keynote" to set fs to my flat(file name of every image of {path})',
            "\t\tif (count of fs) > 0 then",
            f'\t\t\ttell application id "com.apple.Keynote" to set ds to my flat(description of every image of {path})',
            '\t\t\tif (count of ds) is not (count of fs) then error "misaligned"',
            "\t\t\trepeat with i from 1 to count of fs",
            "\t\t\t\tset end of out to {my nz(item i of fs), my nz(item i of ds)}",
            "\t\t\tend repeat",
            "\t\tend if",
        ]
    out += ["\ton error", "\t\treturn {false, out}", "\tend try", "end groupScan", ""]
    return "\n".join(out)


PRELUDE = PRELUDE.replace("{GROUP_SCAN}", _group_scan_script())


def _run(body: str, *args: str, timeout: float = 120, literal: bool = False) -> str:
    """Runs ``body`` after the prelude. ``literal`` prints the result in AppleScript source
    form (``osascript -s s``), for _lit."""
    src = PRELUDE + body
    try:
        r = subprocess.run(
            ["osascript", *(["-s", "s"] if literal else []), "-", *[str(a) for a in args]],
            input=src,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise KeynoteError(f"Keynote did not answer within {timeout:g} s", TIMEOUT) from None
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
        msg = SCRIPT_ERRORS.get(code, msg)
        raise KeynoteError(msg or "osascript failed", code)
    return r.stdout.rstrip("\n")


# keydeck's own script errors, in words for the user
SCRIPT_ERRORS = {
    1009: "keydeck could not read Keynote's answer. Try again.",
    1011: "The equation changed in Keynote while keydeck was replacing it. Try again.",
    1012: "Another image in the document has the same equation id.",
    1013: "keydeck could not read the images inside groups.",
}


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


def _lit(body: str, *args: str, timeout: float = 120):
    """Runs a script that returns plain AppleScript values and parses them.

    Building JSON through the Foundation bridge (toJSON) costs about 150 ms per script, a
    large part of an equation apply, so the scripts on TeXKey's path return lists instead.
    """
    out = _run(body, *args, timeout=timeout, literal=True)
    return parse_literal(out) if out else None


_LIT_NUM = re.compile(r"-?\d+(?:\.\d+)?(?:E[+-]?\d+)?")
_LIT_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?: [A-Za-z_][A-Za-z0-9_]*)*")


def parse_literal(text: str):
    """Parses a value printed by ``osascript -s s``: strings, numbers, booleans,
    ``missing value``, lists, records, and ``file "..."`` (returned as its HFS path)."""
    pos = 0
    n = len(text)

    def ws():
        nonlocal pos
        while pos < n and text[pos] in " \t\r\n":
            pos += 1

    def string() -> str:
        nonlocal pos
        pos += 1  # opening quote
        out = []
        while True:
            if pos >= n:
                raise ValueError("unterminated string")
            c = text[pos]
            if c == "\\":
                e = text[pos + 1 : pos + 2]
                out.append({"n": "\n", "r": "\r", "t": "\t"}.get(e, e))
                pos += 2
            elif c == '"':
                pos += 1
                return "".join(out)
            else:
                out.append(c)
                pos += 1

    def value():
        nonlocal pos
        ws()
        if pos >= n:
            raise ValueError("unexpected end")
        c = text[pos]
        if c == '"':
            return string()
        if c == "{":
            pos += 1
            ws()
            if text.startswith("}", pos):
                pos += 1
                return []
            if _record_ahead():
                rec = {}
                while True:
                    ws()
                    key = _key()
                    ws()
                    if not text.startswith(":", pos):
                        raise ValueError(f"expected ':' at {pos}")
                    pos += 1
                    rec[key] = value()
                    ws()
                    if text.startswith(",", pos):
                        pos += 1
                        continue
                    if text.startswith("}", pos):
                        pos += 1
                        return rec
                    raise ValueError(f"expected ',' or '}}' at {pos}")
            items = []
            while True:
                items.append(value())
                ws()
                if text.startswith(",", pos):
                    pos += 1
                    continue
                if text.startswith("}", pos):
                    pos += 1
                    return items
                raise ValueError(f"expected ',' or '}}' at {pos}")
        m = _LIT_NUM.match(text, pos)
        if m:
            pos = m.end()
            t = m.group(0)
            return float(t) if ("." in t or "E" in t) else int(t)
        m = _LIT_WORD.match(text, pos)
        if m:
            word = m.group(0)
            pos = m.end()
            if word == "missing value":
                return None
            if word in ("true", "false"):
                return word == "true"
            ws()
            if word in ("file", "alias", "date") and text.startswith('"', pos):
                return string()
            # an object specifier such as `image 3 of slide 2 of document id "..." of
            # application "..."`: returned as its source text
            start = m.start()
            while pos < n and text[pos] not in ",}":
                if text[pos] == '"':
                    string()
                else:
                    pos += 1
            return text[start:pos].rstrip()
        raise ValueError(f"cannot parse AppleScript value at {pos}: {text[pos : pos + 20]!r}")

    def _record_ahead() -> bool:
        if text.startswith("|", pos):
            return True
        m = _LIT_WORD.match(text, pos)
        return bool(m) and text.startswith(":", m.end())

    def _key() -> str:
        nonlocal pos
        if text.startswith("|", pos):
            end = text.index("|", pos + 1)
            k = text[pos + 1 : end]
            pos = end + 1
            return k.lower()
        m = _LIT_WORD.match(text, pos)
        if not m:
            raise ValueError(f"expected a record key at {pos}")
        pos = m.end()
        return m.group(0).lower()

    v = value()
    ws()
    if pos != n:
        raise ValueError(f"trailing text at {pos}")
    return v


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
	-- the ids in one event, then each document by its id: a document opened or closed
	-- meanwhile cannot shift names, ids and files against each other
	tell application id "com.apple.Keynote" to set ids to id of every document
	set out to {}
	repeat with i in ids
		set i to contents of i
		try
			tell application id "com.apple.Keynote"
				set dd to document id i
				set nm to name of dd
				set f to file of dd
			end tell
			set pth to ""
			if f is not missing value then
				try
					set pth to POSIX path of (f as alias)
				end try
			end if
			set end of out to {nm, i, pth}
		end try
	end repeat
	return out
end run
"""


def documents(timeout: float = 120) -> list[dict]:
    if not is_running():
        return []
    r = _lit(_DOCS, timeout=timeout) or []
    return [{"name": nm, "path": pth or None, "id": i} for nm, i, pth in r]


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


_IMPORT_OPEN = r"""
on run argv
	set f to (POSIX file (item 1 of argv)) as alias
	tell application id "com.apple.Keynote"
		with timeout of ((item 2 of argv) as integer) seconds
			set d to open f
		end timeout
		return {id of d, name of d}
	end tell
end run
"""

_IMPORT_SAVE = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	set target to POSIX file (item 2 of argv)
	tell application id "com.apple.Keynote"
		with timeout of ((item 4 of argv) as integer) seconds
			save d in target
		end timeout
	end tell
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		set sk to item 3 of argv
		repeat with i from 1 to length of sk
			if character i of sk is "1" then set skipped of slide i of d to true
		end repeat
		if (count of characters of sk) > 0 and sk contains "1" then save d
		return {my docPath(d), width of d, height of d, count of slides of d}
	end tell
end run
"""

_CLOSE_NOSAVE = r"""
on run argv
	tell application id "com.apple.Keynote"
		with timeout of 20 seconds
			close (document id (item 1 of argv)) saving no
		end timeout
	end tell
	return 1
end run
"""

IMPORT_BUDGET = 150  # seconds for a whole import, failure and cleanup included
IMPORT_TIMEOUT = 60  # most seconds Keynote gets for opening the .keyx
IMPORT_CLEANUP = 20  # seconds to look for an import document that opens late

IMPORT_HINT = (
    "Keynote may be showing a dialog, or it opened the document in another Space (for "
    "example next to a full-screen window). Switch to Keynote, close any dialog, and run "
    "the command again."
)


def _close_import_docs(token: str, doc_id: str | None = None, wait: float = 0) -> None:
    """Closes, without saving, the untitled document an import opened. Only documents
    named after this import's unique token (or with its id) are touched. With
    ``wait``, keeps looking that long for a document that Keynote opens late (an open
    that outlived its time limit)."""
    closed: set[str] = set()
    deadline = time.monotonic() + wait
    while True:
        ids = [doc_id] if doc_id and doc_id not in closed else []
        try:
            for d in documents(timeout=10):
                if (d.get("name") or "").startswith(token) and d["id"] not in ids + list(closed):
                    ids.append(d["id"])
        except KeydeckError:
            pass
        for i in ids:
            with contextlib.suppress(KeydeckError):
                _run(_CLOSE_NOSAVE, i, timeout=10)
            closed.add(i)
        if closed or time.monotonic() >= deadline:
            return
        time.sleep(2)


def import_keyx(keyx: Path, key_path: Path, skipped: list[bool]) -> dict:
    """Opens a .keyx in Keynote 16 and saves it as ``key_path`` (left open).

    The whole import, cleanup included, takes at most IMPORT_BUDGET seconds. The .keyx is opened under a unique name, so when a step fails the
    untitled document it left behind (also one that opens after the time limit) is
    found and closed without saving, and the error says what to do."""
    import uuid

    sk = "".join("1" if s else "0" for s in skipped)
    key_path = Path(key_path)
    target = str(key_path.parent.resolve() / key_path.name)
    token = f"keydeck-import-{uuid.uuid4().hex[:10]}"
    src = Path(keyx).with_name(f"{token}.keyx")
    shutil.copyfile(keyx, src)
    end = time.monotonic() + IMPORT_BUDGET - IMPORT_CLEANUP - 15  # room to clean up

    def step(limit: float) -> int:
        # seconds for the AppleScript's own `with timeout`; osascript gets 10 more
        return max(5, int(min(limit, end - time.monotonic() - 10)))

    try:
        try:
            document_count_timeout(10)
        except KeynoteError as e:
            raise KeynoteError(f"Keynote is not answering. {IMPORT_HINT}", e.code) from None
        try:
            t = step(IMPORT_TIMEOUT)
            did, _name = _lit(_IMPORT_OPEN, _p(src), str(t), timeout=t + 10)
        except KeynoteError as e:
            _close_import_docs(token, wait=IMPORT_CLEANUP)
            raise KeynoteError(
                f"Keynote did not open the built deck ({e}). {IMPORT_HINT}", e.code
            ) from None
        try:
            t = step(IMPORT_BUDGET)
            path, w, h, n = _lit(_IMPORT_SAVE, did, target, sk, str(t), timeout=t + 10)
        except KeynoteError as e:
            _close_import_docs(token, did)
            raise KeynoteError(
                f"Keynote did not save the built deck as {key_path.name} ({e}). {IMPORT_HINT}",
                e.code,
            ) from None
    finally:
        src.unlink(missing_ok=True)
    return {"path": path, "width": w, "height": h, "slides": n}


def document_count_timeout(seconds: float) -> int:
    """count of documents, failing after ``seconds`` (a responsiveness probe)."""
    out = _run(
        'on run argv\ntell application id "com.apple.Keynote" to return count of documents\nend run',
        timeout=seconds,
    )
    return int(out or 0)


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
	set {grpOk, grp} to my groupScan(d)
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
	set r to {|width|:docW, |height|:docH, |layouts|:layoutNames, |layout|:lns, |title_showing|:tss, |body_showing|:bss, |skipped|:sks, |notes|:nts, |title|:tts, |body|:bts, |img_pos|:ips, |img_w|:iws, |img_h|:ihs, |img_desc|:ids, |img_file|:ifs, |txt_text|:tos, |txt_pos|:tps, |txt_w|:tws, |txt_h|:ths, |shp_text|:sos, |shp_pos|:sps, |shp_w|:sws, |shp_h|:shs, |grouped|:grp, |grouped_ok|:grpOk}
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
    grouped = [{"file": nz(f), "desc": _nl(nz(dv))} for f, dv in r.get("grouped") or []]
    if not r.get("grouped_ok", True):
        _warn_groups()
    return {
        "width": r["width"],
        "height": r["height"],
        "layouts": r["layouts"],
        "slides": slides,
        "grouped": grouped,  # images inside groups
        "grouped_ok": bool(r.get("grouped_ok", True)),  # False: some may be missing
    }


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


_STATE = r"""
on run argv
	set di to item 1 of argv
	set detail to (item 2 of argv) is "1"
	tell application id "com.apple.Keynote"
		if di is "" then
			if (count of documents) = 0 then error "No document is open in Keynote." number 1002
			set d to front document
		else
			set d to my findDoc(di)
		end if
		set did to id of d
		set sn to slide number of current slide of d
		set sel to selection of d
		set allDescs to description of every image of every slide of d
		set allFiles to file name of every image of every slide of d
		set docW to width of d
		set docH to height of d
		-- Geometry of the selected image only when exactly one image is selected. Its
		-- index comes from the selection's object specifier, parsed in Python.
		set geo to {}
		if (count of sel) = 1 then
			set x to item 1 of sel
			if class of x is image then
				if detail then
					set geo to {position of x, width of x, height of x, my nz(description of x), my nz(file name of x), rotation of x, opacity of x, locked of x}
				else
					set geo to {position of x, width of x, height of x, my nz(description of x), my nz(file name of x)}
				end if
			end if
		end if
		set kinds to {}
		repeat with x in sel
			set end of kinds to (class of x) as text
		end repeat
	end tell
	-- the tag line of every image description, by slide, for duplicate counts
	set tagRows to {}
	repeat with sl in allDescs
		set row to {}
		repeat with ds in sl
			set dv to contents of ds
			set tg to ""
			if dv is not missing value then
				if dv starts with "texkey:" then set tg to paragraph 1 of dv
			end if
			set end of row to tg
		end repeat
		set end of tagRows to row
	end repeat
	-- images inside groups, for duplicate counts
	set {grpOk, grp} to my groupScan(d)
	return {did, my docPath(d), sn, docW, docH, sel, kinds, geo, tagRows, allFiles, allDescs, grp, grpOk}
end run
"""

_SPEC_RE = re.compile(r"^image (\d+) of slide (\d+) of document\b")
_GROUPED_RE = re.compile(r"^image \d+ of group\b")

_ITEM_KEYS = ("kind", "index", "x", "y", "w", "h", "desc", "file", "rot", "opacity", "locked")

# path (resolved) -> Keynote document id, for TeXKey's long-running `keydeck serve`.
# Every use checks the path the script reports, so a moved or reopened document is
# looked up again.
_DOC_IDS: dict[str, str] = {}


def _state_raw(doc_id: str, detail: bool = False) -> dict:
    r = _lit(_STATE, doc_id, "1" if detail else "0")
    did, path, sn, w, h, sel, kinds, geo, tag_rows, files, descs, grp, grp_ok = r
    if not grp_ok:
        _warn_groups()
    files = [[f or "" for f in row] for row in files]
    items = []
    for spec, kind in zip(sel, kinds, strict=False):
        if kind != "image":
            items.append({"kind": kind})
            continue
        it: dict = {"kind": "image", "index": 0, "slide": None}
        m = _SPEC_RE.match(spec) if isinstance(spec, str) else None
        if m:
            it["index"], it["slide"] = int(m.group(1)), int(m.group(2))
            row = it["slide"] - 1
            it["desc"] = _nl(descs[row][it["index"] - 1] or "")
            it["file"] = files[row][it["index"] - 1]
        else:  # inside a group: no slide-level index
            it["grouped"] = bool(isinstance(spec, str) and _GROUPED_RE.match(spec))
            it["desc"] = ""
            it["file"] = ""
        if len(sel) == 1 and geo:
            it.update(x=geo[0][0], y=geo[0][1], w=geo[1], h=geo[2])
            it.update(desc=_nl(geo[3] or ""), file=geo[4] or "")
            if len(geo) > 5:
                it.update(rot=geo[5], opacity=geo[6], locked=geo[7])
        items.append(it)
    tags = [t for row in tag_rows for t in row if t]
    return {
        "doc_id": did,
        "document": path,
        "slide": sn,
        "width": w,
        "height": h,
        "items": items,
        "tag_rows": tag_rows,
        "file_rows": files,
        "desc_rows": [[_nl(d or "") for d in row] for row in descs],
        "grouped": [{"file": f, "desc": _nl(dv)} for f, dv in grp or []],
        "grouped_ok": bool(grp_ok),
        "tags": tags,
    }


def _warn_groups() -> None:
    print(
        "keydeck: could not read every image inside groups; equations count as possibly duplicated",
        file=sys.stderr,
    )


def selection(path: Path | str | None, detail: bool = False) -> dict:
    """Selection of the document at ``path`` (front document when None), with the
    tag line and file name of every image of the document (``tag_rows``,
    ``file_rows``: one list per slide) and the document id (``doc_id``). Geometry is
    read only when exactly one image is selected; ``detail`` adds rotation, opacity and
    locked state."""
    if path is None:
        return _state_raw("", detail)
    key = _p(path)
    for attempt in range(2):
        did = _DOC_IDS.get(key) or _d(path)
        try:
            r = _state_raw(did, detail)
        except KeynoteError as e:
            _DOC_IDS.pop(key, None)
            if e.code == 1001 and attempt == 0:
                continue
            raise
        if r["document"] and _same(r["document"], key):
            _DOC_IDS[key] = did
            return r
        _DOC_IDS.pop(key, None)  # moved or saved elsewhere: look it up again
    raise KeynoteError(f"Document is not open in Keynote: {path}", 1001)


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
	set di to item 1 of argv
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
	set expFile to item 14 of argv
	set expTag to item 15 of argv
	tell application id "com.apple.Keynote"
		set d to my findDoc(di)
		set s to slide sn of d
		if oldIdx > 0 then
			-- The image to replace must still be the one that was read: the user may
			-- have changed the slide in the meantime.
			if oldIdx > (count of images of s) then error "keydeck: the equation changed in Keynote while it was being replaced" number 1011
			set old to image oldIdx of s
			if expFile is not "-" then
				if my nz(file name of old) is not expFile then error "keydeck: the equation changed in Keynote while it was being replaced" number 1011
			end if
			if expTag is not "-" then
				set dv to my nz(description of old)
				set tg to ""
				if dv starts with "texkey:" then set tg to paragraph 1 of dv
				if tg is not expTag then error "keydeck: the equation changed in Keynote while it was being replaced" number 1011
			end if
			-- Every scripting command, and every property a command sets, is a separate
			-- undo step in Keynote. The image's file name names the equation version, so
			-- every intermediate state stays recognisable (see ops.identify).
			if locked of old then set locked of old to false
			delete old
		end if
		if rot is 0 then
			tell s to make new image with properties {description:desc, file:f, width:(round pw), height:(round ph), position:{(round px), (round py)}, opacity:op}
			set newIdx to count of images of s
		else
			-- rotation set at creation moves the image, so place it in separate steps
			tell s to make new image with properties {description:desc, file:f, width:(round pw), height:(round ph), opacity:op}
			set newIdx to count of images of s
			set rotation of image newIdx of s to rot
			set position of image newIdx of s to {(round px), (round py)}
		end if
		set x to image newIdx of s
		if lk then set locked of x to true
		if doSelect then
			if slide number of current slide of d is not sn then set current slide of d to s
			set selection of d to {x}
		end if
		set pp to position of x
		return {sn, newIdx, item 1 of pp, item 2 of pp, width of x, height of x}
	end tell
end run
"""


def place_image(
    path: Path | str | None,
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
    *,
    doc_id: str | None = None,
    expect_file: str | None = None,
    expect_tag: str | None = None,
) -> dict:
    """Adds an image on top of the z-order. When ``replace_index`` > 0, the image at that
    index is deleted first; ``expect_file`` and ``expect_tag`` (the description's first
    line, "" for none) make the script refuse (error 1011) when that image is no longer
    the expected one. ``doc_id`` skips the path lookup. Geometry is rounded to integer
    points."""
    r = _lit(
        _PLACE,
        doc_id or _d(path),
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
        "-" if expect_file is None else expect_file,
        "-" if expect_tag is None else expect_tag,
    )
    return dict(zip(("slide", "index", "x", "y", "w", "h"), r, strict=True))


_REPLACE_EQ = r"""
on tagOf(dv)
	if dv is missing value then return ""
	if dv starts with "texkey:" then return paragraph 1 of dv
	return ""
end tagOf

on isCopy(dv, fv, tagA, tagB, fileA)
	-- an image of the id: by its tag line, else by its file name
	set tg to my tagOf(dv)
	if tg is not "" then return (tg is tagA or tg starts with tagB)
	set fv to my nz(fv)
	return (fv starts with fileA and fv contains ".texkey")
end isCopy

on run argv
	set di to item 1 of argv
	set sn to (item 2 of argv) as integer
	set oldIdx to (item 3 of argv) as integer
	set expFile to item 4 of argv
	set expTag to item 5 of argv
	set checkId to item 6 of argv
	set f to (POSIX file (item 7 of argv)) as alias
	set desc to item 8 of argv
	set newW to (item 9 of argv) as real
	set newH to (item 10 of argv) as real
	set newD to (item 11 of argv) as real
	set oldW10 to (item 12 of argv) as real
	set oldD10 to (item 13 of argv) as real
	set doSelect to (item 14 of argv) is "1"
	tell application id "com.apple.Keynote"
		set d to my findDoc(di)
		set allDescs to description of every image of every slide of d
		set allFiles to file name of every image of every slide of d
	end tell
	set grp to {}
	if checkId is not "" then
		set {grpOk, grp} to my groupScan(d)
		-- some images inside groups could not be read: let Python decide (copy-on-write)
		if not grpOk then error "keydeck: images inside groups could not be read" number 1013
	end if
	if sn < 1 or sn > (count of allDescs) then error "keydeck: the equation changed in Keynote" number 1011
	set n to count of item sn of allDescs
	if oldIdx < 1 or oldIdx > n then error "keydeck: the equation changed in Keynote" number 1011
	considering case
		if my tagOf(item oldIdx of item sn of allDescs) is not expTag then error "keydeck: the equation changed in Keynote" number 1011
		if my nz(item oldIdx of item sn of allFiles) is not expFile then error "keydeck: the equation changed in Keynote" number 1011
		if checkId is not "" then
			-- another image of this id anywhere in the document: Python gives the
			-- edited copy a new id instead
			set tagA to "texkey:" & checkId
			set tagB to tagA & " "
			set fileA to checkId & "."
			set cnt to 0
			repeat with si from 1 to count of allDescs
				set ds to item si of allDescs
				set fs to item si of allFiles
				repeat with ii from 1 to count of ds
					if my isCopy(item ii of ds, item ii of fs, tagA, tagB, fileA) then set cnt to cnt + 1
				end repeat
			end repeat
			repeat with gi in grp
				if my isCopy(item 2 of gi, item 1 of gi, tagA, tagB, fileA) then set cnt to cnt + 1
			end repeat
			if cnt > 1 then error "keydeck: duplicate id" number 1012
		end if
	end considering
	tell application id "com.apple.Keynote"
		set s to slide sn of d
		set old to image oldIdx of s
		set pp to position of old
		set ow to width of old
		set oh to height of old
		set rot to rotation of old
		set op to opacity of old
		set lk to locked of old
		-- keep the left edge and the baseline: the old version's depth scaled by the
		-- image's actual size, so a moved or resized equation stays where it is
		if oldW10 > 0 then
			set baseline to (item 2 of pp) + oh - oldD10 * (ow / oldW10)
		else
			set baseline to (item 2 of pp) + oh
		end if
		set newX to round (item 1 of pp)
		set newY to round (baseline - (newH - newD))
		set roundW to round newW
		set roundH to round newH
		if lk then set locked of old to false
		-- Each command, and each property of a new image, is its own undo step in
		-- Keynote. The image's file name names the equation version, so every state
		-- that Undo or Redo passes through stays recognisable.
		delete old
		if rot is 0 then
			tell s to make new image with properties {description:desc, file:f, width:roundW, height:roundH, position:{newX, newY}, opacity:op}
		else
			-- rotation set at creation moves the image, so place it in separate steps
			tell s to make new image with properties {description:desc, file:f, width:roundW, height:roundH, opacity:op}
			set rotation of image n of s to rot
			set position of image n of s to {newX, newY}
		end if
		-- a new image goes on top of the z-order: the last index, n again
		set x to image n of s
		if lk then set locked of x to true
		if doSelect then
			set current slide of d to s
			set selection of d to {x}
		end if
	end tell
	return {sn, n, newX, newY, roundW, roundH}
end run
"""


def replace_equation(
    doc_id: str,
    slide: int,
    index: int,
    expect_file: str,
    expect_tag: str,
    check_id: str,
    pdf: Path,
    description: str,
    w: float,
    h: float,
    depth: float,
    old_width10: float,
    old_depth10: float,
    select: bool = True,
) -> dict:
    """Replaces image ``index`` of ``slide`` with ``pdf`` (w x h, ``depth`` below the
    baseline, all in slide points) in one script, keeping its left edge and baseline,
    rotation, opacity and lock. The image must still have file name ``expect_file`` and
    description tag line ``expect_tag``, else error 1011. With ``check_id``, a second
    image of that id in the document fails with error 1012. ``old_width10`` and
    ``old_depth10`` are the old version's size at 10 pt (0 when unknown: the bottom edge
    is kept)."""
    r = _lit(
        _REPLACE_EQ,
        doc_id,
        str(slide),
        str(index),
        expect_file,
        expect_tag,
        check_id,
        str(Path(pdf).resolve()),
        description,
        f"{w:.4f}",
        f"{h:.4f}",
        f"{depth:.4f}",
        f"{old_width10:.4f}",
        f"{old_depth10:.4f}",
        "1" if select else "0",
    )
    return dict(zip(("slide", "index", "x", "y", "w", "h"), r, strict=True))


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
			if nS < 2 then error "A deck needs at least one slide, so keydeck cannot delete the only one." number 1003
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
