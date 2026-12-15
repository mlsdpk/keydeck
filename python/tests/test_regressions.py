"""Regression tests for the review findings (no Keynote: AppleScript calls are faked)."""

import io
import json
import os
import subprocess
import time
import unicodedata
import zipfile
from pathlib import Path

import pytest

from keydeck import keynote, latex, ops, serve, sync
from keydeck.deck import (
    SYNC_MESSAGE,
    Config,
    KeydeckError,
    _head_is_amendable_sync,
    commit_all,
    deck_lock,
    git_run,
)
from keydeck.equations import EqContext

# --- fakes ------------------------------------------------------------------------


class FakeKeynote:
    """A small model of one open Keynote document, standing in for the AppleScript
    calls ops and sync make. ``selection`` (from selection_of) or ``document`` (from
    doc_with) seeds it. Records placements (``placed``) and description writes
    (``descs``)."""

    DOC_ID = "FAKE-DOC-ID"

    def __init__(self, monkeypatch, deck, *, selection=None, document=None):
        self.deck = deck
        self.placed = []
        self.descs = []
        self.saved = 0
        self.grouped = None
        self.grouped_images = []  # {"file", "desc"} of images inside groups
        self.grouped_ok = True  # False: Keynote could not list them all
        self.selected = None
        self.current = 1
        if document is not None:
            self.slides = [[dict(im) for im in s["images"]] for s in document["slides"]]
        else:
            self.slides = [[], [], []]
        if selection is not None:
            self.current = selection["slide"]
            for img in selection["items"]:
                if img.get("index"):
                    row = self.slides[selection["slide"] - 1]
                    while len(row) < img["index"]:
                        row.append({"x": 0, "y": 0, "w": 10, "h": 10, "desc": "", "file": "x.png"})
                    row[img["index"] - 1] = dict(img)
                    self.selected = (selection["slide"], img["index"])
                else:
                    self.grouped = dict(img)
            for t in selection.get("extra", []):
                self.slides[0].append(dict(t))
        for name in (
            "is_running",
            "is_open",
            "selection",
            "place_image",
            "replace_equation",
            "set_description",
            "save",
            "read_document",
            "image_at",
            "layouts",
        ):
            monkeypatch.setattr(keynote, name, getattr(self, name))

    # -- model helpers
    def image(self, slide, index):
        return self.slides[slide - 1][index - 1]

    @staticmethod
    def _full(im):
        return {"rot": 0, "opacity": 100, "locked": False, "desc": "", "file": "", **im}

    def is_running(self):
        return True

    def is_open(self, path):
        return True

    def selection(self, path, detail=False):
        items = []
        if self.grouped is not None:
            g = self._full(self.grouped)
            items.append({**g, "kind": "image", "index": 0, "slide": None})
        elif self.selected:
            si, ii = self.selected
            im = self._full(self.image(si, ii))
            items.append({**im, "kind": "image", "index": ii, "slide": si})
        descs = [[latex.normalize(im.get("desc") or "") for im in row] for row in self.slides]
        return {
            "doc_id": self.DOC_ID,
            "document": str(self.deck.key_path),
            "slide": self.current,
            "width": 1920,
            "height": 1080,
            "items": items,
            "desc_rows": descs,
            "file_rows": [[im.get("file") or "" for im in row] for row in self.slides],
            "tag_rows": [[latex.tag_line(d) for d in row] for row in descs],
            "tags": [latex.tag_line(d) for row in descs for d in row if latex.tag_line(d)],
            "grouped": [dict(g) for g in self.grouped_images],
            "grouped_ok": self.grouped_ok,
        }

    def _check(self, slide, index, expect_file, expect_tag):
        row = self.slides[slide - 1]
        if index < 1 or index > len(row):
            raise keynote.KeynoteError("changed", 1011)
        im = row[index - 1]
        if expect_file is not None and (im.get("file") or "") != expect_file:
            raise keynote.KeynoteError("changed", 1011)
        if expect_tag is not None and latex.tag_line(im.get("desc")) != expect_tag:
            raise keynote.KeynoteError("changed", 1011)
        return im

    def place_image(
        self,
        path,
        slide,
        file,
        x,
        y,
        w,
        h,
        description="",
        replace_index=0,
        rotation=0,
        opacity=100,
        locked=False,
        select=False,
        *,
        doc_id=None,
        expect_file=None,
        expect_tag=None,
    ):
        row = self.slides[slide - 1]
        if replace_index:
            self._check(slide, replace_index, expect_file, expect_tag)
            del row[replace_index - 1]
        new = {"x": round(x), "y": round(y), "w": round(w), "h": round(h)}
        row.append({**new, "desc": description, "file": Path(file).name})
        self.placed.append(
            {
                "slide": slide,
                **new,
                "desc": description,
                "replace": replace_index,
                "file": Path(file).name,
                "x_exact": x,
                "y_exact": y,
            }
        )
        if select:
            self.current, self.selected = slide, (slide, len(row))
        return {"slide": slide, "index": len(row), **new}

    def replace_equation(
        self,
        doc_id,
        slide,
        index,
        expect_file,
        expect_tag,
        check_id,
        pdf,
        description,
        w,
        h,
        depth,
        old_width10,
        old_depth10,
        select=True,
    ):
        if doc_id != self.DOC_ID:
            raise keynote.KeynoteError("Document is no longer open in Keynote", 1001)
        if slide < 1 or slide > len(self.slides):
            raise keynote.KeynoteError("changed", 1011)
        old = self._check(slide, index, expect_file, expect_tag)
        if check_id and not self.grouped_ok:
            raise keynote.KeynoteError("groups", 1013)
        if check_id:
            n = 0
            for row in self.slides:
                for im in row:
                    t = latex.tag_line(im.get("desc"))
                    if t:
                        n += t == f"texkey:{check_id}" or t.startswith(f"texkey:{check_id} ")
                    else:  # as the AppleScript: starts with "<id>." and contains ".texkey"
                        f = im.get("file") or ""
                        n += f.startswith(check_id + ".") and ".texkey" in f
            for g in self.grouped_images:  # as the AppleScript's isCopy
                t, f = latex.tag_line(g.get("desc")), g.get("file") or ""
                if t:
                    n += t == f"texkey:{check_id}" or t.startswith(f"texkey:{check_id} ")
                else:
                    n += f.startswith(check_id + ".") and ".texkey" in f
            if n > 1:
                raise keynote.KeynoteError("duplicate", 1012)
        if old_width10 > 0:
            baseline = old["y"] + old["h"] - old_depth10 * (old["w"] / old_width10)
        else:
            baseline = old["y"] + old["h"]
        nx, ny = round(old["x"]), round(baseline - (h - depth))
        row = self.slides[slide - 1]
        del row[index - 1]
        new = {"x": nx, "y": ny, "w": round(w), "h": round(h)}
        row.append({**new, "desc": description, "file": Path(pdf).name})
        assert Path(pdf).is_file()
        self.placed.append(
            {"slide": slide, **new, "desc": description, "replace": index, "file": Path(pdf).name}
        )
        if select:
            self.current, self.selected = slide, (slide, len(row))
        return {"slide": slide, "index": len(row), **new}

    def set_description(self, path, slide, index, desc):
        self.descs.append((slide, index, desc))
        self.image(slide, index)["desc"] = desc

    def save(self, path):
        self.saved += 1

    def read_document(self, path):
        data = doc_with([[self._full(im) for im in row] for row in self.slides])
        data["grouped"] = [dict(g) for g in self.grouped_images]
        data["grouped_ok"] = self.grouped_ok
        return data

    def image_at(self, path, slide, index):
        im = self._full(self.image(slide, index))
        im["count"] = len(self.slides[slide - 1])
        return im

    def layouts(self, path):
        return {
            "slides": len(self.slides),
            "width": 1920,
            "height": 1080,
            "layouts": ["Title"],
            "skipped": [False] * len(self.slides),
        }


