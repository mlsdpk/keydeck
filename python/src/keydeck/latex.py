"""Equation sources, LaTeX compilation, depth measurement and PDF metadata."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from .deck import ID_RE, Config, KeydeckError

TAG_PREFIX = "texkey:"
HEADER_RE = re.compile(r"^%\s*texkey:(.*)$")
TAG_RE = re.compile(r"^texkey:([a-z0-9][a-z0-9-]*)(?:\s+sha=([0-9a-f]{8}))?\s*$")
MODES = ("display", "inline", "text")


@dataclass
class EqSource:
    body: str
    size: float
    color: str
    mode: str

    def text(self) -> str:
        """Canonical file text: header line, body, trailing newline."""
        size = int(self.size) if float(self.size).is_integer() else self.size
        body = normalize(self.body).strip("\n")
        return f"% texkey: size={size} color={self.color} mode={self.mode}\n{body}\n"

    def to_json(self) -> dict:
        size = int(self.size) if float(self.size).is_integer() else self.size
        return {"body": self.body, "size": size, "color": self.color, "mode": self.mode}


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_source(text: str, cfg: Config) -> EqSource:
    """Parses a ``.tex`` file text; missing header fields fall back to ``cfg``."""
    text = normalize(text)
    first, _, rest = text.partition("\n")
    fields: dict[str, str] = {}
    m = HEADER_RE.match(first.strip())
    if m:
        for k, v in re.findall(r"(\w+)=(\S*)", m.group(1)):
            fields[k] = v
        body = rest
    else:
        body = text
    try:
        size = float(fields["size"]) if fields.get("size") else float(cfg.eq_size)
    except ValueError:
        size = float(cfg.eq_size)
    mode = fields.get("mode") or cfg.eq_mode
    if mode not in MODES:
        mode = cfg.eq_mode
    color = fields.get("color", cfg.eq_color)
    return EqSource(body=body.strip("\n"), size=size, color=color, mode=mode)


def sha8(text: str) -> str:
    return hashlib.sha256(normalize(text).encode()).hexdigest()[:8]


def validate_id(eq_id: str) -> str:
    if not ID_RE.match(eq_id):
        raise KeydeckError(f"invalid equation id {eq_id!r} (must match {ID_RE.pattern})")
    if eq_id.startswith("kd-"):
        # kd-palette.tex / kd-preamble.tex are the wrapper's own files in the build dir
        raise KeydeckError(f"invalid equation id {eq_id!r}: the kd- prefix is reserved")
    return eq_id


def next_free_id(taken: set[str]) -> str:
    n = 1
    while f"eq-{n:03d}" in taken:
        n += 1
    return f"eq-{n:03d}"


# The description is "texkey:<id> sha=<sha8>\n<full .tex text>". Keynote keeps at least
# 16k characters of description unchanged, so the full source always fits.


def make_description(eq_id: str, tex_text: str) -> str:
    tex_text = normalize(tex_text)
    return f"{TAG_PREFIX}{eq_id} sha={sha8(tex_text)}\n{tex_text}"


@dataclass
class Tag:
    id: str
    sha: str | None
    source: str  # the backup .tex text ("" when absent)

    @property
    def valid(self) -> bool:
        """The backup source hashes to the tag's sha."""
        return bool(self.sha) and bool(self.source) and sha8(self.source) == self.sha


def parse_description(desc: str | None) -> Tag | None:
    if not desc:
        return None
    desc = normalize(desc)
    first, _, rest = desc.partition("\n")
    m = TAG_RE.match(first.strip())
    if not m:
        return None
    return Tag(id=m.group(1), sha=m.group(2), source=rest)


# The file an equation image is placed from is named after its id and version, and
# Keynote reports that name as the image's ``file name``, keeps it through save and
# reopen, and carries it with copies. Keynote records every property of a new image as
# its own undo step, so Undo can leave an image without its description; the file name
# still says which equation and version it shows. Keynote stores identical image data
# once and reports the first name for it, so the PDF bytes carry the id and source
# (/TexkeyID, /TexkeySource), which makes them differ between versions and ids.
EQ_FILE_SUFFIX = ".texkey.pdf"
# "<id>.<sha>.texkey 2.pdf": a second copy in one build (unique_filename)
EQ_FILE_RE = re.compile(r"^([a-z0-9][a-z0-9-]*)\.([0-9a-f]{8})\.texkey(?: \d+)?\.pdf$")


def eq_file_name(eq_id: str, sha: str) -> str:
    return f"{eq_id}.{sha}{EQ_FILE_SUFFIX}"


def parse_eq_file_name(name: str | None) -> tuple[str, str] | None:
    """(id, sha) from a file name made by eq_file_name, else None."""
    m = EQ_FILE_RE.match(name or "")
    return (m.group(1), m.group(2)) if m else None


def tag_line(desc: str | None) -> str:
    """The first line of an equation description ("" for other descriptions)."""
    if not desc:
        return ""
    first = normalize(desc).partition("\n")[0]
    return first if first.startswith(TAG_PREFIX) else ""


