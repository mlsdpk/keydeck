"""Keynote 16 behaviours the equation editor relies on, and apply timing.

Each test builds its own scratch deck (the ``built`` fixture of test_keynote) and
closes it without saving. Run with ``pytest -m keynote``.
"""

import time

import pytest
import yaml
from test_keynote import built  # noqa: F401  (fixture)

from keydeck import keynote, latex, ops

pytestmark = pytest.mark.keynote


def _set(doc, slide, index, prop, value):
    """Changes one property of an image, as the user would by hand."""
    keynote._run(
        'on run argv\ntell application id "com.apple.Keynote"\n'
        "set x to image ((item 3 of argv) as integer) of slide ((item 2 of argv) as integer) "
        "of document id (item 1 of argv)\n"
        f"set {prop} of x to {value}\nend tell\nend run",
        keynote._d(doc),
        str(slide),
        str(index),
    )


def _payload(deck, sel, body, **kw):
    return {
        "deck": str(deck.root),
        "id": sel.get("id"),
        "body": body,
        "size": kw.pop("size", sel.get("size") or 40),
        "color": "",
        "mode": "display",
        "target": sel["target"],
        **kw,
    }


def _images(doc, slide):
    return keynote.read_document(doc)["slides"][slide - 1]["images"]


def test_file_name_names_the_version_and_survives_reopen(built):  # noqa: F811
    deck, _ = built
    doc = deck.key_path
    keynote.select_image(doc, 3, 1)
    sel = ops.eq_selection(deck)
    assert ops.eq_apply(_payload(deck, sel, r"a^2+b^2=c^2"))["ok"]
    im = _images(doc, 3)[0]
    sha = latex.parse_description(im["desc"]).sha
    assert im["file"] == latex.eq_file_name("eq-main", sha)
    keynote.save(doc)
    keynote.close(doc, saving=False)
    keynote.open_document(doc, activate=False)
    assert _images(doc, 3)[0]["file"] == latex.eq_file_name("eq-main", sha)


def test_identical_sources_of_two_ids_keep_their_own_file_names(built):  # noqa: F811
    """Keynote stores identical image data once and reports the first name for it."""
    deck, _ = built
    doc = deck.key_path
    a = ops.eq_new(deck, 2, r"\pi r^2", eq_id="eq-a")
    b = ops.eq_new(deck, 2, r"\pi r^2", eq_id="eq-b")
    files = {latex.parse_description(i["desc"]).id: i["file"] for i in _images(doc, 2)}
    ctx = ops.EqContext.for_deck(deck)
    sha = latex.sha8(ctx.read_text("eq-a"))
    assert a["ok"] and b["ok"] and latex.sha8(ctx.read_text("eq-b")) == sha
    assert files == {"eq-a": f"eq-a.{sha}.texkey.pdf", "eq-b": f"eq-b.{sha}.texkey.pdf"}


def test_recognised_after_the_description_is_cleared(built):  # noqa: F811
    """The state Undo leaves after taking back the description of a new image."""
    deck, _ = built
    doc = deck.key_path
    keynote.select_image(doc, 3, 1)
    sel = ops.eq_selection(deck)
    assert ops.eq_apply(_payload(deck, sel, r"x+y"))["ok"]
    keynote.set_description(doc, 3, 1, "")
    keynote.select_image(doc, 3, 1)
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["id"] == "eq-main" and sel["body"] == "x+y"
    assert "lost its keydeck description" in sel["message"]
    r = ops.eq_apply(_payload(deck, sel, r"x+z"))
    assert r == {"ok": True, "id": "eq-main", "slide": 3, "replaced": True}
    tag = latex.parse_description(_images(doc, 3)[0]["desc"])
    assert tag.valid and tag.source.endswith("x+z\n")


