"""Equation images in every state Keynote can leave them in, without Keynote.

Keynote records each property of a new image as its own undo step, so Undo and Redo
pass through images without their description, at their natural size, and old and
new versions side by side. These tests drive ops and sync against the document model in
test_regressions.FakeKeynote.
"""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from test_regressions import FakeKeynote, selection_of

from keydeck import deck as deckmod
from keydeck import keynote, latex, ops, sync
from keydeck.equations import EqContext, identify

V1 = latex.EqSource(r"E=mc^2", 40, "", "display").text()
V2 = latex.EqSource(r"E=mc^3", 40, "", "display").text()


def image(eq_id, text, *, desc=True, x=200, y=500, w=None, h=None, ctx=None):
    """An equation image as apply places it: file named after the version."""
    if w is None and ctx is not None:
        g = ctx.geometry_for(text, eq_id)
        w, h = g["width"] * 4, g["height"] * 4
    return {
        "kind": "image",
        "index": 1,
        "x": x,
        "y": y,
        "w": w or 300,
        "h": h or 40,
        "desc": latex.make_description(eq_id, text) if desc else "",
        "file": latex.eq_file_name(eq_id, latex.sha8(text)),
        "rot": 0,
        "opacity": 100,
        "locked": False,
    }


def payload(deck, target, body="x^2", **kw):
    return {
        "deck": str(deck.root),
        "id": target.get("id") if isinstance(target, dict) else None,
        "body": body,
        "size": 40,
        "color": "",
        "mode": "display",
        "target": target,
        **kw,
    }


@pytest.fixture
def two_versions(deck):
    """eq-main placed as V1 and then edited to V2, as apply records them."""
    ctx = EqContext.for_deck(deck)
    old = None
    for text in (V1, V2):
        with ctx.placing("eq-main", text, ctx.compiled(text)) as placed:
            ctx.commit_version("eq-main", text, placed, old=old)
        old = (latex.sha8(text), text)
    return ctx


# --- recognition -------------------------------------------------------------------


def test_identify_prefers_a_valid_description(two_versions):
    ctx = two_versions
    i = identify(ctx, latex.make_description("eq-main", V1), "eq-main.pdf")
    assert (i.id, i.sha, i.text, i.via, i.retag) == (
        "eq-main",
        latex.sha8(V1),
        V1,
        "description",
        False,
    )


def test_identify_from_file_name_when_description_is_missing(two_versions):
    ctx = two_versions
    i = identify(ctx, "", latex.eq_file_name("eq-main", latex.sha8(V1)))
    assert (i.id, i.sha, i.text, i.via, i.retag) == ("eq-main", latex.sha8(V1), V1, "file", True)
    assert ctx.classify(i.tag) == "reverted"  # an older placed version (Undo in Keynote)


def test_identify_from_file_name_when_description_is_damaged(two_versions):
    ctx = two_versions
    bad = latex.make_description("eq-main", V1).replace("mc^2", "mc^9")
    i = identify(ctx, bad, latex.eq_file_name("eq-main", latex.sha8(V1)))
    assert i.via == "file" and i.text == V1


def test_identify_legacy_and_foreign_names(two_versions, deck):
    ctx = two_versions
    assert identify(ctx, "", "eq-main.pdf").id == "eq-main"  # placed before file names
    assert identify(ctx, "", "eq-main-3.pdf").id == "eq-main"
    assert identify(ctx, "", "photo.pdf") is None
    # a version keydeck has never seen, of an id this deck does not have: not editable
    assert identify(ctx, "", latex.eq_file_name("eq-zzz", "0123abcd")) is None


def test_versions_are_found_across_decks(two_versions, tmp_path):
    """The sha store covers pastes from another deck that lost their description."""
    other, _ = deckmod.new_deck("other", None, tmp_path / "o")
    octx = EqContext.for_deck(other)
    i = identify(octx, "", latex.eq_file_name("eq-main", latex.sha8(V1)))
    assert i is not None and i.text == V1 and octx.classify(i.tag) == "missing"


