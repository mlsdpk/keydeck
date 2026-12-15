"""Tests for the semantic .keyx diff (pure, no Keynote)."""

import copy
import json
import zipfile

import pytest

from keydeck.fmt import semdiff

PNG_A = b"\x89PNG\r\n\x1a\n" + b"A" * 64
PNG_B = b"\x89PNG\r\n\x1a\n" + b"B" * 64


def rgba(r, g, b, a=1.0):
    return {"rgba": {"red": r, "green": g, "blue": b, "alpha": a, "color_space": "srgb"}}


def geometry(x, y, w=400.0, h=100.0):
    return {"position": {"x": x, "y": y}, "size": {"width": w, "height": h}}


def run(text, **style):
    return {"run": {"string": text, "style": style} if style else {"string": text}}


def textbox(paragraphs, x=100.0, y=100.0, ident="T1", **extra):
    return {
        "textbox": {
            "identifier": ident,
            "geometry": geometry(x, y),
            "text": {"paragraphs": paragraphs},
            **extra,
        }
    }


def image(filename, x=500.0, y=500.0, ident="I1"):
    return {
        "image": {
            "identifier": ident,
            "geometry": geometry(x, y, 200, 200),
            "resource": {"indirect": {"identifier": filename, "filename": filename}},
        }
    }


def entry(obj, **extra):
    return {"object": obj, **extra}


BASE_PRESETS = [
    {
        "identifier": "char-root",
        "properties": {"font_name": "HelveticaNeue", "font_size": 24, "bold": False},
    },
    {
        "identifier": "para-body",
        "display_name": "Body",
        "properties": {
            "alignment": "left",
            "space_after": 6,
            "list_style": None,
            "character_properties": {
                "font_name": "HelveticaNeue",
                "font_size": 30,
                "bold": False,
                "character_fill": {"color": rgba(0, 0, 0)},
            },
        },
    },
    {
        "identifier": "textbox-0-shapestyle",
        "properties": {
            "stroke": "empty",
            "fill": None,
            "opacity": 1,
            "layout_properties": {"vertical_alignment": "top"},
            "paragraph_properties": {"preset_identifier": "para-body"},
        },
    },
]


def make_doc(contents, presets=None, resources=None, layouts=None, slides=None):
    """A minimal raw document: one slide with ``contents`` unless ``slides`` is given."""
    main = {
        "slide_size": {"width": 1920, "height": 1080},
        "theme": {
            "name": "White",
            "slide_layouts": layouts or [{"identifier": "L1", "name": "Blank", "contents": []}],
        },
        "slides": slides or [{"identifier": "S1", "layout": "L1", "contents": contents}],
    }
    return {
        "main": main,
        "presets": copy.deepcopy(presets if presets is not None else BASE_PRESETS),
        "resources": dict(resources or {}),
    }


def write(tmp_path, name, doc):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("main.json", json.dumps(doc["main"]))
        z.writestr("presets.json", json.dumps(doc["presets"]))
        z.writestr("manifest.json", json.dumps({"package_version": "1.0"}))
        for fname, data in doc["resources"].items():
            z.writestr("Data/" + fname, data)
    return path


def compare(tmp_path, a, b):
    pa, pb = write(tmp_path, "a.keyx", a), write(tmp_path, "b.keyx", b)
    return semdiff.diff(semdiff.normalize(pa), semdiff.normalize(pb))


def body_box(paragraphs, **extra):
    return entry(textbox(paragraphs, preset_identifier="textbox-0-shapestyle", **extra))


def para(*runs, **style):
    p = {"contents": list(runs)}
    p["style"] = {"preset_identifier": "para-body", **style}
    return p


def test_equal_documents_have_no_diff(tmp_path):
    doc = make_doc([body_box([para(run("Hello"))])])
    assert compare(tmp_path, doc, copy.deepcopy(doc)) == []


def test_fixture_equals_itself(fixtures_dir):
    a = semdiff.normalize(fixtures_dir / "Tidal_en.keyx")
    b = semdiff.normalize(fixtures_dir / "Tidal_en.keyx")
    assert a and semdiff.diff(a, b) == []


def test_changed_font_is_reported(tmp_path):
    a = make_doc([body_box([para(run("Hello"))])])
    b = make_doc([body_box([para(run("Hello", font_name="HelveticaNeue-Bold"))])])
    diffs = compare(tmp_path, a, b)
    assert len(diffs) == 1
    assert "slide 1 / object 1 (textbox) / text / paragraph 1 / run 1" in diffs[0]
    assert "font_name: 'HelveticaNeue' != 'HelveticaNeue-Bold'" in diffs[0]


def test_changed_colour_is_reported(tmp_path):
    a = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(1, 0, 0)}))])])
    b = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(0.9, 0, 0)}))])])
    diffs = compare(tmp_path, a, b)
    assert any("red: 1" in d for d in diffs)


def test_colour_within_tolerance_is_equal(tmp_path):
    a = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(0.5, 0, 0)}))])])
    b = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(0.500001, 0, 0)}))])])
    assert compare(tmp_path, a, b) == []


def test_run_split_is_equal(tmp_path):
    a = make_doc([body_box([para(run("Hello world"))])])
    b = make_doc([body_box([para(run("Hello "), run("wor"), run("ld"), run(""))])])
    assert compare(tmp_path, a, b) == []


def test_run_split_with_different_style_is_reported(tmp_path):
    a = make_doc([body_box([para(run("Hello world"))])])
    b = make_doc([body_box([para(run("Hello "), run("world", bold=True))])])
    assert compare(tmp_path, a, b)


def test_geometry_change_is_reported(tmp_path):
    a = make_doc([body_box([para(run("Hi"))])])
    b = copy.deepcopy(a)
    b["main"]["slides"][0]["contents"][0]["object"]["textbox"]["geometry"]["position"]["x"] = 101
    diffs = compare(tmp_path, a, b)
    assert len(diffs) == 1
    assert diffs[0].endswith("geometry / position / x: 100.0 != 101.0")


def _bump(doc, keys, value):
    d = copy.deepcopy(doc)
    node = d["main"]["slides"][0]["contents"][0]["object"]
    for k in keys[:-1]:
        node = node[k]
    node[keys[-1]] = value
    return d


def test_geometry_compares_exactly(tmp_path):
    a = make_doc([body_box([para(run("Hi"))])])
    pos = ["textbox", "geometry", "position", "x"]
    size = ["textbox", "geometry", "size", "width"]
    assert compare(tmp_path, a, _bump(a, pos, 100.0 + 1e-12)) == []
    assert any("x: 100.0 != 100.00004" in d for d in compare(tmp_path, a, _bump(a, pos, 100.00004)))
    assert any("width" in d for d in compare(tmp_path, a, _bump(a, size, 400.00004)))


