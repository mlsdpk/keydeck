"""Exact decks: value codecs, styles, rich text, import -> build round trips (no Keynote)."""

from __future__ import annotations

import io

import pytest
import yaml

from keydeck import build, deckyaml, latex
from keydeck.deck import Deck, KeydeckError
from keydeck.fmt import text as T
from keydeck.fmt import values as V

# --- value codecs ---------------------------------------------------------------------


def test_color_hex_only_when_lossless():
    assert V.decode_color({"rgba": {"red": 1, "green": 0.5019607843137255, "blue": 0}}) == "#FF8000"
    # float32 noise from Keynote still reads as hex
    assert V.decode_color({"rgba": {"red": 0.9999999403953552, "green": 0, "blue": 0}}) == "#FF0000"
    assert V.decode_color({"rgba": {"red": 0, "green": 0, "blue": 0, "alpha": 0.4}}) == "#00000066"
    assert V.decode_color({"rgba": {"red": 1, "green": 1, "blue": 1, "color_space": "p3"}}) == (
        "p3:#FFFFFF"
    )
    m = V.decode_color({"rgba": {"red": 0.123456, "green": 0, "blue": 1}})
    assert m == {"r": 0.123456, "g": 0, "b": 1}
    assert V.encode_color(m) == {"rgba": {"red": 0.123456, "green": 0.0, "blue": 1.0}}
    hdr = V.decode_color({"rgba": {"red": 1, "green": 1, "blue": 1, "headroom": 2}})
    assert hdr["headroom"] == 2
    assert V.encode_color("#FF800080")["rgba"]["alpha"] == pytest.approx(128 / 255)
    assert V.encode_color("accent", {"accent": "#1F6FB2"})["rgba"]["red"] == pytest.approx(
        0x1F / 255
    )
    with pytest.raises(V.FmtError):
        V.encode_color("nope")


def test_fill_stroke_shadow_reflection_roundtrip():
    for fj in (
        {"color": {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}},
        None,
        {
            "gradient": {
                "stops": [
                    {"color": {"rgba": {"red": 1.0, "green": 1.0, "blue": 1.0}}, "fraction": 0},
                    {"color": {"rgba": {"red": 0.0, "green": 0.0, "blue": 0.0}}, "fraction": 1},
                ],
                "flavor": {"linear": {"angle": 90}},
            }
        },
    ):
        assert V.same(V.encode_fill(V.decode_fill(fj)), fj)
    for sj in (
        {"empty": True},
        {"line": {"color": {"rgba": {"red": 0.0, "green": 0.0, "blue": 1.0}}, "width": 3.0}},
        {"line": {"pattern": "short_dash"}},
        {"frame": {"name": "antique", "scale_percent": 50.0}},
    ):
        assert V.same(V.encode_stroke(V.decode_stroke(sj)), sj)
    assert V.decode_stroke({"empty": True}) == "none"
    sh = {"dropShadow": {"angle": 315.0, "offset": 4.0, "radius": 8.0, "opacity": 0.5}}
    assert V.decode_shadow(sh) == {
        "type": "drop",
        "angle": 315,
        "offset": 4,
        "radius": 8,
        "opacity": 0.5,
    }
    assert V.same(V.encode_shadow(V.decode_shadow(sh)), sh)
    assert V.encode_shadow("none") is None
    rj = {"opacity": 0.5, "fade_acceleration": 2.0}
    assert V.decode_reflection(rj) == {"opacity": 0.5, "fade": 2}
    assert V.same(V.encode_reflection(V.decode_reflection(rj)), rj)
    with pytest.raises(V.FmtError):
        V.encode_opacity(2)


def test_geometry_rounding_and_flags():
    gj = {
        "position": {"x": 102.39150387180876, "y": 60.0},
        "size": {"width": 27.817999999999998, "height": 44.46600341796875},
        "angle": 30.0,
        "flip_horizontally": True,
        "width_valid": False,
        "height_valid": True,
    }
    y = V.decode_geometry(gj)
    assert y == {
        "x": 102.39150387180876,
        "y": 60,
        "width": 27.817999999999998,
        "height": 44.46600341796875,
        "angle": 30,
        "flip": True,
        "auto_width": True,
    }
    back = V.encode_geometry(y)
    assert back["position"]["x"] == gj["position"]["x"]  # geometry is never rounded
    assert back["flip_horizontally"] is True and back["width_valid"] is False
    assert "height_valid" not in back


# --- styles -----------------------------------------------------------------------------


def _index():
    from creator_studio_doc_format.core import Preset

    from keydeck.fmt.styles import StyleIndex

    presets = [
        Preset(
            "text-1-paragraphstyle-Body",
            {
                "alignment": "left",
                "space_before": 0.0,
                "character_properties": {"font_size": 30.0, "bold": False},
            },
            display_name="Body",
        ),
        Preset(
            "ANON-1",
            {"alignment": "center", "character_properties": {"font_size": 40.0}},
            parent_identifier="text-1-paragraphstyle-Body",
        ),
        Preset("ANON-2", {"space_before": 0.0}, parent_identifier="ANON-1"),
        Preset("textbox-0-shapestyle", {"opacity": 1.0, "stroke": {"empty": True}}),
        Preset("textbox-1-shapestyle", {"opacity": 0.5}),
        Preset("character-style-null", {}, display_name="None"),
    ]
    stylesheet = {
        "paragraph_styles": [
            {"name": "Body", "properties": {"preset_identifier": "text-1-paragraphstyle-Body"}}
        ]
    }
    return StyleIndex(presets, stylesheet)


def test_style_roots_and_overrides():
    idx = _index()
    assert idx.root("ANON-2") == "text-1-paragraphstyle-Body"
    assert idx.root("text-1-paragraphstyle-Body") == "text-1-paragraphstyle-Body"
    c = idx.canon(
        {
            "type_identifier": "com.apple.apps.content-language.paragraph-properties",
            "preset_identifier": "ANON-2",
            "space_after": 6.0,
        }
    )
    # bags merge key by key; values equal to the root are dropped
    assert c == {
        "preset_identifier": "text-1-paragraphstyle-Body",
        "alignment": "center",
        "character_properties": {"font_size": 40.0},
        "space_after": 6.0,
    }
    assert idx.text_style_name("paragraph", "text-1-paragraphstyle-Body") == "Body"
    assert idx.text_style_id("paragraph", "Body") == "text-1-paragraphstyle-Body"
    assert idx.default_object_root("textbox") == "textbox-0-shapestyle"
    assert idx.object_style_name("textbox", "textbox-1-shapestyle") == "textbox-1"
    assert idx.object_style_id("textbox-1") == "textbox-1-shapestyle"
    assert idx.is_object_style("textbox-1", "textbox")
    assert not idx.is_object_style("Body", "textbox")


