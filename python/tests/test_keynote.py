"""End-to-end tests that drive Keynote 16 (com.apple.Keynote).

They create, open and close only their own documents (in a temporary folder, or under
KEYDECK_TEST_DIR when it is set) and close them without saving at the end. Run them
alone with ``pytest -m keynote``.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from keydeck import keynote, latex, ops, sync
from keydeck.deck import git_run
from keydeck.equations import EqContext

pytestmark = pytest.mark.keynote

PY = sys.executable


def cli(*args, stdin=None):
    r = subprocess.run(
        [PY, "-m", "keydeck.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    return r


@pytest.fixture
def built(scratch, fixtures_dir, monkeypatch):
    """A 4-slide deck (title, bullets+notes, equation, image) built into Keynote."""
    if not keynote.is_running():
        pytest.skip("Keynote 16 is not running")
    monkeypatch.setenv("KEYDECK_CACHE_DIR", str(scratch / "cache"))
    from keydeck.deck import new_deck

    deck, _ = new_deck("talk", "E2E", scratch)
    (deck.images_dir / "figure.png").write_bytes(
        (fixtures_dir / "photo_placeholder.png").read_bytes()
    )
    EqContext.for_deck(deck).write_text(
        "eq-main",
        latex.EqSource(r"\int_0^1 f(x)^2\,dx", 40, "accent", "display").text(),
    )
    deck.yaml_path.write_text("""version: 1
source: build
slides:
  - layout: Title
    title: E2E
    subtitle: Tidal subtitle
  - layout: Title & Bullets
    title: Points
    body: [one, [two], three]
    notes: Say this.
  - layout: Title & Bullets
    title: Equation
    objects:
      - equation: eq-main
        x: 200
        y: 500
  - layout: Title, Bullets & Photo
    title: Figure
    skipped: true
    objects:
      - image: images/figure.png
        x: 1100
        y: 300
        width: 600