def test_path_and_line_points_compare_exactly(tmp_path):
    a = make_doc([bezier("M 0 0 L 10 10 Z")])
    b = make_doc([bezier("M 0 0 L 10.00004 10 Z")])
    assert compare(tmp_path, a, b) != []

    def line(x):
        return make_doc([entry({"connectionLine": {"head": {"end_point": {"x": x, "y": 9}}}})])

    assert any("end_point / x" in d for d in compare(tmp_path, line(9), line(9.00004)))
    t = table(["x"])
    t2 = copy.deepcopy(t)
    t2["object"]["table"]["content"][0]["row_height"] = 20.00004
    t["object"]["table"]["content"][0]["row_height"] = 20
    diffs = compare(
        tmp_path, make_doc([t], presets=TABLE_PRESETS), make_doc([t2], presets=TABLE_PRESETS)
    )
    assert any("row_heights" in d for d in diffs)


def test_non_geometry_lengths_keep_tolerance(tmp_path):
    a = make_doc([body_box([para(run("Hi"), space_after=6)])])
    b = make_doc([body_box([para(run("Hi"), space_after=6.0004)])])
    assert compare(tmp_path, a, b) == []


def test_preset_and_inline_encodings_are_equal(tmp_path):
    """The same effective style through presets in A and written inline in B."""
    presets = BASE_PRESETS + [
        {
            "identifier": "anon-char",
            "parent_identifier": "char-root",
            "properties": {"italic": True, "font_size": 40},
        },
        {
            "identifier": "anon-para",
            "parent_identifier": "para-body",
            "properties": {"alignment": "center", "character_properties": {"font_size": 36}},
        },
        {
            "identifier": "anon-box",
            "parent_identifier": "textbox-0-shapestyle",
            "properties": {"opacity": 0.5, "fill": {"color": rgba(0, 0, 1)}},
        },
    ]
    a = make_doc(
        [
            entry(
                textbox(
                    [
                        {
                            "style": {"preset_identifier": "anon-para"},
                            "contents": [
                                run("Styled", preset_identifier="anon-char"),
                                run(" plain"),
                            ],
                        }
                    ],
                    preset_identifier="anon-box",
                )
            )
        ],
        presets=presets,
    )
    b = make_doc(
        [
            entry(
                textbox(
                    [
                        {
                            "style": {
                                "preset_identifier": "para-body",
                                "alignment": "center",
                                "character_properties": {"font_size": 36},
                            },
                            "contents": [
                                run(
                                    "Styled",
                                    font_name="HelveticaNeue",
                                    font_size=40,
                                    bold=False,
                                    italic=True,
                                ),
                                run(" plain"),
                            ],
                        }
                    ],
                    preset_identifier="textbox-0-shapestyle",
                    opacity=0.5,
                    fill={"color": rgba(0, 0, 1)},
                )
            )
        ],
        presets=presets,
    )
    assert compare(tmp_path, a, b) == []
    # Paragraph character properties cascade key by key: font_size 36 over Body's 30.
    pa = write(tmp_path, "c.keyx", a)
    runs = semdiff.normalize(pa)[0]["objects"][0]["text"][0]["runs"]
    assert runs[1]["font_size"] == 36.0 and runs[1]["font_name"] == "HelveticaNeue"
    assert runs[0]["font_size"] == 40.0 and runs[0]["italic"] is True


def test_preset_null_clears_parent_value(tmp_path):
    presets = BASE_PRESETS + [
        {
            "identifier": "filled",
            "properties": {"stroke": "empty", "fill": {"color": rgba(1, 0, 0)}},
        },
        {"identifier": "cleared", "parent_identifier": "filled", "properties": {"fill": None}},
    ]
    a = make_doc([entry(textbox([], preset_identifier="cleared"))], presets=presets)
    b = make_doc([entry(textbox([], preset_identifier="filled"))], presets=presets)
    diffs = compare(tmp_path, a, b)
    assert any("fill: '<cleared>' != " in d for d in diffs)


def test_media_rename_is_equal(tmp_path):
    a = make_doc([entry(image("one.png"))], resources={"one.png": PNG_A})
    b = make_doc([entry(image("renamed.png"))], resources={"renamed.png": PNG_A})
    assert compare(tmp_path, a, b) == []


def test_media_content_change_is_reported(tmp_path):
    a = make_doc([entry(image("one.png"))], resources={"one.png": PNG_A})
    b = make_doc([entry(image("one.png"))], resources={"one.png": PNG_B})
    diffs = compare(tmp_path, a, b)
    assert any("resource / sha256" in d for d in diffs)


def test_missing_media_never_compares_equal(tmp_path):
    a = make_doc([entry(image("gone.png"))])
    b = make_doc([entry(image("lost.png"))])
    assert compare(tmp_path, a, b)


def test_z_order_change_is_reported(tmp_path):
    box = body_box([para(run("Caption"))])
    pic = entry(image("one.png"))
    res = {"one.png": PNG_A}
    a = make_doc([box, pic], resources=res)
    b = make_doc([pic, box], resources=res)
    diffs = compare(tmp_path, a, b)
    assert any("object 1 (textbox)" in d and "kind" in d for d in diffs)


def test_object_count_change_is_reported(tmp_path):
    res = {"one.png": PNG_A}
    a = make_doc([entry(image("one.png"))], resources=res)
    b = make_doc([entry(image("one.png")), entry(image("one.png", ident="I2"))], resources=res)
    diffs = compare(tmp_path, a, b)
    assert diffs[0].endswith("objects: count 1 != 2")
    assert any("only in B" in d for d in diffs)


def test_identifiers_do_not_matter_but_anchor_targets_do(tmp_path):
    def doc(ids, target):
        line = {
            "connectionLine": {
                "identifier": "L",
                "tail": {"end_point": {"x": 0, "y": 0}, "anchor": {"object_id": ids[0]}},
                "head": {"end_point": {"x": 9, "y": 9}, "anchor": {"object_id": target}},
            }
        }
        boxes = [
            body_box([para(run("A"))], ident=ids[0]),
            body_box([para(run("B"))], ident=ids[1]),
        ]
        boxes[1]["object"]["textbox"]["geometry"] = geometry(600, 100)
        return make_doc([*boxes, entry(line)])

    a = doc(("X1", "X2"), "X2")
    b = doc(("Y1", "Y2"), "Y2")
    assert compare(tmp_path, a, b) == []
    c = doc(("Y1", "Y2"), "Y1")
    diffs = compare(tmp_path, a, c)
    assert any("head / anchor / object: 2 != 1" in d for d in diffs)


