"""Exact decks: movies, animated GIFs, audio and inline images (no Keynote)."""

from __future__ import annotations

import struct

import pytest
import yaml

from keydeck import build, deckyaml
from keydeck.deck import Deck, KeydeckError
from keydeck.fmt import semdiff
from keydeck.gif import gif_frames, is_animated_gif


def _gif(frames: int, w: int = 40, h: int = 30) -> bytes:
    """A GIF with ``frames`` 1x1 frames on a ``w`` x ``h`` screen."""
    out = b"GIF89a" + struct.pack("<HH", w, h) + b"\x80\x00\x00" + b"\xff\xff\xff\x00\x00\x00"
    if frames > 1:
        out += b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for _ in range(frames):
        out += b"!\xf9\x04\x00\x0a\x00\x00\x00"
        out += b",\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00"
    return out + b";"


GIF2 = _gif(2)
GIF1 = _gif(1)
MOV = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  not a real movie"


def test_gif_frames():
    assert gif_frames(GIF1) == 1
    assert gif_frames(GIF2) == 2
    assert gif_frames(_gif(5), stop=10) == 5
    assert is_animated_gif(GIF2) and not is_animated_gif(GIF1)
    assert gif_frames(b"\x89PNG\r\n\x1a\n") == 0
    # frames with 2-entry local colour tables, which must be skipped to find frame 2
    lct = b",\x00\x00\x00\x00\x01\x00\x01\x00\x80\xff\xff\xff\x00\x00\x00\x02\x02D\x01\x00"
    assert gif_frames(GIF1[:19] + lct + lct + b";", stop=10) == 2
    # a frame counts only once its data is complete (as ImageIO counts)
    assert gif_frames(GIF2[:-4], stop=10) == 1
    assert gif_frames(GIF2[:-1], stop=10) == 2  # a missing trailer is fine


def _so(cj, ctx):
    from creator_studio_doc_format.core import CanvasObject, SlideObject, SourceKind

    return SlideObject(
        object=CanvasObject.model_validate(cj, context=ctx), source_kind=SourceKind.USER
    )


def _geo(x, y, w, h, **kw):
    return {"position": {"x": x, "y": y}, "size": {"width": w, "height": h}, **kw}


