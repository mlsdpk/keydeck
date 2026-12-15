"""Shapes, connection lines and groups: codecs and import -> build round trips."""

from __future__ import annotations

import re

import pytest
import yaml

from keydeck import build, deckyaml
from keydeck.deck import Deck, KeydeckError
from keydeck.fmt import obj_line as L
from keydeck.fmt import obj_shape as S
from keydeck.fmt.values import FmtError

# --- path codec ------------------------------------------------------------------------------


def _geo(w, h):
    return {"position": {"x": 0, "y": 0}, "size": {"width": w, "height": h}}


def _bz(cmds):
    return {"bezier": {"path": S._raw_path(cmds)}}


def test_path_shorthands_only_when_exact():
    assert S.decode_path(None, _geo(10, 10)) == ("rect", {})
    assert S.decode_path(_bz(S.oval_path(120, 80)), _geo(120, 80)) == ("oval", {})
    # The same oval in a box of another size is a plain path.
    v, extra = S.decode_path(_bz(S.oval_path(120, 80)), _geo(120, 81))
    assert isinstance(v, str) and v.startswith("M ") and extra == {}
    assert S.decode_path(_bz(S.rounded_path(300, 100, 15)), _geo(300, 100)) == (
        "rounded",
        {"radius": 15},
    )
    assert S.decode_path(_bz(S.rounded_path(300, 100, 12.5)), _geo(300, 100)) == (
        "rounded",
        {"radius": 12.5},
    )


def test_path_points_and_strings():
    pj = {"bezier": {"path": "M 670.58294677 559.17669677 L 1249.41704191 559.17669677"}}
    assert S.decode_path(pj, None) == (
        [[670.58294677, 559.17669677], [1249.41704191, 559.17669677]],
        {},
    )
    star = {"bezier": {"path": "M 0.0 0.0 L 10.123456 0.0 C 1 2 3 4 5 6 Z"}}
    assert S.decode_path(star, None) == ("M 0 0 L 10.123456 0 C 1 2 3 4 5 6 Z", {})
    spaced = {"bezier": {"path": "M 0 0 L 1 1", "space": {"position": {"x": 0, "y": 0}}}}
    assert S.decode_path(spaced, None)[0] == {"path": spaced}
    assert S.encode_path([[1, 2], [3, 4]], {}, "w") == {"bezier": {"path": "M 1.0 2.0 L 3.0 4.0"}}
    assert S.encode_path("rect", {}, "w") is None
    assert S.encode_path("M 0 0 L 1 1", {}, "w") == {"bezier": {"path": "M 0 0 L 1 1"}}
    oval = S.encode_path("oval", {"width": 20, "height": 10}, "w")
    assert S.parse_path(oval["bezier"]["path"])[0] == ("M", pytest.approx([17.0711, 1.4645], 1e-4))
    with pytest.raises(FmtError, match="radius"):
        S.encode_path("rounded", {"width": 20, "height": 10}, "w")
    with pytest.raises(FmtError, match="radius"):
        S.encode_path("rect", {"radius": 3}, "w")
    with pytest.raises(FmtError, match="width and height"):
        S.encode_path("oval", {}, "w")
    with pytest.raises(FmtError, match="must start with M"):
        S.encode_path("L 1 1", {}, "w")


def test_link_anchors_names_by_position():
    objs = [
        {"text": "t"},
        {"group": [{"shape": "rect"}]},
        {"line": [[0, 0], [1, 1]], "from": L.Ref("A"), "to": {"id": L.Ref("T"), "magnet": "x"}},
        {"line": [[0, 0], [1, 1]], "from": L.Ref("gone"), "end": "filled_arrow"},
    ]
    L.link_anchors(objs, [None, "A", None, None], {"T": "title"})
    assert list(objs[1]) == ["id", "group"] and objs[1]["id"] == "o2"
    assert objs[2]["from"] == "o2" and objs[2]["to"] == {"id": "title", "magnet": "x"}
    assert objs[3] == {"line": [[0, 0], [1, 1]], "end": "filled_arrow"}  # not a sibling