def test_layout_reference_equals_layout_copy(tmp_path):
    logo = {"shape": {"identifier": "LOGO", "geometry": geometry(10, 10, 50, 50)}}
    layout = {
        "identifier": "L1",
        "name": "Blank",
        "slide_objects_layer_with_layout": True,
        "contents": [entry(logo, source_kind="layout")],
    }
    stale = copy.deepcopy(logo)
    stale["shape"]["geometry"] = geometry(99, 99, 5, 5)
    box = body_box([para(run("Hi"))])
    a = make_doc([box, entry(logo, source_kind="layout")], layouts=[layout])
    b = make_doc([box, entry(stale, source_kind="layout")], layouts=[layout])
    assert compare(tmp_path, a, b) == []
    # Layout objects behind the slide when the layout does not layer.
    flat_layout = {**layout, "slide_objects_layer_with_layout": False}
    c = make_doc([box], layouts=[flat_layout])
    d = make_doc([entry(copy.deepcopy(logo)), box], layouts=[{**flat_layout, "contents": []}])
    assert compare(tmp_path, c, d) == []


def test_background_inherits_from_layout(tmp_path):
    layout = {
        "identifier": "L1",
        "name": "Blank",
        "background": {"standard": {"color": rgba(1, 1, 1)}},
    }
    slide = {"identifier": "S1", "layout": "L1", "contents": []}
    a = make_doc([], layouts=[layout], slides=[slide])
    b = make_doc(
        [],
        layouts=[layout],
        slides=[{**slide, "background": {"standard": {"color": rgba(1, 1, 1)}}}],
    )
    assert compare(tmp_path, a, b) == []
    c = make_doc([], layouts=[layout], slides=[{**slide, "background": None}])
    assert compare(tmp_path, a, c)


def test_list_style_does_not_carry_to_following_paragraphs(tmp_path):
    presets = BASE_PRESETS + [
        {
            "identifier": "bullets",
            "properties": {
                "levels": [
                    {"label_indent": 0, "text_indent": 1, "label": {"string": {"string": "*"}}}
                ]
            },
        }
    ]
    p1 = para(run("one"))
    p1["list_style"] = {"preset_identifier": "bullets"}
    p2 = para(run("two"))
    p2b = copy.deepcopy(p2)
    p2b["list_style"] = {"preset_identifier": "bullets"}
    a = make_doc([body_box([p1, p2])], presets=presets)
    b = make_doc([body_box([p1, p2b])], presets=presets)
    assert any("paragraph 2 / list" in d for d in compare(tmp_path, a, b))
    assert "list" not in norm(tmp_path, a)[0]["objects"][0]["text"][1]


def test_presenter_notes_are_compared(tmp_path):
    slide = {"identifier": "S1", "layout": "L1", "contents": []}
    a = make_doc([], slides=[{**slide, "note": {"string": "remember this"}}])
    b = make_doc([], slides=[{**slide, "note": {"string": "remember that"}}])
    diffs = compare(tmp_path, a, b)
    assert len(diffs) == 1 and "note 1" in diffs[0]


def test_library_round_trip_is_stable(tmp_path, fixtures_dir):
    from creator_studio_doc_format.core import KeyxDocument

    src = fixtures_dir / "Tidal_en.keyx"
    out = tmp_path / "resaved.keyx"
    with KeyxDocument.open(src) as doc:
        from_doc = semdiff.normalize(doc)
        doc.save(out)
    direct = semdiff.normalize(src)
    assert semdiff.diff(direct, semdiff.normalize(out)) == []
    assert semdiff.diff(direct, from_doc) == []


def test_fixture_z_order_swap_is_reported(tmp_path, fixtures_dir):
    with zipfile.ZipFile(fixtures_dir / "Tidal_en.keyx") as z:
        doc = {
            "main": json.loads(z.read("main.json")),
            "presets": json.loads(z.read("presets.json")),
            "resources": {n[5:]: z.read(n) for n in z.namelist() if n.startswith("Data/")},
        }
    b = copy.deepcopy(doc)
    slide = next(s for s in b["main"]["slides"] if len(s.get("contents") or []) >= 3)
    slide["contents"][0], slide["contents"][1] = slide["contents"][1], slide["contents"][0]
    assert compare(tmp_path, doc, b)


def test_cli_exit_codes(tmp_path, capsys):
    a = write(tmp_path, "a.keyx", make_doc([body_box([para(run("Hi"))])]))
    b = write(tmp_path, "b.keyx", make_doc([body_box([para(run("Ho"))])]))
    assert semdiff.main([str(a), str(a)]) == 0
    assert semdiff.main([str(a), str(b), "--slides", "1", "--max", "5"]) == 1
    assert "text: 'Hi' != 'Ho'" in capsys.readouterr().out


@pytest.mark.parametrize("spec,expected", [("1,3-4", [1, 3, 4]), ("2", [2]), ("", [])])
def test_slide_selection(spec, expected):
    doc = [{"n": i} for i in range(1, 6)]
    assert [s["n"] for s in semdiff.select_slides(doc, spec or None)] == (
        expected or [1, 2, 3, 4, 5]
    )


def table(cells_text, cell_style=None, vp=None):
    row = {
        "row_identifier": "R0",
        "cells": [
            {"value": t, **({"cell_properties": cell_style} if cell_style else {})}
            for t in cells_text
        ],
    }
    return entry(
        {
            "table": {
                "identifier": "TB",
                "geometry": geometry(0, 0, 400, 40),
                "number_of_rows": 1,
                "number_of_columns": len(cells_text),
                "column_headers": [
                    {"column_identifier": f"C{i}", "column_width": 200}
                    for i in range(len(cells_text))
                ],
                "content": [row],
                "visual_properties": vp
                or {
                    "body_cell_properties": {"preset_identifier": "cell-body"},
                    "body_text_properties": {"preset_identifier": "para-body"},
                },
            }
        }
    )


TABLE_PRESETS = BASE_PRESETS + [
    {
        "identifier": "cell-body",
        "properties": {"text_wrap": True, "fill": {"color": rgba(1, 1, 1)}},
    },
    {
        "identifier": "cell-red",
        "parent_identifier": "cell-body",
        "properties": {"fill": {"color": rgba(1, 0, 0)}},
    },
]


def test_table_cell_preset_and_inline_are_equal(tmp_path):
    a = make_doc([table(["x", "y"], {"preset_identifier": "cell-red"})], presets=TABLE_PRESETS)
    b = make_doc([table(["x", "y"], {"fill": {"color": rgba(1, 0, 0)}})], presets=TABLE_PRESETS)
    assert compare(tmp_path, a, b) == []