""")
    r = ops.build(deck, settle=0.5)
    yield deck, r
    if keynote.is_open(deck.key_path):
        keynote.close(deck.key_path, saving=False)


def test_build_opens_at_1920x1080(built):
    deck, r = built
    assert (r["width"], r["height"], r["slides"]) == (1920, 1080, 4)
    data = keynote.read_document(deck.key_path)
    s = data["slides"]
    assert s[0]["title"] == "E2E"
    assert s[1]["body"] == "one\ntwo\nthree" and s[1]["notes"] == "Say this."
    assert s[3]["skipped"] is True
    eq = s[2]["images"][0]
    assert latex.parse_description(eq["desc"]).valid
    assert (eq["x"], eq["y"]) == (200, 500)
    mirror = deck.yaml_path.read_text()
    assert mirror.startswith("# Mirror of deck.key")
    assert git_run(deck.root, "log", "-1", "--format=%s").stdout.strip().startswith("feat(deck)")


def test_selection_apply_keeps_left_edge_and_baseline(built):
    deck, _ = built
    doc = deck.key_path
    keynote.select_image(doc, 3, 1)
    sel = json.loads(cli("eq", "selection", "--json", "--deck", str(deck.root)).stdout)
    assert sel["ok"] and sel["kind"] == "equation" and sel["id"] == "eq-main"
    assert sel["duplicates"] == 1 and sel["stale"] is False
    assert (sel["slide_width"], sel["slide_height"]) == (1920, 1080)
    assert sel["target"]["slide"] == 3 and sel["target"]["index"] == 1
    before = keynote.image_at(doc, 3, 1)
    d0 = latex.read_pdf_meta(deck.eq_dir / "eq-main.pdf")["depth"]
    base0 = before["y"] + before["h"] - d0 * 4
    # always name the deck: with "deck": null apply acts on the front document, which
    # may be someone else's
    req = {
        "deck": str(deck.root),
        "id": sel["id"],
        "body": r"\sum_{i=1}^{N} \frac{1}{2} q_i^2",
        "size": 40,
        "color": "accent",
        "mode": "display",
        "target": sel["target"],
    }
    r = json.loads(cli("eq", "apply", "--json", stdin=json.dumps(req)).stdout)
    assert r == {"ok": True, "id": "eq-main", "slide": 3, "replaced": True}
    after = keynote.image_at(doc, 3, 1)
    d1 = latex.read_pdf_meta(deck.eq_dir / "eq-main.pdf")["depth"]
    assert after["x"] == before["x"]
    assert abs(after["y"] + after["h"] - d1 * 4 - base0) <= 1.0  # integer geometry
    assert after["h"] != before["h"]
    # The editor's target is now out of date (the image was replaced). Apply finds the
    # equation again by its id on the slide and replaces it once more.
    r2 = json.loads(cli("eq", "apply", "--json", stdin=json.dumps(dict(req, body="y"))).stdout)
    assert r2 == {"ok": True, "id": "eq-main", "slide": 3, "replaced": True}
    imgs = keynote.read_document(doc)["slides"][2]["images"]
    assert len(imgs) == 1 and latex.parse_description(imgs[0]["desc"]).source.endswith("y\n")
    assert latex.parse_eq_file_name(imgs[0]["file"])[0] == "eq-main"
    # apply does not save; sync later records the file + index
    assert (deck.eq_dir / "eq-main.tex").read_text().endswith("\ny\n")


def test_new_equation_and_copy_on_write(built):
    deck, _ = built
    doc = deck.key_path
    keynote.select_image(doc, 2, 0)
    req = {
        "deck": str(deck.root),
        "id": "eq-main",
        "body": "a+b",
        "size": 40,
        "color": "",
        "mode": "inline",
        "target": "new",
    }
    r = json.loads(cli("eq", "apply", "--json", stdin=json.dumps(req)).stdout)
    assert r["ok"] and r["id"] != "eq-main" and r["replaced"] is False  # no overwrite
    sel = ops.eq_selection(deck)
    assert sel["kind"] == "equation" and sel["id"] == r["id"] and sel["slide"] == 2
    # duplicate eq-main onto slide 2 by placing the same tag twice -> copy-on-write
    ctx = EqContext.for_deck(deck)
    text = ctx.read_text("eq-main")
    comp = ctx.pdf_for_text(text, "eq-main")
    keynote.place_image(
        doc,
        2,
        comp.pdf,
        100,
        100,
        comp.width * 4,
        comp.height * 4,
        latex.make_description("eq-main", text),
        select=True,
    )
    sel = ops.eq_selection(deck)
    assert sel["id"] == "eq-main" and sel["duplicates"] == 2
    r = ops.eq_apply(
        {
            "deck": str(deck.root),
            "id": "eq-main",
            "body": "c",
            "size": 40,
            "color": "",
            "mode": "display",
            "target": sel["target"],
        }
    )
    assert r["ok"] and r["id"] not in ("eq-main",)
    assert "c" in ctx.read_text(r["id"]) and "f(x)" in ctx.read_text("eq-main")


def test_sync_slide_eq_image_render(built, fixtures_dir):
    deck, _ = built
    d = str(deck.root)
    r = json.loads(
        cli(
            "slide",
            "add",
            "--json",
            "--deck",
            d,
            "--after",
            "1",
            "--layout",
            "Title & Bullets",
            "--title",
            "Added",
            "--body",
            "x\n\ty",
            "--notes",
            "n",
        ).stdout
    )
    assert r["ok"] and r["slide"] == 2 and r["warnings"]
    r = json.loads(cli("slide", "add", "--json", "--deck", d, "--layout", "Nope").stdout)
    assert r["ok"] is False and "Available" in r["error"]
    r = json.loads(
        cli("eq", "new", "--json", "--deck", d, "--slide", "2", "--id", "eq-g", "g_{ij}").stdout
    )
    assert r["ok"] and r["id"] == "eq-g"
    r = json.loads(cli("eq", "set", "--json", "--deck", d, "eq-g", "--size", "60").stdout)
    assert r["replaced"] == 1
    r = json.loads(
        cli(
            "image",
            "add",
            "--json",
            "--deck",
            d,
            str(fixtures_dir / "image.png"),
            "--slide",
            "2",
            "--width",
            "200",
        ).stdout
    )
    assert r["ok"] and r["image"] == "images/image.png"
    r = json.loads(cli("slide", "move", "--json", "--deck", d, "2", "--to", "5").stdout)
    assert r["ok"]
    # edit the file behind Keynote's back: refresh replaces the stale image
    ctx = EqContext.for_deck(deck)
    ctx.write_text("eq-g", latex.EqSource("h_{ij}", 60, "", "display").text())
    r = json.loads(cli("eq", "refresh", "--json", "--deck", d).stdout)
    assert r["replaced"] == [{"slide": 5, "id": "eq-g"}]
    r = sync.sync(deck, settle=0.5)
    assert r["slides"] == 5 and r["commit"] in ("commit", "amend")
    import yaml

    m = yaml.safe_load(deck.yaml_path.read_text())
    s5 = m["slides"][4]
    assert s5["title"] == "Added" and s5["body"] == ["x", "y"]
    assert {"equation": "eq-g"}.items() <= s5["objects"][0].items() or any(
        o.get("equation") == "eq-g" for o in s5["objects"]
    )
    assert any(o.get("image") == "images/image.png" for o in s5["objects"])
    assert (deck.images_dir / "figure.png").exists()
    # slide 4 (the skipped "Figure" slide after the move) cannot be exported by Keynote
    r = json.loads(cli("render", "--json", "--deck", d, "--slides", "1,4-5").stdout)
    assert r.get("ok"), r
    assert [Path(p).name for p in r["renders"]] == ["slide-001.png", "slide-005.png"]
    assert r["skipped"] == [4]
    r = json.loads(cli("slide", "delete", "--json", "--deck", d, "5").stdout)
    assert r["slides"] == 4


def test_sync_restores_missing_source_and_retags_foreign(built):
    deck, _ = built
    doc = deck.key_path
    (deck.eq_dir / "eq-main.tex").unlink()
    r = sync.sync(deck, settle=0.5, commit=False)
    assert "eq-main" in r["equations_written"]
    assert (deck.eq_dir / "eq-main.tex").exists()
    # a pasted equation from another deck with the same id but a different source
    foreign = latex.EqSource("z^3", 40, "", "display").text()
    ctx = EqContext.for_deck(deck)
    comp = ctx.compile_text(foreign, "foreign")
    keynote.place_image(
        doc,
        1,
        comp.pdf,
        50,
        50,
        comp.width * 4,
        comp.height * 4,
        latex.make_description("eq-main", foreign),
    )
    r = sync.sync(deck, settle=0.5, commit=False)
    assert r["retagged"] and r["retagged"][0]["from"] == "eq-main"
    new_id = r["retagged"][0]["to"]
    assert ctx.read_text(new_id) == foreign
    descs = [i["desc"] for i in keynote.read_document(doc)["slides"][0]["images"]]
    assert any(d.startswith(f"texkey:{new_id} ") for d in descs)


def test_serve_selection_and_apply(built):
    deck, _ = built
    keynote.select_image(deck.key_path, 3, 1)
    p = subprocess.Popen(
        [PY, "-m", "keydeck.cli", "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    p.stdin.write(json.dumps({"seq": 1, "cmd": "selection", "deck": str(deck.root)}) + "\n")
    p.stdin.flush()
    sel = json.loads(p.stdout.readline())
    assert sel["seq"] == 1 and sel["kind"] == "equation"
    req = {
        "seq": 2,
        "cmd": "apply",
        "deck": str(deck.root),
        "id": sel["id"],
        "body": "y^2",
        "size": 40,
        "color": "",
        "mode": "display",
        "target": sel["target"],
    }
    p.stdin.write(json.dumps(req) + "\n")
    p.stdin.flush()
    r = json.loads(p.stdout.readline())
    p.stdin.close()
    p.wait(timeout=30)
    assert r == {"seq": 2, "ok": True, "id": "eq-main", "slide": 3, "replaced": True}
