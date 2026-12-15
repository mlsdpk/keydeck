"""Exact decks: tables round trip through import -> build -> semdiff (no Keynote)."""

from __future__ import annotations

import pytest
import yaml

from keydeck import build, deckyaml
from keydeck.deck import Deck, KeydeckError
from keydeck.fmt import obj_table as TB
from keydeck.fmt import semdiff

BLACK = {"rgba": {"red": 0.0, "green": 0.0, "blue": 0.0}}
RED = {"rgba": {"red": 1.0, "green": 0.0, "blue": 0.0}}
PALE = {"rgba": {"red": 0.9, "green": 0.95, "blue": 1.0}}
HDR = {"preset_identifier": "tableCellText-0-headerRowStyle"}
HCOL = {"preset_identifier": "tableCellText-0-headerColumnStyle"}
FOOT = {"preset_identifier": "tableCellText-0-footerRowStyle"}


def _geo(x, y, w, h):
    return {"position": {"x": x, "y": y}, "size": {"width": w, "height": h}}


def _rich(*paras):
    """Rich text JSON from (text, paragraph style JSON or None) pairs."""
    out = []
    for text, style in paras:
        p = {"contents": [{"run": {"string": text}}]} if text else {}
        if style is not None:
            p["style"] = style
        out.append(p)
    return {"paragraphs": out}


def _plain_table():
    """A table the way the library builds one: values only, no table style."""
    return {
        "table": {
            "geometry": _geo(100, 100, 600, 120),
            "number_of_columns": 3,
            "number_of_rows": 2,
            "content": [
                {"cells": [{"value": "a"}, {"value": "b"}, {"value": "c"}]},
                {"cells": [{"value": "1"}, {"column_index": 2, "value": "3"}]},
            ],
        }
    }