class _Ctx:
    palette: dict = {}

    def __init__(self):
        self.index = _index()

    def decode_inline(self, cj):
        return {"image": "images/x.png"}

    def encode_inline(self, obj, where):
        return {"image": {"resource": {"indirect": {"filename": "x.png"}}}}


def _roundtrip_text(tj, default="text-1-paragraphstyle-Body"):
    ctx = _Ctx()
    y, obj = T.decode_text(tj, ctx, default)
    back = T.encode_text(y, obj, ctx, default)
    return y, obj, back


def test_text_plain_string_and_lifting():
    body = {"preset_identifier": "text-1-paragraphstyle-Body"}
    tj = {
        "paragraphs": [
            {"style": body, "contents": [{"run": {"string": "one"}}]},
            {"style": body},
            {"style": body, "contents": [{"run": {"string": "two"}}]},
        ]
    }
    y, obj, back = _roundtrip_text(tj)
    assert y == "one\n\ntwo" and obj == {}
    assert V.same(back, tj)

    big = {"preset_identifier": "character-style-null", "font_size": 60.0, "bold": True}
    tj = {
        "paragraphs": [
            {"style": body, "contents": [{"run": {"string": "A", "style": big}}]},
            {
                "style": {**body, "alignment": "right"},
                "contents": [
                    {"run": {"string": "B ", "style": {**big, "bold": False}}},
                    {
                        "run": {
                            "string": "C",
                            "style": {
                                **big,
                                "bold": False,
                                "character_fill": {
                                    "color": {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}
                                },
                            },
                        }
                    },
                ],
            },
        ]
    }
    y, obj, back = _roundtrip_text(tj)
    assert obj == {"size": 60}
    assert y[0] == {"text": "A", "bold": True}
    assert y[1]["runs"] == ["B ", {"text": "C", "color": "#FF0000"}]
    assert y[1]["align"] == "right" and y[1]["bold"] is False
    assert V.same(back, tj)


def test_text_styles_links_and_inline():
    tj = {
        "paragraphs": [
            {
                "contents": [
                    {
                        "hyperlink": {
                            "target": {"url": "https://example.com"},
                            "run": {"string": "link"},
                        }
                    },
                    {"inline_object": {"image": {}}},
                ]
            },
            {"style": {"preset_identifier": "ANON-1"}, "contents": [{"run": {"string": ""}}]},
        ]
    }
    ctx = _Ctx()
    canon = ctx.index.canon(tj)
    y, obj = T.decode_text(canon, ctx, "text-1-paragraphstyle-Body")
    assert y[0]["style"] is None
    assert y[0]["runs"][0] == {"text": "link", "link": "https://example.com"}
    assert y[0]["runs"][1] == {"image": "images/x.png"}
    assert y[1]["runs"] == [""] and y[1]["align"] == "center"
    back = T.encode_text(y, obj, ctx, "text-1-paragraphstyle-Body")
    assert V.same(back["paragraphs"][1], canon["paragraphs"][1])
    assert back["paragraphs"][0]["contents"][0]["hyperlink"]["target"] == {
        "url": "https://example.com"
    }


def test_text_key_namespaces_do_not_overlap():
    assert not (T.PARA_STYLE_KEYS & T.PARA_CHAR_KEYS)
    assert not (T.PARA_STRUCT & (T.PARA_STYLE_KEYS | T.PARA_CHAR_KEYS))


# --- schema -------------------------------------------------------------------------------


def test_yaml_new_keys_validate():
    good = {
        "version": 1,
        "exact": True,
        "slides": [
            {
                "layout": "Blank",
                "background": "#FFFFFF",
                "slide_number": False,
                "order": [1, "title"],
                "title": {"text": [{"text": "Hi", "bold": True}], "x": 10},
                "objects": [
                    {"text": ["a", {"runs": ["b", {"text": "c", "size": 20}]}], "x": 1, "y": 2},
                    {"image": "images/a.png", "opacity": 0.5, "mask": {"x": 0, "y": 0}},
                    {"equation": "eq-1", "x": 1, "y": 2, "width": 30},
                ],
            }
        ],
    }
    assert deckyaml.validate(good)
    for bad in (
        {"slides": [{"layout": "T", "objects": [{"text": "x", "bogus": 1}]}]},
        {"slides": [{"layout": "T", "objects": [{"text": [{"runs": "x"}]}]}]},
        {"slides": [{"layout": "T", "objects": [{"text": [{"zzz": 1}]}]}]},
        {"slides": [{"layout": "T", "order": "1,2"}]},
        {"slides": [{"layout": "T", "depth": 9}]},
        {"slides": [{"layout": "T", "title": {"nope": 1}}]},
        {"exact": "yes", "slides": [{"layout": "T"}]},
    ):
        with pytest.raises(KeydeckError):
            deckyaml.validate(bad)


# --- round trips through import and build ---------------------------------------------


def _eq_pdf(text: str, w10: float, h10: float) -> bytes:
    from pypdf import PdfWriter

    wr = PdfWriter()
    wr.add_blank_page(width=w10, height=h10)
    wr.add_metadata({"/TexkeyID": "eq-main", "/TexkeySource": text, "/TexkeyDepth": "1.0000"})
    buf = io.BytesIO()
    wr.write(buf)
    return buf.getvalue()