def test_table_cell_text_change_is_reported(tmp_path):
    a = make_doc([table(["x", "y"])], presets=TABLE_PRESETS)
    b = make_doc([table(["x", "z"])], presets=TABLE_PRESETS)
    diffs = compare(tmp_path, a, b)
    assert any("row 1 / cell 2 / text / paragraph 1 / run 1 / text: 'y' != 'z'" in d for d in diffs)


# One negative test per resolution rule, so dropping the rule fails a test.

BULLET = [{"label_indent": 0, "text_indent": 1, "label": {"string": {"string": "*"}}}]
NO_LABEL = [{"label_indent": 0, "text_indent": 1, "label": "none"}]


def listed(text, levels=None, **extra):
    p = para(run(text), **extra.pop("style", {}))
    if levels is not None:
        p["list_style"] = {"levels": levels}
    p.update(extra)
    return p


def norm(tmp_path, doc, name="n.keyx"):
    return semdiff.normalize(write(tmp_path, name, doc))


def test_list_style_is_compared(tmp_path):
    a = make_doc([body_box([listed("one", BULLET)])])
    b = make_doc([body_box([listed("one", NO_LABEL)])])
    assert any("list / level_def" in d for d in compare(tmp_path, a, b))


def test_each_paragraph_has_its_own_list(tmp_path):
    a = make_doc([body_box([listed("one", BULLET), listed("two")])])
    b = make_doc([body_box([listed("one", BULLET), listed("two", NO_LABEL)])])
    assert any("paragraph 2 / list" in d for d in compare(tmp_path, a, b))


def test_paragraph_list_style_null_is_no_list(tmp_path):
    a = make_doc([body_box([listed("one", BULLET), listed("two", list_style=None)])])
    b = make_doc([body_box([listed("one", BULLET), listed("two")])])
    assert compare(tmp_path, a, b) == []


def test_list_level_selects_level_definition(tmp_path):
    two = [*BULLET, {"label_indent": 20, "text_indent": 1, "label": {"string": {"string": "-"}}}]
    other = [*BULLET, {"label_indent": 20, "text_indent": 1, "label": {"string": {"string": "+"}}}]
    a = make_doc([body_box([listed("one", two, list_level=1)])])
    b = make_doc([body_box([listed("one", other, list_level=1)])])
    assert any("level_def" in d for d in compare(tmp_path, a, b))


def test_colour_difference_above_tolerance_is_reported(tmp_path):
    a = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(0.5, 0, 0)}))])])
    b = make_doc([body_box([para(run("Hi", character_fill={"color": rgba(0.5001, 0, 0)}))])])
    assert any("red: 0.5 != 0.5001" in d for d in compare(tmp_path, a, b))


SHAPE_PRESETS = BASE_PRESETS + [
    {
        "identifier": "arrow-shadow",
        "properties": {
            "stroke": "empty",
            "head": "filled_arrow",
            "shadow": {"dropShadow": {"opacity": 0.5}},
        },
    }
]


def shape(**extra):
    return entry({"shape": {"identifier": "SH", "geometry": geometry(0, 0), **extra}})


def test_inline_null_on_defaulted_field_gives_default(tmp_path):
    a = make_doc([shape(preset_identifier="arrow-shadow", head=None)], presets=SHAPE_PRESETS)
    b = make_doc([shape(preset_identifier="arrow-shadow", head="none")], presets=SHAPE_PRESETS)
    assert compare(tmp_path, a, b) == []


def test_inline_null_on_override_field_clears_preset_value(tmp_path):
    a = make_doc([shape(preset_identifier="arrow-shadow", shadow=None)], presets=SHAPE_PRESETS)
    b = make_doc([shape(preset_identifier="arrow-shadow")], presets=SHAPE_PRESETS)
    assert any("shadow: '<cleared>' != " in d for d in compare(tmp_path, a, b))


def test_null_fill_clears_but_null_scalar_inherits(tmp_path):
    presets = BASE_PRESETS + [
        {
            "identifier": "grey",
            "parent_identifier": "textbox-0-shapestyle",
            "properties": {"fill": {"color": rgba(0.5, 0.5, 0.5)}},
        }
    ]
    a = make_doc([entry(textbox([para(run("Hi"))], preset_identifier="grey", fill=None))], presets)
    b = make_doc([entry(textbox([para(run("Hi"))], preset_identifier="grey"))], presets)
    assert any("fill: '<cleared>' != " in d for d in compare(tmp_path, a, b))
    a = make_doc([body_box([para(run("Hi"))], layout_properties={"padding": None})])
    b = make_doc([body_box([para(run("Hi"))])])
    assert compare(tmp_path, a, b) == []
    # A cleared bullet colour follows the text, as an absent one does.
    p1 = listed("one")
    p1["list_style"] = {"levels": BULLET, "font_color": None}
    p2 = listed("one", BULLET)
    assert compare(tmp_path, make_doc([body_box([p1])]), make_doc([body_box([p2])])) == []


def logo_layout(layering, version="1.1"):
    logo = {"shape": {"identifier": "LOGO", "geometry": geometry(10, 10, 50, 50)}}
    lay = {
        "identifier": "L1",
        "name": "Blank",
        "version": version,
        "slide_objects_layer_with_layout": layering,
        "contents": [entry(logo, source_kind="layout")],
    }
    return lay, logo


def test_layering_flag_sets_draw_order(tmp_path):
    box = body_box([para(run("Hi"))])
    for layering, order in ((True, ["textbox", "shape"]), (False, ["shape", "textbox"])):
        lay, logo = logo_layout(layering)
        doc = make_doc([box, entry(logo, source_kind="layout")], layouts=[lay])
        objs = norm(tmp_path, doc)[0]["objects"]
        assert [o["kind"] for o in objs] == order


def test_layering_flag_needs_layout_version_1_1(tmp_path):
    lay, logo = logo_layout(True, version="1.0")
    doc = make_doc([body_box([para(run("Hi"))]), entry(logo, source_kind="layout")], layouts=[lay])
    assert [o["kind"] for o in norm(tmp_path, doc)[0]["objects"]] == ["shape", "textbox"]


def test_keys_newer_than_object_version_are_ignored(tmp_path):
    def doc(lock):
        box = body_box([para(run("Hi"))])
        tb = box["object"]["textbox"]
        tb["geometry"]["version"] = "1.0"
        tb["identifier"] = "T"
        box["object"]["type_identifier"] = "x"
        box["object"]["version"] = "1.0"
        # ``textbox`` is a 1.1 case of CanvasObject, so a 1.0 envelope drops it.
        return make_doc([box]) if lock else make_doc([])

    objs = norm(tmp_path, doc(True))[0]["objects"]
    assert objs == [{"kind": "unknown"}]