def test_parse_literal():
    p = keynote.parse_literal
    assert p('{"a\\"b\\\\c", 1, -2.5, 1.0E+3, missing value, true, {}, {x:1, |Doc|:"d"}}') == [
        'a"b\\c',
        1,
        -2.5,
        1000.0,
        None,
        True,
        [],
        {"x": 1, "doc": "d"},
    ]
    spec = p('{image 3 of slide 2 of document id "A, B" of application "Keynote"}')
    assert spec == ['image 3 of slide 2 of document id "A, B" of application "Keynote"']
    assert p('file "Macintosh HD:tmp:a b"') == "Macintosh HD:tmp:a b"


# --- selection ------------------------------------------------------------------


def test_selection_of_an_image_undo_left_without_description(deck, two_versions, monkeypatch):
    img = image("eq-main", V1, desc=False)  # V1 shown, description undone
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["id"] == "eq-main"
    # Undo in Keynote took the edit back: the editor shows what is on the slide
    assert sel["body"] == "E=mc^2"
    assert sel["stale"] is False and "lost its keydeck description" in sel["message"]
    t = sel["target"]
    assert t["file"] == img["file"] and t["tag"] == "" and t["sha"] == latex.sha8(V1)


def test_selection_size_follows_the_image_width(deck, two_versions, monkeypatch):
    ctx = two_versions
    img = image("eq-main", V2, ctx=ctx)
    img["w"] *= 1.5  # resized by hand in Keynote
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    assert ops.eq_selection(deck)["size"] == 60


def test_selection_offers_the_previous_version(deck, two_versions, monkeypatch):
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    sel = ops.eq_selection(deck)
    assert sel["previous"]["body"] == "E=mc^2" and sel["previous"]["sha"] == latex.sha8(V1)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    assert ops.eq_selection(deck)["previous"] is None  # the first version


def test_selection_of_nothing_names_the_document(deck, monkeypatch):
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, None))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "none" and sel["target"]["new"] is True
    assert sel["target"]["doc_id"] == FakeKeynote.DOC_ID


# --- apply ------------------------------------------------------------------------


def test_apply_restores_the_description_in_one_script(deck, two_versions, monkeypatch):
    img = image("eq-main", V2, desc=False)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = ops.eq_selection(deck)["target"]
    calls = []
    monkeypatch.setattr(keynote, "selection", lambda *a, **k: calls.append(a) or fk.selection(*a))
    r = ops.eq_apply(payload(deck, target, body="E=mc^4"))
    assert r == {"ok": True, "id": "eq-main", "slide": 3, "replaced": True}
    assert calls == []  # the fast path does not read the document again
    new = fk.image(3, 1)
    tag = latex.parse_description(new["desc"])
    assert tag.valid and tag.id == "eq-main" and "mc^4" in tag.source
    assert new["file"] == latex.eq_file_name("eq-main", tag.sha)
    assert two_versions.read_text("eq-main") == latex.normalize(tag.source)
    assert (deck.eq_dir / ".history" / f"eq-main.{tag.sha}.tex").is_file()


def test_apply_keeps_left_edge_and_baseline_of_a_moved_resized_image(
    deck, two_versions, monkeypatch
):
    ctx = two_versions
    img = image("eq-main", V2, ctx=ctx, x=640, y=300)
    img["w"] *= 2
    img["h"] *= 2  # resized to 80 pt
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["size"] == 80
    g = ctx.geometry_for(V2)
    baseline = 300 + img["h"] - g["depth"] * 8
    fk.image(3, 1).update(x=700, y=320)  # moved after the editor opened
    baseline += 20
    r = ops.eq_apply(payload(deck, sel["target"], body="E=mc^3", size=sel["size"]))
    assert r["ok"]
    new = fk.image(3, 1)
    text = latex.EqSource("E=mc^3", 80, "", "display").text()
    g2 = ctx.geometry_for(text)
    assert new["x"] == 700
    assert abs(new["y"] + new["h"] - g2["depth"] * 8 - baseline) <= 1


def test_apply_finds_the_equation_after_its_index_changed(deck, two_versions, monkeypatch):
    sel_img = dict(image("eq-main", V2), index=2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, sel_img))
    target = ops.eq_selection(deck)["target"]
    del fk.slides[2][0]  # the image before it was deleted (or undone)
    fk.selected = (3, 1)  # Keynote's selection follows the object
    r = ops.eq_apply(payload(deck, target, body="y"))
    assert r["ok"] and r["id"] == "eq-main" and len(fk.slides[2]) == 1
    assert "y" in latex.parse_description(fk.image(3, 1)["desc"]).source