def eq_image(eq_id, text, x=200, y=500, w=300, h=40):
    return {
        "kind": "image",
        "index": 1,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "desc": latex.make_description(eq_id, text),
        "file": f"{eq_id}.pdf",
        "rot": 0,
        "opacity": 100,
        "locked": False,
    }


def selection_of(deck, img, tags=None):
    return {
        "document": str(deck.key_path),
        "slide": 3,
        "items": [img] if img else [],
        "tags": tags if tags is not None else ([img["desc"].split("\n")[0]] if img else []),
        "width": 1920,
        "height": 1080,
    }


def doc_with(images_per_slide):
    return {
        "width": 1920,
        "height": 1080,
        "layouts": ["Title"],
        "slides": [
            {
                "layout": "Title",
                "title_showing": True,
                "body_showing": True,
                "title": "",
                "body": "",
                "notes": "",
                "skipped": False,
                "images": imgs,
                "texts": [],
            }
            for imgs in images_per_slide
        ],
        "grouped": [],
    }


@pytest.fixture
def placed_eq(deck):
    """eq-main written, compiled and recorded in the index (as build would)."""
    ctx = EqContext.for_deck(deck)
    text = latex.EqSource(r"E=mc^2", 40, "", "display").text()
    ctx.pdf_for_text(text, "eq-main")
    ctx.write_text("eq-main", text)
    ctx.index_add("eq-main", latex.sha8(text))
    return ctx, text