@dataclass
class Compiled:
    pdf: Path
    width: float  # PDF size in points at 10 pt
    height: float
    depth: float  # depth below the baseline, pt at 10 pt

    def placed(self, size: float) -> tuple[float, float]:
        k = size / 10
        return self.width * k, self.height * k


class LatexError(KeydeckError):
    def __init__(self, message: str, line: int | None, log: str, where: str = "body"):
        super().__init__(message)
        self.line = line
        self.log = log
        self.where = where  # "body" | "preamble" | "palette"

    def to_json(self) -> dict:
        return {
            "ok": False,
            "error": str(self),
            "line": self.line,
            "where": self.where,
            "log": self.log,
        }


def palette_tex(palette: dict[str, str]) -> str:
    lines = [
        f"\\definecolor{{{name}}}{{HTML}}{{{hexv.lstrip('#').upper()}}}"
        for name, hexv in palette.items()
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name)
    ]
    return "\n".join(lines) + "\n"


def color_setup(color: str, palette: dict[str, str]) -> tuple[str, str]:
    """Returns (definition lines, \\color command) for a whole-equation color."""
    if not color:
        return "", ""
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        return f"\\definecolor{{kdcolor}}{{HTML}}{{{color[1:].upper()}}}\n", "\\color{kdcolor}"
    if color in palette or re.fullmatch(r"[A-Za-z]+", color):
        return "", f"\\color{{{color}}}"
    raise KeydeckError(f"invalid color {color!r} (palette name or #RRGGBB)")


TEXT_MODE_DISPLAYS = (
    "\\makeatletter%\n"
    "\\@ifundefined{aligned}{}{%\n"
    "\\renewenvironment{align*}{$\\displaystyle\\aligned[b]}{\\endaligned$}%\n"
    "\\renewenvironment{align}{$\\displaystyle\\aligned[b]}{\\endaligned$}%\n"
    "\\renewenvironment{gather*}{$\\displaystyle\\gathered[b]}{\\endgathered$}%\n"
    "\\renewenvironment{gather}{$\\displaystyle\\gathered[b]}{\\endgathered$}%\n"
    "\\renewenvironment{equation*}{$\\displaystyle}{$}%\n"
    "}%\n"
    "\\makeatother%\n"
)


def wrapper(src: EqSource, palette: dict[str, str]) -> tuple[str, int]:
    """Returns the wrapper document and the 1-based line where the body starts."""
    defs, colorcmd = color_setup(src.color, palette)
    head = (
        "\\documentclass[10pt,preview,border=0pt]{standalone}\n"
        "\\usepackage{xcolor}\n"
        "\\usepackage{varwidth}\n"
        "\\input{kd-palette.tex}\n"
        "\\input{kd-preamble.tex}\n"
        f"{defs}"
        "\\begin{document}%\n"
    )
    if src.mode == "text":
        # A \vbox (varwidth shrinks it to the natural width); its depth is the depth of
        # the last line, so the baseline is the last line's baseline. varwidth cannot
        # shrink amsmath displays (they take the full line width), so the display
        # environments are mapped to their inline forms aligned/gathered with [b].
        head += TEXT_MODE_DISPLAYS
        open_ = f"\\setbox0=\\hbox{{{colorcmd}\\begin{{varwidth}}[b]{{100cm}}%\n"
        close = "\\end{varwidth}}%\n"
    elif src.mode == "inline":
        open_ = f"\\setbox0=\\hbox{{{colorcmd}$%\n"
        close = "$}%\n"
    else:
        open_ = f"\\setbox0=\\hbox{{{colorcmd}$\\displaystyle%\n"
        close = "$}%\n"
    tail = (
        "\\typeout{KDDEPTH=\\the\\dp0}%\n"
        "\\typeout{KDHEIGHT=\\the\\ht0}%\n"
        "\\typeout{KDWIDTH=\\the\\wd0}%\n"
        "\\box0\n"
        "\\end{document}\n"
    )
    pre = head + open_
    body_line = pre.count("\n") + 1
    body = normalize(src.body).strip("\n")
    return pre + body + "\n" + close + tail, body_line


def parse_depth(log: str) -> float:
    """Box depth below the baseline from the KDDEPTH line (may be negative)."""
    m = re.search(r"KDDEPTH=(-?[0-9.]+)pt", log)
    return float(m.group(1)) if m else 0.0


FILE_LINE_RE = re.compile(r"^(.*?\.(?:tex|sty|cls|def|cfg|clo|fd)):(\d+): (.*)$")