def _styled_table(body_text: str):
    """A Keynote-like table on the theme's table style with anonymous presets."""
    vp = {
        "overall_properties": {"preset_identifier": "ANON-OVERALL"},
        "body_cell_properties": {"preset_identifier": "ANON-CELL"},
        "body_text_properties": {"preset_identifier": "ANON-TEXT"},
        "body_stroke_properties": {
            "preset_identifier": "table-0-tableStyle-bodyStrokes",
            "horizontal_stroke": {"line": {"color": BLACK, "width": 1.0}},
            "vertical_strokes_visible": False,
        },
        "header_row_cell_properties": {
            "preset_identifier": "tableCell-0-headerRowStyle",
            "fill": {"color": PALE},
        },
        "header_row_text_properties": {"preset_identifier": "tableCellText-0-headerRowStyle"},
        "header_row_stroke_properties": {
            "preset_identifier": "table-0-tableStyle-headerRowStrokes",
            "separator_stroke": {"empty": True},
        },
        "header_column_cell_properties": {"preset_identifier": "tableCell-0-headerColumnStyle"},
        "header_column_text_properties": {
            "preset_identifier": "tableCellText-0-headerColumnStyle",
            "alignment": "right",
        },
        "header_column_stroke_properties": {
            "preset_identifier": "table-0-tableStyle-headerColumnStrokes"
        },
        "footer_row_cell_properties": {"preset_identifier": "tableCell-0-footerRowStyle"},
        "footer_row_text_properties": {"preset_identifier": "tableCellText-0-footerRowStyle"},
        "footer_row_stroke_properties": {
            "preset_identifier": "table-0-tableStyle-footerRowStrokes"
        },
    }
    bold = {"preset_identifier": body_text, "character_properties": {"bold": True}}
    rows = [
        {
            "row_identifier": "8E1C-ROW-A",
            "row_height": 40.0,
            "cells": [
                {},
                {"value": "Time", "unformatted_value": {"rich_text": _rich(("Time", HDR))}},
                {
                    "value": "Success",
                    "unformatted_value": {"rich_text": _rich(("Success", bold))},
                    "text_properties": {"preset_identifier": "ANON-TEXT", "alignment": "center"},
                },
            ],
        },
        {
            "row_identifier": "8E1C-ROW-B",
            "cells": [
                {"value": "RRT*", "unformatted_value": {"rich_text": _rich(("RRT*", HCOL))}},
                {
                    "value": "1.50",
                    "unformatted_value": {"number": 1.5},
                    "cell_format": {
                        "format_type": "number",
                        "number_format": {"decimal_places": 2},
                    },
                    "cell_properties": {
                        "fill": {"color": RED},
                        "vertical_alignment": "bottom",
                        "padding": {"top": 2.0, "bottom": 2.0, "left": 4.0, "right": 4.0},
                        "text_wrap": False,
                    },
                    "strokes": {"top": {"line": {"color": RED, "width": 3.0}}},
                },
                {
                    "value": "two lines",
                    "unformatted_value": {
                        "rich_text": {
                            "paragraphs": [
                                {
                                    "contents": [
                                        {"run": {"string": "two "}},
                                        {
                                            "run": {
                                                "string": "lines",
                                                "style": {"italic": True, "font_size": 20.0},
                                            }
                                        },
                                    ]
                                },
                                {},
                            ]
                        }
                    },
                },
            ],
        },
        {
            "row_identifier": "8E1C-ROW-C",
            "visibility_state": "user_hidden",
            "cells": [
                {"value": "hidden", "unformatted_value": {"rich_text": _rich(("hidden", HCOL))}},
                {"value": "7", "unformatted_value": {"number": 7.0}},
            ],
        },
        {
            "row_identifier": "8E1C-ROW-D",
            "cells": [
                {"value": "Total", "unformatted_value": {"rich_text": _rich(("Total", FOOT))}},
                {
                    "value": "8.5",
                    "unformatted_value": {"number": 8.5},
                    "formula": {"display_string": "=B2+B3"},
                },
                {
                    "value": "8.5",
                    "unformatted_value": {"number": 8.5},
                    "formula": {
                        "id_based": {
                            "expression": "=SUM({ref0})",
                            "references": [
                                {
                                    "placeholder": "{ref0}",
                                    "start_row_identifier": "8E1C-ROW-B",
                                    "start_column_identifier": "77F0-COL-1",
                                    "end_row_identifier": "8E1C-ROW-C",
                                    "end_column_identifier": "77F0-COL-1",
                                }
                            ],
                        }
                    },
                },
            ],
        },
    ]
    return {
        "table": {
            "geometry": _geo(200, 300, 900, 200),
            "description": "results",
            "title": {
                "text": {"string": "Table 1"},
                "is_visible": False,
                "layout_properties": {"vertical_alignment": "center"},
            },
            "number_of_columns": 3,
            "number_of_rows": 4,
            "number_of_header_rows": 1,
            "number_of_header_columns": 1,
            "number_of_footer_rows": 1,
            "default_column_width": 120.0,
            "default_row_height": 30.0,
            "visual_properties": vp,
            "column_headers": [
                {"column_identifier": "77F0-COL-0", "title": "Column A", "column_width": 200.0},
                {"column_identifier": "77F0-COL-1", "title": "Time"},
                {
                    "column_identifier": "77F0-COL-2",
                    "title": "Success",
                    "column_width": 300.0,
                    "visibility_state": "user_hidden",
                    "cell_format": {"format_type": "text"},
                },
            ],
            "content": rows,
            "merges": [
                {
                    "row_column_id_range": {
                        "top_left_row_identifier": "8E1C-ROW-D",
                        "top_left_column_identifier": "77F0-COL-1",
                        "bottom_right_row_identifier": "8E1C-ROW-D",
                        "bottom_right_column_identifier": "77F0-COL-2",
                    }
                }
            ],
        }
    }


def _shared_table():
    """Every region shares a cell override and every cell shares a format."""
    pad = {"top": 1.0, "bottom": 1.0, "left": 1.0, "right": 1.0}
    vp = {}
    for region, camel in (
        ("body", "body"),
        ("header_row", "headerRow"),
        ("header_column", "headerColumn"),
        ("footer_row", "footerRow"),
    ):
        vp[f"{region}_cell_properties"] = {
            "preset_identifier": f"tableCell-0-{camel}Style",
            "padding": pad,
        }
        vp[f"{region}_text_properties"] = {"preset_identifier": f"tableCellText-0-{camel}Style"}
    body = {"preset_identifier": "tableCellText-0-bodyStyle"}

    def cell(s):
        return {
            "value": s,
            "unformatted_value": {"rich_text": _rich((s, body))},
            "cell_format": {"format_type": "text"},
        }

    return {
        "table": {
            "geometry": _geo(100, 700, 400, 80),
            "number_of_columns": 2,
            "number_of_rows": 2,
            "visual_properties": vp,
            "content": [
                {"cells": [cell("p"), cell("q")]},
                {"cells": [cell("r"), cell("s")]},
            ],
        }
    }