FOREIGN = latex.EqSource(r"\nabla f", 40, "", "display").text()


# --- 1, 6: git coalescing -------------------------------------------------------------


def test_no_amend_after_push_without_upstream(deck, tmp_path):
    root = deck.root
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    (root / "a.txt").write_text("1")
    commit_all(deck, SYNC_MESSAGE, coalesce=True)
    git_run(root, "remote", "add", "origin", str(remote))
    git_run(root, "push", "-q", "origin", "main")  # no -u: no upstream configured
    (root / "a.txt").write_text("2")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "commit"


def test_coalescing_window_uses_author_date(deck):
    root = deck.root
    (root / "a.txt").write_text("1")
    nine_min_ago = int(time.time()) - 540
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", SYNC_MESSAGE, "--date", f"@{nine_min_ago}"],
        cwd=root,
        check=True,
    )
    assert _head_is_amendable_sync(root)
    # committer date is "now", but the 10-minute window counts from the author date
    assert not _head_is_amendable_sync(root, now=time.time() + 120)


# --- 2: build --force keeps deck.key on failure ------------------------------------------


def test_build_force_keeps_key_on_build_error(deck, monkeypatch):
    monkeypatch.setattr(keynote, "is_running", lambda: False)
    deck.key_path.write_bytes(b"old deck")
    deck.yaml_path.write_text(
        "version: 1\nslides:\n  - layout: Title\n    objects:\n      - equation: eq-missing\n"
    )
    with pytest.raises(KeydeckError):
        ops.build(deck, force=True, settle=0)
    assert deck.key_path.read_bytes() == b"old deck"
    assert not (deck.scratch / "backup").exists() or not any((deck.scratch / "backup").iterdir())


def test_build_force_restores_key_when_import_fails(deck, monkeypatch):
    monkeypatch.setattr(keynote, "is_running", lambda: False)
    deck.key_path.write_bytes(b"old deck")

    def boom(keyx, key, skipped):
        key.write_bytes(b"partial")
        raise keynote.KeynoteError("import failed")

    monkeypatch.setattr(keynote, "import_keyx", boom)
    with pytest.raises(KeydeckError, match="import failed"):
        ops.build(deck, force=True, settle=0)
    assert deck.key_path.read_bytes() == b"old deck"