def _synthetic(fixtures_dir, path, extra_unsupported: bool = False):
    """A .keyx on Apple's Tidal theme with text boxes, images, an equation and
    placeholders, using anonymous presets the way Keynote writes them."""
    from creator_studio_doc_format.authoring import set_slide_placeholder_text, slide_from_layout
    from creator_studio_doc_format.core import (
        CanvasObject,
        KeyxDocument,
        Preset,
        PresetRegistry,
        SlideBackground,
        SlideObject,
        SourceKind,
        Text,
    )
    from creator_studio_doc_format.validation import validate_document

    from keydeck.fmt.styles import StyleIndex

    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    theme = doc.presentation.theme
    idx = StyleIndex.from_doc(doc)
    body = idx.text_style_id("paragraph", "Body")
    bullet = idx.text_style_id("list", "Bullet")
    doc.presets += [
        Preset(
            "ANON-P",
            {"alignment": "center", "character_properties": {"font_size": 44.0}},
            parent_identifier=body,
        ),
        Preset("ANON-C", {"italic": True}, parent_identifier="character-style-null"),
        Preset(
            "ANON-T",
            {"layout_properties": {"vertical_alignment": "top"}},
            parent_identifier="textbox-0-shapestyle",
        ),
        Preset("ANON-I", {"opacity": 0.8}, parent_identifier="image-0-imageStyle"),
    ]
    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    png = (fixtures_dir / "image.png").read_bytes()
    doc.resources["photo one.png"] = png
    doc.resources["photo-copy.png"] = png  # same bytes, deduplicated on import
    tex = latex.EqSource(r"a^2+b^2=c^2", 40, "", "display").text()
    doc.resources["eq.pdf"] = _eq_pdf(tex, 50.0, 12.0)

    def so(cj):
        return SlideObject(
            object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
        )

    s1 = slide_from_layout(theme, "Title")
    set_slide_placeholder_text(s1, "TITLE", "Exact decks")
    set_slide_placeholder_text(s1, "Subtitle", ["Line one", "Line two"])
    s1.note = Text(string="say this\nand that")

    s2 = slide_from_layout(theme, "Blank")
    s2.background = SlideBackground.model_validate(
        {"standard": {"color": {"rgba": {"red": 0.2, "green": 0.4, "blue": 0.6}}}}
    )
    s2.contents = [
        so(
            {
                "textbox": {
                    "preset_identifier": "ANON-T",
                    "geometry": {
                        "position": {"x": 100.25, "y": 200.0},
                        "size": {"width": 900.0, "height": 120.0},
                        "height_valid": False,
                    },
                    "layout_properties": {
                        "padding": {"top": 2, "left": 2, "right": 2, "bottom": 2}
                    },
                    "text": {
                        "paragraphs": [
                            {
                                "style": {"preset_identifier": "ANON-P"},
                                "contents": [
                                    {"run": {"string": "Shorter and "}},
                                    {
                                        "run": {
                                            "string": "lower-energy",
                                            "style": {
                                                "preset_identifier": "ANON-C",
                                                "bold": True,
                                                "character_fill": {
                                                    "color": {
                                                        "rgba": {
                                                            "red": 0.0,
                                                            "green": 0.0,
                                                            "blue": 0.5,
                                                        }
                                                    }
                                                },
                                            },
                                        }
                                    },
                                    {"run": {"string": " curves"}},
                                ],
                            },
                            {
                                "style": {"preset_identifier": body, "space_before": 12.0},
                                "list_style": {"preset_identifier": bullet},
                                "list_level": 1,
                                "contents": [{"run": {"string": "a bullet"}}],
                            },
                            {"style": {"preset_identifier": body}},
                        ]
                    },
                }
            }
        ),
        so(
            {
                "textbox": {
                    "preset_identifier": "textbox-0-shapestyle",
                    "geometry": {
                        "position": {"x": 50.0, "y": 50.0},
                        "size": {"width": 300.0, "height": 40.0},
                        "angle": 15.0,
                    },
                    "fill": {"color": {"rgba": {"red": 1.0, "green": 1.0, "blue": 0.0}}},
                    "text": {
                        "paragraphs": [
                            {
                                "style": {"preset_identifier": body},
                                "contents": [
                                    {"run": {"string": "see "}},
                                    {
                                        "inline_object": {
                                            "image": {
                                                "geometry": {
                                                    "position": {"x": 0, "y": 0},
                                                    "size": {"width": 20.0, "height": 20.0},
                                                },
                                                "resource": {
                                                    "indirect": {"filename": "photo-copy.png"}
                                                },
                                            }
                                        }
                                    },
                                ],
                            }
                        ]
                    },
                }
            }
        ),
    ]

    s3 = slide_from_layout(theme, "Blank")
    s3.contents = [
        so(
            {
                "image": {
                    "preset_identifier": "ANON-I",
                    "geometry": {
                        "position": {"x": 300.0, "y": 100.0},
                        "size": {"width": 400.0, "height": 300.0},
                        "angle": 10.0,
                        "flip_horizontally": True,
                    },
                    "resource": {"indirect": {"filename": "photo one.png"}},
                    "description": "a photo",
                    "stroke": {"line": {"width": 4.0, "color": {"rgba": {"red": 1.0}}}},
                    "shadow": {"dropShadow": {"angle": 300.0, "radius": 10.0, "opacity": 0.5}},
                    "reflection": {"opacity": 0.3},
                    "mask": {
                        "geometry": {
                            "position": {"x": 320.0, "y": 120.0},
                            "size": {"width": 200.0, "height": 150.0},
                        }
                    },
                }
            }
        ),
        so(
            {
                "image": {
                    "preset_identifier": "image-0-imageStyle",
                    "geometry": {
                        "position": {"x": 900.0, "y": 600.0},
                        "size": {"width": 200.0, "height": 48.0},
                    },
                    "resource": {"indirect": {"filename": "eq.pdf"}},
                    "description": latex.make_description("eq-main", tex),
                }
            }
        ),
        so(
            {
                "image": {
                    "geometry": {
                        "position": {"x": 10.0, "y": 10.0},
                        "size": {"width": 64.0, "height": 64.0},
                    },
                    "resource": {"indirect": {"filename": "photo-copy.png"}},
                }
            }
        ),
    ]
    if extra_unsupported:
        s3.contents.append(
            so(
                {
                    "genericCanvasObject": {
                        "geometry": {
                            "position": {"x": 0, "y": 0},
                            "size": {"width": 10.0, "height": 10.0},
                        },
                    }
                }
            )
        )

    s4 = slide_from_layout(theme, "Title & Bullets")
    set_slide_placeholder_text(s4, "TITLE", "Points")
    set_slide_placeholder_text(s4, "BODY", ["first", "nested", "second"], list_levels=[0, 1, 0])
    from keydeck.fmt.obj_placeholder import placeholder_name, set_visible

    for o in s4.contents:
        if placeholder_name(o) == "slide_number":
            set_visible(o, False)
    s4.contents.append(s4.contents.pop(0))  # move the title to the front
    doc.presentation.slides = [s1, s2, s3, s4]
    doc.save(path, pre_save_hooks=[validate_document])
    return path


def _import_build(tmp_path, src, **kw):
    from keydeck.importer import import_keyx

    r = import_keyx(src, "imported", tmp_path, git=False, **kw)
    deck = Deck.load(tmp_path / "imported")
    out = deck.scratch / "build" / "deck.keyx"
    build.build_keyx(deck, deckyaml.load(deck.yaml_path), out)
    return r, deck, out


