"""Tests that need no Keynote."""

import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
import yaml

from keydeck import build, deckyaml, latex
from keydeck.deck import (
    SYNC_MESSAGE,
    Config,
    KeydeckError,
    commit_all,
    deck_lock,
    git_run,
    registry,
    template_init,
)
from keydeck.equations import EqContext

PY = sys.executable


def run_cli(*args, stdin=None, cwd=None):
    r = subprocess.run(
        [PY, "-m", "keydeck.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=os.environ.copy(),
    )
    return r


# --- config -----------------------------------------------------------------


def test_config_defaults_and_values(deck):
    c = deck.config
    assert c.title == "Test Talk"
    assert (c.width, c.height) == (1920, 1080)
    assert c.engine == "pdflatex" and c.eq_mode == "display" and c.eq_size == 40
    assert c.palette["accent"] == "#1F6FB2"
    assert c.base == ".keydeck/base.keyx"
    assert deck.base_path().is_file()
    assert c.defaults() == {"size": 40, "color": "", "mode": "display"}


def test_config_rejects_bad_values(tmp_path):
    p = tmp_path / "keydeck.toml"
    p.write_text('[equations]\nengine = "tex"\n')
    with pytest.raises(KeydeckError):
        Config.load(p)
    p.write_text('[palette]\naccent = "blue"\n')
    with pytest.raises(KeydeckError):
        Config.load(p)


def test_new_deck_layout(register_temp, deck, tmp_path):
    root = deck.root
    for name in (
        "keydeck.toml",
        "deck.yaml",
        "CLAUDE.md",
        "preamble.tex",
        ".gitignore",
        ".gitattributes",
        ".keydeck/base.keyx",
    ):
        assert (root / name).exists(), name
    claude = (root / "CLAUDE.md").read_text()
    assert "Test Talk" in claude and "{{" not in claude
    assert "*.key binary" in (root / ".gitattributes").read_text()
    log = git_run(root, "log", "--format=%s").stdout.split("\n")[0]
    assert log == "chore: create deck"
    assert git_run(root, "status", "--porcelain").stdout == ""
    assert registry() == [str(root)]
    data = deckyaml.load(root / "deck.yaml")
    assert data["slides"][0]["title"] == "Test Talk"
    with pytest.raises(KeydeckError):
        from keydeck.deck import new_deck

        new_deck("talk", None, tmp_path)


def test_template_init_and_user_override(tmp_path):
    dest, written, kept, note = template_init()
    assert "base.keyx" in written and note
    assert (dest / "keydeck.toml").exists()
    (dest / "preamble.tex").write_text("\\usepackage{amsmath}\n% custom\n")
    _, written2, kept2, note2 = template_init()
    assert "preamble.tex" in kept2 and note2 is None
    from keydeck.deck import new_deck

    d, note3 = new_deck("d2", None, tmp_path)
    assert note3 is None  # template now has a base.keyx
    assert "% custom" in (d.root / "preamble.tex").read_text()


def test_template_partial_user_folder_uses_package_defaults(tmp_path, fixtures_dir):
    # A user template holding only base.keyx (like the real one) still yields a full deck.
    tdir = Path(os.environ["KEYDECK_TEMPLATE_DIR"])
    tdir.mkdir(parents=True)
    (tdir / "base.keyx").write_bytes((fixtures_dir / "Tidal_en.keyx").read_bytes())
    from keydeck.deck import new_deck

    d, note = new_deck("d3", None, tmp_path)
    assert note is None
    assert (d.root / "keydeck.toml").exists() and (d.root / "preamble.tex").exists()


def test_template_dir_resolution(tmp_path, monkeypatch):
    from keydeck.deck import config_dir, user_template_dir

    monkeypatch.delenv("KEYDECK_TEMPLATE_DIR")
    assert user_template_dir() == config_dir() / "template"
    config_dir().mkdir(parents=True)
    (config_dir() / "config.toml").write_text('template = "~/kd-template"\n')
    assert user_template_dir() == Path("~/kd-template").expanduser()
    monkeypatch.setenv("KEYDECK_TEMPLATE_DIR", str(tmp_path / "env"))
    assert user_template_dir() == tmp_path / "env"
    monkeypatch.delenv("KEYDECK_TEMPLATE_DIR")
    (config_dir() / "config.toml").write_text("template = [")
    with pytest.raises(KeydeckError):
        user_template_dir()


def test_cli_template_init_is_idempotent_and_path(tmp_path):
    r = run_cli("template", "init")
    assert r.returncode == 0, r.stderr
    assert "created" in r.stdout and "base.keyx" in r.stdout
    tdir = Path(os.environ["KEYDECK_TEMPLATE_DIR"])
    (tdir / "preamble.tex").write_text("% mine\n")
    (tdir / "CLAUDE.md").unlink()
    r = run_cli("template", "init", "--json")
    data = json.loads(r.stdout)
    assert data["written"] == ["CLAUDE.md"] and "preamble.tex" in data["kept"]
    assert (tdir / "preamble.tex").read_text() == "% mine\n"
    r = run_cli("template", "init")
    assert "nothing created" in r.stdout
    r = run_cli("template", "path")
    assert r.stdout.strip() == str(tdir)


def test_status_lists_base_layouts(deck, monkeypatch):
    from keydeck import keynote, ops

    monkeypatch.setattr(keynote, "is_running", lambda: False)
    r = ops.status(deck)
    assert r["base_exists"] and "Title & Bullets" in r["layouts"]


def test_doctor_reports_template_and_exit_code(monkeypatch):
    from keydeck import doctor

    monkeypatch.setattr(doctor, "check_keynote", lambda: doctor.Check("Keynote 16", "ok", "x"))
    monkeypatch.setattr(doctor, "check_automation", lambda: doctor.Check("Automation", "ok", "x"))
    names = {c.name: c for c in doctor.run_checks()}
    assert names["template"].status == "fail" and "template init" in names["template"].hint
    template_init()
    assert {c.name: c for c in doctor.run_checks()}["template"].status == "warn"
    r = run_cli("doctor", "--json")
    data = json.loads(r.stdout)
    assert r.returncode == (0 if data["ok"] else 1)
    assert all(c["status"] in ("ok", "warn", "fail") for c in data["checks"])


# --- headers, tags ------------------------------------------------------------


def test_header_roundtrip_and_fallback():
    cfg = Config(eq_size=36, eq_color="muted", eq_mode="inline")
    src = latex.parse_source("% texkey: size=40 color=accent mode=display\n\\alpha\n", cfg)
    assert (src.size, src.color, src.mode, src.body) == (40, "accent", "display", "\\alpha")
    assert src.text() == "% texkey: size=40 color=accent mode=display\n\\alpha\n"
    partial = latex.parse_source("% texkey: size=12.5\nx\r\ny", cfg)
    assert (partial.size, partial.color, partial.mode, partial.body) == (
        12.5,
        "muted",
        "inline",
        "x\ny",
    )
    bare = latex.parse_source("a+b", cfg)
    assert (bare.size, bare.body) == (36, "a+b")
    empty_color = latex.parse_source("% texkey: color= mode=text\nz", cfg)
    assert empty_color.color == "" and empty_color.mode == "text"


def test_description_tag():
    text = "% texkey: size=40 color= mode=display\nE=mc^2\n"
    desc = latex.make_description("eq-main", text)
    first = desc.split("\n")[0]
    assert first == f"texkey:eq-main sha={latex.sha8(text)}"
    t = latex.parse_description(desc)
    assert t.id == "eq-main" and t.valid and t.source == text
    t2 = latex.parse_description(desc.replace("mc^2", "mc^3"))
    assert not t2.valid
    assert latex.parse_description("a photo") is None
    assert latex.parse_description(desc.replace("\n", "\r\n")).valid
    with pytest.raises(KeydeckError):
        latex.validate_id("Eq_1")
    assert latex.next_free_id({"eq-001", "eq-002"}) == "eq-003"


# --- LaTeX ----------------------------------------------------------------------


def test_compile_modes_depth_and_metadata(deck):
    ctx = EqContext.for_deck(deck)
    for mode, body in [
        ("display", r"\int_0^1 \norm{\nabla f}^2\,dx"),
        ("inline", r"x_i^2"),
        ("text", r"\begin{align*} a &= b \\ c_k &= d \end{align*}"),
    ]:
        text = latex.EqSource(body, 40, "accent", mode).text()
        ctx.write_text(f"eq-{mode}", text)
        _, src, comp = ctx.ensure(f"eq-{mode}")
        assert comp.pdf == deck.eq_dir / f"eq-{mode}.pdf"
        assert comp.width > 5 and comp.height > 5 and comp.depth > 0
        assert comp.width < 300  # natural width, not a full text line
        meta = latex.read_pdf_meta(comp.pdf)
        assert meta["id"] == f"eq-{mode}" and meta["source"] == text
        assert abs(meta["depth"] - comp.depth) < 1e-3
        assert not ctx.is_stale(f"eq-{mode}")
    ctx.write_text("eq-display", latex.EqSource("y", 40, "", "display").text())
    assert ctx.is_stale("eq-display")


def test_compile_vector_pdf_and_hex_color(deck):
    ctx = EqContext.for_deck(deck)
    r = ctx.preview(ctx.make_source(r"\alpha", size=80, color="#FF8800"))
    assert r["ok"] and Path(r["pdf"]).exists()
    from pypdf import PdfReader

    page = PdfReader(r["pdf"]).pages[0]
    assert "/Font" in page["/Resources"]  # vector text, not a bitmap
    comp_w = float(page.mediabox.width)
    assert abs(r["width"] - comp_w * 8) < 0.05


def test_compile_error_maps_line(deck):
    from keydeck import ops

    r = ops.eq_preview({"deck": str(deck.root), "body": "a+b\n+ \\undefinedmacro c\n"})
    assert r["ok"] is False
    assert r["error"] == "Undefined control sequence."
    assert r["line"] == 2
    assert "log" in r


def test_baseline_geometry():
    x, y, w, h = latex.placed_rect(50, 20, 5, 4, left=100, baseline=300)
    assert (x, w, h) == (100, 200, 80)
    assert latex.baseline_of(y, h, 5, 4) == pytest.approx(300)


# --- deck.yaml ------------------------------------------------------------------


def test_yaml_validate_and_errors():
    good = {
        "version": 1,
        "slides": [
            {
                "layout": "Title",
                "title": "x",
                "body": ["a", ["b"]],
                "objects": [{"equation": "eq-1", "x": 1, "y": 2}],
            }
        ],
    }
    assert deckyaml.validate(good)
    for bad in (
        {"slides": []},
        {"slides": [{"title": "no layout"}]},
        {"slides": [{"layout": "T", "foo": 1}]},
        {"slides": [{"layout": "T", "objects": [{"x": 1}]}]},
        {"slides": [{"layout": "T", "objects": [{"image": "a.png", "x": "left"}]}]},
        {"source": "manual", "slides": [{"layout": "T"}]},
    ):
        with pytest.raises(KeydeckError):
            deckyaml.validate(bad)


def test_body_nesting_roundtrip():
    body = ["First", ["sub a", ["deep"], "sub b"], "Second"]
    lines, levels = deckyaml.flatten_body(body)
    assert lines == ["First", "sub a", "deep", "sub b", "Second"]
    assert levels == [0, 1, 2, 1, 0]
    assert deckyaml.nest_body(lines, levels) == body
    text = deckyaml.body_to_text(body)
    assert text == "First\n\tsub a\n\t\tdeep\n\tsub b\nSecond"
    assert deckyaml.body_from_text(text) == body


def test_yaml_dump_mirror_header():
    s = deckyaml.dump(
        {"version": 1, "source": "sync", "slides": [{"layout": "Title", "notes": "two\nlines"}]}
    )
    assert s.startswith(deckyaml.MIRROR_HEADER)
    assert yaml.safe_load(s)["slides"][0]["notes"] == "two\nlines"


# --- build ------------------------------------------------------------------------


def test_build_keyx(deck, fixtures_dir):
    from creator_studio_doc_format.core import Image, KeyxDocument, Textbox
    from creator_studio_doc_format.navigation import iterate_models
    from creator_studio_doc_format.validation import validate_document

    ctx = EqContext.for_deck(deck)
    ctx.write_text("eq-main", latex.EqSource(r"a^2+b^2=c^2", 40, "accent", "display").text())
    (deck.images_dir / "figure.png").write_bytes((fixtures_dir / "image.png").read_bytes())
    data = {
        "version": 1,
        "source": "build",
        "slides": [
            {"layout": "Title", "title": "Hello", "subtitle": "World"},
            {
                "layout": "Title & Bullets",
                "title": "Points",
                "body": ["a", ["b"], "c"],
                "notes": "say this",
                "skipped": True,
                "objects": [
                    {"equation": "eq-main", "x": 200, "y": 400},
                    {"image": "images/figure.png", "x": 1000, "y": 300, "width": 400},
                    {"text": "free text", "x": 100, "y": 900, "size": 32, "color": "accent"},
                ],
            },
        ],
    }
    out = deck.scratch / "build" / "deck.keyx"
    summary = build.build_keyx(deck, deckyaml.validate(data), out)
    assert summary == {"slides": 2, "skipped": [False, True], "equations": ["eq-main"]}
    doc = KeyxDocument.open(out)
    validate_document(doc)
    pres = doc.presentation
    assert (pres.slide_size.width, pres.slide_size.height) == (1920, 1080)
    assert [s.layout for s in pres.slides] == ["Title", "Title & Bullets"]
    s2 = pres.slides[1]
    assert s2.note.string == "say this"
    imgs = [m.model for m in iterate_models(s2) if isinstance(m.model, Image)]
    eq = [i for i in imgs if i.description and i.description.startswith("texkey:eq-main")]
    assert len(eq) == 1
    comp = latex.read_pdf_meta(deck.eq_dir / "eq-main.pdf")
    assert eq[0].geometry.size.width == pytest.approx(comp["width"] * 4)
    assert eq[0].geometry.position.x == 200
    assert latex.parse_description(eq[0].description).valid
    figure = [
        i for i in imgs if i.resource.indirect and i.resource.indirect.filename == "figure.png"
    ]
    assert figure and figure[0].geometry.size.width == 400
    assert any(isinstance(m.model, Textbox) for m in iterate_models(s2))
    assert ctx.index()["eq-main"] == [latex.sha8(ctx.read_text("eq-main"))]


def test_build_errors(deck):
    data = deckyaml.validate({"slides": [{"layout": "No Such Layout"}]})
    with pytest.raises(KeydeckError, match="Available"):
        build.build_keyx(deck, data, deck.scratch / "x.keyx")
    data = deckyaml.validate({"slides": [{"layout": "Blank", "title": "x"}]})
    with pytest.raises(KeydeckError, match="no title placeholder"):
        build.build_keyx(deck, data, deck.scratch / "x.keyx")
    (deck.root / ".keydeck" / "base.keyx").unlink()
    with pytest.raises(KeydeckError, match="Keynote Interchange"):
        build.build_keyx(
            deck, deckyaml.validate({"slides": [{"layout": "Title"}]}), deck.scratch / "x.keyx"
        )


def test_slim_base(tmp_path, fixtures_dir):
    r = build.slim_base(fixtures_dir / "Tidal_en.keyx", tmp_path / "base.keyx")
    from creator_studio_doc_format.core import KeyxDocument

    doc = KeyxDocument.open(tmp_path / "base.keyx")
    assert len(doc.presentation.slides) == 1
    assert "Title & Bullets" in r["layouts"]
    with zipfile.ZipFile(tmp_path / "base.keyx") as z:
        data_names = [n[5:] for n in z.namelist() if n.startswith("Data/")]
    assert not set(r["dropped"]) & set(data_names)
    assert r["bytes"] <= (fixtures_dir / "Tidal_en.keyx").stat().st_size


# --- git ------------------------------------------------------------------------------


def _commits(root):
    return git_run(root, "log", "--format=%s").stdout.strip().split("\n")


def test_commit_coalescing(deck):
    root = deck.root
    (root / "a.txt").write_text("1")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "commit"
    (root / "a.txt").write_text("2")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "amend"
    assert _commits(root) == [SYNC_MESSAGE, "chore: create deck"]
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) is None  # nothing changed
    # an old sync commit is not amended
    (root / "a.txt").write_text("3")
    env = {"GIT_COMMITTER_DATE": "2000-01-01T00:00:00", "GIT_AUTHOR_DATE": "2000-01-01T00:00:00"}
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "commit", "-q", "--amend", "--no-edit", "--date", env["GIT_AUTHOR_DATE"]],
        cwd=root,
        check=True,
        env={**os.environ, **env},
    )
    (root / "a.txt").write_text("4")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "commit"
    assert _commits(root)[:2] == [SYNC_MESSAGE, SYNC_MESSAGE]