def _synthetic(fixtures_dir, path):
    """A .keyx on Apple's Tidal theme with a plain and a styled table."""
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

    from keydeck.fmt.styles import StyleIndex

    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    idx = StyleIndex.from_doc(doc)
    body_text = idx.text_style_id("paragraph", "Body")
    doc.presets += [
        Preset(
            "ANON-OVERALL",
            {"has_alternating_rows": True, "alternating_rows_fill": {"color": PALE}},
            parent_identifier="table-0-tableStyle",
        ),
        Preset(
            "ANON-CELL",
            {
                "vertical_alignment": "top",
                "padding": {"top": 6, "bottom": 6, "left": 8, "right": 8},
            },
            parent_identifier="tableCell-0-bodyStyle",
        ),
        Preset(
            "ANON-TEXT",
            {"character_properties": {"font_size": 24.0}},
            parent_identifier="tableCellText-0-bodyStyle",
        ),
    ]
    ctx = {"wire_presets": PresetRegistry(doc.presets)}

    def so(cj):
        return SlideObject(
            object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
        )

    s1 = slide_from_layout(doc.presentation.theme, "Blank")
    s1.contents = [so(_plain_table()), so(_styled_table(body_text)), so(_shared_table())]
    doc.presentation.slides = [s1]
    doc.save(path, pre_save_hooks=[validate_document])
    return path


def _import_build(tmp_path, src):
    from keydeck.importer import import_keyx

    r = import_keyx(src, "imported", tmp_path, git=False)
    deck = Deck.load(tmp_path / "imported")
    out = deck.scratch / "build" / "deck.keyx"
    build.build_keyx(deck, deckyaml.load(deck.yaml_path), out)
    return r, deck, out


def _formula_ref(path):
    from creator_studio_doc_format.core import KeyxDocument

    t = KeyxDocument.open(path).presentation.slides[0].contents[1].object.table
    ids = [r.row_identifier for r in t.content]
    assert ids == ["R0", "R1", "R2", "R3"]
    f = t.content[3].cells[2].formula.id_based
    return f.references[0].model_dump(mode="json")


def test_a1_notation():
    assert TB.a1(0, 0) == "A1" and TB.a1(9, 27) == "AB10"
    assert TB.parse_a1("ab10") == (9, 27)
    with pytest.raises(TB.FmtError):
        TB.parse_a1("10A")