def test_untagged_copy_at_the_centre_and_old_image_restored(built, scratch):  # noqa: F811
    """Undo states of a replace: the new image at its natural size in the middle of
    the slide without a description, next to the old image brought back. Both carry
    the file names and bytes Keynote had for them."""
    deck, _ = built
    doc = deck.key_path
    ctx = ops.EqContext.for_deck(deck)
    old_im = _images(doc, 3)[0]
    old_bytes = ctx.pdf_path("eq-main").read_bytes()  # what build placed
    keynote.select_image(doc, 3, 1)
    sel = ops.eq_selection(deck)
    assert ops.eq_apply(_payload(deck, sel, r"\beta"))["ok"]
    new_im = _images(doc, 3)[0]
    new_bytes = ctx.pdf_path("eq-main").read_bytes()  # what apply placed
    d = scratch / "undo-state"
    d.mkdir()
    (d / "old").mkdir()
    old = d / "old" / old_im["file"]
    old.write_bytes(old_bytes)
    new = d / new_im["file"]
    new.write_bytes(new_bytes)
    # the old version back beside it, as Undo of the delete restores it
    keynote.place_image(doc, 3, old, 900, 600, old_im["w"], old_im["h"], old_im["desc"])
    # and an untagged copy of the new version at the slide centre (natural size)
    keynote.place_image(doc, 3, new, 900, 480, 120, 50, "")
    imgs = _images(doc, 3)
    assert [i["file"] for i in imgs] == [new_im["file"], old_im["file"], new_im["file"]]
    for index in (3, 2, 1):
        keynote.select_image(doc, 3, index)
        s = ops.eq_selection(deck)
        assert s["kind"] == "equation" and s["id"] == "eq-main" and s["duplicates"] == 3
    # editing one copy gives it a new id; the others keep eq-main and stay editable
    keynote.select_image(doc, 3, 3)
    s = ops.eq_selection(deck)
    r = ops.eq_apply(_payload(deck, s, r"\gamma"))
    assert r["ok"] and r["id"] != "eq-main"
    keynote.select_image(doc, 3, 1)
    s = ops.eq_selection(deck)
    assert s["kind"] == "equation" and s["duplicates"] == 2


def test_grouped_copies_count_as_duplicates(built):  # noqa: F811
    """Copies inside groups (two levels deep) make apply copy-on-write."""
    deck, _ = built
    doc = deck.key_path
    data = yaml.safe_load(deck.yaml_path.read_text())
    copy = {"equation": "eq-main", "x": 0, "y": 0}
    inner = {"group": [{**copy, "y": 100}, {"text": "deep", "x": 300, "y": 100}], "x": 0, "y": 100}
    data["slides"][2]["objects"].append({"group": [copy, inner], "x": 900, "y": 700})
    deck.yaml_path.write_text(yaml.safe_dump(data, sort_keys=False))
    keynote.close(doc, saving=False)
    ops.build(deck, force=True, settle=0.5)
    assert keynote.is_open(doc)
    assert any(d["path"] == str(doc.resolve()) for d in keynote.documents())
    ungrouped = [i for i, im in enumerate(_images(doc, 3), 1) if im["file"].startswith("eq-main.")]
    keynote.select_image(doc, 3, ungrouped[0])
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["duplicates"] == 3
    r = ops.eq_apply(_payload(deck, sel, r"\delta"))
    assert r["ok"] and r["id"] != "eq-main"
    assert ops.EqContext.for_deck(deck).read_text("eq-main").rstrip().endswith(r"f(x)^2\,dx")


def test_moved_and_resized_then_edited(built):  # noqa: F811
    deck, _ = built
    doc = deck.key_path
    before = keynote.image_at(doc, 3, 1)
    _set(doc, 3, 1, "width", str(before["w"] * 2))
    _set(doc, 3, 1, "height", str(before["h"] * 2))
    _set(doc, 3, 1, "position", "{700, 300}")
    keynote.select_image(doc, 3, 1)
    sel = ops.eq_selection(deck)
    assert sel["size"] == 80
    r = ops.eq_apply(_payload(deck, sel, r"\int_0^1 f(x)^2\,dx"))
    assert r["ok"]
    after = keynote.image_at(doc, 3, 1)
    assert after["x"] == 700 and abs(after["w"] - before["w"] * 2) <= 1