def test_apply_ignores_a_different_selection(deck, two_versions, monkeypatch):
    other = dict(image("eq-other", latex.EqSource("z", 40, "", "display").text()), index=2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    target = ops.eq_selection(deck)["target"]
    fk.slides[2].append(other)
    fk.selected = (3, 2)  # the user clicked another equation while the editor was open
    r = ops.eq_apply(payload(deck, target, body="y"))
    assert r["ok"] and r["id"] == "eq-main"
    assert fk.slides[2][0]["file"].startswith("eq-other.")  # untouched
    assert latex.parse_description(fk.slides[2][1]["desc"]).id == "eq-main"


def test_old_version_reappearing_next_to_the_new_one(deck, two_versions, monkeypatch):
    """Undo of the delete brings the old image back beside the new one (same id)."""
    new = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, new))
    fk.slides[2].append(image("eq-main", V1, desc=False, x=900))  # the old one, restored
    sel = ops.eq_selection(deck)
    assert sel["duplicates"] == 2
    r = ops.eq_apply(payload(deck, sel["target"], body="E=mc^5"))
    assert r["ok"] and r["id"] != "eq-main"  # copy-on-write
    assert two_versions.read_text("eq-main") == V2  # the other copy keeps its source
    # the restored old copy is still a recognised, editable equation
    fk.selected = (3, 1)
    sel2 = ops.eq_selection(deck)
    assert sel2["kind"] == "equation" and sel2["id"] == "eq-main" and sel2["duplicates"] == 1
    r2 = ops.eq_apply(payload(deck, sel2["target"], body="E=mc^6"))
    assert r2 == {"ok": True, "id": "eq-main", "slide": 3, "replaced": True}


def test_duplicate_made_while_editor_open_is_copy_on_write(deck, two_versions, monkeypatch):
    img = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = ops.eq_selection(deck)["target"]
    fk.slides[2].append(dict(img, x=260))  # Cmd-D after the editor opened
    r = ops.eq_apply(payload(deck, target, body="q"))
    assert r["ok"] and r["id"] != "eq-main"
    assert two_versions.read_text("eq-main") == V2


def test_cmd_d_duplicate_then_edit(deck, two_versions, monkeypatch):
    img = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    fk.slides[2].append(dict(img, x=260))
    fk.selected = (3, 2)
    sel = ops.eq_selection(deck)
    assert sel["duplicates"] == 2
    r = ops.eq_apply(payload(deck, sel["target"], body="q"))
    assert r["ok"] and r["id"] != "eq-main"
    ids = [latex.parse_description(i["desc"]).id for i in fk.slides[2]]
    assert sorted(ids) == sorted(["eq-main", r["id"]])


def test_two_identical_copies_left_ambiguous_ask_for_a_selection(deck, two_versions, monkeypatch):
    img = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = dict(ops.eq_selection(deck)["target"], slide=1, index=9)
    fk.slides[2].append(dict(img))
    fk.selected = None
    r = ops.eq_apply(payload(deck, target, body="q"))
    assert r["ok"] is False and "Select it in Keynote" in r["error"] and r["detail"]


def test_apply_when_the_equation_is_gone(deck, two_versions, monkeypatch):
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    sel = ops.eq_selection(deck)
    fk.slides[2].clear()  # deleted, or undone past its creation
    fk.selected = None
    r = ops.eq_apply(payload(deck, sel["target"], body="q"))
    assert r["ok"] is False and r["gone"] is True and "Apply again" in r["error"]
    assert fk.placed == []
    # the editor then applies with a new-equation target for the same document
    r2 = ops.eq_apply(payload(deck, {"new": True, "doc_id": FakeKeynote.DOC_ID}, body="q"))
    assert r2["ok"] and r2["replaced"] is False and r2["id"] not in ("eq-main",)