def test_roundtrip_tables(tmp_path, fixtures_dir):
    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    r, deck, out = _import_build(tmp_path, src)
    assert r["unsupported"] == []
    diffs = semdiff.diff(semdiff.normalize(src), semdiff.normalize(out))
    # semdiff compares id-based formula references by raw identifier; the rebuilt table
    # uses generated identifiers, so those references are checked by position below.
    assert [d for d in diffs if "/ formula / id_based / references" not in d] == []
    assert all("_identifier:" in d for d in diffs)
    ref = _formula_ref(out)
    assert (ref["start_row_identifier"], ref["start_column_identifier"]) == ("R1", "C1")
    assert (ref["end_row_identifier"], ref["end_column_identifier"]) == ("R2", "C1")

    text = deck.yaml_path.read_text()
    assert "8E1C" not in text and "77F0" not in text  # no row or column identifiers
    plain, styled, shared = yaml.safe_load(text)["slides"][0]["objects"]
    assert plain["table"] == {
        "rows": [
            [{"value": "a"}, {"value": "b"}, {"value": "c"}],
            [{"value": "1"}, None, {"value": "3"}],
        ],
        "style": None,
        # the library defaults differ from an even split of the object's size
        "column_width": 98,
        "row_height": 20,
    }
    t = styled["table"]
    assert styled["description"] == "results"
    assert (t["header_rows"], t["header_columns"], t["footer_rows"]) == (1, 1, 1)
    assert t["column_widths"] == [200, None, 300] and t["column_width"] == 120
    assert t["row_heights"] == [40, None, None, None] and t["row_height"] == 30
    assert t["hidden_rows"] == [2] and t["hidden_columns"] == [2]
    assert t["merges"] == [[3, 1, 1, 2]]
    assert t["title"] == {"string": "Table 1", "visible": False, "valign": "center"}
    assert "style" not in t  # the theme's default table style
    assert t["overall"] == {
        "alternating_rows": True,
        "alternating_fill": {"r": 0.9, "g": 0.95, "b": 1},
    }
    assert t["body"]["cell"]["valign"] == "top"
    assert t["body"]["strokes"]["vertical_strokes_visible"] is False
    assert t["header_row"]["strokes"] == {"separator_stroke": "none"}
    assert t["header_column"] == {"text": {"align": "right"}}
    header, row1, hidden, footer = t["rows"]
    assert header[:2] == [None, "Time"] and row1[0] == "RRT*"
    assert header[2]["style"] == "Body" and header[2]["paragraph"]["align"] == "center"
    assert header[2]["text"] == [{"text": "Success", "character_properties": {"bold": True}}]
    assert row1[1]["number"] == 1.5 and row1[1]["value"] == "1.50"
    assert row1[1]["format"]["format_type"] == "number"
    assert row1[1]["cell"] == {
        "wrap": False,
        "valign": "bottom",
        "padding": {"top": 2, "right": 4, "bottom": 2, "left": 4},
        "fill": "#FF0000",
    }
    assert row1[1]["strokes"] == {"top": {"color": "#FF0000", "width": 3}}
    assert row1[2]["text"][0]["runs"][1] == {"text": "lines", "size": 20, "italic": True}
    assert hidden == ["hidden", 7] and "[hidden, 7]" in text  # short rows stay on one line
    assert footer[1] == {"number": 8.5, "formula": "=B2+B3"}
    assert footer[2]["formula"]["references"] == [{"placeholder": "{ref0}", "cell": "B2:B3"}]
    assert t["column_props"] == {2: {"format": "text"}}
    t = shared["table"]
    assert t["rows"] == [["p", "q"], ["r", "s"]] and t["cell_defaults"] == {"format": "text"}
    assert t["all_regions"] == {"cell": {"padding": 1}}
    # Bags the source leaves out are written as null.
    assert t["overall"] is None and all(t[r] == {"strokes": None} for r in TB.REGIONS)


def test_hand_written_table_builds(deck):
    from creator_studio_doc_format.core import KeyxDocument

    data = deckyaml.validate(
        {
            "slides": [
                {
                    "layout": "Blank",
                    "objects": [
                        {
                            "table": {
                                "rows": [
                                    ["Method", "Time"],
                                    ["A", 1.5],
                                    ["B", {"text": [{"text": "x", "bold": True}]}],
                                ],
                                "header_rows": 1,
                                "merges": [[2, 0, 1, 2]],
                                "body": {"cell": {"fill": "#FFFFFF"}},
                            },
                            "x": 100,
                            "y": 100,
                            "width": 600,
                            "height": 200,
                        }
                    ],
                }
            ]
        }
    )
    out = deck.scratch / "t.keyx"
    build.build_keyx(deck, data, out)
    doc = KeyxDocument.open(out)
    t = next(c.object.table for c in doc.presentation.slides[0].contents if c.object.table)
    assert (t.number_of_rows, t.number_of_columns, t.number_of_header_rows) == (3, 2, 1)
    assert [h.column_identifier for h in t.column_headers] == ["C0", "C1"]
    assert t.content[1].cells[1].unformatted_value.number == 1.5
    assert t.content[1].cells[1].value == "1.5"
    assert t.content[0].cells[0].value == "Method"
    rng = t.merges[0].row_column_id_range
    assert (rng.top_left_row_identifier, rng.bottom_right_column_identifier) == ("R2", "C1")
    with pytest.raises(KeydeckError, match="unknown table keys"):
        build.build_keyx(
            deck,
            deckyaml.validate(
                {"slides": [{"layout": "Blank", "objects": [{"table": {"rows": [], "nope": 1}}]}]}
            ),
            out,
        )


