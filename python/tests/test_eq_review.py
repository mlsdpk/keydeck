"""Regression tests for the second review of the equation editor: which copy and
which version apply edits, foreign pastes, baselines, Revert to Previous, Undo in
Keynote, imports, the registry and the AppleScript glue. All pure (FakeKeynote)."""

import os
import threading
import zipfile

import pytest
from test_eq_states import V1, V2, image, payload
from test_regressions import FakeKeynote, selection_of

from keydeck import build, deckyaml, keynote, latex, ops, sync
from keydeck.deck import Deck
from keydeck.equations import EqContext, identify

V3 = latex.EqSource(r"E=mc^4", 40, "", "display").text()


def built(ctx, eq_id, text):
    """As keydeck build leaves an equation: .tex, index entry and its first version."""
    ctx.write_text(eq_id, text)
    ctx.index_add(eq_id, latex.sha8(text))
    ctx.remember(eq_id, text)


def edited(ctx, eq_id, *texts):
    """Applies ``texts`` in turn, as the editor does (each one an edit of the last)."""
    old = None
    for text in texts:
        with ctx.placing(eq_id, text, ctx.compiled(text)) as placed:
            ctx.commit_version(eq_id, text, placed, old=old)
        old = (latex.sha8(text), text)


def src(body):
    return latex.EqSource(body, 40, "", "display").text()


# --- 1: foreign pastes keep this deck's equation ------------------------------------------


