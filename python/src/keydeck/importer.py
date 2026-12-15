"""``keydeck import``: a Keynote Interchange export -> a deck folder.

The source .keyx becomes the deck's base theme (slides removed, every preset kept), its
media go to images/ (deduplicated by content), and deck.yaml describes every slide as
differences from the theme so ``keydeck build`` rebuilds the same document.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from . import deckyaml, latex
from .deck import (
    CONFIG_NAME,
    Deck,
    KeydeckError,
    git_run,
    new_deck,
    register,
    registry_lock,
)
from .equations import EqContext, identify


class ImportError_(KeydeckError):
    """Unsupported objects found; carries the list for --json."""

    def __init__(self, message: str, unsupported: list[dict]):
        super().__init__(message)
        self.unsupported = unsupported

    def to_json(self) -> dict:
        return {"ok": False, "error": str(self), "unsupported": self.unsupported}


def safe_name(name: str) -> str:
    """A file name of letters, digits, dots, dashes and underscores."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.") or "file"
    ext = re.sub(r"[^A-Za-z0-9]+", "", ext).lower()
    return f"{stem}.{ext}" if ext else stem


class _Media:
    """Media files to write, keyed by deck path, deduplicated by content hash."""

    def __init__(self, doc):
        self.doc = doc
        self.files: dict[str, bytes] = {}
        self.by_hash: dict[str, str] = {}

    def add(self, resource: dict, folder: str) -> str:
        if "indirect" in resource:
            ind = resource["indirect"]
            fname = ind.get("filename") or ind.get("identifier") or "file"
            data = self.doc.resources.bytes_for(ind.get("identifier") or fname)
        elif "base64_encoded" in resource:
            b = resource["base64_encoded"]
            data = base64.b64decode(b.get("data", ""))
            fname = b.get("filename") or "embedded"
        else:
            raise KeydeckError(f"unknown resource {sorted(resource)}")
        h = hashlib.sha256(data).hexdigest()
        if h in self.by_hash:
            return self.by_hash[h]
        name = safe_name(Path(fname).name)
        path = f"{folder}/{name}"
        n = 2
        taken = {p.lower() for p in self.files}  # APFS is case-insensitive
        while path.lower() in taken:
            stem, dot, ext = name.rpartition(".")
            path = f"{folder}/{stem}-{n}.{ext}" if dot else f"{folder}/{name}-{n}"
            n += 1
        self.files[path] = data
        self.by_hash[h] = path
        return path


def _notes(text) -> str:
    if text is None:
        return ""
    if text.string is not None:
        return text.string
    lines = []
    for p in text.paragraphs or []:
        parts = []
        for c in p.contents or []:
            run = c.run if c.run is not None else getattr(c.hyperlink, "run", None)
            if run is not None and run.string is not None:
                parts.append(run.string)
        lines.append("".join(parts))
    return "\n".join(lines)