def test_roundtrip_text_and_images(tmp_path, fixtures_dir):
    from keydeck.fmt import semdiff

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    r, deck, out = _import_build(tmp_path, src, skipped="2")
    assert r["unsupported"] == []
    assert semdiff.diff(semdiff.normalize(src), semdiff.normalize(out)) == []

    data = yaml.safe_load(deck.yaml_path.read_text())
    assert data["exact"] is True
    s1, s2, s3, s4 = data["slides"]
    assert s1["title"] == "Exact decks"
    assert s1["placeholders"] == {"Subtitle": "Line one\nLine two"}
    assert s1["notes"] == "say this\nand that"
    assert s2["skipped"] is True and s2["background"] == "#336699"
    rich = s2["objects"][0]
    assert rich["valign"] == "top" and rich["padding"] == 2 and rich["auto_height"] is True
    assert rich["text"][0]["runs"][1] == {
        "text": "lower-energy",
        "italic": True,
        "bold": True,
        "color": {"r": 0, "g": 0, "b": 0.5},
    }
    assert rich["text"][0]["align"] == "center"
    assert rich["text"][1]["list"] == {"style": "Bullet", "level": 1}
    assert s2["objects"][1]["text"][0]["runs"][1]["image"] == "images/photo-copy.png"
    img, eq, small = s3["objects"]
    assert img["image"] == "images/photo-copy.png" and img["opacity"] == 0.8
    assert img["flip"] is True and img["mask"] == {"x": 320, "y": 120, "width": 200, "height": 150}
    assert eq == {"equation": "eq-main", "x": 900, "y": 600, "size": 40}
    assert small["style"] is None and small["image"] == "images/photo-copy.png"
    assert (deck.eq_dir / "eq-main.tex").read_text() == latex.normalize(
        latex.EqSource(r"a^2+b^2=c^2", 40, "", "display").text()
    )
    assert sorted(p.name for p in deck.images_dir.iterdir()) == ["photo-copy.png"]
    assert s4["body"] == ["first", ["nested"], "second"]
    assert s4["slide_number"] is False and "order" in s4


def test_import_reports_unsupported_kinds(tmp_path, fixtures_dir):
    from keydeck.importer import ImportError_, import_keyx

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx", extra_unsupported=True)
    with pytest.raises(ImportError_) as ei:
        import_keyx(src, "imported", tmp_path, git=False)
    assert ei.value.unsupported == [{"slide": 3, "kind": "genericCanvasObject", "count": 1}]
    assert "slide 3: genericCanvasObject (1)" in str(ei.value)
    assert not (tmp_path / "imported").exists()
    warnings = []
    r = import_keyx(src, "imported", tmp_path, git=False, partial=True, warn=warnings.append)
    assert r["unsupported"] and warnings
    with pytest.raises(KeydeckError, match="force"):
        import_keyx(src, "imported", tmp_path, git=False, partial=True)
    import_keyx(src, "imported", tmp_path, git=False, partial=True, force=True)


def test_cli_import(tmp_path, fixtures_dir):
    import json
    import subprocess
    import sys

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "keydeck.cli",
            "--json",
            "import",
            str(src),
            "talk",
            "--dir",
            str(tmp_path),
            "--no-git",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["ok"] and out["slides"] == 4
    assert (tmp_path / "talk" / ".keydeck" / "base.keyx").is_file()


def test_hand_written_rich_objects_build(deck, fixtures_dir):
    """New keys work in an ordinary deck; plain objects keep their simple builders."""
    from creator_studio_doc_format.core import KeyxDocument

    (deck.images_dir / "figure.png").write_bytes((fixtures_dir / "image.png").read_bytes())
    data = deckyaml.validate(
        {
            "slides": [
                {
                    "layout": "Title & Bullets",
                    "title": "Big",
                    "slide_number": False,
                    "objects": [
                        {"text": "plain", "x": 1, "y": 2},
                        {
                            "text": ["Hello", {"runs": ["a ", {"text": "b", "bold": True}]}],
                            "x": 100,
                            "y": 100,
                            "width": 500,
                            "height": 100,
                            "color": "accent",
                            "valign": "top",
                        },
                        {"image": "images/figure.png", "x": 0, "y": 0, "opacity": 0.5},
                    ],
                }
            ]
        }
    )
    out = deck.scratch / "x.keyx"
    build.build_keyx(deck, data, out)
    doc = KeyxDocument.open(out)
    contents = doc.presentation.slides[0].contents
    boxes = [c.object.textbox for c in contents if c.object.textbox is not None]
    assert any(
        b.preset_identifier == "" and b.text.paragraphs[0].contents[0].run.string == "plain"
        for b in boxes
    )
    by_id = {p.identifier: p for p in doc.presets}

    def root(pid):
        while pid in by_id and by_id[pid].parent_identifier:
            pid = by_id[pid].parent_identifier
        return pid

    rich = next(b for b in boxes if root(b.preset_identifier) == "textbox-0-shapestyle")
    run = rich.text.paragraphs[1].contents[1].run
    assert run.string == "b"
    assert by_id[run.style.preset_identifier].properties["bold"] is True
    imgs = [c.object.image for c in contents if c.object.image is not None]
    assert imgs[0].opacity == 0.5
    with pytest.raises(KeydeckError, match="no paragraph style"):
        build.build_keyx(
            deck,
            deckyaml.validate(
                {
                    "slides": [
                        {"layout": "Blank", "objects": [{"text": [{"text": "x", "style": "Nope"}]}]}
                    ]
                }
            ),
            out,
        )