def _synthetic(fixtures_dir, path):
    """A .keyx on Apple's Tidal theme with movies, an audio object and inline media."""
    from creator_studio_doc_format.authoring import slide_from_layout
    from creator_studio_doc_format.core import KeyxDocument, Preset, PresetRegistry
    from creator_studio_doc_format.validation import validate_document

    doc = KeyxDocument.open(fixtures_dir / "Tidal_en.keyx")
    theme = doc.presentation.theme
    doc.presets += [
        Preset("ANON-M", {"opacity": 0.7}, parent_identifier="movie-1-movieStyle"),
        Preset(
            "ANON-MI",
            {"stroke": {"line": {"width": 3.0, "color": {"rgba": {"red": 1.0}}}}},
            parent_identifier="image-2-imageStyle",
        ),
    ]
    ctx = {"wire_presets": PresetRegistry(doc.presets)}
    png = (fixtures_dir / "image.png").read_bytes()
    doc.resources["clip one.gif"] = GIF2
    doc.resources["clip-copy.gif"] = GIF2  # same bytes, deduplicated on import
    doc.resources["talk.mov"] = MOV
    doc.resources["poster.png"] = (fixtures_dir / "photo_placeholder.png").read_bytes()
    doc.resources["photo.png"] = png
    doc.resources["voice.m4a"] = b"not real audio"

    def res(name):
        return {"indirect": {"filename": name}}

    s1 = slide_from_layout(theme, "Blank")
    s1.contents = [
        # A GIF the way Keynote writes one: default root, poster, looping, timed end.
        _so(
            {
                "movie": {
                    "preset_identifier": "movie-0-movieStyle",
                    "identifier": "m1",
                    "geometry": _geo(100.0, 120.5, 400.0, 300.0),
                    "resource": res("clip one.gif"),
                    "poster_image": res("poster.png"),
                    "poster_time": {"seconds": 0},
                    "playback_options": {
                        "loop_option": "repeating",
                        "volume": 1,
                        "start_time": {"seconds": 0},
                        "end_time": {"seconds": 14.989999771118164},
                        "plays_across_slides": True,
                    },
                }
            },
            ctx,
        ),
        # A video with every playback option, an anonymous preset and decorations.
        _so(
            {
                "movie": {
                    "preset_identifier": "ANON-M",
                    "geometry": _geo(
                        600.0, 100.0, 640.0, 360.0, angle=12.0, flip_horizontally=True
                    ),
                    "aspect_ratio_locked": False,
                    "description": "a talk",
                    "resource": res("talk.mov"),
                    "poster_time": {"seconds": 2.5},
                    "playback_options": {
                        "loop_option": "back_and_forth",
                        "volume": 0.800000011920929,
                        "start_time": {"seconds": 1.0},
                        "end_time": {"seconds": 9.5},
                    },
                    "stroke": {"frame": {"name": "antique", "scale_percent": 50.0}},
                    "shadow": {"dropShadow": {"angle": 300.0, "radius": 10.0, "opacity": 0.5}},
                    "reflection": {"opacity": 0.3, "fade_acceleration": 2.0},
                    "opacity": 0.9,
                }
            },
            ctx,
        ),
        # A movie on an image style root with overrides, and one with no preset.
        _so(
            {
                "movie": {
                    "preset_identifier": "ANON-MI",
                    "geometry": _geo(10.0, 600.0, 200.0, 150.0),
                    "resource": res("clip-copy.gif"),
                    "playback_options": {"loop_option": "none", "start_time": {"seconds": 0}},
                    "stroke": {"line": {"width": 5.0, "pattern": "short_dash"}},
                }
            },
            ctx,
        ),
        _so(
            {
                "movie": {
                    "geometry": _geo(300.0, 700.0, 80.0, 60.0),
                    "resource": res("clip-copy.gif"),
                    "playback_options": {},
                }
            },
            ctx,
        ),
        _so(
            {
                "audio": {
                    "geometry": _geo(1700.0, 900.0, 64.0, 64.0),
                    "resource": res("voice.m4a"),
                    "native_audio_recording": True,
                    "preset_identifier": "ANON-M",
                    "playback_options": {"loop_option": "repeating", "volume": 0.5},
                }
            },
            ctx,
        ),
    ]

    s2 = slide_from_layout(theme, "Blank")
    inline_image = {
        "image": {
            "preset_identifier": "image-0-imageStyle",
            "geometry": _geo(0, 0, 32.0, 24.0),
            "resource": res("photo.png"),
        }
    }
    inline_movie = {
        "movie": {
            "preset_identifier": "movie-0-movieStyle",
            "geometry": _geo(0, 0, 40.0, 30.0),
            "resource": res("clip-copy.gif"),
            "playback_options": {"loop_option": "repeating", "start_time": {"seconds": 0}},
        }
    }
    s2.contents = [
        _so(
            {
                "textbox": {
                    "preset_identifier": "textbox-0-shapestyle",
                    "geometry": _geo(50.0, 50.0, 600.0, 80.0),
                    "text": {
                        "paragraphs": [
                            {
                                "contents": [
                                    {"run": {"string": "see "}},
                                    {"inline_object": inline_image},
                                    {"run": {"string": " and "}},
                                    {"inline_object": inline_movie},
                                ]
                            }
                        ]
                    },
                }
            },
            ctx,
        )
    ]
    doc.presentation.slides = [s1, s2]
    doc.save(path, pre_save_hooks=[validate_document])
    return path