def decode_document(src: Path, *, warn=None) -> dict:
    """Reads ``src`` and returns {"data", "media", "equations", "width", "height",
    "unsupported"} without writing anything."""
    from creator_studio_doc_format.core import KeyxDocument

    from .fmt import obj_placeholder as P
    from .fmt.objects import DecodeCtx
    from .fmt.styles import StyleIndex

    try:
        doc = KeyxDocument.open(src)
    except Exception as e:
        raise KeydeckError(f"cannot read {src}: {e}") from e
    pres = doc.presentation
    theme = pres.theme
    if theme is None or not theme.slide_layouts:
        raise KeydeckError(f"{src} has no slide layouts; export it from Keynote")
    index = StyleIndex.from_doc(doc)
    media = _Media(doc)
    equations: dict[str, dict] = {}

    def equation(eq_id: str, source: str, payload: dict) -> dict | None:
        text = latex.normalize(source)
        res = payload.get("resource") or {}
        pdf = None
        if "indirect" in res:
            try:
                ind = res["indirect"]
                pdf = doc.resources.bytes_for(ind.get("identifier") or ind["filename"])
            except Exception:
                pdf = None
        prev = equations.get(eq_id)
        if prev is None:
            equations[eq_id] = {"tex": text, "pdf": pdf}
        elif prev["tex"] != text and warn:
            warn(f"equation {eq_id} has two different sources; keeping the first")
        return _eq_size_hint(pdf, text, payload)

    known = EqContext.loose()  # versions placed on this machine (the sha store)

    def identify_eq(desc: str | None, file: str | None) -> tuple[str, str] | None:
        ident = identify(known, desc, file)
        if ident is None:
            return None
        text = ident.text if ident.text is not None else ident.tag.source
        return ident.id, text

    ctx = DecodeCtx(index=index, media=media.add, equation=equation, identify=identify_eq)
    layouts = {lay.identifier: lay for lay in theme.slide_layouts if lay.identifier}
    names = {lay.name: lay for lay in theme.slide_layouts}
    unsupported: list[tuple[int, str]] = []
    slides = []
    for i, s in enumerate(pres.slides, 1):
        lay = layouts.get(s.layout) or names.get(s.layout) or theme.slide_layouts[0]

        def on_unsupported(kind: str, i=i) -> None:
            unsupported.append((i, kind))

        spec = P.decode_slide(s, lay, theme, ctx, on_unsupported)
        if s.note is None:
            spec["notes"] = None
        else:
            notes = _notes(s.note)
            if notes:
                spec["notes"] = notes
        slides.append(spec)
    counts = Counter(unsupported)
    rows = [{"slide": n, "kind": k, "count": c} for (n, k), c in sorted(counts.items())]
    size = pres.slide_size
    return {
        "doc": doc,
        "slides": slides,
        "media": media.files,
        "equations": equations,
        "width": size.width if size else 1920,
        "height": size.height if size else 1080,
        "unsupported": rows,
    }


def _eq_size_hint(pdf: bytes | None, text: str, payload: dict) -> dict | None:
    """{"size": S} when the placed geometry equals the compiled PDF at size S."""
    if not pdf:
        return None
    import io

    from pypdf import PdfReader

    try:
        rd = PdfReader(io.BytesIO(pdf))
        info = rd.metadata or {}
        if latex.normalize(str(info.get("/TexkeySource", "") or "")) != text:
            return None
        box = rd.pages[0].mediabox
        w10, h10 = float(box.width), float(box.height)
    except Exception:
        return None
    size_g = (payload.get("geometry") or {}).get("size") or {}
    w, h = size_g.get("width"), size_g.get("height")
    if not w or not h or not w10:
        return None
    size = round(w * 10 / w10, 4)
    if abs(w10 * size / 10 - w) <= 1e-3 and abs(h10 * size / 10 - h) <= 1e-3:
        return {"size": int(size) if float(size).is_integer() else size}
    return None


def _write_base(doc, dest: Path) -> dict:
    """The source with one blank slide and only the media the theme still uses."""
    from creator_studio_doc_format.authoring import slide_from_layout
    from creator_studio_doc_format.core import KeyxDocument

    from .build import save_slim

    pres = doc.presentation
    keep_slides = pres.slides
    pres.slides = [slide_from_layout(pres.theme, pres.theme.slide_layouts[0].name)]
    try:
        save_slim(doc, dest)
    finally:
        pres.slides = keep_slides
    base = KeyxDocument.open(dest)
    missing = {p.identifier for p in doc.presets} - {p.identifier for p in base.presets}
    if missing:
        raise KeydeckError(f"base theme lost {len(missing)} presets")
    return {"presets": len(base.presets), "bytes": dest.stat().st_size}