def test_roundtrip_keeps_cleared_properties(tmp_path, fixtures_dir):
    """A null in an anonymous preset clears what the root sets; it must survive."""
    from creator_studio_doc_format.authoring import slide_from_layout
    from creator_studio_doc_format.core import (
        CanvasObject,
        KeyxDocument,
        Preset,
        PresetRegistry,
        SlideObject,
        SourceKind,
    )
    from creator_studio_doc_format.validation import validate_document

    from keydeck.fmt import semdiff
    from keydeck.fmt.styles import StyleIndex

    red = {"color": {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}}
    shadow = {"dropShadow": {"angle": 300.0, "radius": 10.0, "opacity": 0.5}}
    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    idx = StyleIndex.from_doc(doc)
    body = idx.text_style_id("paragraph", "Body")
    bullet = idx.text_style_id("list", "Bullet")
    doc.presets += [
        Preset(
            "textbox-9-shapestyle",
            {"fill": red, "shadow": shadow, "reflection": {"opacity": 0.4}},
        ),
        Preset(
            "ANON-BOX",
            {"fill": None, "shadow": None, "reflection": None},
            parent_identifier="textbox-9-shapestyle",
        ),
        Preset("image-9-imageStyle", {"shadow": shadow}),
        Preset("ANON-IMG", {"shadow": None}, parent_identifier="image-9-imageStyle"),
        Preset(
            "CHAR-ROOT",
            {
                "underline": "single",
                "underline_color": red["color"],
                "background_color": red["color"],
            },
            display_name="Marked",
        ),
        Preset(
            "ANON-CHAR",
            {"underline_color": None, "background_color": None},
            parent_identifier="CHAR-ROOT",
        ),
        Preset(
            "PARA-ROOT",
            {"fill": red, "character_properties": {"shadow": shadow, "font_size": 30.0}},
            display_name="Filled",
        ),
        Preset(
            "ANON-PARA",
            {"fill": None, "character_properties": {"shadow": None}},
            parent_identifier="PARA-ROOT",
        ),
        Preset(
            "LIST-ROOT",
            {"font_color": red["color"], "font_name": "Courier"},
            display_name="Red list",
        ),
        Preset("ANON-LIST", {"font_color": None}, parent_identifier="LIST-ROOT"),
    ]
    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    png = (fixtures_dir / "image.png").read_bytes()
    doc.resources["pic.png"] = png
    geo = {"position": {"x": 10.0, "y": 10.0}, "size": {"width": 300.0, "height": 100.0}}

    def so(cj):
        return SlideObject(
            object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
        )

    s = slide_from_layout(doc.presentation.theme, "Blank")
    s.contents += [
        so(
            {
                "textbox": {
                    "preset_identifier": "ANON-BOX",
                    "geometry": geo,
                    "text": {
                        "paragraphs": [
                            {
                                "style": {"preset_identifier": "ANON-PARA"},
                                "list_style": {"preset_identifier": "ANON-LIST"},
                                "contents": [
                                    {
                                        "run": {
                                            "string": "a",
                                            "style": {"preset_identifier": "ANON-CHAR"},
                                        }
                                    }
                                ],
                            },
                            {
                                "style": {"preset_identifier": body, "fill": None},
                                "list_style": {"preset_identifier": bullet},
                                "contents": [{"run": {"string": "b"}}],
                            },
                        ]
                    },
                }
            }
        ),
        so(
            {
                "image": {
                    "preset_identifier": "ANON-IMG",
                    "geometry": geo,
                    "resource": {"indirect": {"filename": "pic.png"}},
                }
            }
        ),
    ]
    doc.presentation.slides = [s]
    src = tmp_path / "src.keyx"
    doc.save(src, pre_save_hooks=[validate_document])

    na = semdiff.normalize(src)
    box = next(o for o in na[0]["objects"] if o["kind"] == "textbox" and "text" in o)
    assert box["fill"] == semdiff.CLEARED  # the fixture really clears
    r, deck, out = _import_build(tmp_path, src)
    assert semdiff.diff(na, semdiff.normalize(out)) == []
    objs = yaml.safe_load(deck.yaml_path.read_text())["slides"][0]["objects"]
    assert objs[0]["fill"] == "none" and objs[0]["shadow"] == "none"
    assert objs[1]["shadow"] == "none"


def test_cleared_bag_values_read_as_none():
    # null clears; it reads as `none` unless `none` is itself a value of the field
    y = T.decode_chars({"underline": None, "font_size": None, "character_fill": None})
    assert y == {"underline": None, "size": "none", "color": "none"}
    assert T.encode_chars(y) == {"underline": None, "font_size": None, "character_fill": None}
    assert T.encode_chars({"underline": "none"}) == {"underline": "none"}
    assert T.decode_para({"fill": None, "alignment": None}) == {"fill": "none", "align": "none"}
    assert T.encode_para({"fill": "none", "align": "none"}) == {"fill": None, "alignment": None}


# --- sync of exact decks ---------------------------------------------------------------


def _read(layout="Blank", title="", body="", objects=(), notes="", skipped=False, **kw):
    return {
        "layout": layout,
        "title": title,
        "title_showing": kw.get("title_showing", bool(title)),
        "body": body,
        "body_showing": kw.get("body_showing", bool(body)),
        "notes": notes,
        "skipped": skipped,
        "objects": [dict(o) for o in objects],
    }


_PREV = {
    "version": 1,
    "source": "build",
    "exact": True,
    "slides": [
        {
            "layout": "Title & Bullets",
            "title": {"text": [{"text": "Hello", "bold": True}], "x": 10},
            "body": ["a", ["b"]],
            "objects": [
                {
                    "text": [{"runs": ["Rich ", {"text": "box", "bold": True}]}],
                    "x": 100,
                    "y": 200,
                    "width": 300,
                    "height": 50,
                    "valign": "top",
                },
                {
                    "image": "images/a.png",
                    "x": 10,
                    "y": 20,
                    "width": 64,
                    "height": 48,
                    "opacity": 0.5,
                },
                {"shape": "rect", "x": 0, "y": 0, "width": 10, "height": 10},
                {"group": [{"text": "inside", "x": 0, "y": 0}], "x": 5, "y": 5},
            ],
            "order": ["title", 3, 1, 2, 4, "body", "slide_number"],
            "notes": "say it",
        }
    ],
}


def _read_prev(**changes):
    objs = [
        {"text": "Rich box", "x": 100, "y": 200, "width": 300, "height": 50},
        {"image": "images/a.png", "x": 10, "y": 20, "width": 64, "height": 48},
    ]
    args = {
        "layout": "Title & Bullets",
        "title": "Hello",
        "body": "a\n\tb",
        "objects": objs,
        "notes": "say it",
    }
    args.update(changes)
    return _read(**args)


def test_sync_merge_unchanged_keeps_yaml():
    from keydeck import syncmerge

    out, notes = syncmerge.merge(_PREV, [_read_prev()])
    assert out == _PREV and notes == []


def test_sync_merge_moves_edits_adds_and_deletes():
    import copy

    from keydeck import syncmerge

    r = _read_prev()
    r["objects"][1].update(x=30.5, y=40)  # moved image
    r["objects"][0]["text"] = "Plain now"  # edited in place
    r["objects"].append({"text": "new box", "x": 1, "y": 2, "width": 3, "height": 4})
    out, notes = syncmerge.merge(copy.deepcopy(_PREV), [r])
    s = out["slides"][0]
    box, img, shape, group, new = s["objects"]
    assert img == {**_PREV["slides"][0]["objects"][1], "x": 30.5, "y": 40}
    assert box["text"] == "Plain now" and box["valign"] == "top"
    assert shape == _PREV["slides"][0]["objects"][2] and group["group"]
    assert new["text"] == "new box"
    assert s["title"] == _PREV["slides"][0]["title"] and s["order"] == _PREV["slides"][0]["order"]
    assert notes and out["exact"] is True and out["source"] == "build"

    r = _read_prev()
    del r["objects"][1]  # image deleted in Keynote
    out, _ = syncmerge.merge(copy.deepcopy(_PREV), [r])
    s = out["slides"][0]
    assert [next(iter(o)) for o in s["objects"]] == ["text", "shape", "group"]
    assert s["order"] == ["title", 2, 1, 3, "body", "slide_number"]