# --- 3: foreign pastes --------------------------------------------------------------------


def test_classify(deck, placed_eq):
    ctx, text = placed_eq

    def tag(t):
        return latex.parse_description(latex.make_description("eq-main", t))

    assert ctx.classify(tag(text)) == "insync"
    assert ctx.classify(tag(FOREIGN)) == "foreign"
    old = latex.EqSource("E=0", 40, "", "display").text()
    ctx.index_add("eq-main", latex.sha8(old))
    assert ctx.classify(tag(old)) == "stale"  # keydeck never wrote this file: a hand edit
    ctx.mark_written("eq-main", latex.sha8(text))
    assert ctx.classify(tag(old)) == "reverted"  # an earlier placed version (Undo)
    ctx.write_text("eq-main", text + "% edited by hand\n")
    assert ctx.classify(tag(old)) == "stale"  # the hand-edited file wins until refresh
    ctx.write_text("eq-main", text)
    assert (
        ctx.classify(
            latex.parse_description(latex.make_description("eq-main", old).replace("E=0", "E=1"))
        )
        == "corrupt"
    )
    assert ctx.classify(tag(FOREIGN).__class__("eq-none", "abcdef12", FOREIGN)) == "missing"


def test_selection_of_foreign_shows_its_own_source(deck, placed_eq, monkeypatch):
    img = eq_image("eq-main", FOREIGN)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["stale"] is False
    assert sel["body"] == r"\nabla f"