def test_scope_ids_unique_and_located():
    objs = [
        {"shape": "rect", "id": "a"},
        {"line": [[0, 0], [1, 1]], "from": "a", "to": "title"},
    ]
    one = L.scope_ids(objs, "deck.yaml slide 1", "object", placeholders=True)
    two = L.scope_ids(objs, "deck.yaml slide 2", "object", placeholders=True)
    assert one[1]["from"] == one[0]["id"] != two[0]["id"]
    assert re.fullmatch(r"[0-9A-F-]{36}", one[0]["id"])
    assert one[1]["to"].startswith(L._PLACEHOLDER)
    with pytest.raises(FmtError, match="slide 1 object 2: id 'a' is already used by object 1"):
        L.scope_ids([objs[0], objs[0]], "deck.yaml slide 1", "object")
    with pytest.raises(FmtError, match=r"child 2: to 'title' names no object in this group"):
        L.scope_ids(objs, "x object 3", "child")


def test_yaml_validation_of_new_kinds():
    good = {
        "slides": [
            {
                "layout": "Blank",
                "objects": [
                    {"shape": "oval", "x": 1, "y": 2, "width": 3, "height": 4, "text": "hi"},
                    {"line": [[0, 0], [5, 5]], "curve": [2, 3], "end": "filled_arrow"},
                    {"group": [{"shape": [[0, 0], [9, 9]], "id": "a"}, {"text": "x"}]},
                ],
            }
        ]
    }
    deckyaml.validate(good)
    for bad in (
        {"shape": "rect", "nope": 1},
        {"line": [[0, 0], [1, 1]], "fill": "#FF0000"},
        {"group": []},
        {"group": [{"shape": "rect", "nope": 1}]},
    ):
        with pytest.raises(KeydeckError):
            deckyaml.validate({"slides": [{"layout": "Blank", "objects": [bad]}]})


# --- round trips --------------------------------------------------------------------------------