def test_sync_merge_placeholders_notes_and_slides():
    import copy

    from keydeck import syncmerge

    out, _ = syncmerge.merge(
        copy.deepcopy(_PREV), [_read_prev(title="Bye", body="x", notes="", skipped=True)]
    )
    s = out["slides"][0]
    assert s["title"] == {"text": "Bye", "x": 10}
    assert s["body"] == ["x"] and "notes" not in s and s["skipped"] is True
    out, _ = syncmerge.merge(copy.deepcopy(_PREV), [_read_prev(title="", title_showing=False)])
    assert out["slides"][0]["title"]["hidden"] is True
    # a slide added in Keynote after the first one
    out, _ = syncmerge.merge(
        copy.deepcopy(_PREV), [_read_prev(), _read(layout="Blank", title="Added")]
    )
    assert out["slides"][0] == _PREV["slides"][0]
    assert out["slides"][1] == {"layout": "Blank", "title": "Added"}
    # the slide deleted in Keynote
    out, _ = syncmerge.merge(copy.deepcopy(_PREV), [])
    assert out["slides"] == []
    # a layout change resets placeholder details only
    out, _ = syncmerge.merge(copy.deepcopy(_PREV), [_read_prev(layout="Blank", body="")])
    s = out["slides"][0]
    assert s["layout"] == "Blank" and s["title"] == "Hello" and "order" not in s
    assert len(s["objects"]) == 4


def test_sync_keeps_exact_deck_yaml(deck, monkeypatch):
    from keydeck import keynote, sync

    data = copy_prev = __import__("copy").deepcopy(_PREV)
    deck.yaml_path.write_text(deckyaml.dump(data, mirror=False))
    deck.key_path.write_bytes(b"not a zip")
    (deck.images_dir / "a.png").write_bytes(b"x")
    r = _read_prev()
    fake = {
        **{k: r[k] for k in ("layout", "title", "title_showing", "body", "body_showing")},
        "notes": r["notes"],
        "skipped": False,
        "images": [{"x": 10, "y": 20, "w": 64, "h": 48, "desc": "", "file": "a.png"}],
        "texts": [{"x": 100, "y": 200, "w": 300, "h": 50, "text": "Rich box"}],
    }
    monkeypatch.setattr(keynote, "is_running", lambda: True)
    monkeypatch.setattr(keynote, "is_open", lambda p: True)
    monkeypatch.setattr(
        keynote,
        "read_document",
        lambda p: {"width": 1920, "height": 1080, "layouts": [], "slides": [fake]},
    )
    res = sync.sync(deck, commit=False, settle=0)
    assert res["ok"]
    assert deckyaml.load(deck.yaml_path) == copy_prev


def test_nulls_follow_keynote_rules():
    """A null clears fills, colours, shadows and levels; for other keys it inherits."""
    from creator_studio_doc_format.core import Preset

    from keydeck.fmt.styles import StyleIndex

    idx = StyleIndex(
        [
            Preset(
                "ROOT", {"font_size": 30.0, "bold": True, "fill": {"color": {}}}, display_name="R"
            ),
            Preset(
                "KID", {"font_size": None, "bold": None, "fill": None}, parent_identifier="ROOT"
            ),
        ]
    )
    flat = idx.flat_preset("KID")
    assert flat["font_size"] == 30.0 and flat["bold"] is True and flat["fill"] is None


def test_build_writes_overrides_like_keynote(tmp_path, fixtures_dir):
    """Overrides go into anonymous presets under the root; paragraph bags carry a
    preset; every paragraph with a list names it."""
    import json
    import zipfile

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    _, deck, out = _import_build(tmp_path, src)
    with zipfile.ZipFile(out) as z:
        main = json.loads(z.read("main.json"))
        presets = {p["identifier"]: p for p in json.loads(z.read("presets.json"))}
    bags, inline = [], []

    def walk(o, key=None):
        if isinstance(o, dict):
            t = o.get("type_identifier", "")
            if t.endswith("paragraph-properties"):
                bags.append(o)
            if key in ("style", "list_style") and set(o) - {
                "preset_identifier",
                "type_identifier",
                "version",
            }:
                inline.append(o)
            for k, v in o.items():
                walk(v, k)
        elif isinstance(o, list):
            for v in o:
                walk(v, key)

    walk(main["slides"])
    for p in presets.values():
        if p["identifier"].startswith("keydeck-"):
            walk(p["properties"])
    assert bags and all("preset_identifier" in b for b in bags)
    assert inline == []


# --- review findings ---------------------------------------------------------------------


def _tidal_doc(fixtures_dir):
    from creator_studio_doc_format.core import KeyxDocument

    return KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")


def _save(doc, path):
    from creator_studio_doc_format.validation import validate_document

    doc.save(path, pre_save_hooks=[validate_document])
    return path


def _canvas(doc, cj):
    from creator_studio_doc_format.core import CanvasObject, PresetRegistry, SlideObject, SourceKind

    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    return SlideObject(
        object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
    )


def _semdiff_equal(a, b):
    from keydeck.fmt import semdiff

    return semdiff.diff(semdiff.normalize(a), semdiff.normalize(b)) == []


def test_order_appends_unlisted_and_rejects_repeats(tmp_path, fixtures_dir):
    from creator_studio_doc_format.core import KeyxDocument

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    _, deck, _ = _import_build(tmp_path, src)
    data = deckyaml.load(deck.yaml_path)
    s = data["slides"][3]
    assert "order" in s
    s.setdefault("objects", []).append({"text": "new box", "x": 1, "y": 1})
    out = tmp_path / "x.keyx"
    build.build_keyx(deck, deckyaml.validate(data), out)
    last = KeyxDocument.open(out).presentation.slides[3].contents[-1].object.textbox
    assert last is not None and last.text.paragraphs[0].contents[0].run.string == "new box"
    s["order"] = [*s["order"], s["order"][0]]
    with pytest.raises(KeydeckError, match="more than once"):
        deckyaml.validate(data)