def test_commit_not_amended_after_push(deck, tmp_path):
    root = deck.root
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    (root / "a.txt").write_text("1")
    commit_all(deck, SYNC_MESSAGE, coalesce=True)
    git_run(root, "remote", "add", "origin", str(remote))
    git_run(root, "push", "-q", "-u", "origin", "main")
    (root / "a.txt").write_text("2")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "commit"
    (root / "a.txt").write_text("3")
    assert commit_all(deck, SYNC_MESSAGE, coalesce=True) == "amend"  # ahead of upstream


def test_commit_skips_large_key(deck):
    (deck.root / "deck.key").write_bytes(b"x" * 2000)
    deck.config.max_key_mb = 0.001
    warnings = []
    (deck.root / "b.txt").write_text("b")
    commit_all(deck, "chore: test", warn=warnings.append)
    files = git_run(deck.root, "show", "--name-only", "--format=").stdout.split()
    assert "b.txt" in files and "deck.key" not in files
    assert warnings and "max_key_mb" in warnings[0]


# --- locking -------------------------------------------------------------------------


def test_lock_excludes_and_times_out(deck):
    with deck_lock(deck), pytest.raises(TimeoutError), deck_lock(deck, timeout=0.3):
        pass
    with deck_lock(deck, timeout=0.3):
        pass