def _user_objects(path):
    from creator_studio_doc_format.core import KeyxDocument

    contents = KeyxDocument.open(path).presentation.slides[0].contents
    return [c.object for c in contents if c.placeholder_info is None]


def _import_build(tmp_path, src):
    from keydeck.importer import import_keyx

    r = import_keyx(src, "imported", tmp_path, git=False)
    deck = Deck.load(tmp_path / "imported")
    out = deck.scratch / "build" / "deck.keyx"
    build.build_keyx(deck, deckyaml.load(deck.yaml_path), out)
    return r, deck, out


def test_roundtrip_movies_audio_inline(tmp_path, fixtures_dir):
    src = _synthetic(fixtures_dir, tmp_path / "src.keyx")
    r, deck, out = _import_build(tmp_path, src)
    assert r["unsupported"] == []
    assert semdiff.diff(semdiff.normalize(src), semdiff.normalize(out)) == []

    data = yaml.safe_load(deck.yaml_path.read_text())
    s1, s2 = data["slides"]
    gif, video, styled, bare, audio = s1["objects"]
    assert gif == {
        "movie": "media/clip-one.gif",
        "poster": "media/poster.png",
        "x": 100,
        "y": 120.5,
        "width": 400,
        "height": 300,
        "end": 14.99,
        "across_slides": True,
    }
    assert video["movie"] == "media/talk.mov" and video["style"] == "movie-1"
    assert video["loop"] == "back_and_forth" and video["volume"] == 0.8
    assert (video["start"], video["end"], video["poster_time"]) == (1, 9.5, 2.5)
    assert video["opacity"] == 0.9 and video["angle"] == 12 and video["flip"] is True
    assert video["stroke"] == {"frame": "antique", "scale": 50}
    assert video["reflection"] == {"opacity": 0.3, "fade": 2}
    assert video["lock_aspect"] is False and video["description"] == "a talk"
    assert styled["style"] == "image-2" and styled["movie"] == "media/clip-one.gif"
    assert styled["stroke"] == {"width": 5, "pattern": "short_dash"}
    assert styled["loop"] == "none" and "start" not in styled  # a GIF loops by default
    assert bare["style"] is None and bare["loop"] == "none" and bare["start"] is None
    assert audio == {
        "audio": "media/voice.m4a",
        "x": 1700,
        "y": 900,
        "width": 64,
        "height": 64,
        "recorded": True,
        "loop": "repeating",
        "start": None,
        "volume": 0.5,
        "style": "movie-1",
    }
    runs = s2["objects"][0]["text"][0]["runs"]
    assert runs[1] == {"image": "images/photo.png", "width": 32, "height": 24}
    assert runs[3] == {"movie": "media/clip-one.gif", "width": 40, "height": 30}
    assert sorted(p.name for p in (deck.root / "media").iterdir()) == [
        "clip-one.gif",
        "poster.png",
        "talk.mov",
        "voice.m4a",
    ]