def test_foreign_paste_without_description_gets_its_own_id(
    deck, two_versions, tmp_path, monkeypatch
):
    other, _ = deckmod.new_deck("other", None, tmp_path / "o")
    foreign = latex.EqSource(r"\nabla f", 40, "", "display").text()
    octx = EqContext.for_deck(other)
    octx.commit_version(
        "eq-main", foreign, octx.placement_file("eq-main", foreign, octx.compiled(foreign))
    )
    img = image("eq-main", foreign, desc=False)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["body"] == r"\nabla f"
    r = ops.eq_apply(payload(deck, sel["target"], body=r"\nabla g"))
    assert r["ok"] and r["id"] != "eq-main"
    assert two_versions.read_text("eq-main") == V2
    assert fk.placed[-1]["file"].startswith(r["id"] + ".")


def test_revert_to_previous_version(deck, two_versions, monkeypatch):
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    sel = ops.eq_selection(deck)
    prev = sel["previous"]
    r = ops.eq_apply(
        {**payload(deck, sel["target"]), **{k: prev[k] for k in ("body", "size", "color", "mode")}}
    )
    assert r["ok"] and r["id"] == "eq-main"
    tag = latex.parse_description(fk.image(3, 1)["desc"])
    assert latex.normalize(tag.source) == V1 and two_versions.read_text("eq-main") == V1
    assert two_versions.index()["eq-main"] == [latex.sha8(V1), latex.sha8(V2)]


def test_apply_reuses_the_preview_pdf(deck, two_versions, monkeypatch):
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    sel = ops.eq_selection(deck)
    p = payload(deck, sel["target"], body=r"\alpha+\beta")
    assert ops.eq_preview(p)["ok"]
    calls = []
    real = latex.compile_equation
    monkeypatch.setattr(latex, "compile_equation", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert ops.eq_apply(p)["ok"]
    assert calls == []
    assert fk.placed[-1]["file"].startswith("eq-main.")


def test_new_equation_goes_into_the_document_it_was_opened_on(deck, monkeypatch):
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, None))
    sel = ops.eq_selection(deck)
    r = ops.eq_apply(payload(deck, sel["target"], body="a+b"))
    assert r["ok"] and r["replaced"] is False
    new = fk.image(3, 1)
    assert new["file"] == latex.eq_file_name(r["id"], latex.parse_description(new["desc"]).sha)


# --- sync -------------------------------------------------------------------------


def _zip_key(deck):
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")


def test_sync_records_an_image_without_description_as_equation(deck, two_versions, monkeypatch):
    fk = FakeKeynote(
        monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2, desc=False))
    )
    _zip_key(deck)
    r = sync.sync(deck, settle=0, commit=False)
    assert r["images_added"] == [] and fk.descs == []  # no retag: it would clear Redo
    assert "equation: eq-main" in deck.yaml_path.read_text()


def test_delete_equation_then_sync(deck, two_versions, monkeypatch):
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    fk.slides[2].clear()
    _zip_key(deck)
    r = sync.sync(deck, settle=0, commit=True)
    assert r["ok"] and "eq-main" not in deck.yaml_path.read_text()
    assert two_versions.read_text("eq-main") == V2  # kept: Undo may bring the image back
    fk.selected = None
    r2 = ops.eq_apply(payload(deck, "new", body="w"))
    assert r2["ok"] and r2["id"] != "eq-main"  # the id is not reused


# --- registry ---------------------------------------------------------------------


def test_registry_skips_temporary_decks_unless_asked(tmp_path):
    assert "KEYDECK_REGISTER_TEMP" not in os.environ  # as for users: no fixture help
    d, _ = deckmod.new_deck("talk", None, tmp_path)
    assert deckmod.registry() == [] and not deckmod.registry_path().exists()
    assert deckmod.register(d.root, force=True) and deckmod.registry() == [str(d.root)]


def _listed(*paths):
    deckmod.registry_path().parent.mkdir(parents=True, exist_ok=True)
    deckmod.registry_path().write_text(json.dumps([str(p) for p in paths]))