def _write_deck_files(deck, r: dict, yaml_text: str) -> dict:
    """Base theme, slide size, media, equations and deck.yaml of a new deck folder."""
    base = deck.root / ".keydeck" / "base.keyx"
    binfo = _write_base(r["doc"], base)
    cfg = deck.root / CONFIG_NAME
    text = cfg.read_text()
    for key in ("width", "height"):
        v = r[key]
        v = int(v) if float(v).is_integer() else v
        text, n = re.subn(rf"(?m)^(\s*){key}\s*=\s*[^#\n]*", rf"\g<1>{key} = {v}", text, count=1)
        if not n:
            raise KeydeckError(f"template {CONFIG_NAME} has no {key} setting")
    cfg.write_text(text)
    for path, data in r["media"].items():
        p = deck.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    ectx = EqContext.for_deck(deck)
    for eq_id, eq in r["equations"].items():
        (deck.eq_dir / f"{eq_id}.tex").write_text(eq["tex"])
        if eq["pdf"]:
            (deck.eq_dir / f"{eq_id}.pdf").write_bytes(eq["pdf"])
        ectx.remember(eq_id, eq["tex"])  # the first version, for Revert to Previous
    for sub in ("equations", "images"):
        keep = deck.root / sub / ".gitkeep"
        if keep.exists() and len(list((deck.root / sub).iterdir())) > 1:
            keep.unlink()
    deck.yaml_path.write_text(yaml_text)
    return binfo


def import_keyx(
    src: Path,
    name: str,
    parent: Path | None = None,
    *,
    title: str | None = None,
    skipped: str | None = None,
    force: bool = False,
    partial: bool = False,
    git: bool = True,
    warn=None,
) -> dict:
    """Creates deck folder ``parent/name`` from ``src``. Returns a summary.

    The deck is written to a hidden sibling folder first; an existing deck is replaced
    (with ``force``) only after the new one is complete."""
    if not src.is_file():
        raise KeydeckError(f"{src} not found")
    parent = (parent or Path.cwd()).resolve()
    root = parent / name
    if root.exists() and not root.is_dir():
        raise KeydeckError(f"{root} is a file, not a folder")
    if root.exists() and any(root.iterdir()):
        if not force:
            raise KeydeckError(f"{root} already exists and is not empty (--force replaces it)")
        if not (root / CONFIG_NAME).is_file():
            raise KeydeckError(f"{root} is not a keydeck deck; refusing to replace it")
    r = decode_document(src, warn=warn)
    rows = r["unsupported"]
    if rows and not partial:
        lines = "\n".join(f"  slide {x['slide']}: {x['kind']} ({x['count']})" for x in rows)
        raise ImportError_(
            f"{src.name} has objects keydeck cannot import yet:\n{lines}\n"
            "Pass --partial to import the rest without them.",
            rows,
        )
    if rows and warn:
        total = sum(x["count"] for x in rows)
        kinds = Counter()
        for x in rows:
            kinds[x["kind"]] += x["count"]
        warn(
            f"left out {total} unsupported objects ("
            + ", ".join(f"{k} {c}" for k, c in kinds.most_common())
            + ")"
        )
    slides = r["slides"]
    if skipped:
        from .ops import parse_slide_spec

        for k in parse_slide_spec(skipped, len(slides)):
            slides[k - 1]["skipped"] = True
    data: dict[str, Any] = {"version": 1, "source": "build", "exact": True, "slides": slides}
    out = deckyaml.dump(data, mirror=False)
    deckyaml.validate(yaml.safe_load(out))

    tmp = parent / f".{name}.importing-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        deck, _ = new_deck(tmp.name, title or name, parent, git=False, watch=False)
        binfo = _write_deck_files(deck, r, out)
        old = None
        # Under the registry lock: no other keydeck process prunes the deck while its
        # folder is briefly missing.
        with registry_lock():
            if root.exists():
                old = parent / f".{name}.replaced-{os.getpid()}"
                root.rename(old)
            tmp.rename(root)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)
    register(root)
    deck = Deck.load(root)
    if git:
        git_run(deck.root, "init", "-q", "-b", "main")
        git_run(deck.root, "add", "-A")
        git_run(deck.root, "commit", "-q", "-m", f"chore: import {src.name}")
    return {
        "ok": True,
        "deck": str(deck.root),
        "slides": len(slides),
        "media": len(r["media"]),
        "equations": len(r["equations"]),
        "unsupported": rows,
        "base_presets": binfo["presets"],
    }