def test_hand_written_movies_validate_and_build(deck, fixtures_dir):
    (deck.root / "media").mkdir()
    (deck.root / "media" / "clip.gif").write_bytes(GIF2)
    (deck.root / "media" / "talk.mov").write_bytes(MOV)
    (deck.images_dir / "poster.png").write_bytes((fixtures_dir / "image.png").read_bytes())
    data = deckyaml.validate(
        {
            "slides": [
                {
                    "layout": "Blank",
                    "objects": [
                        {"movie": "media/clip.gif", "loop": "repeating", "x": 10},
                        {"movie": "media/talk.mov", "poster": "images/poster.png", "volume": 0},
                        {"movie": "media/talk.mov"},
                        {"text": [{"runs": ["a ", {"image": "images/poster.png", "width": 20}]}]},
                    ],
                }
            ]
        }
    )
    out = deck.scratch / "x.keyx"
    build.build_keyx(deck, data, out)
    objs = _user_objects(out)
    gif, posted, plain = (o.movie for o in objs[:3])
    assert gif.geometry.position.x == 10 and gif.geometry.size.width == 40
    assert gif.playback_options.loop_option.value == "repeating"
    assert gif.preset_identifier == "movie-0-movieStyle"
    # a video's size comes from its poster, else Keynote uses the natural size
    pw, ph = build.image_size(deck.images_dir / "poster.png")
    assert posted.geometry.size.width == pw
    assert posted.geometry.size.height == pytest.approx(ph)
    assert posted.playback_options.volume == 0
    assert plain.geometry is None
    inline = objs[3].textbox.text.paragraphs[0].contents[1].inline_object.image
    assert inline.geometry.position.x == 0 and inline.geometry.size.width == 20

    for bad in (
        {"movie": "media/clip.gif", "loop": "sometimes"},
        {"movie": "media/clip.gif", "volume": 2},
        {"movie": "media/clip.gif", "x": 1, "y": 2, "width": 3},
    ):
        d = deckyaml.validate({"slides": [{"layout": "Blank", "objects": [bad]}]})
        if "width" in bad:
            (deck.root / "media" / "x.mov").write_bytes(MOV)
            d["slides"][0]["objects"][0]["movie"] = "media/x.mov"
        with pytest.raises(KeydeckError):
            build.build_keyx(deck, d, out)
    with pytest.raises(KeydeckError, match="unknown keys"):
        deckyaml.validate(
            {"slides": [{"layout": "Blank", "objects": [{"movie": "media/clip.gif", "mask": {}}]}]}
        )
    with pytest.raises(KeydeckError, match="poster"):
        deckyaml.validate(
            {"slides": [{"layout": "Blank", "objects": [{"movie": "m.gif", "poster": 3}]}]}
        )


def _build_one(deck, obj, exact=True):
    data = deckyaml.validate({"exact": exact, "slides": [{"layout": "Blank", "objects": [obj]}]})
    out = deck.scratch / "one.keyx"
    build.build_keyx(deck, data, out)
    return _user_objects(out)[0]


def _media(deck):
    (deck.root / "media").mkdir(exist_ok=True)
    (deck.root / "media" / "clip.gif").write_bytes(_gif(2, 200, 100))
    (deck.root / "media" / "talk.mov").write_bytes(MOV)
    (deck.root / "media" / "voice.m4a").write_bytes(b"x")


def test_movie_defaults_follow_keynote(deck):
    """A GIF loops, a video plays once, playback starts at 0, start: null leaves it unset."""
    _media(deck)
    gif = _build_one(deck, {"movie": "media/clip.gif"}).movie
    assert gif.playback_options.loop_option.value == "repeating"
    assert gif.playback_options.start_time.seconds == 0
    assert (gif.geometry.size.width, gif.geometry.size.height) == (200, 100)
    video = _build_one(deck, {"movie": "media/talk.mov", "start": None}).movie
    assert video.playback_options.loop_option.value == "none"
    assert video.playback_options.start_time is None
    once = _build_one(deck, {"movie": "media/clip.gif", "loop": "none"}).movie
    assert once.playback_options.loop_option.value == "none"
    pt = _build_one(deck, {"movie": "media/talk.mov", "poster_time": None}).movie
    assert pt.poster_time.seconds == 0


def test_height_alone_keeps_aspect_ratio(deck):
    _media(deck)
    (deck.images_dir / "wide.gif").write_bytes(_gif(1, 200, 100))
    for exact in (False, True):
        for obj in (
            {"movie": "media/clip.gif", "height": 50},
            {"image": "media/clip.gif", "height": 50},  # animated GIF image: a movie
            {"image": "images/wide.gif", "height": 50},
        ):
            o = _build_one(deck, obj, exact)
            g = (o.movie or o.image).geometry
            assert (g.size.width, g.size.height) == (100, 50), (exact, obj)