def test_media_names_collide_case_insensitively():
    from keydeck.importer import _Media

    class Res:
        def bytes_for(self, name):
            return name.encode()

    class Doc:
        resources = Res()

    m = _Media(Doc())
    a = m.add({"indirect": {"identifier": "Photo.png", "filename": "Photo.png"}}, "images")
    b = m.add({"indirect": {"identifier": "photo.png", "filename": "photo.png"}}, "images")
    assert a.lower() != b.lower()


def test_notes_keep_hyperlink_text():
    from creator_studio_doc_format.core import Text

    from keydeck.importer import _notes

    t = Text.model_validate(
        {
            "paragraphs": [
                {
                    "contents": [
                        {"run": {"string": "see "}},
                        {
                            "hyperlink": {
                                "target": {"url": "https://example.com"},
                                "run": {"string": "this"},
                            }
                        },
                    ]
                }
            ]
        }
    )
    assert _notes(t) == "see this"


def test_duplicate_layout_names_import_unambiguously(tmp_path, fixtures_dir):
    from creator_studio_doc_format.authoring import set_slide_placeholder_text, slide_from_layout
    from creator_studio_doc_format.core import SlideBackground

    doc = _tidal_doc(fixtures_dir)
    th = doc.presentation.theme
    names = [lay.name for lay in th.slide_layouts]
    first, later = sorted((names.index("Title"), names.index("Title & Bullets")))
    s = slide_from_layout(th, th.slide_layouts[later].name)
    set_slide_placeholder_text(s, "TITLE", "on the later layout")
    s.layout = th.slide_layouts[later].identifier
    th.slide_layouts[later].background = SlideBackground.model_validate(
        {"standard": {"color": {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}}}
    )
    th.slide_layouts[later].name = th.slide_layouts[first].name
    doc.presentation.slides = [s]
    src = _save(doc, tmp_path / "dup.keyx")
    _, deck, out = _import_build(tmp_path, src, partial=True)
    assert deckyaml.load(deck.yaml_path)["slides"][0]["layout"].endswith("#2")
    assert _semdiff_equal(src, out)


@pytest.mark.parametrize(
    "title",
    [
        {"fill": {"gradient": 5}},
        {"text": [{"text": "a", "line_spacing": {"exact": "x"}}]},
        {"columns": "x"},
        {"paragraph_properties": "x"},
    ],
)
def test_bad_rich_values_give_located_errors(deck, title):
    data = deckyaml.validate({"exact": True, "slides": [{"layout": "Title", "title": title}]})
    with pytest.raises(KeydeckError, match="deck.yaml slide 1"):
        build.build_keyx(deck, data, deck.scratch / "x.keyx")


def test_cleared_size_validates():
    deckyaml.validate({"slides": [{"layout": "T", "objects": [{"text": "a", "size": "none"}]}]})
    with pytest.raises(KeydeckError):
        deckyaml.validate(
            {"slides": [{"layout": "T", "objects": [{"equation": "e", "size": "none"}]}]}
        )


def test_force_import_keeps_old_deck_until_new_one_is_complete(tmp_path, fixtures_dir, monkeypatch):
    from keydeck import importer

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    importer.import_keyx(src, "d", tmp_path, git=False)
    (tmp_path / "d" / "mine.txt").write_text("keep")

    def boom(*a, **k):
        raise KeydeckError("disk full")

    monkeypatch.setattr(importer, "_write_base", boom)
    with pytest.raises(KeydeckError, match="disk full"):
        importer.import_keyx(src, "d", tmp_path, git=False, force=True)
    assert (tmp_path / "d" / "mine.txt").read_text() == "keep"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".d.")) == []
    (tmp_path / "f").write_text("a file")
    with pytest.raises(KeydeckError, match="is a file"):
        importer.import_keyx(src, "f", tmp_path, git=False)


def test_plain_slide_keeps_meaning_with_a_rich_key(deck):
    outs = []
    for extra in ({}, {"depth": 1}):
        sp = {"layout": "Title & Bullets", "title": "Hello", "body": ["a", ["b"]], **extra}
        p = deck.scratch / f"x{len(outs)}.keyx"
        build.build_keyx(deck, deckyaml.validate({"slides": [sp]}), p)
        outs.append(p)
    assert _semdiff_equal(*outs)


def test_shape_paragraph_style_round_trips(tmp_path, fixtures_dir):
    from creator_studio_doc_format.authoring import slide_from_layout

    from keydeck.fmt.styles import StyleIndex

    doc = _tidal_doc(fixtures_dir)
    body = StyleIndex.from_doc(doc).text_style_id("paragraph", "Body")
    s = slide_from_layout(doc.presentation.theme, "Blank")
    para = {"style": {"preset_identifier": body}, "contents": [{"run": {"string": "a"}}]}
    s.contents = (s.contents or []) + [
        _canvas(
            doc,
            {
                "shape": {
                    "preset_identifier": "shape-0-shapestyle",
                    "geometry": {
                        "position": {"x": 1, "y": 1},
                        "size": {"width": 400, "height": 100},
                    },
                    "path": {"bezier": {"path": "M 0 0 L 400 0 L 400 100 L 0 100 Z"}},
                    "text": {"paragraphs": [para, para]},
                }
            },
        )
    ]
    doc.presentation.slides = [s]
    src = _save(doc, tmp_path / "shape.keyx")
    _, deck, out = _import_build(tmp_path, src)
    assert _semdiff_equal(src, out)


def test_readable_text_forms():
    from keydeck.deckyaml import dump, short_float

    assert short_float(0.8999999761581421) == 0.9 and short_float(0.123456789) == 0.123456789
    assert dump({"a": [1.100000023841858, 2.0]}, mirror=False) == "a:\n- 1.1\n- 2\n"
    ctx = _Ctx()
    body = {"preset_identifier": "text-1-paragraphstyle-Body"}
    tj = {
        "paragraphs": [
            {"style": {**body, "space_after": 6.0}, "contents": [{"run": {"string": "a"}}]},
            {"style": {**body, "space_after": 6.0}, "contents": [{"run": {"string": "b"}}]},
        ]
    }
    y, obj = T.decode_text(tj, ctx, "text-1-paragraphstyle-Body")
    assert y == "a\nb" and obj == {"every_paragraph": {"space_after": 6}}
    assert V.same(T.encode_text(y, obj, ctx, "text-1-paragraphstyle-Body"), tj)