def test_newest_case_wins_without_primary_case(tmp_path):
    both = entry({"shape": {"geometry": geometry(0, 0)}, "textbox": {"geometry": geometry(0, 0)}})
    assert norm(tmp_path, make_doc([both]))[0]["objects"][0]["kind"] == "textbox"


def test_hyperlink_target_is_compared(tmp_path):
    def doc(url):
        link = {"hyperlink": {"target": {"url": url}, "run": {"string": "go"}}}
        return make_doc([body_box([para(link)])])

    assert any(
        "link" in d for d in compare(tmp_path, doc("https://a.example"), doc("https://b.example"))
    )


def test_group_angle_is_compared(tmp_path):
    def doc(angle):
        g = {
            "group": {
                "identifier": "G",
                "geometry": {**geometry(0, 0), "angle": angle},
                "children": [shape()["object"], shape()["object"]],
            }
        }
        return make_doc([entry(g)])

    assert any("angle: 0.0 != 30.0" in d for d in compare(tmp_path, doc(0), doc(30)))


def test_placeholder_info_is_compared(tmp_path):
    box = body_box([para(run("Title"))])
    titled = {**box, "placeholder_info": {"defined": {"kind": "title"}}}
    assert any("placeholder" in d for d in compare(tmp_path, make_doc([titled]), make_doc([box])))


def test_hidden_placeholder_keeps_words_not_styles(tmp_path):
    def doc(size, text="7"):
        box = body_box([para(run(text), character_properties={"font_size": size})])
        info = {"defined": {"kind": "slide_number", "is_visible": False}}
        return make_doc([{**box, "placeholder_info": info}])

    assert compare(tmp_path, doc(12), doc(40)) == []
    assert compare(tmp_path, doc(12), doc(12, "8")) != []


def test_empty_paragraph_style_is_compared(tmp_path):
    a = make_doc([body_box([para()])])
    b = make_doc([body_box([para(character_properties={"font_size": 40})])])
    assert any("empty_style / font_size" in d for d in compare(tmp_path, a, b))


def test_break_type_is_compared(tmp_path):
    a = make_doc([body_box([para(run("a")), para(run("b"))])])
    b = copy.deepcopy(a)
    b["main"]["slides"][0]["contents"][0]["object"]["textbox"]["text"]["paragraphs"][0][
        "break_type"
    ] = "column"
    assert any("break: 'para' != 'column'" in d for d in compare(tmp_path, a, b))


def test_slide_background_is_compared(tmp_path):
    def doc(c):
        return make_doc([], slides=[{"layout": "L1", "background": {"standard": {"color": c}}}])

    assert any("background" in d for d in compare(tmp_path, doc(rgba(1, 0, 0)), doc(rgba(0, 0, 1))))


def tbl(**changes):
    t = table(["x", "y"])
    t["object"]["table"].update(changes)
    return t


def test_table_column_header_cascade(tmp_path):
    t = tbl()
    t["object"]["table"]["column_headers"][1]["cell_properties"] = {
        "fill": {"color": rgba(1, 0, 0)}
    }
    diffs = compare(
        tmp_path, make_doc([t], presets=TABLE_PRESETS), make_doc([tbl()], presets=TABLE_PRESETS)
    )
    assert any("row 1 / cell 2 / style / fill" in d for d in diffs)


def test_table_header_rows_use_header_style(tmp_path):
    vp = {
        "body_cell_properties": {"preset_identifier": "cell-body"},
        "header_row_cell_properties": {"fill": {"color": rgba(0, 1, 0)}},
    }
    t = table(["x"], vp=vp)
    t["object"]["table"]["number_of_header_rows"] = 1
    cell = norm(tmp_path, make_doc([t], presets=TABLE_PRESETS))[0]["objects"][0]["rows"][0][0]
    rgb = cell["style"]["fill"]["color"]["rgba"]
    assert (rgb["red"], rgb["green"], rgb["blue"]) == (0.0, 1.0, 0.0)


def test_table_merges_and_row_heights_are_compared(tmp_path):
    merge = {
        "row_column_id_range": {
            "top_left_row_identifier": "R0",
            "top_left_column_identifier": "C0",
            "bottom_right_row_identifier": "R0",
            "bottom_right_column_identifier": "C1",
        }
    }
    a = make_doc([tbl(merges=[merge])], presets=TABLE_PRESETS)
    b = make_doc([tbl()], presets=TABLE_PRESETS)
    assert any("merges" in d for d in compare(tmp_path, a, b))
    c = tbl()
    c["object"]["table"]["content"][0]["row_height"] = 55
    diffs = compare(tmp_path, b, make_doc([c], presets=TABLE_PRESETS))
    assert any("row_heights" in d for d in diffs)


def test_table_default_sizes_null_take_model_defaults(tmp_path):
    a = tbl(default_row_height=None)
    b = tbl(default_row_height=20)
    assert (
        compare(
            tmp_path, make_doc([a], presets=TABLE_PRESETS), make_doc([b], presets=TABLE_PRESETS)
        )
        == []
    )


def test_conditional_style_rules_are_compared(tmp_path):
    def doc(sets):
        t = table(["5"])
        t["object"]["table"]["content"][0]["cells"][0]["conditional_style_set_identifier"] = "CS"
        if sets is not None:
            t["object"]["table"]["conditional_style_sets"] = sets
        return make_doc([t], presets=TABLE_PRESETS)

    rule = {
        "predicate": {"predicate_type": "value_greater_than"},
        "cell_style": {"text_wrap": False},
    }
    assert compare(tmp_path, doc([{"identifier": "CS", "rules": [rule]}]), doc(None))
    # A set id that matches nothing is the same as no rules.
    assert compare(tmp_path, doc([{"identifier": "OTHER", "rules": [rule]}]), doc(None)) == []


def test_chart_does_not_crash(tmp_path):
    chart = {"chart": {"column": {"identifier": "C", "geometry": geometry(0, 0)}}}
    objs = norm(tmp_path, make_doc([entry(chart)]))[0]["objects"]
    assert objs[0]["kind"] == "chart" and "column" in objs[0]["chart"]


def bezier(path):
    return entry(
        {
            "shape": {
                "identifier": "S",
                "geometry": geometry(0, 0, 20, 20),
                "path": {"bezier": {"path": path}},
            }
        }
    )


def test_relative_path_commands_resolve_to_absolute(tmp_path):
    rel = make_doc([bezier("M 0 0 l 10 10 h 10 v -10 z")])
    absolute = make_doc([bezier("M0,0 L10,10 L20,10 L20,0 Z")])
    assert compare(tmp_path, rel, absolute) == []
    wrong = make_doc([bezier("M 0 0 L 10 10 H 10 V -10 Z")])
    assert compare(tmp_path, rel, wrong)