def test_apply_on_foreign_gets_new_id(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    img = eq_image("eq-main", FOREIGN)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    r = ops.eq_apply(
        {
            "deck": str(deck.root),
            "id": "eq-main",
            "body": r"\nabla g",
            "size": 40,
            "color": "",
            "mode": "display",
        }
    )
    assert r["ok"] and r["id"] != "eq-main"
    assert ctx.read_text("eq-main") == text  # this deck's equation untouched
    assert r"\nabla g" in ctx.read_text(r["id"])
    assert fk.placed[0]["desc"].startswith(f"texkey:{r['id']} ")


def test_refresh_skips_foreign(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    fk = FakeKeynote(monkeypatch, deck, document=doc_with([[eq_image("eq-main", FOREIGN)]]))
    deck.key_path.write_bytes(b"x")
    r = ops.eq_refresh(deck)
    assert r["replaced"] == [] and r["skipped_foreign"] == [{"slide": 1, "id": "eq-main"}]
    assert fk.placed == []


def test_set_retags_foreign_instead_of_replacing(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    deck.key_path.write_bytes(b"x")
    doc = doc_with([[eq_image("eq-main", text)], [eq_image("eq-main", FOREIGN)]])
    fk = FakeKeynote(monkeypatch, deck, document=doc)
    r = ops.eq_set(deck, "eq-main", body="E=mc^3")
    assert r["replaced"] == 1 and r["slides"] == [1]
    new_id = r["retagged"][0]["to"]
    assert ctx.read_text(new_id) == FOREIGN
    assert fk.descs[0][2].startswith(f"texkey:{new_id} ")


def test_sync_gives_two_copies_of_one_paste_one_id(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    doc = doc_with([[eq_image("eq-main", FOREIGN)], [eq_image("eq-main", FOREIGN)]])
    fk = FakeKeynote(monkeypatch, deck, document=doc)
    deck.key_path.write_bytes(b"")
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")
    r = sync.sync(deck, settle=0, commit=False)
    assert len({t["to"] for t in r["retagged"]}) == 1 and len(r["retagged"]) == 2
    assert r["equations_written"] == [r["retagged"][0]["to"]]
    assert len(fk.descs) == 2


# --- 4, 5, 10: apply ------------------------------------------------------------------------


def test_apply_compile_error_leaves_no_tex(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, None))
    before = sorted(p.name for p in deck.eq_dir.iterdir())
    with pytest.raises(latex.LatexError):
        ops.eq_apply(
            {
                "deck": str(deck.root),
                "body": r"\broken{",
                "size": 40,
                "color": "",
                "mode": "display",
                "target": "new",
            }
        )
    img = eq_image("eq-main", text)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    with pytest.raises(latex.LatexError):
        ops.eq_apply(
            {
                "deck": str(deck.root),
                "id": "eq-main",
                "body": r"\undefinedx",
                "size": 40,
                "color": "",
                "mode": "display",
            }
        )
    assert sorted(p.name for p in deck.eq_dir.iterdir()) == before
    assert ctx.read_text("eq-main") == text


def test_apply_does_not_overwrite_another_equation(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    other = latex.EqSource("y", 40, "", "display").text()
    ctx.write_text("eq-other", other)
    img = eq_image("eq-main", text)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    r = ops.eq_apply(
        {
            "deck": str(deck.root),
            "id": "eq-other",
            "body": "z",
            "size": 40,
            "color": "",
            "mode": "display",
        }
    )
    assert r["ok"] and r["id"] not in ("eq-other", "eq-main")
    assert ctx.read_text("eq-other") == other


def test_group_member_is_refused(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    img = dict(eq_image("eq-main", text), index=0)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "other" and "Ungroup it" in sel["message"]
    with pytest.raises(KeydeckError, match="Ungroup it in Keynote"):
        ops.eq_apply(
            {
                "deck": str(deck.root),
                "id": "eq-main",
                "body": "x",
                "size": 40,
                "color": "",
                "mode": "display",
            }
        )
    assert fk.placed == []


# --- 7: locking and serve -------------------------------------------------------------------


def test_apply_times_out_on_busy_deck(deck, placed_eq, monkeypatch):
    ctx, text = placed_eq
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, eq_image("eq-main", text)))
    monkeypatch.setattr(ops, "APPLY_LOCK_TIMEOUT", 0.3)
    with deck_lock(deck), pytest.raises(KeydeckError, match="deck busy, try again"):
        ops.eq_apply(
            {"deck": str(deck.root), "body": "x", "size": 40, "color": "", "mode": "display"}
        )


def test_sync_waits_for_stability_before_locking(deck, monkeypatch):
    seen = {}

    def fake_wait(path, settle=2.0, timeout=60.0):
        # the lock must be free while waiting
        try:
            with deck_lock(deck, timeout=0):
                seen["free"] = True
        except TimeoutError:
            seen["free"] = False
        return False

    monkeypatch.setattr(sync, "wait_stable", fake_wait)
    deck.key_path.write_bytes(b"x")
    r = sync.sync(deck, settle=1)
    assert seen["free"] is True and "still being written" in r["skipped"]


def test_serve_preview_not_blocked_by_apply(deck, monkeypatch):
    def slow_apply(args):
        time.sleep(1.5)
        return {"ok": True, "id": "eq-001", "slide": 1, "replaced": False}

    monkeypatch.setattr(ops, "eq_apply", slow_apply)
    reqs = [
        {
            "seq": 1,
            "cmd": "apply",
            "deck": None,
            "body": "x",
            "size": 40,
            "color": "",
            "mode": "display",
            "target": "new",
        },
        {
            "seq": 2,
            "cmd": "preview",
            "deck": str(deck.root),
            "body": "a",
            "size": 40,
            "color": "",
            "mode": "display",
        },
    ]
    out = io.StringIO()
    serve.serve(io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n"), out)
    resps = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["seq"] for r in resps] == [2, 1]
    assert resps[0]["ok"] and resps[1]["ok"]


# --- 8: path matching ------------------------------------------------------------------------


def test_find_document_matches_same_file_not_same_string(tmp_path, monkeypatch):
    name = unicodedata.normalize("NFC", "Präsentation")
    d = tmp_path / name
    d.mkdir()
    key = d / "deck.key"
    key.write_bytes(b"x")
    nfd = str(tmp_path / unicodedata.normalize("NFD", name) / "deck.key")
    upper = str(tmp_path / name.upper() / "DECK.KEY")
    aliases = [r for r in (nfd, upper) if os.path.exists(r)]
    if not aliases:
        pytest.skip("needs a case- and normalization-insensitive file system (APFS)")
    for reported in aliases:
        monkeypatch.setattr(
            keynote, "documents", lambda r=reported: [{"name": "deck.key", "path": r, "id": "ID1"}]
        )
        assert keynote.find_document(key)["id"] == "ID1"
        assert keynote._d(key) == "ID1"
    monkeypatch.setattr(
        keynote,
        "documents",
        lambda: [{"name": "x", "path": str(tmp_path / "other.key"), "id": "ID2"}],
    )
    assert keynote.find_document(key) is None


# --- 9, 11, 12, 16: LaTeX and config ------------------------------------------------------------


def test_preamble_error_is_reported_as_preamble(deck):
    deck.preamble.write_text(
        "\\usepackage{amsmath}\n\\newcommand{\\R}{\\mathbb{R}}\n\\undefinedpreamblemacro\n"
    )
    r = ops.eq_preview({"deck": str(deck.root), "body": "x+y"})
    assert r["ok"] is False and r["where"] == "preamble" and r["line"] == 3
    deck.preamble.write_text("\\usepackage{amsmath}\n")
    r = ops.eq_preview({"deck": str(deck.root), "body": "x\n+\\nothere"})
    assert r["where"] == "body" and r["line"] == 2


def test_kd_prefix_reserved():
    for bad in ("kd-preamble", "kd-palette", "kd-x"):
        with pytest.raises(KeydeckError, match="reserved"):
            latex.validate_id(bad)
    assert latex.validate_id("eq-kd") == "eq-kd"


def test_palette_names_validated(tmp_path):
    p = tmp_path / "keydeck.toml"
    p.write_text('[palette]\nmy-blue = "#0000FF"\n')
    with pytest.raises(KeydeckError, match="letters and digits"):
        Config.load(p)
    p.write_text('[palette]\nblue2 = "#0000FF"\n')
    assert Config.load(p).palette == {"blue2": "#0000FF"}


def test_negative_depth_parsed():
    assert latex.parse_depth("KDDEPTH=-2.5pt\n") == -2.5
    assert latex.parse_depth("KDDEPTH=3.0pt\n") == 3.0
    assert latex.parse_depth("nothing") == 0.0


# --- 13, 15: zip slip, atomic index ----------------------------------------------------------------


def test_offline_sync_rejects_zip_slip(deck, monkeypatch, fixtures_dir):
    monkeypatch.setattr(keynote, "is_running", lambda: False)
    png = (fixtures_dir / "image.png").read_bytes()
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")
        z.writestr("Data/../../evil-1.png", png)
        z.writestr("Data/sub/dir-2.png", png)
        z.writestr("Data/.hidden-3.png", png)
        z.writestr("Data/ok-4.png", png)
    r = sync.sync(deck, settle=0, commit=False)
    assert r["images_added"] == ["images/ok.png"]
    assert not (deck.root.parent / "evil.png").exists()
    assert not (deck.root / "evil.png").exists()
    assert sorted(p.name for p in deck.images_dir.iterdir() if p.name != ".gitkeep") == ["ok.png"]
    assert sync._safe_name("ok.png") and not sync._safe_name("../x.png")


def test_index_write_is_atomic(deck):
    ctx = EqContext.for_deck(deck)
    ctx.index_add("eq-a", "12345678")
    ctx.index_add("eq-a", "abcdef12")
    assert ctx.index() == {"eq-a": ["12345678", "abcdef12"]}
    assert not list(deck.eq_dir.glob("*.tmp"))