def _synthetic(fixtures_dir, path):
    """Shapes, lines and nested groups on Apple's Tidal theme, written the way Keynote
    writes them (anonymous presets, point-list lines, anchors by identifier)."""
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

    from keydeck.fmt.obj_placeholder import placeholder_name

    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    theme = doc.presentation.theme
    red = {"color": {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}}
    blue = {"rgba": {"red": 0.1, "green": 0.2, "blue": 0.7}}
    doc.presets += [
        Preset("ANON-S", {"fill": None, "opacity": 0.5}, parent_identifier="shape-0-shapestyle"),
        Preset(
            "ANON-L",
            {"stroke": {"line": {"color": blue, "width": 5.0, "pattern": "long_dash"}}},
            parent_identifier="line-0-shapestyle",
        ),
    ]
    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    doc.resources["pic.png"] = (fixtures_dir / "image.png").read_bytes()

    def geo(x, y, w, h, **kw):
        return {"position": {"x": x, "y": y}, "size": {"width": w, "height": h}, **kw}

    def text(s, bold=False):
        run = {"string": s}
        if bold:
            run["style"] = {"preset_identifier": "character-style-null", "bold": True}
        return {"paragraphs": [{"contents": [{"run": run}]}]}

    def so(cj):
        return SlideObject(
            object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
        )

    def shape(ident=None, root="shape-0-shapestyle", **kw):
        p = {"preset_identifier": root, **kw}
        if ident:
            p["identifier"] = ident
        return {"shape": p}

    def end(x, y, line_end="none", anchor=None, outset=0.0):
        e = {"end_point": {"x": x, "y": y}, "line_end": line_end, "outset": outset}
        if anchor:
            e["anchor"] = {"object_id": anchor, "magnet": "center"}
        return e

    empty = {"paragraphs": [{}]}
    star = "M 50 0 L 61 35 L 98 35 L 68 57 L 79 91 L 50 70 L 21 91 L 32 57 L 2 35 L 39 35 Z"

    s1 = slide_from_layout(theme, "Blank")
    s1.contents += [
        so(
            shape(
                geometry=geo(100, 100, 300, 150, angle=15.0),
                text=text("Boxed", bold=True),
                fill=red,
                stroke={"line": {"color": blue, "width": 3.0, "pattern": "solid"}},
                shadow={"dropShadow": {"angle": 90.0, "offset": 4.0, "radius": 6.0}},
                layout_properties={"vertical_alignment": "top"},
            )
        ),
        so(
            shape(
                root="ANON-S",
                geometry=geo(500, 100, 200, 120),
                path=_bz(S.oval_path(200, 120)),
                reflection={"opacity": 0.3},
                text=text("Oval"),
            )
        ),
        so(
            shape(
                geometry=geo(800, 100, 400, 120),
                path=_bz(S.rounded_path(400, 120, 15)),
                text=text("Rounded"),
                aspect_ratio_locked=True,
            )
        ),
        so(
            shape(
                geometry=geo(100, 400, 100, 91, flip_horizontally=True),
                path={"bezier": {"path": star}},
                text=text("Star"),
            )
        ),
        so(
            shape(
                root="line-0-shapestyle",
                path={"bezier": {"path": "M 300 500 L 700.123456 520"}},
                head="filled_arrow",
                tail="none",
                text=empty,
            )
        ),
        so(
            shape(
                root="ANON-L",
                path={"bezier": {"path": "M 300 600 L 500 650 L 700 600"}},
                tail="open_arrow",
                text=empty,
            )
        ),
        so(shape(path={"bezier": {"path": "M 0 700 L 100 800"}}, text=empty)),
    ]

    s2 = slide_from_layout(theme, "Blank")
    s2.contents += [
        so(shape("box-a", geometry=geo(100, 100, 200, 100), text=empty)),
        so(shape("box-b", geometry=geo(800, 400, 200, 100), text=empty)),
        so(
            {
                "connectionLine": {
                    "preset_identifier": "line-0-shapestyle",
                    "tail": end(300, 150, anchor="box-a"),
                    "head": end(800, 450, "filled_arrow", anchor="box-b", outset=4.0),
                    "line_type": {"curved": {"x": 600, "y": 200}},
                }
            }
        ),
        so(
            {
                "connectionLine": {
                    "preset_identifier": "line-2-shapestyle",
                    "tail": end(100, 900, "open_arrow"),
                    "head": end(900, 950),
                    "line_type": {"corner": {"x": 500, "y": 925}},
                    "stroke": {"line": {"color": blue, "width": 2.0, "pattern": "solid"}},
                    "opacity": 0.75,
                }
            }
        ),
        so(
            {
                "connectionLine": {
                    "preset_identifier": "line-0-shapestyle",
                    "tail": end(10, 10),
                    "head": end(20, 20),
                }
            }
        ),
    ]

    s3 = slide_from_layout(theme, "Blank")
    inner = {
        "group": {
            "identifier": "inner",
            "geometry": geo(400, 400, 500, 300, angle=10.0),
            "aspect_ratio_locked": True,
            "children": [
                shape(
                    "c1",
                    geometry=geo(400, 400, 100, 100),
                    path=_bz(S.oval_path(100, 100)),
                    text=empty,
                ),
                shape("c2", geometry=geo(800, 600, 100, 100), text=text("two")),
                {
                    "connectionLine": {
                        "preset_identifier": "line-0-shapestyle",
                        "tail": end(450, 450, anchor="c1"),
                        "head": end(850, 650, "simple_arrow", anchor="c2"),
                    }
                },
            ],
        }
    }
    s3.contents += [
        so(
            {
                "group": {
                    "identifier": "outer",
                    "geometry": geo(100, 100, 900, 700, flip_horizontally=True),
                    "aspect_ratio_locked": True,
                    "children": [
                        {
                            "textbox": {
                                "preset_identifier": "textbox-0-shapestyle",
                                "geometry": geo(100, 100, 300, 50),
                                "text": text("Label"),
                            }
                        },
                        {
                            "image": {
                                "preset_identifier": "image-0-imageStyle",
                                "geometry": geo(0, 0, 120, 80),
                                "resource": {"indirect": {"filename": "pic.png"}},
                            }
                        },
                        inner,
                    ],
                }
            }
        ),
        so(shape("lonely", geometry=geo(1400, 100, 100, 100), text=empty)),
        so(
            {
                "connectionLine": {
                    "preset_identifier": "line-0-shapestyle",
                    "tail": end(1450, 150, anchor="lonely"),
                    "head": end(500, 500, "filled_arrow", anchor="outer"),
                }
            }
        ),
    ]

    s4 = slide_from_layout(theme, "Title & Bullets")
    for o in s4.contents:
        name = placeholder_name(o)
        p = o.object.shape
        if name == "title":
            p.text = CanvasObject.model_validate(
                {"shape": {"text": text("Rich title", bold=True)}}, context=ctx
            ).shape.text
            g = p.geometry
            g.position.x += 40
        elif name == "body":
            p.fill = CanvasObject.model_validate({"shape": {"fill": red}}, context=ctx).shape.fill
    doc.presentation.slides = [s1, s2, s3, s4]
    doc.save(path, pre_save_hooks=[validate_document])
    return path


