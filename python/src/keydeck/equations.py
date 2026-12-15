"""Equation files of a deck (or of a loose document): sources, PDFs, index, cache.

Nothing here talks to Keynote.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import latex
from .deck import Config, Deck, KeydeckError, cache_dir, loose_config
from .latex import Compiled, EqSource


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

    def pdf_for_text(self, text: str, eq_id: str) -> Compiled:
        """Compiled PDF for a .tex text. In a deck, equations/<id>.pdf (recompiled when
        stale); for a loose document, a cache file keyed by the text's sha."""
        sha = latex.sha8(text)
        dest = self.pdf_path(eq_id) if self.eq_dir is not None else self.work / "pdf" / f"{sha}.pdf"
        if dest.is_file():
            try:
                m = latex.read_pdf_meta(dest)
            except Exception:  # unreadable PDF: recompile
                m = None
            if m and m["source"] == text and (self.eq_dir is None or m["id"] == eq_id):
                return Compiled(dest, m["width"], m["height"], m["depth"])
        comp = self.compile_text(text, f"{eq_id}", eq_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(comp.pdf, dest)
        return Compiled(dest, comp.width, comp.height, comp.depth)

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

    def geometry_for(self, text: str) -> dict:
        """{width, height, depth} at 10 pt for a .tex text (cache, else compile)."""
        sha = latex.sha8(text)
        g = self.cache.get(sha)
        if g:
            return g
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
        idx = self.index()
        hist = idx.setdefault(eq_id, [])
        if sha not in hist:
            hist.append(sha)
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(idx, indent=1, sort_keys=True) + "\n")
            os.replace(tmp, p)

    def classify(self, tag: latex.Tag) -> str:
        """One of "loose", "missing", "corrupt", "insync", "stale", "foreign".

        foreign: the description is intact, the file differs, and this deck has never
        placed that sha under that id (a paste from another deck with a colliding id).
        """
        if self.eq_dir is None:
            return "loose"
        file_text = self.read_text(tag.id)
        if file_text is None:
            return "missing"
        if not tag.valid:
            return "corrupt"
        if file_text == latex.normalize(tag.source):
            return "insync"
        hist = self.index().get(tag.id, [])
        if hist and tag.sha not in hist:
            return "foreign"
        return "stale"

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