def _build_table(deck, table, **obj):
    from creator_studio_doc_format.core import KeyxDocument

    data = deckyaml.validate(
        {"slides": [{"layout": "Blank", "objects": [{"table": table, **obj}]}]}
    )
    out = deck.scratch / "t.keyx"
    build.build_keyx(deck, data, out)
    doc = KeyxDocument.open(out)
    return next(c.object.table for c in doc.presentation.slides[0].contents if c.object.table)


def test_character_keys_sizes_and_conditional_styles(deck):
    t = _build_table(
        deck,
        {
            "rows": [[{"text": "Success", "bold": True}, {"number": 0.5, "format": "percent"}]],
            "header_rows": 1,
            "header_row": {"text": {"italic": True}, "cell": {"valign": "middle"}},
            "conditional_styles": [
                {
                    "rules": [
                        {
                            "predicate": {
                                "predicate_type": "value_greater_than",
                                "value1": {"number": 0.1},
                            },
                            "cell": {"fill": "#FF0000"},
                        }
                    ]
                }
            ],
            "cell_defaults": {"conditional_style": 0},
        },
        x=0,
        y=0,
        width=400,
        height=60,
    )
    cell = t.content[0].cells[0]
    run = cell.unformatted_value.rich_text.paragraphs[0].contents[0].run
    assert run.style.bold.get() is True and cell.value == "Success"
    assert t.content[0].cells[1].cell_format.format_type.value == "percentage"
    vp = t.visual_properties
    assert vp.header_row_text_properties.character_properties.italic.get() is True
    assert vp.header_row_cell_properties.vertical_alignment.value == "center"
    # without explicit sizes the object's size is split evenly
    assert (t.default_column_width, t.default_row_height) == (200, 60)
    assert t.conditional_style_sets[0].identifier == "S0"
    assert t.content[0].cells[1].conditional_style_set_identifier == "S0"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"rows": [["a", "b", "c"]], "column_count": 1}, "column_count 1 is less"),
        ({"rows": [["a", "b"]], "merges": [[0, 1, 1, 5]]}, "reaches past the table"),
        ({"rows": [["a", "b"]], "merges": [[0, 0, 0, 1]]}, "at least 1 row"),
        ({"rows": [["a"]], "header_rows": 3}, "exceed the 1 rows"),
        ({"rows": [["a"]], "style": "table-99"}, "not in the base theme"),
        ({"rows": [[True]]}, "quote it"),
        ({"rows": [["a"]], "hidden_rows": [5]}, "not an index"),
        ({"rows": [["a"]], "column_widths": [-5]}, "positive numbers"),
        ({"rows": [["a"]], "column_props": {7: {"format": "text"}}}, "not an index"),
        ({"rows": [[{"text": "x", "cell": {"valign": "centre"}}]]}, "top, center or bottom"),
        ({"rows": [[{"number": 1, "format": "percnt"}]]}, "is not one of"),
        (
            {"rows": [[1, {"formula": {"expression": "={ref0}", "references": [{"x": 1}]}}]]},
            "placeholder and cell",
        ),
        (
            {"rows": [[1, {"formula": {"expression": "={ref0}", "references": [{"cell": "Z9"}]}}]]},
            "outside the table",
        ),
        ({"rows": ["a"]}, "row 1 must be a list"),
    ],
)
def test_hand_written_table_errors(deck, table, message):
    with pytest.raises(KeydeckError, match=message):
        _build_table(deck, table)


def test_short_sizes_and_ranges():
    assert TB.short(547.8594970703125) == 547.8595
    assert TB.short(0.1) == 0.1  # not a float32 value: kept as is
    assert TB.parse_range("A1:B3") == (0, 0, 2, 1)
    for bad in ("A0", "B2:A1"):
        with pytest.raises(TB.FmtError):
            TB.parse_range(bad)


def test_cell_character_lift_is_reversible():
    items = [{"text": "a", "bold": True}, {"text": "", "style": None}, {"text": "b", "bold": True}]
    assert TB._lift_chars(items) == {"bold": True}
    assert items[0] == {"text": "a"}
    back = TB._push_chars(items, {"bold": True})
    assert back[0] == {"bold": True, "text": "a"} and back[2]["bold"] is True
