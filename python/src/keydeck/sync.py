"""Sync Keynote to the deck folder: deck.yaml mirror, images/, equation sources, commit.

The document is read with one Apple event per property (keynote.read_document), and
image sizes and text-box geometry are read only when the deck has plain images or free
text, because per-item reads are slow.
"""

from __future__ import annotations

import re
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import deckyaml, keynote, latex
from .deck import SYNC_MESSAGE, Deck, commit_all, deck_lock
from .equations import EqContext, Ident, descriptions_by_version, identify, versions_on_slides


def wait_stable(path: Path, settle: float = 2.0, timeout: float = 60.0) -> bool:
    """True when ``path`` keeps its size and mtime for ``settle`` seconds and is a
    valid zip (``testzip() is None``)."""
    deadline = time.monotonic() + timeout
    last = None
    since = time.monotonic()
    while time.monotonic() < deadline:
        try:
            st = path.stat()
            cur = (st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            cur = None
        if cur != last:
            last, since = cur, time.monotonic()
        elif cur is not None and time.monotonic() - since >= settle:
            try:
                with zipfile.ZipFile(path) as z:
                    if z.testzip() is None:
                        return True
            except (zipfile.BadZipFile, OSError):
                pass
            since = time.monotonic()
        time.sleep(min(0.2, max(settle / 4, 0.01)))
    return False


def _data_candidates(names: list[str], file_name: str) -> list[str]:
    stem, dot, ext = file_name.rpartition(".")
    if not dot:
        stem, ext = file_name, ""
    pat = re.compile(
        r"^Data/" + re.escape(stem) + r"-\d+" + (r"\." + re.escape(ext) if ext else "") + "$"
    )
    exact = f"Data/{file_name}"
    return [n for n in names if pat.match(n) or n == exact]


def _safe_name(name: str) -> bool:
    """A plain file name: no directory parts, not '.', '..' or hidden."""
    return (
        bool(name)
        and "/" not in name
        and "\\" not in name
        and name not in (".", "..")
        and not name.startswith(".")
        and Path(name).name == name
    )


class ImageExtractor:
    def __init__(self, deck: Deck):
        self.deck = deck
        self.zip = None
        self.names: list[str] = []
        self.added: list[str] = []
        self._memo: dict[str, str] = {}
        if deck.key_path.exists():
            try:
                self.zip = zipfile.ZipFile(deck.key_path)
                self.names = self.zip.namelist()
            except zipfile.BadZipFile:
                self.zip = None

    def close(self) -> None:
        if self.zip:
            self.zip.close()

    def _store(self, data: bytes, file_name: str) -> str:
        d = self.deck.images_dir
        d.mkdir(exist_ok=True)
        stem, dot, ext = file_name.rpartition(".")
        if not dot:
            stem, ext = file_name, ""
        # Same bytes already present under any name: reuse it.
        for p in d.iterdir():
            if p.is_file() and p.stat().st_size == len(data) and p.read_bytes() == data:
                return f"images/{p.name}"
        n = 1
        while True:
            name = file_name if n == 1 else f"{stem}-{n}{dot}{ext}"
            p = d / name
            if not p.exists():
                p.write_bytes(data)
                self.added.append(f"images/{name}")
                return f"images/{name}"
            n += 1

    def path_for(self, file_name: str) -> str:
        """images/... path for an image placed in Keynote with this file name."""
        if not _safe_name(file_name):
            return f"images/{Path(file_name).name or 'image'}"  # never written
        if file_name in self._memo:
            return self._memo[file_name]
        rel = f"images/{file_name}"
        if self.zip:
            cands = _data_candidates(self.names, file_name)
            first = None
            for c in cands:
                r = self._store(self.zip.read(c), file_name)
                first = first or r
            rel = first or rel
        self._memo[file_name] = rel
        return rel

    def extract_unknown(self, skip: set[str]) -> None:
        """Without Keynote: extract Data/ media that is not theme/thumbnail data."""
        if not self.zip:
            return
        for n in self.names:
            base = n[5:] if n.startswith("Data/") else None
            if not base or not _safe_name(base):
                continue  # nested or hostile member names (zip slip)
            if "-small-" in base or re.match(r"^(mt|st)-", base):
                continue
            m = re.match(r"^(.*)-\d+(\.[^.]+)$", base)
            orig = (m.group(1) + m.group(2)) if m else base
            if orig in skip or Path(orig).stem in skip or latex.parse_eq_file_name(orig):
                continue  # theme data or an equation
            self.path_for(orig)


def _base_resource_names(deck: Deck) -> set[str]:
    base = deck.base_path()
    if not base or not base.is_file():
        return set()
    with zipfile.ZipFile(base) as z:
        return {n[5:] for n in z.namelist() if n.startswith("Data/")}


def _r(v) -> float | int:
    v = round(float(v), 1)
    return int(v) if v.is_integer() else v


def sync(
    deck: Deck,
    commit: bool = True,
    settle: float = 2.0,
    message: str = SYNC_MESSAGE,
    lock_timeout: float = 30.0,
    warn: Callable[[str], None] | None = None,
) -> dict:
    """Mirrors deck.key into deck.yaml, equations/ and images/, then commits."""
    # Wait for Keynote to finish writing before taking the lock, so a slow save does
    # not hold up other keydeck commands.
    key = deck.key_path
    if key.exists() and settle > 0 and not wait_stable(key, settle):
        return {"ok": True, "skipped": "deck.key is still being written"}
    try:
        with deck_lock(deck, timeout=lock_timeout):
            return _sync_locked(deck, commit, settle, message, warn)
    except TimeoutError:
        return {"ok": True, "skipped": "deck is locked by another keydeck command"}


def _sync_locked(deck: Deck, commit: bool, settle: float, message: str, warn) -> dict:
    key = deck.key_path
    out: dict = {
        "ok": True,
        "open": False,
        "images_added": [],
        "equations_written": [],
        "retagged": [],
        "commit": None,
    }
    if key.exists() and settle > 0:
        try:  # cheap re-check under the lock (no waiting)
            with zipfile.ZipFile(key) as z:
                if z.testzip() is not None:
                    return {"ok": True, "skipped": "deck.key is still being written"}
        except (zipfile.BadZipFile, OSError):
            return {"ok": True, "skipped": "deck.key is still being written"}
    is_open = key.exists() and keynote.is_running() and keynote.is_open(key)
    out["open"] = is_open
    ctx = EqContext.for_deck(deck)
    ext = ImageExtractor(deck)
    try:
        if is_open:
            doc = key.resolve()
            data = keynote.read_document(doc)
            slides_out = []
            index = ctx.index()
            out["_versions"] = descriptions_by_version(
                im["desc"] for sl in data["slides"] for im in sl["images"]
            )
            out["_shas"] = versions_on_slides(ctx, data, out["_versions"])
            for si, s in enumerate(data["slides"], 1):
                slides_out.append(_slide_yaml(deck, ctx, ext, doc, si, s, index, out))
            prev = _previous_yaml(deck)
            if prev is not None and prev.get("exact"):
                merged, notes = merge_exact(prev, data["slides"], slides_out)
                deck.yaml_path.write_text(deckyaml.dump(merged, mirror=False))
                out["notes"] = notes
            else:
                mirror = {"version": 1, "source": "sync", "slides": slides_out}
                deck.yaml_path.write_text(deckyaml.dump(mirror))
            out["slides"] = len(slides_out)
        else:
            skip = set(ctx.ids()) | _base_resource_names(deck)
            ext.extract_unknown(skip)
        out["images_added"] = ext.added
        out.pop("_memo", None)
        out.pop("_versions", None)
        out.pop("_shas", None)
    finally:
        ext.close()
    if commit:
        out["commit"] = commit_all(deck, message, coalesce=True, warn=warn)
    return out


def _previous_yaml(deck: Deck) -> dict | None:
    """deck.yaml as written (not normalized), so an unchanged deck dumps back the same."""
    try:
        data = deckyaml.load_roundtrip(deck.yaml_path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def merge_exact(prev: dict, read_slides: list[dict], plain: list[dict]) -> tuple[dict, list]:
    """Folds an AppleScript read into an exact deck.yaml (see syncmerge)."""
    from . import syncmerge

    read = [
        {**s, "objects": p.get("objects") or []} for s, p in zip(read_slides, plain, strict=True)
    ]
    return syncmerge.merge(prev, read)


def _slide_yaml(deck, ctx, ext, doc, si, s, index, out) -> dict:
    y: dict = {"layout": s["layout"]}
    if s["title_showing"] and s["title"]:
        y["title"] = s["title"]
    if s["body_showing"] and s["body"]:
        y["body"] = deckyaml.body_from_text(s["body"])
    if s["notes"]:
        y["notes"] = s["notes"]
    if s["skipped"]:
        y["skipped"] = True
    objs = []
    for ii, im in enumerate(s["images"], 1):
        # recognised by description, or by file name when Undo left it without one
        ident = identify(ctx, im["desc"], im.get("file"), out.get("_versions"))
        eq_id = _resolve_equation(ctx, doc, si, ii, ident, index, out) if ident else None
        if eq_id:
            objs.append({"equation": eq_id, "x": _r(im["x"]), "y": _r(im["y"])})
        else:
            fname = im.get("file") or ""
            if not fname:
                continue
            objs.append(
                {
                    "image": ext.path_for(fname),
                    "x": _r(im["x"]),
                    "y": _r(im["y"]),
                    "width": _r(im["w"]),
                    "height": _r(im["h"]),
                }
            )
    for t in s["texts"]:
        text = t["text"].replace("￼", "").strip()
        if not text:
            continue
        objs.append(
            {
                "text": t["text"],
                "x": _r(t["x"]),
                "y": _r(t["y"]),
                "width": _r(t["w"]),
                "height": _r(t["h"]),
            }
        )
    if objs:
        y["objects"] = objs
    return y


def _resolve_equation(
    ctx: EqContext, doc: Path, si: int, ii: int, ident: Ident, index: dict, out: dict
) -> str | None:
    """The id to record for an equation image, adopting foreign pastes under a new id.
    None for a pasted equation whose source keydeck does not have: it is mirrored as a
    plain image, and the editor says why it cannot open it.

    An image recognised by its file name keeps its missing description: writing it
    would be a Keynote undo step and would clear the user's Redo. The next apply
    rewrites it."""
    tag = ident.tag
    kind = ctx.classify(tag)
    if kind == "missing":
        source = latex.normalize(ident.text or tag.source)
        if source.strip():
            ctx.write_text(tag.id, source)
            out["equations_written"].append(tag.id)
            if tag.valid or ident.text is not None:
                ctx.index_add(tag.id, latex.sha8(source))
                ctx.mark_written(tag.id, latex.sha8(source))
        return tag.id
    if kind == "insync":
        ctx.index_add(tag.id, tag.sha)  # no-op when already recorded
        return tag.id
    if kind == "foreign" and not latex.normalize(ident.text or tag.source).strip():
        # another deck's equation without its description, whose source this machine
        # has never seen: never adopt an empty equation, and leave the image untouched
        out.setdefault("unsourced", []).append({"slide": si, "id": tag.id})
        return None
    if kind == "foreign":
        # Pasted from another deck with a colliding id: give it a new id (one per
        # (id, sha) in this run) and retag the image. This modifies the document; sync
        # does not save it.
        memo = out.setdefault("_memo", {})
        is_new = (tag.id, tag.sha) not in memo
        new_id = ctx.adopt_foreign(tag, set(), memo)
        source = latex.normalize(tag.source)
        keynote.set_description(doc, si, ii, latex.make_description(new_id, source))
        if is_new:
            out["equations_written"].append(new_id)
        out["retagged"].append({"slide": si, "from": tag.id, "to": new_id})
        return new_id
    if (
        kind == "reverted"
        and ident.text is not None
        and out.get("_shas", {}).get(tag.id) == {tag.sha}
    ):
        # Undo in Keynote took an edit back, and every copy shows that earlier version:
        # deck.key is the source of truth, so the .tex file follows it.
        ctx.adopt_version(tag.id, ident.text)
        out["equations_written"].append(tag.id)
        return tag.id
    return tag.id  # stale (refresh replaces it) or corrupt (the file wins)