def test_audio_position_only_and_errors(deck):
    _media(deck)
    a = _build_one(deck, {"audio": "media/voice.m4a", "x": 10, "y": 20}).audio
    assert (a.geometry.position.x, a.geometry.size.width) == (10, 64)
    assert _build_one(deck, {"audio": "media/voice.m4a"}).audio.geometry is None
    with pytest.raises(KeydeckError, match="object 1: audio needs both x and y"):
        _build_one(deck, {"audio": "media/voice.m4a", "x": 10})


def test_inline_movie_without_geometry(deck):
    _media(deck)
    box = _build_one(deck, {"text": [{"runs": ["a ", {"movie": "media/talk.mov"}]}]}).textbox
    mv = box.text.paragraphs[0].contents[1].inline_object.movie
    assert mv.geometry is None
    box = _build_one(deck, {"text": [{"runs": [{"movie": "media/clip.gif", "width": 20}]}]})
    g = box.textbox.text.paragraphs[0].contents[0].inline_object.movie.geometry
    assert (g.position.x, g.position.y, g.size.width, g.size.height) == (0, 0, 20, 10)


def test_image_gif_keeps_title_and_caption(deck):
    _media(deck)
    label = {"text": {"string": "T"}}
    mv = _build_one(deck, {"image": "media/clip.gif", "title": label, "caption": label}).movie
    assert mv.title is not None and mv.caption is not None


@pytest.mark.parametrize(
    ("obj", "message"),
    [
        ({"across_slides": "no"}, "across_slides must be true or false"),
        ({"loop": True}, "loop must be none, repeating or back_and_forth"),
        ({"playback": {"bogus": 1}}, "playback has unknown keys"),
        ({"start": "abc"}, "start must be a number"),
        ({"volume": True}, "volume must be a number"),
        ({"x": 1, "y": 2, "width": 3}, "give width and height"),
        ({"poster": "images/none.png"}, "object 1: images/none.png not found"),
    ],
)
def test_movie_errors_are_located(deck, obj, message):
    _media(deck)
    with pytest.raises(KeydeckError) as ei:
        _build_one(deck, {"movie": "media/talk.mov", **obj})
    msg = str(ei.value)
    assert message in msg and msg.startswith("deck.yaml slide 1 object 1: ")
    assert msg.count("deck.yaml slide 1") == 1


def test_raw_geometry_keys_are_rejected(deck):
    for k in ("geometry", "aspect_ratio_locked", "playback_options", "resource"):
        with pytest.raises(KeydeckError, match="unknown keys"):
            deckyaml.validate(
                {"slides": [{"layout": "Blank", "objects": [{"movie": "m.gif", k: {}}]}]}
            )


def test_missing_media_is_located(deck):
    for obj in ({"movie": "media/none.mov"}, {"image": "images/none.gif"}):
        with pytest.raises(KeydeckError, match=r"^deck.yaml slide 1 object 1: .*not found"):
            _build_one(deck, obj)


@pytest.mark.parametrize("exact", [False, True])
def test_image_gif_is_written_as_movie(deck, exact):
    """Keynote drops an image whose resource is an animated GIF, so build writes a
    looping movie; a single-frame GIF stays an image."""
    (deck.images_dir / "anim.gif").write_bytes(GIF2)
    (deck.images_dir / "still.gif").write_bytes(GIF1)
    data = deckyaml.validate(
        {
            "exact": exact,
            "slides": [
                {
                    "layout": "Blank",
                    "objects": [
                        {"image": "images/anim.gif", "x": 5, "y": 6, "width": 80},
                        {"image": "images/still.gif"},
                        {"text": [{"runs": [{"image": "images/anim.gif", "width": 8}]}]},
                    ],
                }
            ],
        }
    )
    out = deck.scratch / "x.keyx"
    build.build_keyx(deck, data, out)
    objs = _user_objects(out)
    mv = objs[0].movie
    assert objs[0].image is None and mv is not None
    assert (mv.geometry.position.x, mv.geometry.position.y) == (5, 6)
    assert mv.geometry.size.width == 80 and mv.geometry.size.height == 60
    assert mv.playback_options.loop_option.value == "repeating"
    assert objs[1].image is not None and objs[1].movie is None
    assert objs[2].textbox.text.paragraphs[0].contents[0].inline_object.movie is not None


