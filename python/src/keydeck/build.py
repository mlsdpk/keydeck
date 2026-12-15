"""Build deck.yaml into a .keyx from the base theme document (no Keynote involved)."""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

from creator_studio_doc_format.authoring import (
    set_slide_placeholder_text,
    slide_from_layout,
    summarize_slide_layouts,
)
from creator_studio_doc_format.core import (
    RGBA,
    CanvasObject,
    CharacterProperties,
    Color,
    Constituent,
    Fill,
    Geometry,
    Image,
    IndirectResource,
    KeyxDocument,
    Paragraph,
    Position,
    Resource,
    Size,
    SlideObject,
    Stroke,
    Text,
    Textbox,
    TextRun,
)
from creator_studio_doc_format.validation import validate_document

from . import deckyaml, latex
from .deck import Deck, KeydeckError
from .equations import EqContext

EXPORT_STEPS = (
    "In Keynote 16, open (or create) a presentation with your theme, then "
    "File > Export To > Keynote Interchange, and run "
    "`keydeck template set-base FILE.keyx` (or point keydeck.toml [deck] base at it)."
)


def missing_base_message(path: Path | None) -> str:
    where = f" ({path} not found)" if path else " (keydeck.toml [deck] base is empty)"
    return f"build needs a base theme document{where}. {EXPORT_STEPS}"