def test_foreign_paste_with_description_gets_a_new_id(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    mine = src("a+b")
    built(ctx, "eq-main", mine)  # this deck's eq-main, on no slide now
    fk = FakeKeynote(
        monkeypatch, deck, selection=selection_of(deck, image("eq-main", src("\\nabla f")))
    )
    sel = ops.eq_selection(deck)
    assert sel["body"] == r"\nabla f"  # the editor shows the pasted equation
    r = ops.eq_apply(payload(deck, sel["target"], body=r"\nabla g"))
    assert r["ok"] and r["id"] != "eq-main"
    assert ctx.read_text("eq-main") == mine
    assert ctx.read_text(r["id"]) == src(r"\nabla g")
    assert fk.placed[-1]["file"].startswith(r["id"] + ".")


def test_fast_path_foreign_without_description_or_source(deck, monkeypatch):
    """The pasted version is unknown here (no description, not in the sha store): the
    target carries no text, and the fast path must still not overwrite eq-main."""
    ctx = EqContext.for_deck(deck)
    mine = src("a+b")
    built(ctx, "eq-main", mine)
    img = image("eq-main", mine, desc=False)
    img["file"] = latex.eq_file_name("eq-main", "0badc0de")
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = {
        "doc_id": FakeKeynote.DOC_ID,
        "document": str(deck.key_path),
        "slide": 3,
        "index": 1,
        "file": img["file"],
        "tag": "",
        "id": "eq-main",
        "sha": "0badc0de",
        "text": None,
        "w10": 30.0,
        "d10": 2.0,
    }
    r = ops.eq_apply(payload(deck, target, body="q"))
    assert r["ok"] and r["id"] != "eq-main" and ctx.read_text("eq-main") == mine
    assert fk.placed[-1]["file"].startswith(r["id"] + ".")


# --- 2: the copy the editor was opened on wins ------------------------------------------


def test_opened_copy_beats_the_selected_duplicate(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2)
    img = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = ops.eq_selection(deck)["target"]  # slide 3, image 1
    fk.slides[0].append(dict(img, x=10))  # a pasted copy on slide 1
    fk.selected = (1, 1)  # the user clicks it while the editor is open
    r = ops.eq_apply(payload(deck, target, body="q"))
    assert r["ok"] and r["slide"] == 3
    assert r["id"] != "eq-main"  # two copies: copy-on-write
    assert latex.parse_description(fk.image(1, 1)["desc"]).id == "eq-main"


def test_selection_breaks_ties_only(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2)
    img = image("eq-main", V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = ops.eq_selection(deck)["target"]
    # the opened copy is gone; two copies elsewhere, one of them selected
    fk.slides[2][:] = []
    fk.slides[0][:] = [dict(img, x=10), dict(img, x=500)]
    fk.selected = (1, 2)
    r = ops.eq_apply(payload(deck, target, body="q"))
    assert r["ok"] and r["slide"] == 1
    assert fk.image(1, 1)["x"] == 10  # the unselected copy is untouched


# --- 3: baselines when the slide's version is unknown ------------------------------------


def test_stale_built_equation_keeps_its_baseline(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    tall = src(r"\frac{a}{b_{j}}")
    built(ctx, "eq-main", tall)
    g = ctx.geometry_for(tall)
    img = image("eq-main", tall, x=100, y=300, w=g["width"] * 4, h=g["height"] * 4)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    baseline = img["y"] + img["h"] - g["depth"] * 4
    ctx.write_text("eq-main", src(r"\frac{a}{c_{j}}"))  # edited by hand: stale image
    sel = ops.eq_selection(deck)
    assert sel["stale"] and sel["target"]["d10"] == pytest.approx(g["depth"])
    assert ops.eq_apply(payload(deck, sel["target"], body=r"\frac{a}{d_{j}}"))["ok"]
    new, g2 = fk.image(3, 1), ctx.geometry_for(src(r"\frac{a}{d_{j}}"))
    assert abs(new["y"] + new["h"] - g2["depth"] * 4 - baseline) <= 1


def test_unknown_version_uses_the_measured_geometry(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    built(ctx, "eq-main", V1)
    img = image("eq-main", V1, desc=False, x=100, y=300, w=120, h=60)
    img["file"] = latex.eq_file_name("eq-main", latex.sha8(V1))
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    target = {**ops.eq_selection(deck)["target"], "text": None, "w10": 30.0, "d10": 5.0}
    target["sha"] = "0badc0de"  # a version keydeck cannot read
    ctx.index_add("eq-main", "0badc0de")
    assert ops.eq_apply(payload(deck, target, body="q"))["ok"]
    new, g = fk.image(3, 1), ctx.geometry_for(src("q"))
    baseline = 300 + 60 - 5.0 * (120 / 30.0)
    assert abs(new["y"] + new["h"] - g["depth"] * 4 - baseline) <= 1


# --- 4: damaged descriptions stay editable ------------------------------------------------


def _damaged(eq_id, text):
    img = image(eq_id, text)
    img["desc"] = img["desc"].replace("mc^2", "mc^2 ")  # edited: the sha no longer matches
    img["file"] = f"{eq_id}.pdf"  # placed by an older keydeck
    return img


def test_loose_document_with_an_edited_description(tmp_path, monkeypatch):
    from types import SimpleNamespace

    doc = SimpleNamespace(key_path=tmp_path / "talk.key")
    FakeKeynote(monkeypatch, doc, selection=selection_of(doc, _damaged("eq-x", V1)))
    sel = ops.eq_selection(None)
    assert sel["kind"] == "equation" and sel["body"] == "E=mc^2 "


def test_deck_without_the_tex_file_opens_the_description(deck, monkeypatch):
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, _damaged("eq-x", V1)))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["id"] == "eq-x"


def test_no_source_gives_a_message(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    built(ctx, "eq-main", V1)
    img = image("eq-main", V1, desc=False)
    img["file"] = latex.eq_file_name("eq-main", "0badc0de")
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "other" and "no source" in sel["message"]


# --- 5: a "selection" apply finds the deck ------------------------------------------------


def test_selection_target_without_deck_records_in_the_deck(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    built(ctx, "eq-main", V1)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    locked = []
    real_lock = ops._lock

    def spy(d, timeout=None):
        locked.append(d.root if d else None)
        return real_lock(d, timeout)

    monkeypatch.setattr(ops, "_lock", spy)
    p = payload(deck, "selection", body="E=mc^9")
    p.pop("deck")
    assert ops.eq_apply(p)["ok"]
    assert "mc^9" in ctx.read_text("eq-main") and locked == [deck.root]


def test_old_target_without_id_edits_the_selection(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    built(ctx, "eq-main", V1)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    old = {"slide": 3, "index": 1, "file": "eq-main.pdf", "tag": "texkey:eq-main"}
    r = ops.eq_apply(payload(deck, old, body="E=mc^9"))
    assert r["ok"] and r["id"] == "eq-main" and "mc^9" in ctx.read_text("eq-main")


# --- 6: Revert to Previous ----------------------------------------------------------------


def test_revert_after_the_first_edit_of_a_built_equation(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    built(ctx, "eq-main", V1)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    sel = ops.eq_selection(deck)
    assert sel["previous"] is None
    assert ops.eq_apply(payload(deck, sel["target"], body="E=mc^3"))["ok"]
    prev = ops.eq_selection(deck)["previous"]
    assert prev["body"] == "E=mc^2" and prev["sha"] == latex.sha8(V1)


def test_previous_is_the_version_before_the_last_edit(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2, V3)
    assert ctx.previous_version("eq-main", latex.sha8(V3))[1] == V2
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V3)))
    sel = ops.eq_selection(deck)
    assert ops.eq_apply(payload(deck, sel["target"], body="E=mc^3"))["ok"]  # revert to V2
    fk.selected = (3, 1)
    prev = ops.eq_selection(deck)["previous"]
    assert prev["body"] == "E=mc^4"  # the version the revert replaced, not V1


def test_build_remembers_the_built_version(deck):
    ctx = EqContext.for_deck(deck)
    ctx.write_text("eq-a", V2)
    data = {
        "version": 1,
        "slides": [
            {
                "layout": "Title & Bullets",
                "title": "T",
                "objects": [{"equation": "eq-a", "x": 1, "y": 1}],
            }
        ],
    }
    build.build_keyx(deck, data, deck.scratch / "b.keyx")
    assert ctx.version_text("eq-a", latex.sha8(V2)) == V2
    assert (ctx.history_dir / f"eq-a.{latex.sha8(V2)}.tex").is_file()


# --- 7: Undo in Keynote: deck.key is the source of truth ---------------------------------


def _undo_to_v1(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    sel = ops.eq_selection(deck)
    assert ops.eq_apply(payload(deck, sel["target"], body="E=mc^3"))["ok"]
    fk.slides[2][:] = [image("eq-main", V1)]  # Cmd-Z: the V1 image is back
    fk.selected = (3, 1)
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")
    return ctx, fk


def test_undo_in_keynote_then_sync_follows_the_slide(deck, monkeypatch):
    ctx, fk = _undo_to_v1(deck, monkeypatch)
    sel = ops.eq_selection(deck)
    assert sel["body"] == "E=mc^2" and not sel["stale"]  # what is on the slide
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V1


def test_undo_in_keynote_then_refresh_does_not_redo(deck, monkeypatch):
    ctx, fk = _undo_to_v1(deck, monkeypatch)
    n = len(fk.placed)
    r = ops.eq_refresh(deck)
    assert r["adopted"] == ["eq-main"] and len(fk.placed) == n
    assert ctx.read_text("eq-main") == V1


def test_two_versions_on_slides_keep_the_file(deck, monkeypatch):
    ctx, fk = _undo_to_v1(deck, monkeypatch)
    fk.slides[0][:] = [image("eq-main", V2)]  # another copy still shows V2
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V2


# --- grouped copies count as duplicates --------------------------------------------------


def test_grouped_copy_forces_copy_on_write(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    img = image("eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    fk.grouped_images = [{"file": img["file"], "desc": img["desc"]}]  # Cmd-D, then grouped
    sel = ops.eq_selection(deck)
    assert sel["duplicates"] == 2
    r = ops.eq_apply(payload(deck, sel["target"], body="q"))
    assert r["ok"] and r["id"] != "eq-main" and ctx.read_text("eq-main") == V1


# --- history and temp files ---------------------------------------------------------------


def test_failed_apply_leaves_no_history_or_placement_copy(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    sel = ops.eq_selection(deck)

    def broken(*a, **k):
        raise keynote.KeynoteError("Keynote got an error", -10000)

    monkeypatch.setattr(keynote, "replace_equation", broken)
    edits = ctx.edits()
    with pytest.raises(keynote.KeynoteError):
        ops.eq_apply(payload(deck, sel["target"], body="q"))
    sha = latex.sha8(src("q"))
    assert ctx.edits() == edits and sha not in ctx.index()["eq-main"]
    assert not (ctx.history_dir / f"eq-main.{sha}.tex").exists()
    assert not [p for p in (ctx.work / "place").rglob("*") if p.is_file()]
    assert fk.placed == []


def test_compile_cache_tolerates_concurrent_writers(deck):
    ctx = EqContext.for_deck(deck)
    comp = ctx.compiled(V1)
    errors = []

    def worker():
        try:
            for _ in range(20):
                ctx._keep_compiled(V1, comp.pdf)
        except Exception as e:  # pragma: no cover - the failure being tested
            errors.append(e)

    ts = [threading.Thread(target=worker) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == [] and latex.read_pdf_meta(comp.pdf)["source"] == V1
    assert not list(comp.pdf.parent.glob("*.tmp"))


# --- AppleScript glue ---------------------------------------------------------------------


def test_documents_reads_each_document_by_reference(monkeypatch):
    monkeypatch.setattr(keynote, "is_running", lambda: True)
    rows = [["a.key", "ID-A", "/x/a.key"], ["Untitled", "ID-B", ""]]
    monkeypatch.setattr(keynote, "_lit", lambda body, *a, timeout=120: rows)
    assert keynote.documents() == [
        {"name": "a.key", "path": "/x/a.key", "id": "ID-A"},
        {"name": "Untitled", "path": None, "id": "ID-B"},
    ]


def test_script_errors_read_as_sentences(monkeypatch):
    import subprocess

    def fake(*a, **k):
        return subprocess.CompletedProcess(
            a, 1, "", "execution error: keydeck: the equation changed in Keynote (1011)"
        )

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(keynote.KeynoteError) as e:
        keynote._run("return 1")
    assert e.value.code == 1011 and "keydeck:" not in str(e.value)
    assert str(e.value).startswith("The equation changed in Keynote")


def test_import_closes_a_document_that_opens_late(tmp_path, monkeypatch):
    keyx = tmp_path / "deck.keyx"
    keyx.write_bytes(b"x")
    closed, calls, timeouts = [], [], []
    monkeypatch.setattr(keynote, "IMPORT_CLEANUP", 5)

    def fake_lit(body, *args, timeout=120):
        timeouts.append(timeout)
        raise keynote.KeynoteError("Keynote did not answer within 60 s")

    def fake_docs(timeout=120):
        timeouts.append(timeout)
        calls.append(1)
        token = next(tmp_path.glob("keydeck-import-*"), None)
        if len(calls) < 2 or token is None:
            return [{"name": "user.key", "id": "USER"}]
        return [{"name": "user.key", "id": "USER"}, {"name": token.stem, "id": "LATE"}]

    def fake_run(body, *args, timeout=120, literal=False):
        timeouts.append(timeout)
        if body is keynote._CLOSE_NOSAVE:
            closed.append(args[0])
        return "1"

    monkeypatch.setattr(keynote, "_lit", fake_lit)
    monkeypatch.setattr(keynote, "_run", fake_run)
    monkeypatch.setattr(keynote, "documents", fake_docs)
    monkeypatch.setattr(keynote.time, "sleep", lambda s: None)
    with pytest.raises(keynote.KeynoteError):
        keynote.import_keyx(keyx, tmp_path / "deck.key", [False])
    assert closed == ["LATE"]
    assert sum(timeouts) <= keynote.IMPORT_BUDGET  # bounded, even when every step times out


# --- 18: imports recognise equations by file name ------------------------------------------


def test_import_recognises_an_equation_without_description(tmp_path, monkeypatch):
    from keydeck.deck import new_deck
    from keydeck.importer import import_keyx

    src_deck, _ = new_deck("src", "T", tmp_path)
    ctx = EqContext.for_deck(src_deck)
    ctx.write_text("eq-a", V2)
    data = {
        "version": 1,
        "slides": [
            {
                "layout": "Title & Bullets",
                "title": "T",
                "objects": [{"equation": "eq-a", "x": 100, "y": 100}],
            }
        ],
    }
    out = tmp_path / "plain.keyx"
    with monkeypatch.context() as m:
        m.setattr(latex, "make_description", lambda eq_id, text: "")  # Undo removed it
        build.build_keyx(src_deck, data, out)
    import_keyx(out, "imported", tmp_path / "i", git=False)
    deck = Deck.load(tmp_path / "i" / "imported")
    y = deckyaml.load(deck.yaml_path)
    assert {"equation": "eq-a"}.items() <= y["slides"][0]["objects"][0].items()
    assert EqContext.for_deck(deck).read_text("eq-a") == V2
    assert identify(EqContext.for_deck(deck), "", latex.eq_file_name("eq-a", latex.sha8(V2)))


# --- third review: hand edits of the .tex file win over the slide ---------------------------


def _saved(deck):
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")


def test_hand_edit_back_to_an_earlier_version_then_refresh(deck, monkeypatch):
    """README: after editing a .tex file directly, run keydeck eq refresh."""
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    ctx.write_text("eq-main", V1)  # git checkout HEAD~1 -- equations/eq-main.tex
    _saved(deck)
    assert ctx.classify(latex.parse_description(fk.image(3, 1)["desc"])) == "stale"
    r = ops.eq_refresh(deck)
    assert r["adopted"] == [] and r["replaced"] == [{"slide": 3, "id": "eq-main"}]
    assert ctx.read_text("eq-main") == V1
    assert latex.parse_description(fk.image(3, 1)["desc"]).sha == latex.sha8(V1)


def test_hand_edit_back_then_sync_keeps_the_file(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2)
    FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V2)))
    ctx.write_text("eq-main", V1)
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")  # Keynote autosaves: TeXKey syncs
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V1


def test_undo_twice_in_keynote_adopts_the_first_version(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1, V2, V3)  # the file holds V3, the last version keydeck wrote
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    _saved(deck)
    assert ctx.classify(latex.parse_description(fk.image(3, 1)["desc"])) == "reverted"
    assert ops.eq_refresh(deck)["adopted"] == ["eq-main"] and fk.placed == []
    assert ctx.read_text("eq-main") == V1


def test_a_grouped_copy_of_another_version_blocks_adoption(deck, monkeypatch):
    ctx, fk = _undo_to_v1(deck, monkeypatch)
    v2 = image("eq-main", V2)
    fk.grouped_images = [{"file": v2["file"], "desc": v2["desc"]}]
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V2


# --- sync never adopts an equation without a source ---------------------------------------


def test_sync_leaves_an_unsourced_foreign_copy_alone(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    img = image("eq-main", src(r"\nabla f"), desc=False)  # from another machine
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")
    ids = ctx.ids()
    r = sync.sync(deck, settle=0, commit=False)
    assert r["retagged"] == [] and fk.descs == [] and ctx.ids() == ids
    assert r["unsourced"] == [{"slide": 3, "id": "eq-main"}]
    objs = deckyaml.load(deck.yaml_path)["slides"][2].get("objects", [])
    assert not any("equation" in o for o in objs)
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "other" and "no source" in sel["message"]


# --- a placement that outlives its time limit --------------------------------------------


def test_timed_out_apply_keeps_the_version(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    sel = ops.eq_selection(deck)
    real = fk.replace_equation

    def late(*a, **k):
        real(*a, **k)  # Keynote places it after keydeck stopped waiting
        raise keynote.KeynoteError("Keynote did not answer within 60 s", keynote.TIMEOUT)

    monkeypatch.setattr(keynote, "replace_equation", late)
    with pytest.raises(keynote.KeynoteError):
        ops.eq_apply(payload(deck, sel["target"], body="q"))
    tag = latex.parse_description(fk.image(3, 1)["desc"])
    assert tag.sha in ctx.index()["eq-main"]
    assert ctx.classify(tag) != "foreign"  # the user's own new image, not a paste
    assert ctx.version_text("eq-main", tag.sha) == src("q")


# --- grouped copies ------------------------------------------------------------------------


def test_a_retagged_grouped_copy_counts_under_its_new_id(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    img = image("eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, img))
    other = latex.make_description("eq-other", V1)
    fk.grouped_images = [{"file": img["file"], "desc": other}]  # same data, retagged
    sel = ops.eq_selection(deck)
    assert sel["duplicates"] == 1
    r = ops.eq_apply(payload(deck, sel["target"], body="q"))
    assert r["ok"] and r["id"] == "eq-main"


# --- edits.json -------------------------------------------------------------------------


def test_edits_file_tolerates_damage_and_concurrent_writers():
    ctx = EqContext.loose()
    ctx.edits_path.parent.mkdir(parents=True, exist_ok=True)
    ctx.edits_path.write_text("{not json")
    assert ctx.edits() == []

    def worker(n):
        for i in range(10):
            ctx.record_edit(f"eq-{n}", f"{i:08x}", f"{i + 1:08x}")

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(ctx.edits()) == 50


# --- registry on file systems without locks, and import --force ---------------------------


def test_registry_works_without_file_locks(tmp_path, monkeypatch):
    import errno
    import fcntl

    from keydeck import deck as deckmod

    def no_locks(fd, op):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "flock", no_locks)
    d, _ = deckmod.new_deck("talk", None, tmp_path)
    assert deckmod.register(d.root, force=True) and deckmod.registry() == [str(d.root)]


def test_new_deck_survives_an_unwritable_registry(tmp_path, monkeypatch):
    from keydeck import deck as deckmod

    def broken(root, force=False):
        raise PermissionError("read-only")

    monkeypatch.setattr(deckmod, "register", broken)
    d, _ = deckmod.new_deck("talk", None, tmp_path)
    assert (d.root / "keydeck.toml").is_file()


def test_import_force_swaps_the_folder_under_the_registry_lock(tmp_path, monkeypatch):
    import contextlib
    from pathlib import Path

    from keydeck import importer

    renames = []
    held = []

    @contextlib.contextmanager
    def spy_lock():
        held.append(True)
        try:
            yield
        finally:
            held.pop()

    real_rename = Path.rename

    def rename(self, target):
        renames.append((self.name, bool(held)))
        return real_rename(self, target)

    from keydeck.deck import new_deck

    src_deck, _ = new_deck("src", "T", tmp_path)
    out = tmp_path / "plain.keyx"
    build.build_keyx(src_deck, {"version": 1, "slides": [{"layout": "Title", "title": "T"}]}, out)
    importer.import_keyx(out, "imported", tmp_path / "i", git=False)
    monkeypatch.setattr(importer, "registry_lock", spy_lock)
    monkeypatch.setattr(Path, "rename", rename)
    importer.import_keyx(out, "imported", tmp_path / "i", git=False, force=True)
    # the old folder moved aside and the new one moved in, both under the lock
    swap = [(n, h) for n, h in renames if n in ("imported", f".imported.importing-{os.getpid()}")]
    assert [n for n, _ in swap] == ["imported", f".imported.importing-{os.getpid()}"]
    assert all(h for _, h in swap)


# --- final review: unreadable groups, lock files, eq set on a closed deck -----------------


def test_unreadable_groups_count_as_possible_duplicates(deck, monkeypatch):
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    fk.grouped_ok = False
    sel = ops.eq_selection(deck)
    assert sel["duplicates"] >= 2
    r = ops.eq_apply(payload(deck, sel["target"], body="q"))  # 1013 in the fast path
    assert r["ok"] and r["id"] != "eq-main" and ctx.read_text("eq-main") == V1


def test_unreadable_groups_block_adoption(deck, monkeypatch):
    ctx, fk = _undo_to_v1(deck, monkeypatch)
    fk.grouped_ok = False
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V2  # a grouped copy might still show V2
    assert ops.eq_refresh(deck)["adopted"] == []


def test_group_scan_never_asks_keynote_about_each_group():
    script = keynote._group_scan_script(3)
    assert "leafCount(gs, 2)" in script and "leafCount(gs, 4)" in script
    assert "every group of every group of every group of every slide of d" in script
    assert "return {false, out}" in script  # deeper than 3 levels, or a failed read
    assert "on groupScan(d)" in keynote.PRELUDE


def test_sync_never_commits_lock_files(tmp_path):
    from keydeck.deck import commit_all, git_run, new_deck

    d, _ = new_deck("talk", None, tmp_path)
    (d.eq_dir / ".index.json.lock").write_text("")
    (d.eq_dir / ".history").mkdir(exist_ok=True)
    (d.eq_dir / ".history" / "edits.json.lock").write_text("")
    (d.eq_dir / ".history" / "edits.json").write_text("[]\n")
    # a lock file an older keydeck committed
    (d.eq_dir / "old.lock").write_text("")
    git_run(d.root, "add", "-f", "equations/old.lock")
    git_run(d.root, "commit", "-q", "-m", "old")
    commit_all(d, "sync")
    tracked = git_run(d.root, "ls-files").stdout.split()
    assert "equations/.history/edits.json" in tracked
    assert not [f for f in tracked if f.endswith(".lock")]
    assert "*.lock" in (d.root / ".gitignore").read_text()


def test_eq_set_on_a_closed_deck_is_placed_by_refresh(deck, monkeypatch):
    """eq set with the deck closed writes a version the slides do not show yet, so it
    is not recorded as written: like a hand edit, it wins until refresh places it
    (recording it would make the old slide look like an Undo and sync would drop it)."""
    ctx = EqContext.for_deck(deck)
    edited(ctx, "eq-main", V1)
    fk = FakeKeynote(monkeypatch, deck, selection=selection_of(deck, image("eq-main", V1)))
    monkeypatch.setattr(keynote, "is_open", lambda path: False)
    assert ops.eq_set(deck, "eq-main", body="E=mc^4")["replaced"] == 0
    assert ctx.last_written("eq-main") == latex.sha8(V1)
    monkeypatch.setattr(keynote, "is_open", lambda path: True)
    _saved(deck)
    sync.sync(deck, settle=0, commit=False)
    assert ctx.read_text("eq-main") == V3
    assert ops.eq_refresh(deck)["replaced"] == [{"slide": 3, "id": "eq-main"}]
    assert ctx.last_written("eq-main") == latex.sha8(V3)
    assert latex.parse_description(fk.image(3, 1)["desc"]).sha == latex.sha8(V3)