def test_theme_is_compared(tmp_path):
    a = make_doc([])
    b = copy.deepcopy(a)
    b["main"]["theme"]["name"] = "Gradient"
    assert any("document / theme_name" in d for d in compare(tmp_path, a, b))


def test_label_takes_paragraph_properties_from_preset(tmp_path):
    presets = BASE_PRESETS + [
        {"identifier": "cap", "properties": {"paragraph_properties": {"alignment": "center"}}}
    ]

    def doc(cap):
        o = image("one.png")
        o["image"]["caption"] = cap
        return make_doc([entry(o)], presets=presets, resources={"one.png": PNG_A})

    a = doc({"preset_identifier": "cap", "text": {"string": "c"}})
    b = doc({"paragraph_properties": {"alignment": "center"}, "text": {"string": "c"}})
    assert compare(tmp_path, a, b) == []
    assert compare(tmp_path, a, doc({"text": {"string": "c"}}))


def test_resource_identifier_wins_over_file_name(tmp_path):
    o = image("one.png")
    o["image"]["resource"]["indirect"]["identifier"] = "gone.png"
    a = make_doc([entry(o)], resources={"one.png": PNG_A})
    b = make_doc([entry(image("one.png"))], resources={"one.png": PNG_A})
    assert any("missing" in d for d in compare(tmp_path, a, b))


def test_resource_lookup_does_not_match_other_names(tmp_path):
    a = make_doc([entry(image("图.png"))], resources={"片.png": PNG_A})
    b = make_doc([entry(image("one.png"))], resources={"one.png": PNG_A})
    assert any("missing" in d for d in compare(tmp_path, a, b))


def test_list_names_and_paragraph_style_lists_are_ignored(tmp_path):
    presets = BASE_PRESETS + [
        {"identifier": "real", "display_name": "Real", "properties": {"levels": BULLET}},
    ]
    a = make_doc([body_box([para(run("x"), list_style="real")])], presets=presets)
    b = make_doc([body_box([para(run("x"))])], presets=presets)
    assert compare(tmp_path, a, b) == []
    by_name = para(run("x"))
    by_name["list_style"] = {"preset_identifier": "Real"}
    c = make_doc([body_box([by_name])], presets=presets)
    assert compare(tmp_path, b, c) == []


def formula_table(ids=("R0", "C0", "C1", "C2"), tid="TB", end_col=None, other=None):
    """A 1x3 table whose third cell sums the first two by id-based reference.

    With ``other``, the reference points into that table, whose row and column ids are
    taken to be ``ids`` with the row id upper-cased.
    """
    r, c0, c1, c2 = ids
    t = table(["1", "2", "3"])
    body = t["object"]["table"]
    body["identifier"] = tid
    body["content"][0]["row_identifier"] = r
    for h, c in zip(body["column_headers"], (c0, c1, c2), strict=True):
        h["column_identifier"] = c
    rr = r if other is None else r.upper()
    ref = {
        "placeholder": "{ref0}",
        "start_row_identifier": rr,
        "start_column_identifier": c0,
        "end_row_identifier": rr,
        "end_column_identifier": end_col or c1,
    }
    if other is not None:
        ref["table_identifier"] = other
    body["content"][0]["cells"][2]["formula"] = {
        "id_based": {"expression": "=SUM({ref0})", "references": [ref]}
    }
    body["content"][0]["cells"][2]["spill_range"] = {
        "top_left_row_identifier": r,
        "top_left_column_identifier": c2,
        "bottom_right_row_identifier": r,
        "bottom_right_column_identifier": c2,
    }
    return t


def ftdoc(*tables):
    return make_doc(list(tables), presets=TABLE_PRESETS)


def test_formula_references_compare_by_position(tmp_path):
    a = ftdoc(formula_table())
    b = ftdoc(formula_table(ids=("row-9", "col-a", "col-b", "col-c"), tid="T2"))
    assert compare(tmp_path, a, b) == []
    cell = norm(tmp_path, a)[0]["objects"][0]["rows"][0][2]
    assert cell["spill_range"]["top_left_column_identifier"] == 2


def test_formula_reference_to_other_cell_is_detected(tmp_path):
    a = ftdoc(formula_table())
    b = ftdoc(formula_table(end_col="C2"))
    assert any("formula" in d for d in compare(tmp_path, a, b))


def test_unresolved_formula_reference_differs_from_resolved(tmp_path):
    a = ftdoc(formula_table())
    b = ftdoc(formula_table(end_col="gone"))
    assert any("unresolved" in d for d in compare(tmp_path, a, b))


def test_cross_table_reference_resolves_in_target_table(tmp_path):
    a = ftdoc(
        formula_table(tid="A"), formula_table(ids=("r0", "C0", "C1", "C2"), tid="B", other="A")
    )
    b = ftdoc(
        formula_table(ids=("S", "x", "y", "z"), tid="P"),
        formula_table(ids=("s", "x", "y", "z"), tid="Q", other="P"),
    )
    assert compare(tmp_path, a, b) == []
    # The same ids resolved in the wrong table do not match.
    c = ftdoc(formula_table(tid="A"), formula_table(ids=("r0", "C0", "C1", "C2"), tid="B"))
    assert compare(tmp_path, a, c) != []


# Synthetic versions of the Keynote probe cases. Each pair below rendered identically
# (or visibly differently) in Keynote 16 when built from the same preset structure.
RED, GREEN, BLUE, GREY = rgba(1, 0, 0), rgba(0, 0.6, 0), rgba(0, 0, 1), rgba(0.85, 0.85, 0.85)
LV = {"label_indent": 0, "text_indent": 1, "label": {"string": {"string": "*"}}}
LV80 = {**LV, "label_indent": 80}


def _ins(top, left, right, bottom):
    return {"top": top, "left": left, "right": right, "bottom": bottom}


def _p(pid, props, parent=None, **extra):
    d = {"identifier": pid, "properties": props, **extra}
    if parent:
        d["parent_identifier"] = parent
    return d


def _pp(pid=None, **kw):
    return {"preset_identifier": pid, **kw} if pid else dict(kw)


def _cp(**kw):
    return {"character_properties": kw}