def test_registry_reading_never_writes(tmp_path):
    a, _ = deckmod.new_deck("a", None, tmp_path)
    gone = tmp_path / "gone"
    _listed(a.root, gone)
    before = deckmod.registry_path().stat().st_mtime_ns
    assert deckmod.registry() == [str(a.root)]  # a deleted folder is left out
    assert deckmod.registry_path().stat().st_mtime_ns == before
    assert json.loads(deckmod.registry_path().read_text()) == [str(a.root), str(gone)]
    b, _ = deckmod.new_deck("b", None, tmp_path)
    deckmod.register(b.root, force=True)  # a change drops it from the file
    assert json.loads(deckmod.registry_path().read_text()) == [str(a.root), str(b.root)]


def test_registry_keeps_decks_in_transient_states(tmp_path):
    a, _ = deckmod.new_deck("a", None, tmp_path)
    (a.root / "keydeck.toml").unlink()  # mid git checkout
    moved = tmp_path / "renamed-parent" / "talk"  # its parent folder is missing
    vol = "/Volumes/keydeck-not-mounted/talk"
    _listed(a.root, moved, vol)
    b, _ = deckmod.new_deck("b", None, tmp_path)
    deckmod.register(b.root, force=True)  # any change prunes
    assert deckmod.registry() == [str(a.root), str(moved), vol, str(b.root)]
    assert deckmod.forget_missing() == [str(a.root), str(moved)]  # asked for: dropped
    assert deckmod.registry() == [vol, str(b.root)]


def test_registry_changes_do_not_lose_each_other(tmp_path):
    import threading

    roots = []
    for i in range(12):
        d = tmp_path / f"d{i}"
        d.mkdir()
        roots.append(d)
    ts = [threading.Thread(target=deckmod.register, args=(r, True)) for r in roots]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(deckmod.registry()) == sorted(str(r.resolve()) for r in roots)


def test_registry_guard_refuses_the_real_registry(monkeypatch):
    monkeypatch.delenv("KEYDECK_CONFIG_DIR")
    with pytest.raises(RuntimeError, match="real deck registry"):
        deckmod._write_registry([])


def test_cli_watch_forget(tmp_path):
    d, _ = deckmod.new_deck("talk", None, tmp_path)
    env = os.environ.copy()

    def cli(*args):
        r = subprocess.run(
            [sys.executable, "-m", "keydeck.cli", *args, "--json"],
            capture_output=True,
            text=True,
            env=env,
        )
        return json.loads(r.stdout)

    assert cli("list")["decks"] == []  # a deck in a temporary folder is not watched
    assert cli("watch", str(d.root))["ok"]  # unless asked
    assert cli("list")["decks"][0]["path"] == str(d.root)
    assert cli("forget", str(d.root))["removed"] == [str(d.root)]
    assert cli("list")["decks"] == []
    assert cli("forget", str(tmp_path / "nope"))["ok"] is False
    keep = Path.home() / "keydeck-test-no-such-parent" / "talk"  # not temporary, kept
    _listed(d.root, keep)
    assert cli("forget", "--temp")["removed"] == [str(d.root)]
    assert json.loads(deckmod.registry_path().read_text()) == [str(keep)]


# --- build import ---------------------------------------------------------------------


def test_import_failure_closes_the_untitled_document(tmp_path, monkeypatch):
    keyx = tmp_path / "deck.keyx"
    keyx.write_bytes(b"x")
    closed, opened = [], []

    def fake_lit(body, *args, timeout=120):
        if body is keynote._IMPORT_OPEN:
            opened.append(args[0])
            return ["DOC-1", "x"]
        if body is keynote._IMPORT_SAVE:
            raise keynote.KeynoteError("Keynote did not answer within 105 s")
        raise AssertionError(body)

    def fake_run(body, *args, timeout=120, literal=False):
        if body is keynote._CLOSE_NOSAVE:
            closed.append(args[0])
            return "1"
        return "1"

    monkeypatch.setattr(keynote, "_lit", fake_lit)
    monkeypatch.setattr(keynote, "_run", fake_run)
    monkeypatch.setattr(keynote, "documents", lambda timeout=120: [{"name": "other", "id": "USER"}])
    with pytest.raises(keynote.KeynoteError, match="did not save the built deck"):
        keynote.import_keyx(keyx, tmp_path / "deck.key", [False])
    assert closed == ["DOC-1"]  # never the user's documents
    assert "keydeck-import-" in opened[0] and not any(tmp_path.glob("keydeck-import-*"))