def test_image_gif_with_mask_is_refused(deck):
    (deck.images_dir / "anim.gif").write_bytes(GIF2)
    data = deckyaml.validate(
        {
            "slides": [
                {
                    "layout": "Blank",
                    "objects": [
                        {
                            "image": "images/anim.gif",
                            "mask": {"x": 0, "y": 0, "width": 5, "height": 5},
                        }
                    ],
                }
            ]
        }
    )
    with pytest.raises(KeydeckError, match="animated GIF"):
        build.build_keyx(deck, data, deck.scratch / "x.keyx")


_COUNT_MOVIES = r"""
on run argv
	set d to my findDoc(item 1 of argv)
	tell application id "com.apple.Keynote"
		set s to slide ((item 2 of argv) as integer) of d
		set out to {}
		repeat with m in movies of s
			set pp to position of m
			set end of out to {|x|:(item 1 of pp), |y|:(item 2 of pp), |w|:(width of m), |rep|:((repetition method of m) as string)}
		end repeat
		return my toJSON({|movies|:out, |images|:(count of images of s)})
	end tell
end run
"""


@pytest.mark.keynote
def test_keynote_keeps_gif_images_and_image_add_places_movie(scratch, fixtures_dir):
    """Drives Keynote: a deck.yaml image GIF survives the build as a movie, and
    ``keydeck image add`` places, sizes and saves an animated GIF."""
    from keydeck import keynote, ops
    from keydeck.deck import new_deck

    if not keynote.is_running():
        pytest.skip("Keynote 16 is not running")
    deck, _ = new_deck("gifs", "GIFs", scratch)
    big = _gif(3, 200, 100)
    (deck.images_dir / "anim.gif").write_bytes(big)
    deck.yaml_path.write_text(
        "version: 1\nsource: build\nslides:\n  - layout: Blank\n    objects:\n"
        "      - image: images/anim.gif\n        x: 100\n        y: 100\n        width: 400\n"
    )
    try:
        ops.build(deck, settle=0.5)
        doc = keynote._d(deck.key_path)
        info = keynote._json(_COUNT_MOVIES, doc, "1")
        assert info["images"] == 0
        assert [(m["x"], m["y"], m["w"]) for m in info["movies"]] == [(100, 100, 400)]
        src = scratch / "added.gif"
        src.write_bytes(big)
        r = ops.image_add(deck, src, 1, x=700, y=500, width=300)
        assert r["kind"] == "movie" and (r["x"], r["y"], r["width"]) == (700, 500, 300)
        assert r["height"] == 150
        info = keynote._json(_COUNT_MOVIES, doc, "1")
        assert len(info["movies"]) == 2 and info["images"] == 0
        assert info["movies"][1]["rep"] == "loop"
        keynote.place_movie(deck.key_path, 1, src, 10, 10, 100, 50, loop="none")
        info = keynote._json(_COUNT_MOVIES, doc, "1")
        assert info["movies"][2]["rep"] == "none"
        # a file Keynote does not place as a movie leaves the slide unchanged
        png = scratch / "still.png"
        png.write_bytes((fixtures_dir / "image.png").read_bytes())
        with pytest.raises(keynote.KeynoteError):
            keynote.place_movie(deck.key_path, 1, png, 10, 10, 100, 50)
        info = keynote._json(_COUNT_MOVIES, doc, "1")
        assert len(info["movies"]) == 3 and info["images"] == 0
    finally:
        if keynote.is_open(deck.key_path):
            keynote.close(deck.key_path, saving=False)