def test_apply_time(built, capsys):  # noqa: F811
    """Editor open (selection), preview and apply as TeXKey sends them through serve."""
    deck, _ = built
    doc = deck.key_path
    keynote.select_image(doc, 3, 1)
    ops.eq_selection(deck)  # warm the document id cache, as a running serve has
    times = []
    for i in range(3):
        keynote.select_image(doc, 3, 1)
        t0 = time.perf_counter()
        sel = ops.eq_selection(deck)
        t1 = time.perf_counter()
        p = _payload(deck, sel, rf"\sum_{{k=1}}^{{{i + 5}}} k^2")
        assert ops.eq_preview(p)["ok"]
        t2 = time.perf_counter()
        assert ops.eq_apply(p)["ok"]
        t3 = time.perf_counter()
        times.append((t1 - t0, t3 - t2))
    with capsys.disabled():
        for s, a in times:
            print(f"\n  selection {s * 1000:.0f} ms, apply {a * 1000:.0f} ms", end="")
    assert min(a for _, a in times) < 1.0


@pytest.fixture
def grouped_deck(scratch, fixtures_dir, monkeypatch):
    """A 10-slide deck with 30 groups (10 of them nested), 40 images and an equation."""
    if not keynote.is_running():
        pytest.skip("Keynote 16 is not running")
    monkeypatch.setenv("KEYDECK_CACHE_DIR", str(scratch / "cache"))
    from keydeck.deck import new_deck

    deck, _ = new_deck("talk", "Groups", scratch)
    (deck.images_dir / "figure.png").write_bytes(
        (fixtures_dir / "photo_placeholder.png").read_bytes()
    )
    ctx = ops.EqContext.for_deck(deck)
    ctx.write_text("eq-main", latex.EqSource(r"\int_0^1 f(x)\,dx", 40, "", "display").text())
    pic = {"image": "images/figure.png", "width": 120}
    slides = []
    for n in range(10):
        objs = []
        for g in range(3):
            kids = [{**pic, "x": 0, "y": 0}, {"text": f"label {n}.{g}", "x": 0, "y": 130}]
            if g == 2:  # nested
                kids = [{"group": kids, "x": 0, "y": 0}, {**pic, "x": 200, "y": 0}]
            objs.append({"group": kids, "x": 100 + 400 * g, "y": 300})
        objs.append({**pic, "x": 1500, "y": 700})
        if n == 0:
            objs.append({"equation": "eq-main", "x": 200, "y": 800})
        slides.append({"layout": "Title & Bullets", "title": f"S{n + 1}", "objects": objs})
    deck.yaml_path.write_text(yaml.safe_dump({"version": 1, "slides": slides}, sort_keys=False))
    ops.build(deck, settle=0.5)
    yield deck
    if keynote.is_open(deck.key_path):
        keynote.close(deck.key_path, saving=False)


def test_editor_time_on_a_deck_with_groups(grouped_deck, capsys):
    """Selection and apply read the images inside groups in a few bulk Apple events,
    not per group: each stays under a second on a deck with 30 groups."""
    deck = grouped_deck
    doc = deck.key_path

    def eq_index():
        return next(
            i for i, im in enumerate(_images(doc, 1), 1) if im["file"].startswith("eq-main.")
        )

    keynote.select_image(doc, 1, eq_index())
    first = ops.eq_selection(deck)
    assert first["kind"] == "equation" and first["duplicates"] == 1
    st = keynote.selection(doc)
    assert st["grouped_ok"] and len(st["grouped"]) == 40
    times = []
    for i in range(3):
        keynote.select_image(doc, 1, eq_index())
        t0 = time.perf_counter()
        sel = ops.eq_selection(deck)
        t1 = time.perf_counter()
        p = _payload(deck, sel, rf"\int_0^{{{i + 2}}} f(x)\,dx")
        assert ops.eq_preview(p)["ok"]
        t2 = time.perf_counter()
        r = ops.eq_apply(p)
        t3 = time.perf_counter()
        assert r["ok"] and r["id"] == "eq-main"
        times.append((t1 - t0, t3 - t2))
    with capsys.disabled():
        for s, a in times:
            print(f"\n  groups: selection {s * 1000:.0f} ms, apply {a * 1000:.0f} ms", end="")
    assert min(s for s, _ in times) < 1.0
    assert min(a for _, a in times) < 1.0