def _parse_error(log: str, name: str, body_line: int, nbody: int) -> LatexError:
    """Maps the first error of a ``-file-line-error`` log to body/preamble/palette."""
    lines = log.splitlines()
    tail = "\n".join(lines[-20:])
    for line in lines:
        m = FILE_LINE_RE.match(line)
        if m:
            fname, lnum, msg = m.group(1), int(m.group(2)), m.group(3).strip()
            base = fname.rsplit("/", 1)[-1]
            if base == f"{name}.tex":
                if lnum < body_line:
                    return LatexError(msg, None, tail, "preamble")
                n = lnum - body_line + 1
                return LatexError(msg, min(max(n, 1), max(nbody, 1)), tail, "body")
            if base == "kd-preamble.tex":
                return LatexError(msg, lnum, tail, "preamble")
            if base == "kd-palette.tex":
                return LatexError(msg, lnum, tail, "palette")
            # inside a package loaded by the preamble
            return LatexError(f"{msg} (in {base})", None, tail, "preamble")
    for i, line in enumerate(lines):
        if line.startswith("! "):
            msg = line[2:].strip()
            for context in lines[i : i + 30]:
                m = re.match(r"^l\.(\d+)", context)
                if m:
                    n = int(m.group(1)) - body_line + 1
                    return LatexError(msg, min(max(n, 1), max(nbody, 1)), tail, "body")
            return LatexError(msg, None, tail, "body")
    return LatexError("LaTeX failed", None, tail, "body")


def compile_equation(
    src: EqSource,
    workdir: Path,
    name: str,
    *,
    palette: dict[str, str],
    preamble: Path | None,
    engine: str = "pdflatex",
    meta_id: str | None = None,
    meta_source: str | None = None,
    timeout: float = 30,
) -> Compiled:
    """Compiles ``src`` in ``workdir`` to ``workdir/<name>.pdf``.

    Writes /TexkeyID, /TexkeySource and /TexkeyDepth into the PDF Info dictionary.
    """
    if shutil.which(engine) is None:
        raise KeydeckError(f"{engine} not found on PATH")
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "kd-palette.tex").write_text(palette_tex(palette))
    pre = preamble.read_text() if preamble and preamble.is_file() else ""
    (workdir / "kd-preamble.tex").write_text(pre)
    doc, body_line = wrapper(src, palette)
    tex = workdir / f"{name}.tex"
    tex.write_text(doc)
    pdf = workdir / f"{name}.pdf"
    pdf.unlink(missing_ok=True)
    try:
        r = subprocess.run(
            [
                engine,
                "-interaction=nonstopmode",
                "-halt-on-error",
                "-file-line-error",
                f"{name}.tex",
            ],
            cwd=workdir,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise LatexError(f"{engine} timed out after {timeout:g} s", None, "") from None
    logp = workdir / f"{name}.log"
    log = logp.read_text(errors="replace") if logp.exists() else r.stdout
    nbody = len(normalize(src.body).strip("\n").splitlines())
    if r.returncode != 0 or not pdf.exists():
        raise _parse_error(log, name, body_line, nbody)
    depth = parse_depth(log)
    rd = PdfReader(pdf)
    box = rd.pages[0].mediabox
    width, height = float(box.width), float(box.height)
    write_pdf_meta(
        pdf,
        {
            "/TexkeyID": meta_id or name,
            "/TexkeySource": meta_source if meta_source is not None else src.text(),
            "/TexkeyDepth": f"{depth:.4f}",
        },
    )
    return Compiled(pdf=pdf, width=width, height=height, depth=depth)


def write_pdf_meta(pdf: Path, meta: dict[str, str]) -> None:
    w = PdfWriter(clone_from=str(pdf))
    w.add_metadata(meta)
    tmp = pdf.with_name(f".{pdf.name}.{os.getpid()}-{threading.get_ident()}.tmp.pdf")
    with open(tmp, "wb") as f:
        w.write(f)
    tmp.replace(pdf)


def read_pdf_meta(pdf: Path) -> dict:
    """Returns {id, source, depth, width, height} from a compiled equation PDF."""
    rd = PdfReader(pdf)
    info = rd.metadata or {}
    box = rd.pages[0].mediabox
    try:
        depth = float(info.get("/TexkeyDepth", 0) or 0)
    except ValueError:
        depth = 0.0
    return {
        "id": info.get("/TexkeyID"),
        "source": normalize(str(info.get("/TexkeySource", "") or "")),
        "depth": depth,
        "width": float(box.width),
        "height": float(box.height),
    }


def placed_rect(
    comp_w: float, comp_h: float, comp_d: float, scale: float, left: float, baseline: float
) -> tuple[float, float, float, float]:
    """(x, y, w, h) of an image whose PDF is comp_w x comp_h (depth comp_d) at 10 pt,
    scaled by ``scale`` (= size/10), with the given left edge and baseline."""
    w, h = comp_w * scale, comp_h * scale
    top = baseline - (h - comp_d * scale)
    return left, top, w, h


def baseline_of(y: float, h: float, depth10: float, scale: float) -> float:
    """baseline_y = top + (height - depth*S/10)."""
    return y + h - depth10 * scale


class GeometryCache:
    """sha8 of a .tex text -> {width, height, depth} at 10 pt, in a JSON file."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def get(self, sha: str) -> dict | None:
        return self.data.get(sha)

    def put(self, sha: str, comp: Compiled) -> None:
        self.data[sha] = {"width": comp.width, "height": comp.height, "depth": comp.depth}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # the preview and apply workers of `keydeck serve` both write here
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