def test_list_levels_as_changes():
    base = [{"label_indent": 0.0, "label": "x"}, {"label_indent": 0.0, "label": "x"}]
    cur = [{"label_indent": 0.0, "label": "x"}, {"label_indent": 36.0, "label": "x"}]
    d = T._decode_levels(cur, base)
    assert d == {"label_indent": [0, 36]}
    assert T._encode_levels(d, base) == cur
    cur2 = [{"label_indent": 0.0, "label": "y"}, {"label_indent": 0.0}]
    d2 = T._decode_levels(cur2, base)
    assert d2 == {0: {"label": "y"}, 1: {"label": None}}
    assert T._encode_levels(d2, base) == cur2


def test_text_relative_to_a_base_bag():
    ctx = _Ctx()
    root = "text-1-paragraphstyle-Body"
    base = {
        "alignment": "center",
        "space_before": 0.0,
        "character_properties": {"font_size": 30.0, "bold": True},
    }
    tj = {
        "paragraphs": [
            {
                "style": {
                    "preset_identifier": root,
                    "alignment": "center",
                    "character_properties": {"font_size": 20.0},
                },
                "contents": [{"run": {"string": "a"}}],
            }
        ]
    }
    y, obj = T.decode_text(tj, ctx, root, base=base)
    # only what differs from the base shows; bold comes from the root, not the base
    assert obj.get("align") is None and y[0]["character_properties"]["size"] == 20
    back = T.encode_text(y, obj, ctx, root, base=base)
    assert V.same(back, tj)


def fake_read_document(keyx) -> dict:
    """What keynote.read_document would report for a built .keyx: whole-point geometry
    (rounded half up), top-level images and free text, placeholder text and notes."""
    import math

    from creator_studio_doc_format.core import KeyxDocument, SourceKind

    from keydeck.fmt.obj_placeholder import is_visible, placeholder_name

    def rnd(v):
        return math.floor(float(v) + 0.5)

    def plain(text):
        if text is None:
            return ""
        if text.string is not None:
            return text.string
        lines = []
        for p in text.paragraphs or []:
            parts = []
            for c in p.contents or []:
                run = c.run if c.run is not None else getattr(c.hyperlink, "run", None)
                parts.append(run.string if run is not None and run.string else "")
                if c.inline_object is not None:
                    parts.append("￼")
            lines.append("\t" * (p.list_level or 0) + "".join(parts))
        return "\n".join(lines)

    doc = KeyxDocument.open(keyx)
    lays = {lay.identifier: lay.name for lay in doc.presentation.theme.slide_layouts}
    slides = []
    for s in doc.presentation.slides:
        title = body = ""
        ts = bs = False
        images, texts = [], []
        for so in s.contents or []:
            name = placeholder_name(so)
            case, o = so.object.union_primary()
            if name in ("title", "body"):
                vis = is_visible(so)
                t = plain(getattr(o, "text", None))
                if name == "title":
                    title, ts = (t if vis else ""), vis
                else:
                    body, bs = (t if vis else ""), vis
                continue
            if so.source_kind != SourceKind.USER:
                continue
            g = getattr(o, "geometry", None)
            if g is None or g.position is None or g.size is None:
                continue
            box = {
                "x": rnd(g.position.x),
                "y": rnd(g.position.y),
                "w": rnd(g.size.width),
                "h": rnd(g.size.height),
            }
            if case == "image":
                fname = o.resource.indirect.filename if o.resource.indirect else ""
                images.append({**box, "desc": o.description or "", "file": fname})
            elif case in ("textbox", "shape"):
                t = plain(o.text)
                fresh = t not in {title, body} and t not in {x["text"] for x in texts}
                if t.replace("\ufffc", "").strip() and fresh:
                    texts.append({**box, "text": t})
        slides.append(
            {
                "layout": lays.get(s.layout, s.layout),
                "title_showing": ts,
                "body_showing": bs,
                "title": title,
                "body": body,
                "notes": plain(s.note),
                "skipped": False,
                "images": images,
                "texts": texts,
            }
        )
    return {"width": 1920, "height": 1080, "layouts": [], "slides": slides}


def test_sync_after_build_leaves_imported_yaml_unchanged(tmp_path, fixtures_dir, monkeypatch):
    import shutil

    from keydeck import keynote, sync

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    _, deck, out = _import_build(tmp_path, src)
    before = deck.yaml_path.read_text()
    shutil.copyfile(out, deck.key_path)
    fake = fake_read_document(out)
    skipped = [s.get("skipped", False) for s in deckyaml.load(deck.yaml_path)["slides"]]
    for s, k in zip(fake["slides"], skipped, strict=True):
        s["skipped"] = k
    monkeypatch.setattr(keynote, "is_running", lambda: True)
    monkeypatch.setattr(keynote, "is_open", lambda p: True)
    monkeypatch.setattr(keynote, "read_document", lambda p: fake)
    assert sync.sync(deck, commit=False, settle=0)["ok"]
    assert deck.yaml_path.read_text() == before


def test_round_trip_loader_keeps_formatting():
    text = deckyaml.dump(
        {
            "a": deckyaml.FlowDict({"r": 0.1, "g": 0.2}),
            "b": deckyaml.FlowList([0.0, 36.5]),
            "x": __import__("keydeck.fmt.values", fromlist=["coord"]).coord(165.38119506835938),
            "s": 0.8999999761581421,
        },
        mirror=False,
    )
    assert "165.38119506835938" in text and "s: 0.9" in text and "{r: 0.1, g: 0.2}" in text
    assert deckyaml.dump(deckyaml.load_roundtrip(text), mirror=False) == text


def test_sync_merge_whole_point_geometry_and_shared_file_names():
    import copy

    from keydeck import syncmerge

    assert not syncmerge.moved(165.3812, 165) and syncmerge.moved(165.3812, 166)
    assert not syncmerge.moved(10.5, 11) and syncmerge.moved(10.5, 10)
    prev = {
        "exact": True,
        "slides": [
            {
                "layout": "Blank",
                "objects": [
                    {"image": "images/p.png", "x": 10.4, "y": 20.6, "width": 5.5, "height": 5},
                    {"image": "images/p-2.png", "x": 100.2, "y": 20, "width": 5, "height": 5},
                ],
            }
        ],
    }
    # both images report the same file name, at whole points
    objs = [
        {"image": "images/p.png", "x": 100, "y": 20, "width": 5, "height": 5},
        {"image": "images/p.png", "x": 10, "y": 21, "width": 6, "height": 5},
    ]
    out, _ = syncmerge.merge(copy.deepcopy(prev), [_read(objects=objs)])
    assert out == prev
