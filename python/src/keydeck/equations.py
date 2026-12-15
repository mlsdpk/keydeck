"""Equation files of a deck (or of a loose document): sources, PDFs, index, cache.

Nothing here talks to Keynote.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from . import latex
from .deck import Config, Deck, KeydeckError, cache_dir, file_lock, loose_config
from .latex import Compiled, EqSource

EDITS_KEPT = 500


def _write_json(path: Path, data, **kw) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_name(path)
    try:
        tmp.write_text(json.dumps(data, **kw) + "\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _tmp_name(path: Path, suffix: str = "") -> Path:
    """A temporary name next to ``path``, unique per process and thread."""
    return path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}.tmp{suffix}")


@dataclass
class EqContext:
    cfg: Config
    preamble: Path | None
    eq_dir: Path | None  # None for a loose document
    work: Path  # scratch dir for compiles
    deck: Deck | None = None

    @classmethod
    def for_deck(cls, deck: Deck) -> EqContext:
        deck.eq_dir.mkdir(exist_ok=True)
        return cls(deck.config, deck.preamble, deck.eq_dir, deck.scratch, deck)

    @classmethod
    def loose(cls) -> EqContext:
        cfg, pre = loose_config()
        work = cache_dir() / "loose"
        work.mkdir(parents=True, exist_ok=True)
        return cls(cfg, pre, None, work, None)

    @classmethod
    def for_optional_deck(cls, deck: Deck | None) -> EqContext:
        return cls.for_deck(deck) if deck else cls.loose()

    @property
    def cache(self) -> latex.GeometryCache:
        return latex.GeometryCache(self.work / "geometry.json")

    def tex_path(self, eq_id: str) -> Path:
        assert self.eq_dir is not None
        return self.eq_dir / f"{eq_id}.tex"

    def pdf_path(self, eq_id: str) -> Path:
        assert self.eq_dir is not None
        return self.eq_dir / f"{eq_id}.pdf"

    def ids(self) -> set[str]:
        if self.eq_dir is None:
            return set()
        return {p.stem for p in self.eq_dir.glob("*.tex")}

    def palette_list(self) -> list[dict]:
        return [{"name": k, "hex": v.upper()} for k, v in self.cfg.palette.items()]

    def read_text(self, eq_id: str) -> str | None:
        if self.eq_dir is None:
            return None
        p = self.tex_path(eq_id)
        return latex.normalize(p.read_text()) if p.is_file() else None

    def parse(self, text: str) -> EqSource:
        return latex.parse_source(text, self.cfg)

    def source(self, eq_id: str) -> EqSource:
        text = self.read_text(eq_id)
        if text is None:
            raise KeydeckError(f"no equation {eq_id} (equations/{eq_id}.tex missing)")
        return self.parse(text)

    def write_text(self, eq_id: str, text: str) -> None:
        latex.validate_id(eq_id)
        self.tex_path(eq_id).write_text(latex.normalize(text))

    def make_source(
        self,
        body: str,
        size: float | None = None,
        color: str | None = None,
        mode: str | None = None,
    ) -> EqSource:
        """An EqSource with deck defaults for unset fields; validates color and mode."""
        src = EqSource(
            body=latex.normalize(body).strip("\n"),
            size=float(size) if size is not None else float(self.cfg.eq_size),
            color=color if color is not None else self.cfg.eq_color,
            mode=mode or self.cfg.eq_mode,
        )
        if src.mode not in latex.MODES:
            raise KeydeckError(f"mode must be one of {', '.join(latex.MODES)}")
        if not src.size > 0:
            raise KeydeckError("size must be positive")
        latex.color_setup(src.color, self.cfg.palette)  # validates
        return src

    def compile_text(self, text: str, name: str, eq_id: str | None = None) -> Compiled:
        src = self.parse(text)
        comp = latex.compile_equation(
            src,
            self.work / "build",
            name,
            palette=self.cfg.palette,
            preamble=self.preamble,
            engine=self.cfg.engine,
            meta_id=eq_id or name,
            meta_source=text,
        )
        self.cache.put(latex.sha8(text), comp)
        return comp

    def _compiled_key(self, text: str) -> str:
        """Cache key of a compile: the source and everything else that shapes the PDF."""
        pre = self.preamble.read_text() if self.preamble and self.preamble.is_file() else ""
        pal = json.dumps(self.cfg.palette, sort_keys=True)
        return latex.sha8(f"{text}\0{pre}\0{pal}\0{self.cfg.engine}")

    def _compiled_path(self, text: str) -> Path:
        return self.work / "compiled" / f"{self._compiled_key(text)}.pdf"

    def _keep_compiled(self, text: str, pdf: Path) -> None:
        """Keeps a compiled PDF (a preview's, say) so pdf_for_text reuses it."""
        dest = self._compiled_path(text)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_name(dest)
        try:
            shutil.copyfile(pdf, tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        # keep the folder small (the preview and apply workers may both be here)
        stamped = []
        for q in dest.parent.glob("*.pdf"):
            try:
                stamped.append((q.stat().st_mtime, q))
            except OSError:
                continue
        for _, old in sorted(stamped)[:-40]:
            old.unlink(missing_ok=True)

    def compiled(self, text: str) -> Compiled:
        """A compiled PDF of a .tex text, from the compile cache (which also holds the
        live preview's PDFs) or compiled now. Its /TexkeyID is not ``eq_id``-specific."""
        pre = self._compiled_path(text)
        if pre.is_file():
            try:
                m = latex.read_pdf_meta(pre)
            except Exception:
                m = None
            if m and m["source"] == text:
                comp = Compiled(pre, m["width"], m["height"], m["depth"])
                if self.cache.get(latex.sha8(text)) is None:
                    self.cache.put(latex.sha8(text), comp)
                return comp
        comp = self.compile_text(text, f"c-{latex.sha8(text)}")
        self._keep_compiled(text, comp.pdf)
        return Compiled(pre, comp.width, comp.height, comp.depth)

    def pdf_for_text(self, text: str, eq_id: str) -> Compiled:
        """Compiled PDF for a .tex text, with /TexkeyID ``eq_id``. In a deck,
        equations/<id>.pdf (recompiled when stale); for a loose document, a cache file
        keyed by id and sha."""
        sha = latex.sha8(text)
        dest = (
            self.pdf_path(eq_id)
            if self.eq_dir is not None
            else self.work / "pdf" / f"{eq_id}.{sha}.pdf"
        )
        if dest.is_file():
            try:
                m = latex.read_pdf_meta(dest)
            except Exception:  # unreadable PDF: recompile
                m = None
            if m and m["source"] == text and m["id"] == eq_id:
                return Compiled(dest, m["width"], m["height"], m["depth"])
        comp = self.compiled(text)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._copy_with_id(comp.pdf, dest, eq_id)
        return Compiled(dest, comp.width, comp.height, comp.depth)

    @staticmethod
    def _copy_with_id(src: Path, dest: Path, eq_id: str) -> None:
        tmp = _tmp_name(dest, ".pdf")
        try:
            shutil.copyfile(src, tmp)
            latex.write_pdf_meta(tmp, {"/TexkeyID": eq_id})
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def placement_file(self, eq_id: str, text: str, comp: Compiled) -> Path:
        """A copy of ``comp.pdf`` with /TexkeyID ``eq_id``, named after the equation
        version (latex.eq_file_name), for Keynote to import. The caller deletes it
        (``placing``) and records the version with commit_version once Keynote placed
        it."""
        d = self.work / "place" / f"{os.getpid()}-{threading.get_ident()}"
        d.mkdir(parents=True, exist_ok=True)
        dest = d / latex.eq_file_name(eq_id, latex.sha8(text))
        self._copy_with_id(comp.pdf, dest, eq_id)
        return dest

    @contextlib.contextmanager
    def placing(self, eq_id: str, text: str, comp: Compiled):
        """placement_file, removed afterwards whether or not Keynote placed it."""
        path = self.placement_file(eq_id, text, comp)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                path.parent.rmdir()

    def commit_version(
        self,
        eq_id: str,
        text: str,
        placed: Path | None,
        old: tuple[str, str] | None = None,
    ) -> None:
        """Records a placed version: equations/<id>.tex and .pdf and the index (a deck),
        the history, and the edit from ``old`` ((sha, text) of the version it replaced)
        for Revert to Previous."""
        text = latex.normalize(text)
        sha = latex.sha8(text)
        if self.eq_dir is not None:
            self.write_text(eq_id, text)
            self.mark_written(eq_id, sha)
            if placed is not None:
                self._copy_with_id(placed, self.pdf_path(eq_id), eq_id)
            self.index_add(eq_id, sha)
        self.remember(eq_id, text)
        if old and old[0] and old[0] != sha:
            if old[1] is not None:
                self.remember(eq_id, old[1])
            self.record_edit(eq_id, old[0], sha)

    # Version sources. Every placed version is kept, so an image that Keynote's Undo
    # left without its description (or a copy of it) can be opened from its file name,
    # and the editor can go back to the previous version. Deck versions are kept in
    # equations/.history (committed with the deck); every version is also kept by sha in
    # the cache, which covers loose documents and pastes between decks.

    @property
    def history_dir(self) -> Path:
        return self.eq_dir / ".history" if self.eq_dir is not None else self.work / "history"

    def remember(self, eq_id: str, text: str) -> None:
        text = latex.normalize(text)
        sha = latex.sha8(text)
        for path in (
            self.history_dir / f"{eq_id}.{sha}.tex",
            cache_dir() / "sources" / f"{sha}.tex",
        ):
            if path.is_file():
                continue
            tmp = _tmp_name(path)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(text)
                os.replace(tmp, path)
            except OSError:
                pass  # a cache that cannot be written only loses recovery
            finally:
                tmp.unlink(missing_ok=True)

    def version_text(self, eq_id: str, sha: str, extra: dict | None = None) -> str | None:
        """The .tex text of version ``sha`` of ``eq_id``: from the history, the sha
        store, the current .tex file, or ``extra`` ((id, sha) -> text, such as the
        descriptions of other copies in the document)."""
        cands = [self.history_dir / f"{eq_id}.{sha}.tex", cache_dir() / "sources" / f"{sha}.tex"]
        for path in cands:
            try:
                text = latex.normalize(path.read_text())
            except OSError:
                continue
            if latex.sha8(text) == sha:
                return text
        cur = self.read_text(eq_id)
        if cur is not None and latex.sha8(cur) == sha:
            return cur
        if extra:
            text = extra.get((eq_id, sha))
            if text is not None and latex.sha8(text) == sha:
                return text
        return None

    @property
    def edits_path(self) -> Path:
        return self.history_dir / "edits.json"

    def edits(self) -> list[list[str]]:
        """Applied edits, oldest first: [id, sha before, sha after]."""
        try:
            data = json.loads(self.edits_path.read_text())
        except (OSError, ValueError):
            return []
        return (
            [e for e in data if isinstance(e, list) and len(e) == 3]
            if isinstance(data, list)
            else []
        )

    def record_edit(self, eq_id: str, before: str, after: str) -> None:
        path = self.edits_path
        try:
            with file_lock(path):  # loose documents share one file between processes
                edits = self.edits()  # a damaged file reads as empty and is replaced
                edits.append([eq_id, before, after])
                _write_json(path, edits[-EDITS_KEPT:])
        except OSError:
            pass  # only Revert to Previous loses this edit

    # The version keydeck last wrote to each .tex file (build, apply, sync). When the
    # file still holds it and the slide shows an earlier placed version, Undo in Keynote
    # took an edit back and the slide wins; when the file holds anything else, it was
    # edited by hand and wins until refresh.

    @property
    def written_path(self) -> Path | None:
        return self.eq_dir / ".history" / "written.json" if self.eq_dir is not None else None

    def _written(self) -> dict[str, str]:
        p = self.written_path
        try:
            data = json.loads(p.read_text()) if p else {}
        except (OSError, ValueError):
            return {}
        return (
            {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
        )

    def last_written(self, eq_id: str) -> str | None:
        return self._written().get(eq_id)

    def mark_written(self, eq_id: str, sha: str) -> None:
        p = self.written_path
        if p is None:
            return
        try:
            with file_lock(p):
                data = self._written()
                if data.get(eq_id) != sha:
                    data[eq_id] = sha
                    _write_json(p, data)
        except OSError:
            pass

    @contextlib.contextmanager
    def pending(self, eq_id: str, text: str):
        """Records version ``text`` of ``eq_id`` (index and history) before Keynote
        places it, so an image that Keynote places after keydeck stopped waiting is
        still this deck's own. A definite failure takes the record back; a time-out
        keeps it."""
        text = latex.normalize(text)
        sha = latex.sha8(text)
        had_index = sha in self.index().get(eq_id, [])
        hist = self.history_dir / f"{eq_id}.{sha}.tex"
        had_hist = hist.is_file()
        self.index_add(eq_id, sha)
        self.remember(eq_id, text)
        try:
            yield
        except BaseException as e:
            if not getattr(e, "timed_out", False):
                if not had_index:
                    self.index_remove(eq_id, sha)
                if not had_hist:
                    hist.unlink(missing_ok=True)
            raise

    def previous_version(self, eq_id: str, sha: str | None) -> tuple[str, str] | None:
        """(sha, text) of the version that the last edit to ``sha`` replaced: what
        Revert to Previous places. A revert is an edit too, so reverting twice returns to
        where it started."""
        if not sha:
            return None
        for e_id, before, after in reversed(self.edits()):
            if e_id == eq_id and after == sha:
                text = self.version_text(eq_id, before)
                return (before, text) if text is not None else None
        return None

    def adopt_version(self, eq_id: str, text: str) -> None:
        """Makes the version on the slides the current one (after Undo in Keynote)."""
        text = latex.normalize(text)
        if self.read_text(eq_id) == text:
            return
        self.write_text(eq_id, text)
        self.mark_written(eq_id, latex.sha8(text))
        self.index_add(eq_id, latex.sha8(text))
        self.remember(eq_id, text)

    def ensure(self, eq_id: str) -> tuple[str, EqSource, Compiled]:
        text = self.read_text(eq_id)
        if text is None:
            raise KeydeckError(f"no equation {eq_id} (equations/{eq_id}.tex missing)")
        return text, self.parse(text), self.pdf_for_text(text, eq_id)

    def is_stale(self, eq_id: str) -> bool:
        text = self.read_text(eq_id)
        pdf = self.pdf_path(eq_id)
        if text is None or not pdf.is_file():
            return True
        try:
            return latex.read_pdf_meta(pdf)["source"] != text
        except Exception:
            return True

    def geometry_for(self, text: str, eq_id: str | None = None) -> dict:
        """{width, height, depth} at 10 pt for a .tex text (cache, a compiled PDF of the
        same source, else compile)."""
        sha = latex.sha8(text)
        g = self.cache.get(sha)
        if g:
            return g
        for pdf in (
            self.pdf_path(eq_id) if eq_id and self.eq_dir is not None else None,
            self._compiled_path(text),
        ):
            if pdf is None or not pdf.is_file():
                continue
            try:
                m = latex.read_pdf_meta(pdf)
            except Exception:
                continue
            if m["source"] == text:
                comp = Compiled(pdf, m["width"], m["height"], m["depth"])
                self.cache.put(sha, comp)
                return {"width": comp.width, "height": comp.height, "depth": comp.depth}
        comp = self.compile_text(text, f"geom-{sha}")
        return {"width": comp.width, "height": comp.height, "depth": comp.depth}

    def preview(self, src: EqSource) -> dict:
        out = self.work / "preview"
        out.mkdir(parents=True, exist_ok=True)
        nums = [
            int(m.group(1))
            for f in out.glob("preview-*.pdf")
            if (m := re.fullmatch(r"preview-(\d+)\.pdf", f.name))
        ]
        n = max(nums, default=0) + 1
        text = src.text()
        comp = latex.compile_equation(
            src,
            out,
            f"preview-{n}",
            palette=self.cfg.palette,
            preamble=self.preamble,
            engine=self.cfg.engine,
            meta_id="preview",
            meta_source=text,
        )
        self.cache.put(latex.sha8(text), comp)
        self._keep_compiled(text, comp.pdf)  # Apply of the same source reuses it
        # Keep the directory small: drop previews older than the last 5.
        for old in out.glob("preview-*"):
            try:
                k = int(old.stem.split("-")[1].split(".")[0])
            except (IndexError, ValueError):
                continue
            if k <= n - 5:
                old.unlink(missing_ok=True)
        w, h = comp.placed(src.size)
        return {"ok": True, "pdf": str(comp.pdf), "width": round(w, 2), "height": round(h, 2)}

    @property
    def index_path(self) -> Path | None:
        return self.eq_dir / ".index.json" if self.eq_dir else None

    def index(self) -> dict[str, list[str]]:
        p = self.index_path
        if p is None:
            return {}
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return {}

    def index_add(self, eq_id: str, sha: str) -> None:
        p = self.index_path
        if p is None:
            return
        with file_lock(p):
            idx = self.index()
            hist = idx.setdefault(eq_id, [])
            if sha not in hist:
                hist.append(sha)
                _write_json(p, idx, indent=1, sort_keys=True)

    def index_remove(self, eq_id: str, sha: str) -> None:
        p = self.index_path
        if p is None:
            return
        with file_lock(p):
            idx = self.index()
            if sha in idx.get(eq_id, []):
                idx[eq_id].remove(sha)
                if not idx[eq_id]:
                    del idx[eq_id]
                _write_json(p, idx, indent=1, sort_keys=True)

    def classify(self, tag: latex.Tag) -> str:
        """One of "loose", "missing", "corrupt", "insync", "stale", "reverted",
        "foreign".

        foreign: the description is intact, the file differs, and this deck has never
        placed that sha under that id (a paste from another deck with a colliding id).
        """
        if self.eq_dir is None:
            return "loose"
        file_text = self.read_text(tag.id)
        if file_text is None:
            return "missing"
        hist = self.index().get(tag.id, [])
        if tag.sha and hist and tag.sha not in hist and latex.sha8(file_text) != tag.sha:
            # a version this deck never placed under the id, whether or not keydeck
            # knows its source: another deck's equation
            return "foreign"
        if not tag.valid:
            return "corrupt"
        if file_text == latex.normalize(tag.source):
            return "insync"
        if hist and tag.sha not in hist:
            return "foreign"
        if tag.sha in hist and latex.sha8(file_text) == self.last_written(tag.id):
            # The file holds what keydeck last wrote, and the slide shows an earlier
            # placed version: Undo in Keynote took the edit back. deck.key wins.
            return "reverted"
        return "stale"  # the .tex file was edited by hand: it wins until refresh

    def adopt_foreign(self, tag: latex.Tag, taken: set[str], memo: dict | None = None) -> str:
        """Gives a foreign equation a new id: writes its source to a new file and
        records it in the index. ``memo`` maps (old id, sha) -> new id within one run,
        so several copies of one paste share one new id. Returns the new id; the caller
        retags the image(s)."""
        key = (tag.id, tag.sha)
        if memo is not None and key in memo:
            return memo[key]
        new_id = latex.next_free_id(taken | self.ids() | set(self.index()))
        self.write_text(new_id, latex.normalize(tag.source))
        self.mark_written(new_id, tag.sha)
        self.index_add(new_id, tag.sha)
        taken.add(new_id)
        if memo is not None:
            memo[key] = new_id
        return new_id


def listing(ctx: EqContext) -> list[dict]:
    out = []
    for eq_id in sorted(ctx.ids()):
        text = ctx.read_text(eq_id) or ""
        src = ctx.parse(text)
        out.append(
            {"id": eq_id, **src.to_json(), "sha": latex.sha8(text), "stale": ctx.is_stale(eq_id)}
        )
    return out


@dataclass
class Ident:
    """Which equation (and version) an image shows."""

    id: str
    sha: str | None
    text: str | None  # .tex text of that version, when known
    via: str  # "description" or "file"
    tag: latex.Tag  # the tag to classify with (built from the file name when needed)
    retag: bool = False  # the description is missing or wrong: the next apply rewrites it


def identify(ctx: EqContext, desc: str | None, file: str | None, extra=None) -> Ident | None:
    """Recognises an equation image from its description and file name.

    A valid description (its source hashes to its sha) wins. Otherwise the file name
    (latex.eq_file_name) names the version, whose source comes from the history; this
    covers images that Keynote's Undo left without their description. Images placed
    before file names carried the version (``<id>.pdf``) are recognised by their
    description, or by the name when the deck has that id.
    """
    tag = latex.parse_description(desc)
    if tag and tag.valid:
        return Ident(tag.id, tag.sha, latex.normalize(tag.source), "description", tag)
    fn = latex.parse_eq_file_name(file)
    if fn:
        eq_id, sha = fn
        if tag is None or tag.id == eq_id:
            text = ctx.version_text(eq_id, sha, extra)
            if text is not None or eq_id in ctx.ids():
                t = latex.Tag(eq_id, sha, text or "")
                return Ident(eq_id, sha, text, "file", t, retag=True)
    if tag:
        # an edited or truncated description: the deck's .tex file wins (classify)
        return Ident(tag.id, tag.sha, None, "description", tag)
    if ctx.eq_dir is not None and file:
        m = re.fullmatch(r"([a-z0-9][a-z0-9-]*?)(-\d+)?\.pdf", file)
        ids = ctx.ids()
        for cand in (file[:-4] if file.endswith(".pdf") else None, m.group(1) if m else None):
            if cand and cand in ids:
                return Ident(cand, None, None, "file", latex.Tag(cand, None, ""), retag=True)
    return None


def versions_on_slides(ctx: EqContext, data: dict, extra=None) -> dict[str, set[str]]:
    """id -> the set of version shas its copies show, over a keynote.read_document
    (images inside groups included)."""
    out: dict[str, set[str]] = {}
    images = [im for s in data["slides"] for im in s["images"]] + list(data.get("grouped") or [])
    for im in images:
        ident = identify(ctx, im.get("desc"), im.get("file"), extra)
        if ident is not None and ident.sha:
            out.setdefault(ident.id, set()).add(ident.sha)
    if not data.get("grouped_ok", True):
        for shas in out.values():
            shas.add("?")  # a grouped copy may show another version: adopt nothing
    return out


def descriptions_by_version(descs) -> dict:
    """(id, sha) -> source for every valid equation description in ``descs``."""
    out = {}
    for d in descs:
        t = latex.parse_description(d)
        if t and t.valid:
            out[(t.id, t.sha)] = latex.normalize(t.source)
    return out