def _header_size(data: bytes) -> tuple[int, int] | None:
    """Pixel size from a PNG, GIF or JPEG header, or None for other formats."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return w, h
            i += 2 + seg_len
    return None


def image_size(path: Path) -> tuple[float, float]:
    """Natural size in points: PDF media box, image header, else `sips` (macOS)."""
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        box = PdfReader(path).pages[0].mediabox
        return float(box.width), float(box.height)
    try:
        size = _header_size(path.read_bytes())
    except (OSError, struct.error):
        size = None
    if size:
        return float(size[0]), float(size[1])
    if shutil.which("sips") is None:
        raise KeydeckError(f"cannot read image size of {path}")
    r = subprocess.run(
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    w = re.search(r"pixelWidth:\s*(\d+)", r.stdout)
    h = re.search(r"pixelHeight:\s*(\d+)", r.stdout)
    if not (w and h):
        raise KeydeckError(f"cannot read image size of {path}")
    return float(w.group(1)), float(h.group(1))


def hex_rgba(hexv: str) -> RGBA:
    h = hexv.lstrip("#")
    return RGBA(red=int(h[0:2], 16) / 255, green=int(h[2:4], 16) / 255, blue=int(h[4:6], 16) / 255)


SUBTITLE_NAMES = ("Subtitle", "SUBTITLE", "Text")
BODY_NAMES = ("BODY", "Text")


def _layout_summary(theme, lay) -> list:
    """summarize_slide_layouts for exactly one layout (names may repeat in a theme)."""
    one = theme.model_copy(update={"slide_layouts": [lay]})
    return next(iter(summarize_slide_layouts(one).values()), [])


def _pick(names_available: list[str], wanted: tuple[str, ...]) -> str | None:
    for w in wanted:
        if w in names_available:
            return w
    return None


def placeholder_slots(
    spec: dict, layout_name: str, placeholders: list[str], where: str, prompts: dict
) -> dict[str, str]:
    """The layout placeholder each of ``title``, ``subtitle`` and ``body`` fills."""
    out: dict[str, str] = {}
    if spec.get("title"):
        if "TITLE" not in placeholders:
            raise KeydeckError(f"{where}: layout {layout_name!r} has no title placeholder")
        out["title"] = "TITLE"
    used = {"TITLE"}
    if spec.get("subtitle"):
        # Prefer a placeholder whose prompt says "subtitle" (themes differ: Tidal has a
        # "Subtitle" tag, Basic White uses BODY prompted "Presentation Subtitle").
        by_prompt = [
            n for n, pr in prompts.items() if n not in used and "subtitle" in (pr or "").lower()
        ]
        name = (
            by_prompt[0]
            if by_prompt
            else _pick([p for p in placeholders if p not in used], SUBTITLE_NAMES)
        )
        if not name:
            raise KeydeckError(f"{where}: layout {layout_name!r} has no subtitle placeholder")
        out["subtitle"] = name
        used.add(name)
    if spec.get("body") is not None:
        name = _pick([p for p in placeholders if p not in used], BODY_NAMES)
        if not name:
            raise KeydeckError(f"{where}: layout {layout_name!r} has no body placeholder")
        out["body"] = name
    return out


def _fill_slide(
    slide,
    layout_name: str,
    spec: dict,
    placeholders: list[str],
    where: str,
    prompts: dict[str, str | None],
):
    slots = placeholder_slots(spec, layout_name, placeholders, where, prompts)
    if "title" in slots:
        set_slide_placeholder_text(slide, "TITLE", spec["title"])
    if "subtitle" in slots:
        set_slide_placeholder_text(slide, slots["subtitle"], spec["subtitle"].split("\n"))
    if "body" in slots:
        lines, levels = deckyaml.flatten_body(spec["body"], where)
        set_slide_placeholder_text(slide, slots["body"], lines, list_levels=levels)
    for name, value in (spec.get("placeholders") or {}).items():
        if name not in placeholders:
            raise KeydeckError(
                f"{where}: layout {layout_name!r} has no placeholder {name!r} "
                f"(has {', '.join(placeholders)})"
            )
        if isinstance(value, list):
            lines, levels = deckyaml.flatten_body(value, where)
            set_slide_placeholder_text(slide, name, lines, list_levels=levels)
        else:
            set_slide_placeholder_text(
                slide, name, None if value is None else str(value).split("\n")
            )


def build_keyx(deck: Deck, data: dict, out: Path) -> dict:
    from .fmt.obj_placeholder import layout_names, layout_ref, resolve_layout

    """Builds ``data`` (validated deck.yaml) into ``out``. Returns a summary with the
    per-slide ``skipped`` flags (which .keyx cannot carry) and the equations placed."""
    base = deck.base_path()
    if base is None or not base.is_file():
        raise KeydeckError(missing_base_message(base))
    doc = KeyxDocument.open(base)
    pres = doc.presentation
    theme = pres.theme
    layouts = summarize_slide_layouts(theme) if theme is not None else {}
    if not layouts:
        raise KeydeckError(f"{base} has no slide layouts. {EXPORT_STEPS}")
    ctx = EqContext.for_deck(deck)
    W, H = deck.config.width, deck.config.height
    pres.slide_size = Size(width=W, height=H)
    built = []
    placed_eqs: list[tuple[str, str]] = []
    skipped: list[bool] = []
    exact = bool(data.get("exact", False))
    fctx = None

    def fmt_ctx():
        nonlocal fctx
        if fctx is None:
            fctx = _fmt_context(deck, doc, ctx, placed_eqs, (float(W), float(H)))
        return fctx

    for i, spec in enumerate(data["slides"], 1):
        where = f"deck.yaml slide {i}"
        lname = spec["layout"]
        lay = resolve_layout(theme, lname)
        if lay is None:
            raise KeydeckError(
                f"{where}: no layout {lname!r} in the base theme. Available: "
                + ", ".join(repr(n) for n, _ in layout_names(theme))
            )
        summary = _layout_summary(theme, lay)
        spec = _scope_anchors(spec, where)
        names = [p.name for p in summary if p.object_case != "image"]
        prompts = {p.name: p.prompt for p in summary if p.object_case != "image"}
        if exact or deckyaml.is_rich_slide(spec):
            slide = _exact_slide(
                spec, theme, fmt_ctx(), where, names, prompts, exact, deck, doc, ctx, placed_eqs
            )
        else:
            slide = slide_from_layout(theme, layout_ref(theme, lay))
            _fill_slide(slide, lname, spec, names, where, prompts)
            if slide.contents is None:
                slide.contents = []
            for j, obj in enumerate(spec.get("objects") or [], 1):
                ow = f"{where} object {j}"
                if deckyaml.is_legacy_object(obj):
                    slide.contents.append(
                        _legacy_object(deck, doc, ctx, obj, ow, placed_eqs, W, H, fmt_ctx())
                    )
                else:
                    slide.contents.append(_fmt_object(obj, fmt_ctx(), ow))
        _link_placeholders(slide, where)
        if spec.get("notes"):
            slide.note = Text(string=spec["notes"])
        elif exact and "notes" not in spec:
            slide.note = Text(string="")  # Keynote writes an empty note on every slide
        built.append(slide)
        skipped.append(bool(spec.get("skipped", False)))
    pres.slides = built
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out, pre_save_hooks=[validate_document])
    for eq_id, sha in placed_eqs:
        ctx.index_add(eq_id, sha)
    for eq_id in {e for e, _ in placed_eqs}:
        text = ctx.read_text(eq_id)
        if text is not None:
            ctx.remember(eq_id, text)  # the built version, for Revert to Previous
            ctx.mark_written(eq_id, latex.sha8(text))  # the slides show the file
    return {"slides": len(built), "skipped": skipped, "equations": [e for e, _ in placed_eqs]}


def _scope_anchors(spec: dict, where: str) -> dict:
    """Slide objects with YAML ids and line anchors turned into Keynote identifiers."""
    from .fmt.obj_line import scope_ids
    from .fmt.values import FmtError

    if not spec.get("objects"):
        return spec
    try:
        return {**spec, "objects": scope_ids(spec["objects"], where, "object", True)}
    except FmtError as e:
        raise KeydeckError(str(e)) from None


def _link_placeholders(slide, where: str) -> None:
    from .fmt.obj_line import link_placeholders
    from .fmt.values import FmtError

    try:
        link_placeholders(slide, where)
    except FmtError as e:
        raise KeydeckError(str(e)) from None


def place_equation(doc, ctx, placed_eqs: list, eq_id: str, obj: dict):
    """Adds an equation's compiled PDF to ``doc``; returns (file name, description,
    (width, height)) at the object's size or the source's."""
    eq_id = latex.validate_id(eq_id)
    text, src, comp = ctx.ensure(eq_id)
    w, h = comp.placed(float(obj.get("size") or src.size))
    # named after the version, as apply names it (latex.eq_file_name): Keynote reports
    # the first name it saw for identical image data
    fname = doc.resources.unique_filename(latex.eq_file_name(eq_id, latex.sha8(text)))
    doc.resources[fname] = comp.pdf.read_bytes()
    placed_eqs.append((eq_id, latex.sha8(text)))
    return fname, latex.make_description(eq_id, text), (w, h)


def _legacy_object(deck, doc, ctx, obj, ow, placed_eqs, W, H, fctx=None) -> SlideObject:
    """The objects keydeck has always built: equation, image, plain text box. An image
    that is an animated GIF becomes a looping movie (Keynote drops it as an image)."""
    if "equation" in obj:
        fname, desc, (w, h) = place_equation(doc, ctx, placed_eqs, obj["equation"], obj)
        x = float(obj.get("x", (W - w) / 2))
        y = float(obj.get("y", (H - h) / 2))
        return _image(fname, x, y, w, h, desc)
    if "image" in obj:
        p = (deck.root / obj["image"]).resolve()
        if not p.is_file():
            raise KeydeckError(f"{ow}: image {obj['image']} not found")
        nw, nh = image_size(p)
        if obj.get("height") and not obj.get("width"):
            w = float(obj["height"]) * nw / nh  # keep the aspect ratio
        else:
            w = float(obj.get("width") or min(nw, W * 0.6))
        h = float(obj.get("height") or w * nh / nw)
        x = float(obj.get("x", (W - w) / 2))
        y = float(obj.get("y", (H - h) / 2))
        if fctx is not None and p.suffix.lower() == ".gif":
            from .gif import is_animated_gif

            if is_animated_gif(p.read_bytes()):
                movie = {"movie": obj["image"], "loop": "repeating"}
                return _fmt_object({**movie, "x": x, "y": y, "width": w, "height": h}, fctx, ow)
        fname = doc.resources.unique_filename(p.name)
        doc.resources[fname] = p.read_bytes()
        return _image(fname, x, y, w, h, None)
    return _textbox(deck, obj)


def _fmt_context(deck: Deck, doc, ctx: EqContext, placed_eqs: list, size: tuple[float, float]):
    from .fmt.objects import EncodeCtx
    from .fmt.styles import StyleIndex
    from .fmt.values import FmtError

    names: dict[Path, str] = {}

    def media(path: str, where: str) -> dict:
        p = (deck.root / path).resolve()
        if not p.is_file():
            raise FmtError(f"{where}: {path} not found")
        if p not in names:
            names[p] = doc.resources.unique_filename(p.name)
            doc.resources[names[p]] = p.read_bytes()
        return {"indirect": {"filename": names[p]}}

    def read(path: str, where: str) -> bytes:
        p = (deck.root / path).resolve()
        if not p.is_file():
            raise FmtError(f"{where}: {path} not found")
        return p.read_bytes()

    def natural(path: str, where: str) -> tuple[float, float]:
        return image_size((deck.root / path).resolve())

    def equation(eq_id: str, obj: dict, where: str):
        fname, desc, size = place_equation(doc, ctx, placed_eqs, eq_id, obj)
        return {"indirect": {"filename": fname}}, desc, size

    return EncodeCtx(
        index=StyleIndex.from_doc(doc),
        media=media,
        palette=deck.config.palette,
        slide_size=size,
        equation=equation,
        image_size=natural,
        read=read,
    )


def _fmt_object(obj: dict, fctx, where: str) -> SlideObject:
    from creator_studio_doc_format.core import SourceKind

    from .fmt.objects import encode_object
    from .fmt.values import FmtError, error_text, located

    try:
        cj = encode_object(obj, fctx, where)
        co = CanvasObject.model_validate(cj, context=fctx.index.context)
    except FmtError as e:
        raise KeydeckError(str(located(e, where))) from None
    except (ValueError, TypeError) as e:
        raise KeydeckError(f"{where}: {error_text(e)}") from None
    return SlideObject(object=co, source_kind=SourceKind.USER)


def _exact_slide(spec, theme, fctx, where, names, prompts, exact, deck, doc, eq_ctx, placed_eqs):
    from .fmt import obj_placeholder as P
    from .fmt.values import FmtError, error_text, located

    extra: dict = {}
    token = {"TITLE": "title", "BODY": "body", "SLIDE_NUMBER": "slide_number"}
    # In an exact deck title and body name the defined placeholders; elsewhere they
    # fill the same placeholders as on a plain slide.
    keys = ("subtitle",) if exact else ("title", "subtitle", "body")
    slots = placeholder_slots(
        {k: spec[k] for k in keys if k in spec}, spec["layout"], names, where, prompts
    )
    for key, name in slots.items():
        extra[token.get(name, name)] = spec[key]
    spec = {k: v for k, v in spec.items() if k not in keys}

    def make(obj: dict, ow: str):
        if not exact and deckyaml.is_legacy_object(obj):
            return _legacy_object(deck, doc, eq_ctx, obj, ow, placed_eqs, *fctx.slide_size, fctx)
        return _fmt_object(obj, fctx, ow)

    try:
        return P.build_slide(spec, theme, fctx, where, extra, make)
    except FmtError as e:
        raise KeydeckError(str(located(e, where))) from None
    except (ValueError, TypeError) as e:
        raise KeydeckError(f"{where}: {error_text(e)}") from None


def _image(fname: str, x: float, y: float, w: float, h: float, desc: str | None) -> SlideObject:
    return SlideObject(
        object=CanvasObject(
            image=Image(
                geometry=Geometry(position=Position(x=x, y=y), size=Size(width=w, height=h)),
                resource=Resource(indirect=IndirectResource(filename=fname)),
                description=desc,
            )
        )
    )


def _textbox(deck: Deck, obj: dict) -> SlideObject:
    style = None
    props = {}
    if obj.get("size"):
        props["font_size"] = float(obj["size"])
    color = obj.get("color")
    if color:
        hexv = deck.config.palette.get(color, color)
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hexv):
            raise KeydeckError(f"text color {color!r} is not a palette name or #RRGGBB")
        props["character_fill"] = Fill(color=Color(rgba=hex_rgba(hexv)))
    if props:
        style = CharacterProperties(**props)
    paragraphs = [
        Paragraph(contents=[Constituent(run=TextRun(string=line, style=style))])
        for line in obj["text"].split("\n")
    ]
    w = float(obj.get("width") or 800)
    h = float(obj.get("height") or 80)
    return SlideObject(
        object=CanvasObject(
            textbox=Textbox(
                stroke=Stroke(empty=True),
                geometry=Geometry(
                    position=Position(x=float(obj.get("x", 100)), y=float(obj.get("y", 100))),
                    size=Size(width=w, height=h),
                ),
                text=Text(paragraphs=paragraphs),
            )
        )
    )


def _referenced_names(obj, out: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("filename", "identifier") and isinstance(v, str):
                out.add(v)
            else:
                _referenced_names(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _referenced_names(v, out)


def base_layouts(base: Path) -> list[str]:
    """Slide layout names of a base .keyx, in theme order."""
    try:
        theme = KeyxDocument.open(base).presentation.theme
    except Exception as e:
        raise KeydeckError(f"cannot read {base}: {e}") from e
    return list(summarize_slide_layouts(theme)) if theme is not None else []


def save_slim(doc, dest: Path) -> list[str]:
    """Saves ``doc`` to ``dest`` without the Data/ entries main.json and presets.json no
    longer reference (the library's save keeps every resource). Returns the dropped."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "saved.keyx"
        doc.save(tmp, pre_save_hooks=[validate_document])
        refs: set[str] = set()
        with zipfile.ZipFile(tmp) as zin:
            for name in ("main.json", "presets.json"):
                if name in zin.namelist():
                    _referenced_names(json.loads(zin.read(name)), refs)
            out = Path(td) / "slim.keyx"
            dropped = []
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    if info.filename.startswith("Data/") and info.filename[5:] not in refs:
                        dropped.append(info.filename[5:])
                        continue
                    zout.writestr(info, zin.read(info.filename))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out, dest)
    return dropped


def slim_base(src: Path, dest: Path) -> dict:
    """Copies an exported .keyx to ``dest`` keeping only its first slide, and drops
    Data/ entries that main.json/presets.json no longer reference (the library's save
    keeps every resource)."""
    doc = KeyxDocument.open(src)
    pres = doc.presentation
    if not pres.slides:
        raise KeydeckError(f"{src} has no slides")
    if pres.theme is None or not summarize_slide_layouts(pres.theme):
        raise KeydeckError(f"{src} has no slide layouts; export a themed presentation")
    pres.slides = pres.slides[:1]
    dropped = save_slim(doc, dest)
    KeyxDocument.open(dest)  # must still open
    return {
        "base": str(dest),
        "layouts": list(summarize_slide_layouts(KeyxDocument.open(dest).presentation.theme)),
        "dropped": dropped,
        "bytes": dest.stat().st_size,
    }