def _import_build(tmp_path, src):
    from keydeck.importer import import_keyx

    r = import_keyx(src, "imported", tmp_path, git=False)
    deck = Deck.load(tmp_path / "imported")
    out = deck.scratch / "build" / "deck.keyx"
    build.build_keyx(deck, deckyaml.load(deck.yaml_path), out)
    return r, deck, out


def test_roundtrip_shapes_lines_groups(tmp_path, fixtures_dir):
    from keydeck.fmt import semdiff

    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    r, deck, out = _import_build(tmp_path, src)
    assert r["unsupported"] == []
    assert semdiff.diff(semdiff.normalize(src), semdiff.normalize(out)) == []

    text = deck.yaml_path.read_text()
    assert not re.search(r"[0-9A-F]{8}-[0-9A-F]{4}-", text)
    s1, s2, s3, s4 = yaml.safe_load(text)["slides"]
    rect, oval, rounded, star, line, poly, plain = s1["objects"]
    assert rect["shape"] == "rect" and rect["angle"] == 15 and rect["valign"] == "top"
    assert rect["fill"] == "#FF0000" and rect["shadow"]["type"] == "drop"
    assert "style" not in rect
    assert oval["shape"] == "oval" and oval["fill"] == "none" and oval["opacity"] == 0.5
    assert rounded["shape"] == "rounded" and rounded["radius"] == 15
    assert star["shape"].startswith("M 50 0 L 61 35") and star["flip"] is True
    assert line == {"shape": [[300, 500], [700.123456, 520]], "end": "filled_arrow"}
    assert poly["shape"] == [[300, 600], [500, 650], [700, 600]]
    assert poly["start"] == "open_arrow" and poly["stroke"]["pattern"] == "long_dash"
    assert plain == {"shape": [[0, 700], [100, 800]], "style": "shape-0"}

    a, b, curved, corner, bare = s2["objects"]
    assert a["id"] == "o1" and b["id"] == "o2"
    assert list(curved.items()) == [
        ("line", [[300, 150], [800, 450]]),
        ("curve", [600, 200]),
        ("from", "o1"),
        ("to", "o2"),
        ("end", "filled_arrow"),
        ("end_outset", 4),
    ]
    assert corner["corner"] == [500, 925] and corner["style"] == "line-2"
    assert corner["start"] == "open_arrow" and corner["opacity"] == 0.75
    assert bare == {"line": [[10, 10], [20, 20]]}

    outer, lonely, link = s3["objects"]
    assert outer["id"] == "o1" and outer["flip"] is True
    assert list(outer)[:2] == ["id", "group"] and outer["x"] == 100
    label, pic, inner = outer["group"]
    assert label["text"] == [{"text": "Label", "style": None}]
    assert pic["image"].startswith("images/")
    assert inner["angle"] == 10 and "id" not in inner
    assert "x" not in inner  # equal to the box around its children
    c1, c2, l2 = inner["group"]
    assert c1["id"] == "o1" and c1["shape"] == "oval"
    assert l2["from"] == "o1" and l2["to"] == "o2"
    assert link["from"] == "o2" and link["to"] == "o1"

    assert s4["title"] == {"text": [{"text": "Rich title", "bold": True}], "x": 160}
    assert s4["body"] == {"fill": "#FF0000"}


