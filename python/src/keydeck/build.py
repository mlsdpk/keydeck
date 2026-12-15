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


def _pick(names_available: list[str], wanted: tuple[str, ...]) -> str | None:
    for w in wanted:
        if w in names_available:
            return w
    return None


def _fill_slide(
    slide,
    layout_name: str,
    spec: dict,
    placeholders: list[str],
    where: str,
    prompts: dict[str, str | None],
):
    if spec.get("title"):
        if "TITLE" not in placeholders:
            raise KeydeckError(f"{where}: layout {layout_name!r} has no title placeholder")
        set_slide_placeholder_text(slide, "TITLE", spec["title"])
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
        set_slide_placeholder_text(slide, name, spec["subtitle"].split("\n"))
        used.add(name)
    if spec.get("body") is not None:
        name = _pick([p for p in placeholders if p not in used], BODY_NAMES)
        if not name:
            raise KeydeckError(f"{where}: layout {layout_name!r} has no body placeholder")
        lines, levels = deckyaml.flatten_body(spec["body"], where)
        set_slide_placeholder_text(slide, name, lines, list_levels=levels)
        used.add(name)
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
    for i, spec in enumerate(data["slides"], 1):
        where = f"deck.yaml slide {i}"
        lname = spec["layout"]
        if lname not in layouts:
            raise KeydeckError(
                f"{where}: no layout {lname!r} in the base theme. Available: "
                + ", ".join(repr(n) for n in layouts)
            )
        slide = slide_from_layout(theme, lname)
        names = [p.name for p in layouts[lname] if p.object_case != "image"]
        prompts = {p.name: p.prompt for p in layouts[lname] if p.object_case != "image"}
        _fill_slide(slide, lname, spec, names, where, prompts)
        if spec.get("notes"):
            slide.note = Text(string=spec["notes"])
        if slide.contents is None:
            slide.contents = []
        for j, obj in enumerate(spec.get("objects") or [], 1):
            ow = f"{where} object {j}"
            if "equation" in obj:
                eq_id = latex.validate_id(obj["equation"])
                text, src, comp = ctx.ensure(eq_id)
                size = float(obj.get("size") or src.size)
                w, h = comp.placed(size)
                fname = doc.resources.unique_filename(f"{eq_id}.pdf")
                doc.resources[fname] = comp.pdf.read_bytes()
                x = float(obj.get("x", (W - w) / 2))
                y = float(obj.get("y", (H - h) / 2))
                slide.contents.append(
                    _image(fname, x, y, w, h, latex.make_description(eq_id, text))
                )
                placed_eqs.append((eq_id, latex.sha8(text)))
            elif "image" in obj:
                p = (deck.root / obj["image"]).resolve()
                if not p.is_file():
                    raise KeydeckError(f"{ow}: image {obj['image']} not found")
                nw, nh = image_size(p)
                w = float(obj.get("width") or min(nw, W * 0.6))
                h = float(obj.get("height") or w * nh / nw)
                fname = doc.resources.unique_filename(p.name)
                doc.resources[fname] = p.read_bytes()
                slide.contents.append(
                    _image(
                        fname,
                        float(obj.get("x", (W - w) / 2)),
                        float(obj.get("y", (H - h) / 2)),
                        w,
                        h,
                        None,
                    )
                )
            else:
                slide.contents.append(_textbox(deck, obj))
        built.append(slide)
        skipped.append(bool(spec.get("skipped", False)))
    pres.slides = built
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out, pre_save_hooks=[validate_document])
    for eq_id, sha in placed_eqs:
        ctx.index_add(eq_id, sha)
    return {"slides": len(built), "skipped": skipped, "equations": [e for e, _ in placed_eqs]}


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
    KeyxDocument.open(dest)  # must still open
    return {
        "base": str(dest),
        "layouts": list(summarize_slide_layouts(KeyxDocument.open(dest).presentation.theme)),
        "dropped": dropped,
        "bytes": dest.stat().st_size,
    }