PROBE_PRESETS = [
    _p(
        "cap",
        {"alignment": "center", **_cp(font_size=16, bold=True, character_fill={"color": GREY})},
    ),
    _p("body2", {"alignment": "left", **_cp(font_size=36, font_name="HelveticaNeue")}),
    _p("PP_A", {"alignment": "right", **_cp(font_size=40, character_fill={"color": RED})}, "cap"),
    _p("PP_AL", {"alignment": "left", **_cp(font_size=40, character_fill={"color": RED})}, "cap"),
    _p(
        "PP_B",
        {"alignment": "left", **_cp(font_size=24, bold=False, character_fill={"color": GREEN})},
        "cap",
    ),
    _p("PP_C", _cp(italic=True), "PP_A"),
    _p("PP_E", {"alignment": None, **_cp(font_size=None)}, "PP_A"),
    _p("PP_F", _cp(bold=None), "PP_A"),
    _p("PP_G", _cp(character_fill=None), "PP_A"),
    _p("PP_L", {"list_style": "bul"}, "PP_A"),
    _p("PP_LL", {"list_style": "bul"}, "PP_AL"),
    _p("PP_SB", {"list_style": "bul", "alignment": "left"}, "body2"),
    _p("bul", {"font_color": None, "levels": [LV]}, display_name="Bullet"),
    _p("bul80", {"levels": [LV80]}, "bul"),
    _p("nolist", {"levels": [{"label_indent": 0, "text_indent": 0, "label": "none"}]}),
    _p("LS_Y", {"font_color": BLUE}, "bul"),
    _p("CS_X", {"underline": "single"}),
    _p("root", {"layout_properties": {"vertical_alignment": "top", "padding": _ins(4, 4, 4, 4)}}),
    _p(
        "SP",
        {
            "fill": {"color": GREY},
            "opacity": 0.5,
            "paragraph_properties": _pp("PP_A"),
            "layout_properties": {"padding": _ins(30, 60, 10, 10), "vertical_alignment": "bottom"},
        },
        "root",
    ),
    _p(
        "SPL",
        {
            "fill": {"color": GREY},
            "paragraph_properties": _pp("PP_AL"),
            "layout_properties": {"padding": _ins(30, 20, 20, 10), "vertical_alignment": "top"},
        },
        "root",
    ),
    _p(
        "SPN",
        {
            "fill": {"color": GREY},
            "paragraph_properties": _pp("PP_AL"),
            "layout_properties": {"padding": _ins(30, 10, 60, 10)},
        },
        "root",
    ),
    _p(
        "SPN2",
        {
            "fill": {"color": GREY},
            "paragraph_properties": _pp("PP_AL"),
            "layout_properties": {"padding": _ins(30, 10, 10, 10)},
        },
        "root",
    ),
    _p("SP_L", {"paragraph_properties": _pp("PP_L")}, "SP"),
    _p("SPLL", {"paragraph_properties": _pp("PP_LL")}, "SPL"),
    _p("SP_SB", {"paragraph_properties": _pp("PP_SB")}, "SPL"),
    _p("SPI", {"paragraph_properties": _pp("PP_A", **_cp(italic=True))}, "SP"),
    _p("PA1", {"paragraph_properties": _cp(italic=True)}, "SP"),
    _p("PA2", {"paragraph_properties": _pp("PP_C")}, "SP"),
    _p("PA3", {"paragraph_properties": {"alignment": "left"}}, "SP"),
    _p("PA6", {"layout_properties": {"vertical_alignment": "top"}}, "SP"),
    _p("PA7", {"fill": None}, "SP"),
    _p("PA8", {"paragraph_properties": _pp("PP_E")}, "SP"),
    _p("PA9", {"opacity": None}, "SP"),
    _p("PA10", {"layout_properties": {"padding": None}}, "SP"),
    _p("PA11", {"paragraph_properties": _pp("PP_F")}, "SP"),
    _p("PA12", {"paragraph_properties": _pp("PP_A", **_cp(italic=True))}, "SP"),
    _p("PA14", {"layout_properties": {"vertical_alignment": "top", "padding": None}}, "SP"),
    _p("PA15", {"paragraph_properties": _pp("PP_G")}, "SP"),
    _p("PG2", {"paragraph_properties": _pp("PP_A")}, "SPI"),
    _p("PG4", {"paragraph_properties": {"alignment": "left"}}, "SPI"),
    _p("PG6", {"layout_properties": {"padding": {"left": 0}}}, "SP"),
]


def _tb(preset=None, paras=None, run_style=None, **fields):
    if paras is None:
        paras = [{}]
    built = []
    for i, kw in enumerate(paras):
        r = {"run": {"string": f"p{i}", **({"style": run_style} if run_style else {})}}
        built.append({"contents": [r], **kw})
    if preset:
        fields["preset_identifier"] = preset
    return entry(textbox(built, **fields))


def _ls(pid=None, **kw):
    return {"list_style": _pp(pid, **kw)}