def test_hand_written_shapes_build(deck):
    """Shorthands build the paths Keynote draws, and anchors resolve by id."""
    from creator_studio_doc_format.core import KeyxDocument

    from keydeck.fmt import semdiff

    data = deckyaml.validate(
        {
            "exact": True,
            "slides": [
                {
                    "layout": "Blank",
                    "objects": [
                        {
                            "shape": "oval",
                            "id": "a",
                            "x": 100,
                            "y": 100,
                            "width": 100,
                            "height": 100,
                            "fill": "#00FF00",
                            "text": "A",
                        },
                        {
                            "shape": "rounded",
                            "id": "b",
                            "radius": 10,
                            "x": 600,
                            "y": 100,
                            "width": 200,
                            "height": 100,
                        },
                        {
                            "line": [[200, 150], [600, 150]],
                            "from": "a",
                            "to": "b",
                            "end": "filled_arrow",
                        },
                        {"shape": [[100, 500], [900, 500]], "end": "open_arrow"},
                        {
                            "group": [
                                {"shape": "rect", "x": 0, "y": 0, "width": 5, "height": 5},
                                {"text": "in group", "x": 10, "y": 0},
                            ],
                            "x": 0,
                            "y": 0,
                            "width": 200,
                            "height": 50,
                        },
                    ],
                }
            ],
        }
    )
    out = deck.scratch / "x.keyx"
    build.build_keyx(deck, data, out)
    objs = semdiff.normalize(out)[0]["objects"]
    kinds = [o["kind"] for o in objs]
    assert kinds.count("connectionLine") == 1 and kinds.count("group") == 1
    line = objs[kinds.index("connectionLine")]
    first = kinds.index("shape") + 1
    assert line["tail"]["anchor"]["object"] == first
    assert line["head"]["anchor"]["object"] == first + 1
    doc = KeyxDocument.open(out)
    shapes = [c.object.shape for c in doc.presentation.slides[0].contents if c.object.shape]
    assert shapes[0].path.bezier.path.startswith("M 85.35")
    from keydeck.fmt.styles import StyleIndex

    assert StyleIndex.from_doc(doc).root(shapes[2].preset_identifier) == "line-0-shapestyle"
    with pytest.raises(KeydeckError, match="radius"):
        build.build_keyx(
            deck,
            deckyaml.validate(
                {
                    "slides": [
                        {
                            "layout": "Blank",
                            "objects": [
                                {"shape": "rounded", "x": 0, "y": 0, "width": 5, "height": 5}
                            ],
                        }
                    ]
                }
            ),
            out,
        )


def test_path_parser_checks_and_arc_flags():
    assert S.parse_path("M0 0 A5 5 0 0110 10z") == [
        ("M", [0, 0]),
        ("A", [5, 5, 0, 0, 1, 10, 10]),
        ("z", []),
    ]
    assert S.parse_path("m1,2l3-4") == [("m", [1, 2]), ("l", [3, -4])]
    for bad, msg in (
        ("M 10 10 Q", "Q takes 4"),
        ("M 1 2 3", "M takes 2"),
        ("L 1 2", "start with M"),
        ("M 1 2 X 3", "unknown command"),
        ("M 1 2 A 1 1 0 2 0 3 3", "arc flag"),
        ("M 1 2 Z 3", "Z takes 0"),
    ):
        with pytest.raises(FmtError, match=msg):
            S.parse_path(bad)