def test_sync_gives_up_quietly_when_locked(deck, monkeypatch):
    from keydeck import sync

    with deck_lock(deck):
        r = sync.sync(deck, lock_timeout=0.2, settle=0)
    assert r["ok"] and "locked" in r["skipped"]


def test_lock_across_processes(deck):
    code = (
        "import sys,time;from keydeck.deck import Deck,deck_lock;"
        "d=Deck.load(__import__('pathlib').Path(sys.argv[1]));"
        "cm=deck_lock(d);cm.__enter__();print('locked',flush=True);time.sleep(1.5)"
    )
    p = subprocess.Popen([PY, "-c", code, str(deck.root)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "locked"
    t = time.monotonic()
    with deck_lock(deck, timeout=10):
        waited = time.monotonic() - t
    p.wait()
    assert waited > 0.5


# --- sync without Keynote --------------------------------------------------------------


def test_wait_stable_and_offline_sync(deck, monkeypatch, fixtures_dir):
    from keydeck import keynote, sync

    monkeypatch.setattr(keynote, "is_running", lambda: False)
    png = (fixtures_dir / "image.png").read_bytes()
    with zipfile.ZipFile(deck.key_path, "w") as z:
        z.writestr("Index/Document.iwa", b"x")
        z.writestr("Data/figure-123.png", png)
        z.writestr("Data/figure-small-124.png", b"thumb")
        z.writestr("Data/mt-ABC-1.jpg", b"theme")
    assert sync.wait_stable(deck.key_path, settle=0.2, timeout=5)
    before = deck.yaml_path.read_text()
    r = sync.sync(deck, settle=0.2)
    assert r["open"] is False
    assert r["images_added"] == ["images/figure.png"]
    assert (deck.images_dir / "figure.png").read_bytes() == png
    assert deck.yaml_path.read_text() == before
    assert r["commit"] == "commit"
    assert _commits(deck.root)[0] == SYNC_MESSAGE


def test_wait_stable_rejects_bad_zip(tmp_path):
    from keydeck import sync

    p = tmp_path / "deck.key"
    p.write_bytes(b"not a zip")
    assert sync.wait_stable(p, settle=0.1, timeout=0.6) is False


# --- CLI and serve -------------------------------------------------------------------------


def test_cli_new_list_palette_preview(register_temp, tmp_path):
    r = run_cli("new", "cli-deck", "--title", "CLI", "--dir", str(tmp_path), "--json")
    assert r.returncode == 0, r.stderr
    root = json.loads(r.stdout)["deck"]
    assert "Tidal" in r.stderr  # the base.keyx note
    r = run_cli("list", "--json")
    assert json.loads(r.stdout)["decks"] == [{"path": root, "title": "CLI"}]
    r = run_cli("eq", "palette", "--json", "--deck", root)
    pal = json.loads(r.stdout)
    assert pal["ok"] and {"name": "accent", "hex": "#1F6FB2"} in pal["palette"]
    assert pal["defaults"] == {"size": 40, "color": "", "mode": "display"}
    req = json.dumps(
        {"deck": root, "body": r"\frac{a}{b}", "size": 40, "color": "accent", "mode": "display"}
    )
    r = run_cli("eq", "preview", "--json", stdin=req)
    p = json.loads(r.stdout)
    assert r.returncode == 0 and p["ok"] and p["pdf"].startswith(root) and p["width"] > 0
    r = run_cli("eq", "preview", "--json", stdin=json.dumps({"deck": None, "body": r"\bad{"}))
    p = json.loads(r.stdout)
    assert r.returncode == 1 and p["ok"] is False and "error" in p and "log" in p
    r = run_cli("status", "--json", cwd=root)
    assert json.loads(r.stdout)["deck"] == root


def test_cli_errors_json_and_exit_code(tmp_path):
    r = run_cli("status", "--json", cwd=tmp_path)
    assert r.returncode == 1
    assert json.loads(r.stdout) == {"ok": False, "error": json.loads(r.stdout)["error"]}
    r = run_cli("status", cwd=tmp_path)
    assert r.returncode == 1 and r.stderr.startswith("keydeck: ")


def test_cli_build_refuses_mirror(deck):
    deck.yaml_path.write_text(
        deckyaml.dump({"version": 1, "source": "sync", "slides": [{"layout": "Title"}]})
    )
    r = run_cli("build", "--json", "--deck", str(deck.root))
    assert r.returncode == 1 and "source: sync" in json.loads(r.stdout)["error"]


def test_eq_list(deck):
    ctx = EqContext.for_deck(deck)
    ctx.write_text("eq-a", latex.EqSource("a", 40, "", "display").text())
    r = run_cli("eq", "list", "--json", "--deck", str(deck.root))
    eqs = json.loads(r.stdout)["equations"]
    assert eqs[0]["id"] == "eq-a" and eqs[0]["stale"] is True


def test_serve(deck):
    reqs = [
        {"seq": 1, "cmd": "palette", "deck": str(deck.root)},
        {"seq": 2, "cmd": "preview", "deck": str(deck.root), "body": "a", "size": 40},
        {"seq": 3, "cmd": "preview", "deck": str(deck.root), "body": "b", "size": 40},
        {"seq": 4, "cmd": "nope"},
    ]
    p = subprocess.Popen(
        [PY, "-m", "keydeck.cli", "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    out, _ = p.communicate("\n".join(json.dumps(r) for r in reqs) + "\nnot json\n", timeout=60)
    resps = [json.loads(line) for line in out.splitlines()]
    by = {r["seq"]: r for r in resps if r["seq"] is not None}
    assert by[1]["ok"] and by[1]["palette"]
    assert by[3]["ok"] and by[3]["pdf"].endswith(".pdf")
    assert by[2]["ok"] or by[2].get("superseded")
    assert by[4]["ok"] is False
    assert any(r["seq"] is None and not r["ok"] for r in resps)