PROBE_CASES = {
    "A0": _tb("SP"),
    "A1": _tb("SP", paragraph_properties=_cp(italic=True)),
    "A2": _tb("SP", paragraph_properties={"alignment": "left"}),
    "A3": _tb("SP", paragraph_properties=_pp("PP_A", **_cp(italic=True))),
    "A5": _tb("SP", paragraph_properties={}),
    "A5x2": _tb("SP", paras=[{}, {}], paragraph_properties={}),
    "A6": _tb("SP", paragraph_properties=_pp("PP_A")),
    "A8": _tb("PA1"),
    "A9": _tb("PA2"),
    "A10": _tb("PA3"),
    "A12": _tb("PA12"),
    "B0": _tb("SP", paras=[{"style": _cp(italic=True)}]),
    "B1": _tb("SP", paras=[{"style": {"alignment": "left"}}]),
    "B5": _tb("SP", run_style={"italic": True}),
    "B9": _tb("SP", run_style={"font_size": None}),
    "B11": _tb("SP", run_style={"character_fill": None}),
    "B12": _tb(
        "SP", paras=[{"style": {"alignment": "left"}}], paragraph_properties=_cp(italic=True)
    ),
    "B14": _tb("SP", run_style={"preset_identifier": "CS_X"}),
    "C0": _tb("SP"),
    "C1": _tb("SP", layout_properties={"vertical_alignment": "top"}),
    "C2": _tb("SP", layout_properties={"padding": _ins(0, 0, 0, 0)}),
    "C3": _tb("PA6"),
    "C4": _tb("SP", layout_properties={"padding": None}),
    "C5": _tb("SP", layout_properties={"vertical_alignment": None}),
    "C6": _tb("SP", fill=None),
    "C7": _tb("PA7"),
    "C9": _tb("SP", paragraph_properties={"alignment": None}),
    "C10": _tb("SP", paragraph_properties=_cp(bold=None)),
    "C11": _tb("PA8"),
    "C12": _tb("SP", paragraph_properties=_pp("PP_A", alignment=None)),
    "C13": _tb("SP", opacity=None),
    "C14": _tb("PA9"),
    "C15": _tb("PA10"),
    "D0": _tb("SP_L", paras=[{}, {}]),
    "D1": _tb("SP", paras=[{}, {}], paragraph_properties={"list_style": "bul"}),
    "D2": _tb("SP", paras=[{}, {}], paragraph_properties={"list_style": "Bullet"}),
    "D3": _tb("SP", paras=[_ls("bul"), {}]),
    "D4": _tb("SP", paras=[_ls(levels=[LV]), {}]),
    "D5": _tb("SP", paras=[_ls("bul", levels=[LV80]), {}]),
    "D6": _tb("SP", paras=[_ls(levels=[LV80]), {}]),
    "D7": _tb("SP_L", paras=[_ls("nolist"), {}]),
    "D8": _tb("SP_L", paras=[{"list_style": None}, {}]),
    "D9": _tb("SP", paras=[_ls("bul"), {"list_level": 1}]),
    "D11": _tb("SP", paras=[_ls("bul80"), {}]),
    "D12": _tb("PA11"),
    "D14": _tb("SP", paras=[_ls("bul"), _ls()]),
    "D15": _tb("SP_L", paras=[{}, _ls("nolist")]),
    "E0": _tb("SPLL"),
    "E1": _tb("SPL", paras=[{"style": _pp("PP_LL")}]),
    "E2": _tb("SPL", paras=[_ls("bul")]),
    "E3": _tb("SPL", paras=[_ls("bul"), _ls("bul")]),
    "E3b": _tb("SPL", paras=[_ls("bul"), {}]),
    "E4": _tb("SPL", paras=[_ls("bul"), {"list_level": 1}]),
    "E5": _tb("SPL", paras=[_ls("bul", font_color=BLUE)]),
    "E6a": _tb(
        "SPL", paras=[_ls("bul", levels=[LV80]), {**_ls("bul", levels=[LV80]), "list_level": 1}]
    ),
    "E6b": _tb("SPL", paras=[_ls("bul", levels=[LV80]), _ls("bul", levels=[LV80])]),
    "E7": _tb("SPL", paras=[_ls("LS_Y")]),
    "E8": _tb("SPL", paras=[_ls("LS_Y", font_color=None)]),
    "E9": _tb("SPL", paras=[_ls(font_color=BLUE)]),
    "E11": _tb("SPL", paragraph_properties=_pp("PP_AL", list_style="bul")),
    "E12": _tb("SPL", paras=[_ls("Bullet")]),
    "E13": _tb("SPL", paras=[_ls("bul", levels=None)]),
    "E15": _tb("SPL", paras=[_ls("nolist", levels=[LV])]),
    "F0": _tb("SP", paras=[{"style": _pp("PP_A", **_cp(font_size=None))}]),
    "F1": _tb("SP", paras=[{"style": _pp("PP_A", **_cp(character_fill=None))}]),
    "F2": _tb("PA15"),
    "F3": _tb("SP", paragraph_properties=_pp("PP_A", **_cp(character_fill=None))),
    "F4": _tb("SP", run_style={"bold": None}),
    "F5": _tb("SP", run_style={"italic": True, "font_name": None}),
    "F6": _tb("SP", paragraph_properties=_pp("PP_A", character_properties={})),
    "F7": _tb("SP", run_style={"bold": False}),
    "F8": _tb("SPN"),
    "F8r": _tb("SPN2"),
    "F10": _tb("SP", paragraph_properties=_pp("NOPE", **_cp(italic=True))),
    "F11": _tb("SP", paragraph_properties=_pp("Body", **_cp(italic=True))),
    "F14": _tb("PA14"),
    "F15": _tb("SP", layout_properties={}),
    "G0": _tb("SPL", paras=[{"style": _pp("PP_SB")}]),
    "G1": _tb("SP_SB"),
    "G2": _tb("PG2"),
    "G4": _tb("PG4"),
    "G5": _tb("SPN", paragraph_properties=_pp("PP_A")),
    "G7": _tb("SPI"),
    "G9": _tb("SP", layout_properties={"padding": {"left": 0}}),
    "G10": _tb("PG6"),
    "G12": _tb("SP", paras=[{"style": _pp("body2")}]),
    "G13": _tb("SP", paras=[{"style": _pp("PP_SB")}]),
}

PROBE_SAME = [
    *[("A0", c) for c in ("A6", "C4", "C5", "C11", "C12", "C15", "F0", "F4", "F6", "F15")],
    *[("A0", c) for c in ("B9", "D12", "G2")],
    *[("A5", c) for c in ("A2", "A10", "C9", "C10", "G4", "B1", "B12")],
    ("A5x2", "D1"),
    ("A5x2", "D2"),
    *[("A1", c) for c in ("A8", "B0", "F10", "F11")],
    *[("A3", c) for c in ("A9", "A12", "G7")],
    ("C6", "C7"),
    ("C13", "C14"),
    ("C1", "C3"),
    ("C1", "F14"),
    ("C2", "G9"),
    ("C2", "G10"),
    ("F1", "F2"),
    ("F1", "F3"),
    ("F1", "B11"),
    ("D0", "D7"),
    ("D0", "D8"),
    ("D0", "D15"),
    ("D3", "D9"),
    ("D3", "D4"),
    ("D5", "D11"),
    ("D14", "E9"),
    ("E0", "E1"),
    ("E0", "E11"),
    ("E0", "E12"),
    ("E0", "E13"),
    ("E3b", "E4"),
    ("E2", "E8"),
    ("E5", "E7"),
    ("E6a", "E6b"),
    ("G0", "G1"),
    ("G12", "G13"),
    ("F8", "F8r"),
]
PROBE_DIFFERENT = [
    ("A0", "A1"),
    ("A0", "A5"),
    ("A1", "A3"),
    ("A0", "A8"),
    ("G2", "G7"),
    ("A0", "A12"),
    ("B0", "B12"),
    ("C0", "C6"),
    ("C0", "C13"),
    ("C0", "C1"),
    ("C0", "C2"),
    ("D3", "D0"),
    ("D0", "D1"),
    ("D3", "D14"),
    ("E3", "E3b"),
    ("E5", "E2"),
    ("E0", "E2"),
    ("A0", "F5"),
    ("A0", "F7"),
    ("A0", "B5"),
    ("A0", "B14"),
    ("A0", "B11"),
    ("E15", "E0"),
    ("D4", "D6"),
    ("F8", "G5"),
]


@pytest.mark.parametrize(("a", "b"), PROBE_SAME + PROBE_DIFFERENT)
def test_probe_cases_match_keynote_renders(tmp_path, a, b):
    da = make_doc([PROBE_CASES[a]], presets=PROBE_PRESETS)
    db = make_doc([PROBE_CASES[b]], presets=PROBE_PRESETS)
    diffs = compare(tmp_path, da, db)
    assert (diffs == []) == ((a, b) in PROBE_SAME), diffs