def test_rounded_radius_bounds():
    assert S.max_radius(200, 50) == pytest.approx(50 / (2 * S._A))
    for r in (25, 0, -5):
        with pytest.raises(FmtError, match="radius must be above 0 and at most 16.3541"):
            S.encode_path("rounded", {"width": 200, "height": 50, "radius": r}, "w")
    # A Keynote path that would need a larger radius stays a path on import.
    big = _bz(S.rounded_path(200, 50, 25))
    assert isinstance(S.decode_path(big, _geo(200, 50))[0], str)


def _build(deck, slides):
    out = deck.scratch / "x.keyx"
    build.build_keyx(deck, deckyaml.validate({"exact": True, "slides": slides}), out)
    return out


def test_hand_written_ids_are_per_siblings(deck):
    from keydeck.fmt import semdiff

    def slide():
        return {
            "layout": "Title & Bullets",
            "objects": [
                {"shape": "rect", "id": "a", "x": 0, "y": 0, "width": 9, "height": 9},
                {
                    "group": [
                        {"shape": "oval", "id": "a", "x": 50, "y": 50, "width": 9},
                        {"shape": "rect", "id": "b", "x": 90, "y": 50, "width": 9, "height": 9},
                        {"line": [[55, 55], [95, 55]], "from": "a", "to": "b"},
                    ],
                    "angle": 30,
                },
                {"line": [[0, 0], [100, 100]], "from": "a", "to": "title"},
            ],
        }

    out = _build(deck, [slide(), slide()])  # a copied slide keeps working
    for s in semdiff.normalize(out):
        objs = s["objects"]
        kinds = [o["kind"] for o in objs]
        line = objs[len(kinds) - 1 - kinds[::-1].index("connectionLine")]
        assert objs[line["tail"]["anchor"]["object"] - 1]["kind"] == "shape"
        target = objs[line["head"]["anchor"]["object"] - 1]
        assert target["placeholder"]["defined"]["kind"] == "title"
        group = objs[kinds.index("group")]
        inner = group["children"][2]
        assert (inner["tail"]["anchor"]["object"], inner["head"]["anchor"]["object"]) == (1, 2)
        assert group["geometry"]["angle"] == 30
    from creator_studio_doc_format.core import KeyxDocument

    doc = KeyxDocument.open(out)
    g = next(c.object.group for c in doc.presentation.slides[0].contents if c.object.group)
    assert (g.geometry.position.x, g.geometry.size.width) == (50, 49)  # box of the children
    assert g.children[0].shape.geometry.size.height == 9  # oval with only width is a circle


@pytest.mark.parametrize(
    ("objects", "msg"),
    [
        (
            [{"shape": "rect", "id": "a"}, {"line": [[0, 0], [1, 1]], "from": "aa"}],
            r"object 2: from 'aa' names no object or placeholder on this slide \(ids: a; "
            r"placeholders: title, body, Presentation Name, slide_number\)",
        ),
        (
            [{"shape": "rect", "id": "a"}, {"shape": "oval", "id": "a"}],
            "object 2: id 'a' is already used by object 1",
        ),
        (
            [
                {"group": [{"shape": "rect", "id": "g"}, {"shape": "oval"}]},
                {"line": [[0, 0], [1, 1]], "to": "g"},
            ],
            "object 2: to 'g' names no object or placeholder",
        ),
        ([{"group": [{"shape": "rect"}], "angle": 30}], "a group needs two or more objects"),
        ([{"line": [[0, 0], [1, 1]], "straight": False}], "straight must be true"),
        ([{"shape": "rounded", "radius": 30, "width": 100, "height": 50}], "at most 16.3541"),
        ([{"shape": "M 10 10 Q", "x": 0, "y": 0, "width": 1, "height": 1}], "Q takes 4"),
        ([{"shape": "rect", "x": "left", "y": 0}], "object 1: x must be a number"),
    ],
)
def test_hand_written_errors_are_located(deck, objects, msg):
    with pytest.raises(KeydeckError, match=msg):
        _build(deck, [{"layout": "Title & Bullets", "objects": objects}])


def test_points_with_position_keep_their_size(deck):
    from creator_studio_doc_format.core import KeyxDocument

    out = _build(
        deck,
        [
            {
                "layout": "Blank",
                "objects": [{"shape": [[0, 0], [100, 0], [100, 50]], "x": 5, "y": 6}],
            }
        ],
    )
    sh = next(
        c.object.shape
        for c in KeyxDocument.open(out).presentation.slides[0].contents
        if c.object.shape
    )
    assert (sh.geometry.size.width, sh.geometry.size.height) == (100, 50)


def test_roundtrip_placeholder_and_inline_anchors(tmp_path, fixtures_dir):
    """A line anchored to the title, and a group inline in text with an anchored line."""
    from creator_studio_doc_format.authoring import slide_from_layout
    from creator_studio_doc_format.core import (
        CanvasObject,
        KeyxDocument,
        PresetRegistry,
        SlideObject,
        SourceKind,
    )
    from creator_studio_doc_format.validation import validate_document

    from keydeck.fmt import semdiff
    from keydeck.fmt.obj_placeholder import placeholder_name

    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    s = slide_from_layout(doc.presentation.theme, "Title & Bullets")
    title = next(o for o in s.contents if placeholder_name(o) == "title")
    tid = title.object.union_primary()[1].identifier

    def geo(x, y, w, h):
        return {"position": {"x": x, "y": y}, "size": {"width": w, "height": h}}

    def end(x, y, anchor=None):
        e = {"end_point": {"x": x, "y": y}}
        if anchor:
            e["anchor"] = {"object_id": anchor, "magnet": "center"}
        return e

    rect = {"preset_identifier": "shape-0-shapestyle", "geometry": geo(0, 0, 10, 10)}
    grp = {
        "group": {
            "geometry": geo(0, 0, 60, 60),
            "children": [
                {"shape": {**rect, "identifier": "A"}},
                {"shape": {**rect, "identifier": "B", "geometry": geo(50, 50, 10, 10)}},
                {
                    "connectionLine": {
                        "preset_identifier": "line-0-shapestyle",
                        "tail": end(5, 5, "A"),
                        "head": end(55, 55, "B"),
                    }
                },
            ],
        }
    }
    objs = [
        {
            "connectionLine": {
                "preset_identifier": "line-0-shapestyle",
                "tail": end(100, 100, tid),
                "head": end(500, 500),
            }
        },
        {
            "textbox": {
                "preset_identifier": "textbox-0-shapestyle",
                "geometry": geo(100, 100, 400, 100),
                "text": {
                    "paragraphs": [
                        {"contents": [{"run": {"string": "see "}}, {"inline_object": grp}]}
                    ]
                },
            }
        },
    ]
    for o in objs:
        s.contents.append(
            SlideObject(
                object=CanvasObject.model_validate(o, context=ctx), source_kind=SourceKind.USER
            )
        )
    doc.presentation.slides = [s]
    src = tmp_path / "src.keyx"
    doc.save(src, pre_save_hooks=[validate_document])
    r, deck, out = _import_build(tmp_path, src)
    assert semdiff.diff(semdiff.normalize(src), semdiff.normalize(out)) == []
    line, box = yaml.safe_load(deck.yaml_path.read_text())["slides"][0]["objects"]
    assert line["from"] == "title"
    inline = box["text"][0]["runs"][1]["group"]
    assert inline[2]["from"] == "o1" and inline[2]["to"] == "o2"
